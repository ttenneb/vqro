"""Event-driven launch completion. Events wake callers; they never run effects.

Only a live command callback performs setup. A later explicit finish call has
its own caller authority, never a copied or retained invocation proof.
"""
import collections
import copy
import threading
import time

from vqro_ext import VqroError

PREFIX = 'doc/agent-launch/pending/'
IDENTITY = ('id', 'provider', 'instance', 'backend_ref', 'incarnation')
LIMIT = 128
# Leave time to serialize/send the command reply, not a readiness timeout.
REPLY_MARGIN = 0.25


def identity(resource):
    return {key: resource.get(key) for key in IDENTITY}


def install(ext):
    """Called before Extension.run(), so the setup-only command is registered."""
    if not hasattr(ext, '_agent_launches'):
        ext._agent_launches = Launches(ext)
    return ext._agent_launches


def finish(ext, args):
    """Generic agents.finish_launch dispatcher; no runtime-specific knowledge."""
    host = args.get('host')
    if not isinstance(host, str) or not host or len(host) > 256:
        raise VqroError('finish_launch needs a host resource id', 'invalid')
    row = ext.vqro.call('workspace.get', {'key': PREFIX + host})
    value = row.get('value') if isinstance(row, dict) else None
    value = value if isinstance(value, dict) else {}
    stored_host = value.get('host') if isinstance(value.get('host'), dict) else {}
    launcher, command = value.get('launcher'), value.get('command')
    if (not isinstance(launcher, str) or not launcher or len(launcher) > 128
            or command != launcher + '.finish_launch' or stored_host.get('id') != host):
        rows = ext.vqro.call('resource.list', {'id': host}).get('resources', [])
        current = next((resource for resource in rows if resource.get('id') == host), None)
        state = 'ended' if current and current.get('state') == 'finished' else 'unknown'
        notice = ('Host ' + host + ' has ended; nothing was set up.' if state == 'ended'
                  else 'Unknown launch host ' + host + '; no launch record is available; nothing was set up.')
        ext.notify(notice, 'warn')
        return {'host': host, 'ready': False, 'state': state, 'notice': notice}
    try:
        return ext.invoke(command, {'host': host})
    except VqroError as error:
        if error.kind not in ('not_found', 'unavailable', 'disconnected'):
            raise
        notice = 'The launcher ' + launcher + ' for ' + host + ' is unavailable; nothing was set up by this call.'
        ext.notify(notice, 'warn')
        return {'host': host, 'ready': False, 'state': 'unavailable', 'notice': notice}


class Launches:
    def __init__(self, ext):
        self.ext = ext
        self.command = ext.name + '.finish_launch'
        self.changed = threading.Condition()
        self.records = collections.OrderedDict()
        self.reserved = 0
        self.removed = set()
        ext.command(self.command, 'Finish setup for an observed launch host (host); never spawn or send a prompt')(self.finish)
        ext.on_event(self.event)

    def event(self, kind, data):
        if kind not in ('resource', 'resource.removed', 'missed'):
            return
        # SDK listeners run after cache adoption and outside cache_lock. Never
        # call the core or perform setup on that serial notification thread.
        with self.changed:
            if kind == 'resource.removed':
                self.removed.add(data['id'])
                # Keep pre-reply removals too: a very short-lived host can end
                # before its observed spawn reply reaches the command worker.
                if len(self.removed) > LIMIT * 2:
                    self.removed.intersection_update(self.records)
            elif kind == 'missed':
                with self.ext.cache_lock:
                    self.removed.update(host for host in self.records if host not in self.ext.resources)
            self.changed.notify_all()

    def reserve(self):
        with self.changed:
            # Bound retained callbacks/results. Never evict an unfinished launch.
            while len(self.records) + self.reserved >= LIMIT:
                old = next((host for host, record in self.records.items() if record['stage'] != 'waiting'
                            and record['stage'] != 'setting_up'), None)
                if old is None:
                    raise VqroError('unfinished launch limit; finish existing launches first; nothing spawned', 'overloaded')
                del self.records[old]
                self.removed.discard(old)
            self.reserved += 1

    def cancel_reservation(self):
        with self.changed:
            self.reserved -= 1

    def add(self, spawned, complete, failure):
        host = spawned['id']
        with self.changed:
            self.reserved -= 1
            record = {'host': copy.deepcopy(spawned), 'stage': 'waiting', 'callback_active': True,
                      'complete': complete, 'failure': failure}
            self.records[host] = record
        # Publish the dispatch address while the ORIGINAL callback is live, before
        # waiting. This is a locator, not authority: only the launcher's exact
        # in-memory host/incarnation record can select any setup callbacks.
        value = {'host': identity(spawned), 'launcher': self.ext.name, 'command': self.command}
        try:
            self.ext.apply([{'op': 'set', 'key': PREFIX + host, 'expect': 0, 'value': value}], 'agent launch: setup address')
        except VqroError as error:
            record['index_error'] = error.kind
            self.ext.notify('Launch ' + host + ' exists; finish address unconfirmed (' + error.kind + '); '
                            'use ' + self.command + ' with this host if agents.finish_launch is unavailable. Never replay launch.', 'warn')
        return record

    def observe(self, record, host, agents):
        expected = record['host']
        if host is None:
            return 'ended', None
        if identity(host) != identity(expected):
            return 'replaced', None
        if host.get('state') == 'finished':
            return 'ended', None
        if host.get('available') is False:
            return 'unavailable', None
        found = [row for row in agents if row.get('kind') == 'agent'
                 and row.get('host') == expected['id'] and row.get('available')]
        expected_agents = record.get('expected_agents')
        if found and expected_agents is not None and len(found) != expected_agents:
            return 'ambiguous', None
        return ('ready', copy.deepcopy(found[0])) if found else ('starting', None)

    def wait(self, record):
        try:
            return self._wait(record)
        finally:
            with self.changed:
                record['callback_active'] = False

    def _wait(self, record):
        # One scoped seed read covers a host that vanished before the spawn
        # reply, including a missed/snapshot recovery before add(). Subsequent
        # readiness/liveness waits are exclusively resource-event driven.
        try:
            rows = self.ext.vqro.call('resource.list', {'id': record['host']['id']}).get('resources', [])
            current = next((row for row in rows if row.get('id') == record['host']['id']), None)
            state, _ = self.observe(record, current, [])
            if state not in ('starting', 'ready'):
                record['stage'] = state
                return record['failure'](state)
        except VqroError:
            pass  # Unknown read status is not a reason to replay spawn/setup.
        # An older core's documented default must start at SDK receipt too,
        # not after resource.spawn or the setup-address transaction completes.
        deadline = self.ext.command_deadline(default_ms=30000) if hasattr(self.ext, 'command_deadline') else None
        if deadline is None:
            # Compatibility with an older SDK without command_deadline(); its
            # core's documented default is 30 seconds, never an unlimited wait.
            deadline = time.monotonic() + 30
        with self.changed:
            while True:
                with self.ext.cache_lock:
                    host = self.ext.resources.get(record['host']['id'], record['host'])
                    if record['host']['id'] in self.removed:
                        host = None
                    state, resource = self.observe(record, host, self.ext.resources.values())
                if state not in ('starting', 'ready'):
                    record['stage'] = state
                    return record['failure'](state)
                left = deadline - REPLY_MARGIN - time.monotonic()
                if left <= 0:
                    return self.starting(record, registered=state == 'ready')
                if state == 'ready':
                    record['stage'] = 'setting_up'
                    break
                # Cache inspection and wait share this condition with the event
                # listener: an event before/during admission cannot be lost.
                self.changed.wait(left)
        return self.complete(record, resource, deferred=False)

    def starting(self, record, *, registered=False):
        host = record['host']['id']
        observation = 'the agent registered, but setup has not started' if registered else 'the agent has not registered yet'
        notice = ('starting: ' + observation + '; its request route and session are NOT set up yet; '
                  'run agents.finish_launch {"host":"' + host + '"} when it appears')
        fields = record.get('starting_fields', lambda: {})()
        if fields.get('launch_error'):
            notice += '; ' + fields['launch_error']['message']
        self.ext.notify(notice, 'warn')
        return {'host': host, 'outcome': record['outcome'], 'ready': False, 'state': 'starting', 'notice': notice,
                **fields, 'finish_launch': {'command': 'agents.finish_launch', 'args': {'host': host}}}

    def complete(self, record, resource, *, deferred):
        try:
            answer = record['complete'](resource, deferred=deferred)
        except Exception:
            # Effects may have happened. No second call may replay route/session
            # setup even when the first callback failed or its receipt was lost.
            with self.changed:
                record['stage'] = 'unconfirmed'
            raise
        with self.changed:
            record['answer'] = copy.deepcopy(answer)
            record['stage'] = 'set_up' if answer.get('setup_confirmed', True) else 'unconfirmed'
        return answer

    def finish(self, args):
        host = args.get('host')
        if not isinstance(host, str) or not host or len(host) > 256:
            raise VqroError('finish_launch needs a host resource id', 'invalid')
        with self.changed:
            record = self.records.get(host)
            if record is None:
                notice = ('The launch record for ' + host + ' was lost when ' + self.ext.name
                          + ' restarted or was retired; nothing was set up by this call.')
                self.ext.notify(notice, 'warn')
                return {'host': host, 'ready': False, 'state': 'lost', 'notice': notice}
            if record['callback_active']:
                return {'host': host, 'ready': False, 'state': 'starting',
                        'notice': 'The original launch callback is still waiting or setting up; nothing repeated.'}
        # One explicit read per finish call, never a polling loop or spawn. Do
        # not trust a known-stale event cache to authorize a different host.
        rows = self.ext.vqro.call('resource.list', {'id': host}).get('resources', [])
        current = next((row for row in rows if row.get('id') == host), None)
        observed_state, _ = self.observe(record, current, [])
        agents = (self.ext.vqro.call('resource.list', {'host': host}).get('resources', [])
                  if observed_state == 'starting' else [])
        with self.changed:
            state, resource = self.observe(record, current, agents)
            if state not in ('starting', 'ready'):
                return record['failure'](state)
            stage = record['stage']
            if stage == 'set_up':
                return dict(copy.deepcopy(record['answer']), state='already_set_up', notice='already set up')
            if stage != 'waiting':
                notice = ('Setup is in progress; nothing repeated.' if stage == 'setting_up' else
                          'Setup was already attempted but is unconfirmed; no setup effects were repeated.')
                return {'host': host, 'ready': False, 'state': stage, 'notice': notice}
            if state == 'starting':
                return self.starting(record)
            record['stage'] = 'setting_up'
        return self.complete(record, resource, deferred=True)
