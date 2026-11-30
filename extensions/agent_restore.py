#!/usr/bin/env python3
"""Native-session restart policy. Delivery remains closed; nothing is replayed."""
import copy
import json
import threading
import uuid

from vqro_ext import Extension, VqroError, views_in
from vqro_display import label

PREFIX = 'doc/agent-restore/views/'
MAX_RECORDS = 1024
MAX_BYTES = 16384
RESTART_REASONS = {'stopped_by_restart', 'holder_lost', 'server_stop', 'host_shutdown'}
COMMANDS = {'pi': 'pi.restore', 'codex': 'codex.restore', 'claude-code': 'claude-code.restore'}
ATTEMPTS = 'operational/agent-restore/'
PASS_VIEW = 'restore.pass'


def agent_restore_views(ext):
    return {key[len(PREFIX):] for key in ext.entries if key.startswith(PREFIX)}


def facts(resource):
    return (resource.get('data') or {}).get('agent') or {}


def session(resource):
    value = facts(resource).get('session')
    return value if isinstance(value, dict) else {}


def put_record(ext, view, record):
    record = copy.deepcopy(record)
    if len(json.dumps(record).encode()) > MAX_BYTES:
        raise VqroError('Agent restore record exceeds 16 KiB', 'too_large')
    key = PREFIX + view
    if not ext.version(key) and len(agent_restore_views(ext)) >= MAX_RECORDS:
        raise VqroError('Agent restore record limit reached', 'too_large')
    if ext.value(key) == record:
        return
    result = ext.apply([{'op': 'set', 'key': key, 'value': record, 'expect': ext.version(key)}],
                       'agent-restore: launch/session changed')
    for change in result.get('changes', []):
        if change['key'] == key:
            ext.entries[key] = {'value': record, 'version': change['version']}


def launch_metadata(ext, runtime, account):
    """Nonsecret launch selection; account references, never credentials or argv."""
    binding = None
    if account is not None:
        entry = ext.vqro.call('workspace.get', {'key': 'doc/settings/accounts'})
        binding = {'account': account['id'],
                   'ref': {key: account[key] for key in ('native_provider', 'login_ref', 'secret_ref', 'host') if key in account},
                   'revision': (entry or {}).get('version', 0)}
    return {'configuration': runtime['name'], 'account': binding}


def record_launch(ext, resource, view, runtime, metadata=None):
    """Called inside the authenticated launcher command, never from supplied args."""
    metadata = metadata or {}
    native = session(resource)
    host = ext.resources.get(resource.get('host'), {})
    record = {'resource': resource['id'], 'host': resource.get('host'),
              'runtime': {'Pi': 'pi', 'Pi resume': 'pi', 'Codex': 'codex', 'Claude': 'claude-code'}.get(runtime, runtime),
              'session': native, 'cwd': native.get('cwd') or resource.get('cwd'),
              'provider': host.get('provider') or resource.get('provider'),
              'account': metadata.get('account'), 'configuration': metadata.get('configuration'),
              'model': native.get('model'),
              'principal': resource.get('principal') or facts(resource).get('principal') or facts(resource).get('tool_principal'),
              'title': resource.get('title') or native.get('title') or resource.get('name') or runtime}
    put_record(ext, view, record)


def restart_candidate(record, resources):
    if not isinstance(record, dict) or not record.get('resource'):
        return False
    resource = resources.get(record.get('resource'))
    return resource is None or (resource.get('state') == 'finished'
            and (resource.get('exit') or {}).get('reason') in RESTART_REASONS)


class Attempts:
    """Durable claim before each launch; an uncertain effect is never replayed."""
    def __init__(self, ext):
        self.ext = ext
        ext.vqro.call('operational.register', {'name': 'agent-restore', 'bytes': 4 * 1024 * 1024})
        self.rows = ext.vqro.call('operational.snapshot', {'domain': 'agent-restore'})['entries']

    def get(self, key):
        return copy.deepcopy(self.rows.get(ATTEMPTS + key, {}).get('value'))

    def put(self, key, value):
        key = ATTEMPTS + key
        result = self.ext.vqro.call('operational.apply', {'domain': 'agent-restore',
            'ops': [{'op': 'set', 'key': key, 'value': value, 'expect': self.rows.get(key, {}).get('version', 0)}],
            'note': 'agent-restore: no-replay claim'})
        for change in result['changes']:
            self.rows[key] = {'version': change['version'], 'value': copy.deepcopy(value)}


class Restore:
    def __init__(self, ext, attempts, asynchronous=True):
        self.ext, self.attempts = ext, attempts
        self.asynchronous = asynchronous
        self.epoch = None
        self.lock = threading.RLock()
        self.cards = set()

    def card(self, view, rec, reason):
        native = rec.get('session') or {}
        account = rec.get('account')
        items = [{'type': 'text', 'text': label(rec.get('title') or 'Agent', 512), 'style': 'bold'},
                 {'type': 'text', 'text': 'paused (restart)', 'style': 'warn'},
                 {'type': 'text', 'text': label(reason, 1024), 'style': 'dim'}]
        for title, value in [('Runtime', rec.get('runtime')), ('Folder', rec.get('cwd')),
                             ('Account', account if account is not None else 'shared login'),
                             ('Last session', native.get('id') or 'not observed')]:
            items.append({'type': 'text', 'text': title + ': ' + label(str(value), 4096)})
        for title, command in [('Unpause', 'agent-restore.unpause'), ('Start fresh', 'agent-restore.fresh'),
                               ('Close', 'agent-restore.close')]:
            items.append({'text': title, 'command': command, 'args': {'view': view}})
        return {'kind': 'panel', 'title': label(rec.get('title') or 'Agent', 512), 'items': items,
                'data': {'paused': True, 'reason': 'restart'}}

    def notice(self, view, rec, reason):
        # Synchronously yield the agents publisher before taking live ownership.
        # Suspension is durable so later fact/entry churn cannot steal the card.
        self.ext.invoke('agents.bind', {'view': view, 'resource': None})
        self.ext.publish(view, self.card(view, rec, reason))
        self.cards.add(view)

    def coordination_ready(self):
        status = self.ext.invoke('coord.status', {})
        if status.get('state') != 'ready':
            return False
        preview = self.ext.invoke('coord.scope', {'action': 'inspect', 'scope': 'workspace'})
        epoch = (preview.get('expect') or {}).get('control_epoch')
        return isinstance(epoch, str) and epoch.startswith(self.ext.epoch + ':')

    def reconcile(self, *_):
        with self.lock:
            ext = self.ext
            for view in sorted(agent_restore_views(ext))[:MAX_RECORDS]:
                rec = ext.value(PREFIX + view)
                if not isinstance(rec, dict):
                    continue
                resource = ext.resources.get(rec.get('resource'), {})
                native = session(resource)
                if resource.get('state') == 'live' and native:
                    old = rec.get('session') or {}
                    if (native.get('id'), native.get('native')) != (old.get('id'), old.get('native')):
                        put_record(ext, view, dict(rec, session=native, model=native.get('model'),
                                                  cwd=native.get('cwd') or resource.get('cwd')))
            state = ((ext.live.get(PASS_VIEW) or {}).get('data') or {})
            if state.get('epoch') != ext.epoch or not (state.get('done') is True or state.get('enabled') is False):
                return
            if self.epoch == ext.epoch:
                return
            try:
                if not self.coordination_ready():
                    return
            except VqroError:
                return  # coordination is unavailable: do not start any runtime
            plan = self.attempts.get('pass')
            if not plan or plan.get('epoch') != ext.epoch:
                visible = set()
                active = (ext.value('workspace/active') or {}).get('layout')
                if active:
                    visible = set(views_in(ext.value('layout/' + active) or {}))
                candidates = [view for view in agent_restore_views(ext)
                              if 'view/' + view in ext.entries and restart_candidate(ext.value(PREFIX + view), ext.resources)]
                candidates.sort(key=lambda view: (view not in visible, view))
                plan = {'epoch': ext.epoch, 'views': candidates[:MAX_RECORDS]}
                self.attempts.put('pass', plan)
            self.epoch = ext.epoch
            # One worker gives bounded concurrency=1 even for 200+ panes. Never
            # run this queue on the SDK event thread or make one thread per pane.
            if self.asynchronous:
                threading.Thread(target=self.run_pass, args=(copy.deepcopy(plan),), daemon=True).start()
            else:
                self.run_pass(plan)

    def run_pass(self, plan):
        reserved = {(rec.get('runtime'), (rec.get('session') or {}).get('id'))
                    for view in agent_restore_views(self.ext)
                    if isinstance((rec := self.ext.value(PREFIX + view)), dict)
                    and (self.ext.resources.get(rec.get('resource')) or {}).get('state') == 'live'}
        for view in plan['views']:
            if self.ext.epoch != plan['epoch']:
                return
            rec = copy.deepcopy(self.ext.value(PREFIX + view))
            if not isinstance(rec, dict) or not rec or 'view/' + view not in self.ext.entries:
                continue
            prior = self.attempts.get(view)
            key = (rec.get('runtime'), (rec.get('session') or {}).get('id'))
            if prior and prior.get('epoch') == plan['epoch']:
                reserved.add(key)
                if prior.get('state') != 'resumed':
                    self.notice(view, rec, prior.get('reason') or 'Restore previously attempted; no automatic replay.')
                continue
            if not restart_candidate(rec, self.ext.resources):
                reserved.add(key)
                continue
            if key in reserved and key[1]:
                self.notice(view, rec, 'Session already reserved by another pane; use Start fresh.')
                self.attempts.put(view, {'epoch': plan['epoch'], 'reason': 'Session already reserved; use Start fresh.'})
                continue
            reserved.add(key)
            native = rec.get('session') or {}
            if not native.get('id') or (rec.get('runtime') == 'pi' and not (native.get('native') or {}).get('file')):
                self.notice(view, rec, 'Native session reference was not observed; use Start fresh.')
                self.attempts.put(view, {'epoch': plan['epoch'], 'reason': 'Native session reference missing; use Start fresh.'})
                continue
            command = COMMANDS.get(rec.get('runtime'))
            reason = 'restore for ' + str(rec.get('runtime')) + ' not available yet'
            self.notice(view, rec, reason)
            # The durable claim precedes even an unsupported command. Never retry
            # an uncertain native launch after extension/core disconnection.
            self.attempts.put(view, {'epoch': plan['epoch'], 'reason': 'Restore attempted; no automatic replay.'})
            try:
                if not command:
                    raise VqroError(reason, 'unsupported')
                result = self.ext.invoke(command, {'view': view, 'record': rec})
                if result.get('outcome') != 'resumed' or not result.get('resource'):
                    self.notice(view, rec, result.get('reason') or 'Native resume was not confirmed; use Start fresh.')
                    continue
                # A new endpoint is default-denied already. Record the explicit
                # pause through the normal, revocable pause-only grant; failure
                # cannot grant admission or cause another native launch.
                put_record(self.ext, view, dict(rec, resource=result['resource'], host=result.get('host'), pause_reason='restart'))
                try:
                    scope = 'agent:' + result['resource']
                    preview = self.ext.invoke('coord.scope', {'action': 'inspect', 'scope': scope})
                    paused = self.ext.invoke('coord.scope', {'action': 'pause', 'scope': scope,
                        'expect': preview['expect'], 'op': 'restore-pause:' + uuid.uuid4().hex})
                    if paused.get('state') != 'accepted':
                        raise VqroError('Pause was not confirmed', 'unavailable')
                except VqroError:
                    self.notice(view, rec, 'paused for restart; pause could not be recorded')
                    self.attempts.put(view, {'epoch': plan['epoch'], 'resource': result['resource'],
                        'reason': 'paused for restart; pause could not be recorded'})
                    continue
                # Live content has a single author. Release BEFORE agents.bind
                # synchronously publishes, never after it has claimed the view.
                self.ext.publish(view, None)
                self.ext.invoke('agents.bind', {'view': view, 'resource': result['resource']})
                self.cards.discard(view)
                self.attempts.put(view, {'epoch': plan['epoch'], 'resource': result['resource'],
                    'reason': 'restart', 'state': 'resumed'})
                self.cleanup(rec)
            except VqroError as error:
                message = reason if error.kind in ('not_found', 'unavailable', 'unsupported') else \
                          'Restore unconfirmed (' + error.kind + '); no automatic replay.'
                try:
                    self.notice(view, rec, message)
                except VqroError:
                    # Bind may have adopted its publication before an uncertain
                    # reply. Never steal it back or replay the runtime launch.
                    self.ext.notify(message, 'warn')
            except Exception:
                # Keep the no-replay claim; don't abandon the rest of the bounded queue.
                self.notice(view, rec, 'Restore unconfirmed; no automatic replay.')

    def cleanup(self, rec):
        host = self.ext.resources.get(rec.get('host'), {})
        if host.get('kind') == 'terminal' and host.get('state') == 'finished' \
                and (host.get('exit') or {}).get('reason') in RESTART_REASONS:
            self.ext.vqro.call('resource.forget', {'resource': host['id']})

    def unpause(self, args):
        raise VqroError('Unpause is not available yet.', 'unavailable')

    def fresh(self, args):
        raise VqroError('Start fresh is not available yet.', 'unavailable')

    def close(self, args):
        view = args.get('view')
        if view not in self.cards:
            raise VqroError('Not a paused restart card', 'invalid')
        return self.ext.invoke('panes.close', dict(args, keep=True))


def main():
    ext = Extension('agent-restore', event_types=['entries', 'resource', 'resource.removed', 'view.content', 'command'],
                    view_content={'names': [PASS_VIEW]})
    policy = Restore(ext, Attempts(ext))
    for name, title, handler in [('unpause', 'Unpause agent', policy.unpause),
                                  ('fresh', 'Start fresh agent', policy.fresh),
                                  ('close', 'Close paused agent', policy.close)]:
        ext.command('agent-restore.' + name, title)(handler)
    ext.on_event(policy.reconcile)
    policy.reconcile()
    ext.run()


if __name__ == '__main__':
    main()
