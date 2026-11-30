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
MENU_PREFIX = 'menu/agent-restore.unpause.'
SUPERSEDED = 'this pane now shows another agent; restore skipped'


class ViewSuperseded(Exception):
    pass


def agent_restore_views(ext):
    return {key[len(PREFIX):] for key in ext.entries if key.startswith(PREFIX)}


def mapping(value):
    return value if isinstance(value, dict) else {}


def facts(resource):
    return mapping(mapping(resource.get('data')).get('agent'))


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


def account_observation(resource):
    """Only public binding identity; labels, usage and process epochs are churn."""
    native = facts(resource)
    account = native.get('account') if isinstance(native.get('account'), dict) else {}
    credential = mapping(mapping(native.get('_claude')).get('credential_binding'))
    return {'account': {key: copy.deepcopy(account[key]) for key in ('id', 'provider', 'rev', 'native_provider') if key in account},
            'login_ref': copy.deepcopy(mapping(account.get('native')).get('login_ref')),
            'credential': {key: copy.deepcopy(credential[key]) for key in ('account', 'host', 'ref') if key in credential}}


def binding_conflicts(binding, observed):
    """Positive native evidence must agree even on the initial launch record."""
    published, credential = observed['account'], observed['credential']
    if binding is None:
        return bool(published or credential or observed.get('login_ref'))
    binding = mapping(binding)
    reference = mapping(binding.get('ref'))
    ident = binding.get('account')
    if not isinstance(ident, str) or not ident or not isinstance(binding.get('ref'), dict):
        return True
    return bool((published.get('id') is not None and published['id'] != ident) or
                (credential.get('account') is not None and credential['account'] != ident) or
                (observed.get('login_ref') is not None and observed['login_ref'] != reference.get('login_ref')) or
                (credential.get('host') is not None and credential['host'] != reference.get('host')) or
                (credential.get('ref') is not None and (credential['ref'] != reference.get('secret_ref') or
                                                       credential.get('host') != reference.get('host'))) or
                (published.get('native_provider') is not None and published['native_provider'] != reference.get('native_provider')))


def switched_binding(ext, record, observed):
    """Require positive native reference readback after a switch, never infer shared login."""
    published = observed['account']
    credential = observed['credential']
    ident = published.get('id') or credential.get('account')
    if not isinstance(ident, str) or not ident:
        shared = not published and not credential and record.get('account') is None and not record.get('account_unknown')
        return {'account_unknown': not shared, 'account_observation': observed}
    unknown = {'account_unknown': True, 'account_observation': observed}
    previous = record.get('account_observation') or {}
    saved = mapping(record.get('account'))
    # A delayed first account fact can confirm already validated launcher
    # metadata. This is not a change from one observed binding to another.
    prior_id = (previous.get('account') or {}).get('id') or (previous.get('credential') or {}).get('account')
    if not prior_id and not record.get('account_unknown') and ident == saved.get('account') \
            and not binding_conflicts(saved, observed):
        return {'account_unknown': False, 'account_observation': observed}
    if credential.get('account') and credential['account'] != ident:
        return unknown
    entry = ext.vqro.call('workspace.get', {'key': 'doc/settings/accounts'})
    rows = mapping((entry or {}).get('value')).get('accounts') or []
    rows = rows if isinstance(rows, list) else []
    runtime = {'claude-code': 'claude'}.get(record.get('runtime'), record.get('runtime'))
    selected = next((row for row in rows if isinstance(row, dict) and row.get('id') == ident and row.get('runtime') == runtime), None)
    if not selected or not isinstance(record.get('configuration'), str) or not record['configuration']:
        return unknown
    reference = {key: copy.deepcopy(selected[key]) for key in ('native_provider', 'login_ref', 'secret_ref', 'host') if key in selected}
    confirmed = (runtime == 'codex' and observed.get('login_ref') is not None
                 and observed['login_ref'] == selected.get('login_ref')) or \
                (runtime == 'claude' and credential.get('ref') is not None
                 and credential['ref'] == selected.get('secret_ref') and credential.get('host') == selected.get('host')) or \
                (runtime == 'pi' and published.get('native_provider') is not None
                 and published['native_provider'] == selected.get('native_provider'))
    if not confirmed:
        return unknown
    return {'account': {'account': ident, 'ref': reference, 'revision': entry['version']},
            'configuration': record['configuration'], 'account_unknown': False, 'account_observation': observed}


def record_launch(ext, resource, view, runtime, metadata=None):
    """Called inside the authenticated launcher command, never from supplied args."""
    metadata = metadata or {}
    observed_account = account_observation(resource)
    binding_unknown = binding_conflicts(metadata.get('account'), observed_account)
    native = session(resource)
    host = ext.resources.get(resource.get('host'), {})
    record = {'resource': resource['id'], 'host': resource.get('host'),
              'runtime': {'Pi': 'pi', 'Pi resume': 'pi', 'Codex': 'codex', 'Claude': 'claude-code'}.get(runtime, runtime),
              'session': native, 'cwd': native.get('cwd') or resource.get('cwd'),
              'provider': host.get('provider') or resource.get('provider'),
              'account': metadata.get('account'), 'configuration': metadata.get('configuration'),
              'account_observation': observed_account,
              'account_unknown': binding_unknown,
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
        self.pending_results = {}

    def card(self, view, rec, reason):
        native = rec.get('session') or {}
        account = rec.get('account')
        items = [{'type': 'text', 'text': label(rec.get('title') or 'Agent', 512), 'style': 'bold'},
                 {'type': 'text', 'text': 'paused (restart)', 'style': 'warn'},
                 {'type': 'text', 'text': label(reason, 1024), 'style': 'dim'},
                 {'type': 'text', 'text': 'Unpause affects this agent only; unpause subagents separately for now.', 'style': 'warn'}]
        for title, value in [('Runtime', rec.get('runtime')), ('Folder', rec.get('cwd')),
                             ('Account', account if account is not None else 'shared login'),
                             ('Last session', native.get('id') or 'not observed')]:
            items.append({'type': 'text', 'text': title + ': ' + label(str(value), 4096)})
        for title, command in [('Unpause', 'agent-restore.unpause'), ('Start fresh', 'agent-restore.fresh'),
                               ('Close', 'agent-restore.close')]:
            items.append({'text': title, 'command': command, 'args': {'view': view}})
        return {'kind': 'panel', 'title': label(rec.get('title') or 'Agent', 512), 'items': items,
                'data': {'paused': True, 'reason': 'restart'}}

    @staticmethod
    def notice_items(view):
        return [{'type': 'chips', 'id': 'restart-unpause', 'pin': 'bottom', 'style': 'warn',
                 'text': 'Restored after restart. Unpause subagents separately for now.',
                 'chips': [{'text': 'Unpause', 'command': 'agent-restore.unpause', 'args': {'view': view}}]}]

    def menu(self, view, present):
        key = MENU_PREFIX + view
        if present:
            self.ext.contribute({key: {'where': 'pane', 'label': 'Unpause', 'command': 'agent-restore.unpause',
                'args': {'view': view}, 'when': {'view': view}, 'group': 'agent', 'order': 90}}, exclusive=False)
        elif self.ext.value(key) is not None:
            self.ext.apply([{'op': 'delete', 'key': key, 'expect': self.ext.version(key)}], 'agent-restore: unpaused menu')

    def binding_snapshot(self, view, record, expected=None):
        row = self.ext.vqro.call('workspace.get', {'key': 'view/' + view})
        value = mapping((row or {}).get('value'))
        if row and self.ext.version('view/' + view) <= row['version']:
            self.ext.entries['view/' + view] = copy.deepcopy(row)
        if not row or value.get('kind') != 'panel' or value.get('owner') != 'agents' \
                or value.get('resource') not in (None, record.get('resource')) \
                or (expected is not None and row['version'] != expected):
            raise ViewSuperseded()
        return row

    def follow_binding(self, view, record, row):
        value = mapping((row or {}).get('value'))
        rid = value.get('resource')
        if not rid or rid == record.get('resource') or not value.get('agent_binding'):
            return record
        latest = mapping(self.ext.value(PREFIX + view))
        if latest.get('resource') == rid:
            return latest
        source = next((copy.deepcopy(self.ext.value(PREFIX + other)) for other in agent_restore_views(self.ext)
                       if other != view and mapping(self.ext.value(PREFIX + other)).get('resource') == rid), None)
        if source is None:
            rows = self.ext.vqro.call('resource.list', {'id': rid}).get('resources', [])
            resource = next((item for item in rows if item.get('id') == rid), {})
            source = {'resource': rid, 'host': resource.get('host'), 'runtime': None, 'configuration': None,
                      'provider': resource.get('provider'), 'cwd': resource.get('cwd'), 'session': session(resource),
                      'account': None, 'account_unknown': True, 'account_observation': account_observation(resource),
                      'title': resource.get('title') or resource.get('name') or 'Agent',
                      'principal': resource.get('principal') or facts(resource).get('principal')}
        put_record(self.ext, view, source)
        return source

    def rescue_restored(self, record, result, epoch):
        rid = result['resource']
        view = 'restored-' + uuid.uuid4().hex
        updated = dict(record, resource=rid, host=result.get('host'), pause_reason='restart')
        notices = [{'type': 'text', 'pin': 'bottom', 'style': 'warn',
                    'text': 'restored here: the original pane now shows another agent'}, *self.notice_items(view)]
        presentation = {'kind': 'panel', 'owner': 'agents', 'title': updated.get('title') or 'Restored agent',
                        'resource': rid, 'agent_binding': True, 'publication_paused': True, 'agent_notice': notices}
        if len(agent_restore_views(self.ext)) >= MAX_RECORDS or len(json.dumps(updated).encode()) > MAX_BYTES:
            raise VqroError('Restore record limit reached; resumed agent ' + rid + ' remains paused', 'too_large')
        ops = [{'op': 'set', 'key': PREFIX + view, 'value': updated, 'expect': 0},
               {'op': 'set', 'key': 'view/' + view, 'value': presentation, 'expect': 0}]
        receipt = self.ext.apply(ops, 'agent-restore: preserve superseded restored runtime')
        versions = {item['key']: item.get('version') for item in receipt.get('changes', [])}
        for op in ops:
            version = versions.get(op['key']) or self.ext.version(op['key'])
            if self.ext.version(op['key']) <= version:
                self.ext.entries[op['key']] = {'value': op['value'], 'version': version}
        try:
            self.pause_resource(rid)
        except VqroError:
            self.ext.notify('Restored agent remains default-denied; explicit pause could not be recorded.', 'warn')
        self.attempts.put(view, {'epoch': epoch, 'resource': rid, 'state': 'resumed', 'reason': 'restart'})
        self.ext.invoke('agents.bind', {'view': view, 'resource': rid, 'expect': versions.get('view/' + view) or self.ext.version('view/' + view),
                                       'notice_items': notices})
        self.menu(view, True)
        self.ext.invoke('tabs.show', {'view': view, 'title': presentation['title']})
        self.cleanup(record)

    def superseded(self, view, record, epoch, restored=None):
        try:
            self.ext.publish(view, None)  # release only our own live card
        except VqroError:
            pass
        self.cards.discard(view)
        self.attempts.put(view, {'epoch': epoch, 'resource': record.get('resource'),
                                'state': 'superseded', 'reason': SUPERSEDED})
        row = self.ext.vqro.call('workspace.get', {'key': 'view/' + view})
        self.follow_binding(view, record, row)
        try:
            self.menu(view, False)
            value = mapping((row or {}).get('value'))
            if value.get('resource') and value.get('publication_paused') is not True:
                self.ext.invoke('agents.bind', {'view': view, 'resource': value['resource'], 'expect': row['version'],
                                               'notice_items': value.get('agent_notice') or []})
        except VqroError:
            pass  # a newer human bind wins; never retry over it
        self.ext.notify(SUPERSEDED, 'warn')
        if restored:
            try:
                self.rescue_restored(record, restored, epoch)
            except VqroError as error:
                self.ext.notify('Resumed agent ' + restored['resource'] + ' remains paused; new-tab recovery unconfirmed (' + error.kind + ').', 'warn')

    def notice(self, view, rec, reason, expected=None):
        before = self.binding_snapshot(view, rec, expected)
        try:
            claim = self.ext.invoke('agents.bind', {'view': view, 'resource': None, 'expect': before['version']})
        except VqroError as error:
            if error.kind == 'conflict':
                raise ViewSuperseded() from error
            raise
        claimed = self.binding_snapshot(view, rec, claim['version'])
        self.ext.publish(view, self.card(view, rec, reason))
        self.cards.add(view)
        self.menu(view, True)
        prior = self.attempts.get(view)
        if prior and prior.get('epoch') == self.ext.epoch:
            self.attempts.put(view, dict(prior, binding_version=claimed['version']))
        return claimed

    def commit_binding(self, view, record, record_version, claim, result):
        updated = dict(record, resource=result['resource'], host=result.get('host'), pause_reason='restart')
        presentation = dict(claim['value'], resource=result['resource'], agent_binding=True, publication_paused=True)
        ops = [{'op': 'set', 'key': PREFIX + view, 'value': updated, 'expect': record_version},
               {'op': 'set', 'key': 'view/' + view, 'value': presentation, 'expect': claim['version']}]
        try:
            receipt = self.ext.apply(ops, 'agent-restore: commit observed runtime and view binding')
        except VqroError as error:
            if error.kind == 'conflict':
                raise ViewSuperseded() from error
            raise
        versions = {item['key']: item.get('version') for item in receipt.get('changes', [])}
        for op in ops:
            version = versions.get(op['key']) or self.ext.version(op['key'])
            if self.ext.version(op['key']) <= version:
                self.ext.entries[op['key']] = {'value': op['value'], 'version': version}
        return updated, self.binding_snapshot(view, updated, versions.get('view/' + view) or self.ext.version('view/' + view))

    def scope_operation(self, action):
        window = self.ext.invoke('coord.inbox.window', {})
        epoch = window.get('epoch') if isinstance(window, dict) else None
        if not isinstance(epoch, str) or not epoch:
            raise VqroError('Coordination operation window unavailable', 'unavailable')
        return epoch + ':agent-restore-' + action + ':' + uuid.uuid4().hex

    def pause_resource(self, rid):
        scope = 'agent:' + rid
        preview = self.ext.invoke('coord.scope', {'action': 'inspect', 'scope': scope})
        result = self.ext.invoke('coord.scope', {'action': 'pause', 'scope': scope,
            'expect': preview['expect'], 'op': self.scope_operation('pause')})
        if result.get('state') != 'accepted':
            raise VqroError('Pause was not confirmed', 'unavailable')
        return result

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
                view_row = ext.entries.get('view/' + view)
                followed = self.follow_binding(view, rec, view_row)
                if followed != rec:
                    rec = followed
                    self.ext.notify(SUPERSEDED, 'warn')
                    self.menu(view, False)
                resource = ext.resources.get(rec.get('resource'), {})
                native = session(resource)
                if resource.get('state') == 'live':
                    changed = {}
                    old = rec.get('session') or {}
                    if native and (native.get('id'), native.get('native')) != (old.get('id'), old.get('native')):
                        changed.update(session=native, model=native.get('model'),
                                       cwd=native.get('cwd') or resource.get('cwd'))
                    observed = account_observation(resource)
                    if observed != rec.get('account_observation'):
                        changed.update(switched_binding(ext, rec, observed))
                    if changed:
                        put_record(ext, view, dict(rec, **changed))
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
            row = self.ext.vqro.call('workspace.get', {'key': PREFIX + view})
            rec = copy.deepcopy((row or {}).get('value'))
            if not isinstance(rec, dict) or not rec:
                continue
            try:
                binding = self.binding_snapshot(view, rec)
                self.restore_view(view, rec, row['version'], binding, plan, reserved)
            except ViewSuperseded:
                self.superseded(view, rec, plan['epoch'], self.pending_results.get(view))
            except VqroError as error:
                self.ext.notify('Restore unconfirmed (' + error.kind + '); no automatic replay.', 'warn')
            finally:
                self.pending_results.pop(view, None)

    def restore_view(self, view, rec, record_version, binding, plan, reserved):
            prior = self.attempts.get(view)
            key = (rec.get('runtime'), (rec.get('session') or {}).get('id'))
            if prior and prior.get('epoch') == plan['epoch']:
                reserved.add(key)
                if prior.get('state') not in ('resumed', 'unpaused', 'superseded'):
                    self.notice(view, rec, prior.get('reason') or 'Restore previously attempted; no automatic replay.',
                                prior.get('binding_version'))
                return
            if not restart_candidate(rec, self.ext.resources):
                reserved.add(key)
                return
            if key in reserved and key[1]:
                claim = self.notice(view, rec, 'Session already reserved by another pane; use Start fresh.', binding['version'])
                self.attempts.put(view, {'epoch': plan['epoch'], 'binding_version': claim['version'],
                                         'reason': 'Session already reserved; use Start fresh.'})
                return
            reserved.add(key)
            native = rec.get('session') or {}
            if rec.get('account_unknown'):
                claim = self.notice(view, rec, 'cannot resume: account binding unknown after a switch; use Start fresh.', binding['version'])
                self.attempts.put(view, {'epoch': plan['epoch'], 'binding_version': claim['version'],
                                         'reason': 'cannot resume: account binding unknown after a switch'})
                return
            if not native.get('id') or (rec.get('runtime') == 'pi' and not (native.get('native') or {}).get('file')):
                claim = self.notice(view, rec, 'Native session reference was not observed; use Start fresh.', binding['version'])
                self.attempts.put(view, {'epoch': plan['epoch'], 'binding_version': claim['version'],
                                         'reason': 'Native session reference missing; use Start fresh.'})
                return
            command = COMMANDS.get(rec.get('runtime'))
            reason = 'restore for ' + str(rec.get('runtime')) + ' not available yet'
            claim = self.notice(view, rec, reason, binding['version'])
            original = rec
            # The durable claim precedes even an unsupported command. Never retry
            # an uncertain native launch after extension/core disconnection.
            self.attempts.put(view, {'epoch': plan['epoch'], 'binding_version': claim['version'],
                                     'reason': 'Restore attempted; no automatic replay.'})
            try:
                self.binding_snapshot(view, rec, claim['version'])
                if not command:
                    raise VqroError(reason, 'unsupported')
                result = self.ext.invoke(command, {'view': view, 'record': rec})
                if result.get('outcome') == 'resumed' and result.get('resource'):
                    self.pending_results[view] = copy.deepcopy(result)
                self.binding_snapshot(view, rec, claim['version'])
                if result.get('outcome') != 'resumed' or not result.get('resource'):
                    self.notice(view, rec, result.get('reason') or 'Native resume was not confirmed; use Start fresh.', claim['version'])
                    return
                # A new endpoint is default-denied already. Record the explicit
                # pause through the normal, revocable pause-only grant; failure
                # cannot grant admission or cause another native launch.
                rec, claim = self.commit_binding(view, rec, record_version, claim, result)
                try:
                    self.pause_resource(result['resource'])
                except VqroError:
                    claim = self.notice(view, rec, 'paused for restart; pause could not be recorded', claim['version'])
                    self.attempts.put(view, {'epoch': plan['epoch'], 'resource': result['resource'],
                        'binding_version': claim['version'], 'reason': 'paused for restart; pause could not be recorded'})
                    return
                # Live content has a single author. Release BEFORE agents.bind
                # synchronously publishes, never after it has claimed the view.
                self.binding_snapshot(view, rec, claim['version'])
                self.ext.publish(view, None)
                try:
                    self.ext.invoke('agents.bind', {'view': view, 'resource': result['resource'], 'expect': claim['version'],
                                                   'notice_items': self.notice_items(view)})
                except VqroError as error:
                    if error.kind == 'conflict':
                        raise ViewSuperseded() from error
                    raise
                self.cards.discard(view)
                self.menu(view, True)
                self.attempts.put(view, {'epoch': plan['epoch'], 'resource': result['resource'],
                    'reason': 'restart', 'state': 'resumed'})
                self.cleanup(original)
            except ViewSuperseded:
                raise
            except VqroError as error:
                message = reason if error.kind in ('not_found', 'unavailable', 'unsupported') else \
                          'Restore unconfirmed (' + error.kind + '); no automatic replay.'
                try:
                    self.notice(view, rec, message, claim['version'])
                except VqroError:
                    # Bind may have adopted its publication before an uncertain
                    # reply. Never steal it back or replay the runtime launch.
                    self.ext.notify(message, 'warn')
            except Exception:
                # Keep the no-replay claim; don't abandon the rest of the bounded queue.
                self.notice(view, rec, 'Restore unconfirmed; no automatic replay.', claim['version'])

    def cleanup(self, rec):
        host = self.ext.resources.get(rec.get('host'), {})
        if host.get('kind') == 'terminal' and host.get('state') == 'finished' \
                and (host.get('exit') or {}).get('reason') in RESTART_REASONS:
            self.ext.vqro.call('resource.forget', {'resource': host['id']})

    def unpause(self, args):
        owner = self.ext.owner()
        if not owner or (self.ext.caller() or {}).get('principal') != owner:
            raise VqroError('Only the human workspace owner can unpause a restored agent.', 'not_authorized')
        view = args.get('view') or (args.get('context') or {}).get('view')
        saved = self.ext.vqro.call('workspace.get', {'key': PREFIX + str(view)})
        record = (saved or {}).get('value')
        attempt = self.attempts.get(str(view)) or {}
        if not isinstance(record, dict) or attempt.get('state') == 'superseded' or attempt.get('resource') != record.get('resource'):
            raise VqroError('No confirmed restored runtime is available; use Start fresh.', 'unavailable')
        if record.get('account_unknown'):
            raise VqroError('cannot unpause: account binding unknown after a switch', 'unavailable')
        rid = record['resource']
        try:
            binding = self.binding_snapshot(view, record)
            if binding['value'].get('resource') != rid:
                raise ViewSuperseded()
        except ViewSuperseded as error:
            raise VqroError('Restored view binding changed; nothing unpaused.', 'conflict') from error
        rows = self.ext.vqro.call('resource.list', {'id': rid}).get('resources', [])
        resource = next((row for row in rows if row.get('id') == rid), {})
        if resource.get('kind') != 'agent' or resource.get('state') != 'live' or not resource.get('available') \
                or session(resource).get('id') != (record.get('session') or {}).get('id'):
            raise VqroError('Restored agent is unavailable or its session changed; nothing unpaused.', 'unavailable')
        scope = 'agent:' + rid  # never team:/workspace: and never a runtime launch
        preview = self.ext.invoke('coord.scope', {'action': 'inspect', 'scope': scope})
        result = self.ext.invoke('coord.scope', {'action': 'resume', 'scope': scope,
            'expect': preview['expect'], 'op': self.scope_operation('unpause')})
        if result.get('state') != 'accepted':
            raise VqroError('Unpause was not confirmed; no automatic retry.', 'unavailable')
        self.attempts.put(view, dict(attempt, state='unpaused'))
        try:
            self.binding_snapshot(view, record, binding['version'])
            if view in self.cards:
                self.ext.publish(view, None)
            try:
                self.ext.invoke('agents.bind', {'view': view, 'resource': rid, 'expect': binding['version'], 'notice_items': []})
            except VqroError as error:
                if error.kind == 'conflict':
                    raise ViewSuperseded() from error
                raise
            self.cards.discard(view)
            self.menu(view, False)
            self.ext.notify('Unpaused this agent only; unpause subagents separately for now.', 'ok')
        except ViewSuperseded:
            self.superseded(view, record, self.ext.epoch)
            self.ext.notify('Unpause accepted for the previous agent; the current pane was preserved.', 'warn')
        except VqroError:
            self.ext.notify('Unpause accepted; pane refresh unconfirmed. Do not replay the command.', 'warn')
        return result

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
