"""Caller-owned launch completion; events signal, one worker maintains locators.

Neither recovery nor the worker can spawn, initialize routes/sessions or prompt.
Only a live, authorized command callback can consume the in-memory setup record.
"""
import collections
import contextlib
import copy
import json
import threading
import time
import weakref
import uuid

from vqro_ext import VqroError
from agent_launch_timing import phase, install as install_timing

PREFIX = 'doc/agent-launch/pending/'
IDENTITY = ('id', 'provider', 'instance', 'backend_ref', 'incarnation')
LIMIT = 128
REPLY_MARGIN = 0.25  # serialize/send the reply, not a readiness timeout
SETUP_RESERVE = 10.0  # Codex session's existing 8 s fence plus route/view/record work
JOURNAL_LIMIT = 256


def identity(resource):
    return {key: resource.get(key) for key in IDENTITY}


def command_deadline(ext):
    if hasattr(ext, 'command_deadline'):
        value = ext.command_deadline(default_ms=30000)
        if value is not None:
            return value
    # Older SDK/core compatibility: assume the documented default, never an
    # unlimited callback. The current SDK anchors this fallback at receipt.
    return time.monotonic() + 30


def rpc_budget(ext, deadline, cancel=None):
    budget = getattr(ext.vqro, 'budget', None)
    return budget(deadline - REPLY_MARGIN, cancel=cancel) if budget else contextlib.nullcontext()


def install(ext):
    if not hasattr(ext, '_agent_launches'):
        ext._agent_launches = Launches(ext)
    return ext._agent_launches


def locator(value, host):
    if not isinstance(value, dict) or not isinstance(value.get('host'), dict):
        return None
    launcher, command = value.get('launcher'), value.get('command')
    if (not isinstance(launcher, str) or not launcher or len(launcher) > 128
            or command != launcher + '.finish_launch' or value['host'].get('id') != host):
        return None
    return {'launcher': launcher, 'command': command, 'host': identity(value['host'])}


def remember(ext, kind='missed', data=None):
    """Bounded, untrusted routing hints survive locator cleanup in this lifetime.

    Every dispatch still verifies the CURRENT core command owner. A cache hit is
    never authority and cannot reconstruct a launcher's missing callbacks.
    """
    if kind not in ('entries', 'missed'):
        return
    with ext.cache_lock:
        cache = ext.__dict__.setdefault('_launch_addresses', collections.OrderedDict())
        rows = ((change['key'], change.get('value')) for change in (data or {}).get('changes', [])) if kind == 'entries' else (
            (key, entry.get('value')) for key, entry in ext.entries.items())
        for key, value in rows:
            if key.startswith(PREFIX) and value is not None:
                host = key[len(PREFIX):]
                address = locator(value, host)
                if address is not None:
                    cache[host] = address
                    cache.move_to_end(host)
                    while len(cache) > LIMIT:
                        cache.popitem(last=False)


def finish(ext, args):
    host = args.get('host')
    if not isinstance(host, str) or not host or len(host) > 256:
        raise VqroError('finish_launch needs a host resource id', 'invalid')
    deadline = command_deadline(ext)
    if deadline - time.monotonic() <= REPLY_MARGIN:
        return {'host': host, 'ready': False, 'state': 'starting',
                'notice': 'Callback budget exhausted; no completion was attempted.'}
    with rpc_budget(ext, deadline):
        row = ext.vqro.call('workspace.get', {'key': PREFIX + host})
        if row is not None:
            address = locator(row.get('value') if isinstance(row, dict) else None, host)
            if address is None:
                raise VqroError('launch setup address is malformed; nothing invoked', 'forbidden')
        else:
            with ext.cache_lock:
                address = copy.deepcopy(ext.__dict__.get('_launch_addresses', {}).get(host))
        if address is None and isinstance(args.get('launcher'), str):
            # An optional locator hint is no more trusted than the ordinary row.
            # It still goes through the CURRENT core ownership check below; the
            # genuine handler alone can authorize/claim its in-memory record.
            hint = args['launcher']
            address = locator({'launcher': hint, 'command': hint + '.finish_launch', 'host': {'id': host}}, host)
        if address is None:
            rows = ext.vqro.call('resource.list', {'id': host}).get('resources', [])
            current = next((row for row in rows if row.get('id') == host), None)
            state = 'ended' if current and current.get('state') == 'finished' else 'unknown'
            return {'host': host, 'ready': False, 'state': state,
                    'notice': ('Host ' + host + ' has ended; nothing was set up by this call.' if state == 'ended' else
                               'No launch record for ' + host + ' is available; nothing was set up by this call.')}
        command, launcher = address['command'], address['launcher']
        rows = ext.vqro.call('command.list', {'paged': True, 'name': command, 'limit': 1, 'summary': True}).get('commands', [])
        registered = next((row for row in rows if row.get('name') == command), None)
        if registered is None or registered.get('owner') != 'ext:' + launcher:
            raise VqroError('launch setup command is not registered to its recorded launcher; nothing invoked', 'forbidden')
        if registered.get('available') is False:
            return {'host': host, 'ready': False, 'state': 'unavailable',
                    'notice': 'The launcher ' + launcher + ' is unavailable; nothing was set up by this call.'}
        with ext.cache_lock:
            cache = ext.__dict__.setdefault('_launch_addresses', collections.OrderedDict())
            cache[host] = address
            cache.move_to_end(host)
            while len(cache) > LIMIT:
                cache.popitem(last=False)
        return ext.invoke(command, {'host': host}, owner='ext:' + launcher)


class Launches:
    def __init__(self, ext):
        install_timing(ext)
        self.notice_instance = 'launch-manager:'+uuid.uuid4().hex
        self.notice_snapshot_generation = 0  # only the synchronous cache-lock hook writes this
        self.ext, self.command = ext, ext.name + '.finish_launch'
        self.changed = threading.Condition()
        self.records, self.completed = collections.OrderedDict(), collections.OrderedDict()
        self.tickets = set()
        self.retiring, self.index_pending, self.index_confirmed, self.index_gone = set(), set(), set(), set()
        self.serial = self.snapshot_generation = self.journal_floor = 0
        self.removals = collections.deque(maxlen=JOURNAL_LIMIT)
        self.notice_observations = collections.deque(maxlen=JOURNAL_LIMIT)
        self.notice_observation_floor = 0
        self.notice_spawn_markers = collections.OrderedDict()
        self.work_generation = 0
        self.wake = threading.Event()
        self.snapshot_wake = threading.Event()
        ext.command(self.command, 'Finish your observed launch (host); never spawn or send a prompt',
                    execution={'script': True} if ext.name == 'pi' else None)(self.finish)
        ext.on_event(self.event)
        # Snapshot hooks hold cache_lock: only signal an Event, never changed.
        # The RPC-free notifier is independent of potentially busy locator RPCs.
        ext.on_snapshot(self._notice_snapshot)
        # The idle worker holds no strong reference to an abandoned test facade.
        weakref.finalize(self, self.wake.set)
        weakref.finalize(self, self.snapshot_wake.set)
        threading.Thread(target=self._worker, args=(weakref.ref(self), self.wake), daemon=True,
                         name='launch-locators-' + ext.name).start()
        threading.Thread(target=self._snapshot_notifier, args=(weakref.ref(self), self.snapshot_wake), daemon=True,
                         name='launch-snapshots-' + ext.name).start()
        self.wake.set()  # reconcile previous-lifetime rows using positive facts only

    def _notice_snapshot(self, _snapshot):
        # SDK calls this BEFORE replacing its cache, while holding cache_lock.
        # Fence private provenance synchronously; never acquire changed here.
        # Locator reconciliation keeps its existing asynchronous wake path.
        self.notice_snapshot_generation += 1
        self.snapshot_wake.set()

    @staticmethod
    def _worker(reference, wake):
        while True:
            wake.wait()
            wake.clear()
            manager = reference()
            if manager is None:
                return
            try:
                manager.reconcile()
            except Exception as error:
                # No timer/retry loop and no native effect: a subsequent resource,
                # provider or index event provides the next reconciliation chance.
                log = getattr(manager.ext, 'log', lambda *_: None)
                log('launch locator reconciliation unconfirmed:', getattr(error, 'kind', 'extension'))
            finally:
                del manager

    @staticmethod
    def _snapshot_notifier(reference, wake):
        while True:
            wake.wait()
            wake.clear()
            manager = reference()
            if manager is None:
                return
            try:
                # Hooks precede installation under cache_lock. Wait for that
                # install, release cache_lock, THEN acquire changed: never reverse
                # the waiter's changed -> cache_lock order. No RPC or setup here.
                with manager.ext.cache_lock:
                    pass
                with manager.changed:
                    manager.changed.notify_all()
                manager.wake.set()  # best-effort locator reconciliation, separately
            finally:
                del manager

    def event(self, kind, data):
        if kind not in ('resource', 'resource.removed', 'provider', 'entries', 'missed', 'effect'):
            return
        if kind=='effect' and (data.get('method')!='resource.spawn' or data.get('outcome')!='observed'
                or not isinstance(data.get('effect'),str) or not 0<len(data['effect'])<=4096):
            return
        if kind == 'entries' and not any(row.get('key', '').startswith(PREFIX) for row in data.get('changes', [])):
            return
        # Only bounded admission knowledge/signals here. RPC, retirement and
        # durable cleanup stay on the worker, never the serial event thread.
        with self.changed:
            self.serial += 1
            with self.ext.cache_lock:
                core_epoch,core_seq = self.ext.epoch,getattr(self.ext,'seq',None)
            if kind=='effect':
                marker = {'epoch':core_epoch,'seq':core_seq}
                prior = self.notice_spawn_markers.get(data['effect'])
                self.notice_spawn_markers[data['effect']] = marker if prior in (None,marker) else False
                self.notice_spawn_markers.move_to_end(data['effect'])
                while len(self.notice_spawn_markers)>JOURNAL_LIMIT: self.notice_spawn_markers.popitem(last=False)
            observed = None
            if kind=='resource':
                from agent_notice_repair import child_observation
                observed = child_observation(data.get('resource',data))
            elif kind=='resource.removed':
                rid = data.get('id')
                observed = {'removed':rid} if isinstance(rid,str) and len(rid)<=4096 else {'unknown':True}
            if observed is not None:
                observed.update(core_epoch=core_epoch,core_seq=core_seq)
                if observed.get('unknown'): self.notice_observation_floor = self.serial
                if len(self.notice_observations)==self.notice_observations.maxlen:
                    self.notice_observation_floor = max(self.notice_observation_floor,self.notice_observations[0][0])
                self.notice_observations.append((self.serial,observed))
            if kind == 'resource.removed':
                if len(self.removals) == self.removals.maxlen:
                    self.journal_floor = self.removals[0][0]
                self.removals.append((self.serial, data['id']))
            if kind == 'missed':
                self.snapshot_generation += 1
            if kind == 'entries':
                self.index_gone.update(row['key'][len(PREFIX):] for row in data.get('changes', [])
                                       if row.get('key', '').startswith(PREFIX) and row.get('value') is None
                                       and row['key'][len(PREFIX):] in (self.index_pending | self.retiring | self.index_confirmed))
            self.work_generation += 1
            if kind in ('resource','resource.removed'):
                from agent_notice_repair import seal_child,observe_child
                for record in self.records.values():
                    origin = record.get('notice_origin')
                    if not origin: continue
                    observe_child(self,record)
                    state, resource = self.state(record)
                    if state=='ready': seal_child(self,record,resource)
                # Completed records retain authority too; disappearance must
                # fence them before an identical pin can reappear later.
                for record in self.completed.values():
                    if record.get('notice_origin'): observe_child(self,record)
            self.changed.notify_all()
        self.wake.set()

    def await_notice_marker(self,record,*,deadline=None):
        from agent_notice_continuity import birth_marker
        from agent_notice_repair import _view_continuous
        end = (command_deadline(self.ext) if deadline is None else deadline)-REPLY_MARGIN
        with self.changed:
            while True:
                origin = record.get('notice_origin')
                with self.ext.cache_lock:
                    if not origin or not _view_continuous(self,record,origin) or origin['ticket_serial']<self.notice_observation_floor:
                        raise VqroError('Original view is unavailable while waiting for Core spawn marker.','unavailable',
                                       data={'outcome':'rejected','sent':False})
                    marker = birth_marker(self,origin)
                if marker is False:
                    raise VqroError('Core spawn marker epoch/cut is unavailable.','unavailable',data={'outcome':'rejected','sent':False})
                if marker is not None: return
                left = end-time.monotonic()
                if left<=0:
                    raise VqroError('Core spawn marker not processed within this command deadline; never relaunch.','timeout',
                                   data={'outcome':'rejected','sent':False})
                self.changed.wait(left)  # effect listener signals; no polling/RPC/fresh/replay

    def wait_resource(self, predicate, *, timeout, deadline):
        """Observe publication in the SDK cache; never poll or replay an effect.

        The listener is installed before launch. Holding changed across the cache
        check and Condition.wait prevents a resource event from being lost between
        them. SDK listeners run after releasing cache_lock (including missed reloads).
        This stays on the command thread and shares its remaining reply budget.
        Recheck even at expiry: a concurrent SDK fresh() can install matching facts
        and suppress their queued event before the snapshot worker notifies changed.
        """
        end = min(time.monotonic() + timeout, deadline - REPLY_MARGIN)
        with self.changed:
            while True:
                with self.ext.cache_lock:
                    if not self.ext.__dict__.get('_degraded'):
                        row = next((row for row in self.ext.resources.values() if predicate(row)), None)
                        if row is not None:
                            return copy.deepcopy(row)
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self.changed.wait(left)

    def addresses(self):
        with self.ext.cache_lock:
            return {key[len(PREFIX):]: (copy.deepcopy(entry), locator(entry.get('value'), key[len(PREFIX):]))
                    for key, entry in self.ext.entries.items() if key.startswith(PREFIX)
                    and isinstance(entry.get('value'), dict) and entry['value'].get('launcher') == self.ext.name}

    def reserve(self, *, notice_parent=None):
        with self.changed:
            durable = set(self.addresses())
            if len(durable | set(self.records) | self.retiring) + len(self.tickets) >= LIMIT:
                raise VqroError('unfinished launch/index capacity; wait for lifecycle cleanup; nothing spawned', 'overloaded')
            caller = self.ext.caller() or {}
            with self.ext.cache_lock:
                from agent_notice_continuity import reservation_baseline
                baseline = reservation_baseline(self.ext,notice_parent) if notice_parent is not None else None
                ticket = (self.serial, self.snapshot_generation, object(), caller.get('principal'), caller.get('initiator'),
                          self.notice_snapshot_generation,baseline)
            self.tickets.add(ticket)
            return ticket

    def cancel_reservation(self, ticket):
        with self.changed:
            self.tickets.discard(ticket)

    def add(self, spawned, complete, failure, *, ticket, deadline, outcome):
        host = spawned['id']
        with self.changed:
            self.tickets.discard(ticket)
            if host in self.records or host in self.completed:
                raise VqroError('host already has launch setup state; inspect it, never replay launch', 'indeterminate')
            record = {'host': copy.deepcopy(spawned), 'principal': ticket[3], 'initiator': ticket[4], 'stage': 'waiting',
                      'callback_active': True, 'complete': complete, 'failure': failure, 'deadline': deadline,
                      'outcome': outcome, 'cancel': threading.Event(), 'terminal': None, 'notification': None,
                      'ticket_serial': ticket[0], 'snapshot_generation': ticket[1], 'probed_generation': -1,
                      'notice_snapshot_generation': ticket[5], 'notice_baseline':ticket[6],
                      'uncertain': ticket[0] < self.journal_floor or ticket[1] != self.snapshot_generation,
                      'observation_error': None, 'observed_host': copy.deepcopy(spawned), 'progress': {}}
            if any(rid == host for _, rid in self.removals):
                record['terminal'] = 'ended'
                record['cancel'].set()
            self.records[host] = record
            self.work_generation += 1
        self.wake.set()
        return record

    @staticmethod
    def host_state(expected, current):
        if current is None:
            return 'ended'
        if identity(current) != identity(expected):
            return 'replaced'
        if current.get('state') == 'finished':
            return 'ended'
        if current.get('available') is False:
            return 'unavailable'
        return 'live'

    @staticmethod
    def describe(record, answer):
        """Carry immutable launcher display facts through every post-spawn outcome."""
        answer = dict(copy.deepcopy(record.get('launch_context') or {}), **answer)
        suffix = ' · ' + record['launch_label'] if record.get('launch_label') else ''
        if suffix and isinstance(answer.get('notice'), str) and not answer['notice'].endswith(suffix):
            answer['notice'] += suffix
        return answer

    def _archive(self, record, answer):
        host = record['host']['id']
        if record.get('notice_origin') and (record.get('uncertain') or record.get('observation_error')):
            record['notice_origin']['invalid'] = 'observation_uncertain_at_archive'
        self.records.pop(host, None)
        self.retiring.add(host)
        self.completed[host] = {'host': copy.deepcopy(record['host']), 'principal': record['principal'], 'initiator': record['initiator'],
                                'stage': record['stage'], 'terminal': record['terminal'], 'answer': copy.deepcopy(self.describe(record, answer)),
                                'launch_context': copy.deepcopy(record.get('launch_context') or {}), 'launch_label': record.get('launch_label'),
                                **({'notice_origin':record['notice_origin']} if record.get('notice_origin') else {})}
        self.completed.move_to_end(host)
        while len(self.completed) > LIMIT:
            self.completed.popitem(last=False)

    def reconcile(self):
        addresses = self.addresses()
        with self.ext.cache_lock:
            resources, providers = dict(self.ext.resources), copy.deepcopy(self.ext.providers)
        probes = []
        with self.changed:
            generation = self.work_generation
            self.index_pending.difference_update(self.index_gone)
            self.index_confirmed.difference_update(self.index_gone)
            self.retiring.difference_update(self.index_gone)
            self.index_gone.clear()
            for host, record in list(self.records.items()):
                if record['snapshot_generation'] != self.snapshot_generation or record['ticket_serial'] < self.journal_floor:
                    record['uncertain'] = True
                if any(rid == host for _, rid in self.removals):
                    record['terminal'] = 'ended'
                current = resources.get(host)
                if current is not None:
                    state = self.host_state(record['host'], current)
                    record['observed_host'] = copy.deepcopy(current)
                    if state in ('ended', 'replaced'):
                        record['terminal'] = state
                    if state == 'unavailable':
                        record['cancel'].set()
                    elif record['stage'] == 'waiting' and not record['terminal']:
                        record['cancel'].clear()
                if record['terminal']:
                    record['cancel'].set()
                    record['stage'] = 'retired'
                    self._archive(record, {'host': host, 'ready': False, 'state': record['terminal'],
                                          'notice': 'Host ' + host + ' ' + record['terminal'] + '; setup was not replayed.'})
                elif record['uncertain'] and record['probed_generation'] != generation:
                    record['probed_generation'] = generation
                    probes.append((record, self.snapshot_generation, self.journal_floor))
            self.changed.notify_all()
        for record, probe_snapshot, probe_floor in probes:
            host = record['host']['id']
            try:
                rows = self.ext.vqro.call('resource.list', {'id': host}).get('resources', [])
                current = next((row for row in rows if row.get('id') == host), None)
                state = self.host_state(record['host'], current)
                with self.changed:
                    if host not in self.records:
                        continue
                    record['observed_host'] = copy.deepcopy(current)
                    if (state == 'live' and (probe_snapshot != self.snapshot_generation or probe_floor != self.journal_floor)):
                        continue  # newer recovery knowledge must get its own causal probe
                    if any(rid == host for _, rid in self.removals):
                        state = 'ended'
                    record['uncertain'] = False
                    record['snapshot_generation'] = self.snapshot_generation
                    record['ticket_serial'] = self.serial
                    record['observation_error'] = None
                    if state in ('ended', 'replaced'):
                        record['terminal'] = state
                        record['cancel'].set()
                        record['stage'] = 'retired'
                        self._archive(record, {'host': host, 'ready': False, 'state': state,
                                              'notice': 'Host ' + host + ' ' + state + '; setup was not replayed.'})
                    self.changed.notify_all()
            except VqroError as error:
                with self.changed:
                    record['observation_error'] = error.kind
                    self.changed.notify_all()
        # A successful publication can precede its cache event. Resolve cleanup
        # with a causal key read, never mistake an older recovered cache for proof
        # that a locator was deleted. Uncertain original sets are NOT resent.
        with self.changed:
            tracked = set(self.records) | self.retiring | self.index_pending
            self.index_confirmed.intersection_update(tracked)
            self.index_confirmed.update(host for host, (_, address) in addresses.items() if address is not None and host in tracked)
            lagging = self.retiring & self.index_confirmed - set(addresses)
        for host in lagging:
            try:
                row = self.ext.vqro.call('workspace.get', {'key': PREFIX + host})
            except VqroError:
                continue
            if row is None:
                with self.changed:
                    self.retiring.discard(host)
                    self.index_pending.discard(host)
                    self.index_confirmed.discard(host)
            else:
                address = locator(row.get('value'), host)
                if address is not None and address['launcher'] == self.ext.name:
                    addresses[host] = (row, address)
                else:
                    # An unrelated newer edit is not our locator to erase.
                    with self.changed:
                        self.retiring.discard(host)
                        self.index_pending.discard(host)
                        self.index_confirmed.discard(host)
        # Locators are ordinary metadata, not delegated authority. Publishing and
        # deleting them autonomously cannot perform any route/session/native work.
        with self.changed:
            active = dict(self.records)
            retiring = set(self.retiring)
            unpublished = retiring - self.index_pending - set(addresses)
            self.retiring.difference_update(unpublished)
        ops = []
        for host, (entry, address) in addresses.items():
            current = resources.get(host)
            provider = providers.get((address or {}).get('host', {}).get('provider'), {})
            synced = provider.get('connected') is True and provider.get('synced') is True
            stale = address is not None and (current is not None and self.host_state(address['host'], current) in ('ended', 'replaced')
                                             or current is None and synced)
            if host in retiring or (host not in active and stale):
                ops.append({'op': 'delete', 'key': PREFIX + host, 'expect': entry['version']})
        for host, record in active.items():
            if host not in addresses and host not in self.index_pending and host not in retiring:
                ops.append({'op': 'set', 'key': PREFIX + host, 'expect': 0,
                            'value': {'host': identity(record['host']), 'launcher': self.ext.name, 'command': self.command,
                                      'principal': record['principal'], 'initiator': record['initiator']}})
        if ops:
            more_ops = len(ops) > LIMIT
            ops = ops[:LIMIT]
            with self.changed:
                self.index_pending.update(op['key'][len(PREFIX):] for op in ops if op['op'] == 'set')
            try:
                self.ext.apply(ops, 'agent launch: reconcile setup addresses')
            except VqroError as error:
                # Keep uncertain publication/cleanup in the bounded capacity
                # ledger. In particular, never resend an uncertain set after a
                # later absent read; its original commit may still arrive.
                data = error.data if isinstance(error.data, dict) else {}
                if error.kind == 'conflict' or data.get('outcome') == 'rejected' or data.get('sent') is False:
                    rejected = {op['key'][len(PREFIX):] for op in ops if op['op'] == 'set'}
                    with self.changed:
                        self.index_pending.difference_update(rejected)
                        self.retiring.difference_update(rejected - set(self.records) - set(addresses))
                        self.changed.notify_all()
            else:
                with self.changed:
                    deleted = {op['key'][len(PREFIX):] for op in ops if op['op'] == 'delete'}
                    self.index_confirmed.update(op['key'][len(PREFIX):] for op in ops if op['op'] == 'set')
                    self.index_confirmed.difference_update(deleted)
                    self.index_pending.difference_update(deleted)
                    self.retiring.difference_update(deleted)
                    self.changed.notify_all()
                if more_ops:
                    self.wake.set()
        with self.changed:
            notices = [(record, record['notification']) for record in self.records.values()
                       if record['notification'] and not record['callback_active'] and record['stage'] == 'waiting']
            for record, _ in notices:
                record['notification'] = None
        for _, notice in notices:
            # Delivery can lag an explicit finish. This is the launch reply's
            # observation, not a new claim about the agent's current readiness.
            self.ext.notify('Launch reply observation: ' + notice, 'warn')
        with self.changed:
            self.index_confirmed.intersection_update(set(self.records) | self.retiring | self.index_pending)
            self.changed.notify_all()

    def state(self, record):
        if record['terminal']:
            return record['terminal'], None
        if any(rid == record['host']['id'] for _, rid in self.removals):
            return 'ended', None
        if (record['uncertain'] or record['snapshot_generation'] != self.snapshot_generation
                or record['ticket_serial'] < self.journal_floor):
            return 'unknown', None
        with self.ext.cache_lock:
            if record.get('notice_origin'):
                from agent_notice_continuity import birth_marker
                if not isinstance(birth_marker(self,record['notice_origin']),dict): return 'unknown',None
            current = self.ext.resources.get(record['host']['id'], record['observed_host'])
            # A causal probe can prove absence after a recovered snapshot that
            # predates admission. Never resurrect it from the creation receipt.
            if record['observed_host'] is None:
                current = None
            elif current is not None:
                record['observed_host'] = copy.deepcopy(current)
            state = self.host_state(record['host'], current)
            rows = list(self.ext.resources.values())
        if state != 'live':
            return state, None
        found = [row for row in rows if row.get('kind') == 'agent' and row.get('host') == record['host']['id'] and row.get('available')]
        if found and record.get('expected_agents') is not None and len(found) != record['expected_agents']:
            return 'ambiguous', None
        return ('ready', copy.deepcopy(found[0])) if found else ('starting', None)

    def starting(self, record, *, registered=False, unknown=False):
        host = record['host']['id']
        observed = ('host observation is unavailable' if unknown else 'the agent registered, but setup has not started'
                    if registered else 'the agent has not registered yet')
        notice = ('starting: ' + observed + '; its request route and session are NOT set up yet; '
                  'run agents.finish_launch {"host":"' + host + '"} when it appears')
        # No RPC on this return path, even for Pi diagnostics/notifications. The
        # worker publishes the locator/notice. The optional launcher hint lets
        # the SAME registry-verified dispatcher work before that write is seen.
        fields = record.get('starting_fields', lambda _: {})(record['observed_host'])
        if fields.get('launch_error'):
            notice += '; ' + fields['launch_error']['message']
        notice += '; if its address is not available yet, include launcher:"' + self.ext.name + '" from finish_launch.args'
        notice = self.describe(record, {'notice': notice})['notice']
        record['notification'] = notice
        self.wake.set()
        return {'host': host, 'outcome': record['outcome'], 'ready': False, 'state': 'starting', 'notice': notice, **fields,
                'host_state': 'unknown' if unknown else 'observed',
                'notices': {'state':'not set up','reason':'original launch setup has not completed'},
                'finish_notice': {'required':record.get('notice_required',False),'state':'not_armed','recipient':'none','observation':'launch_setup'},
                'finish_launch': {'command': 'agents.finish_launch', 'args': {'host': host, 'launcher': self.ext.name}},
                'next': {'text': 'finish only this already spawned host; never launch it again',
                         'argv': ['vqro', 'run', 'agents.finish_launch', json.dumps({'host': host, 'launcher': self.ext.name})]}}

    def wait(self, record):
        try:
            with rpc_budget(self.ext, record['deadline']):
                with phase(self.ext, 'registration', record['host']['id']), self.changed:
                    while True:
                        from agent_notice_repair import observe_child
                        observe_child(self,record)
                        state, resource = self.state(record)
                        if state=='ready':
                            from agent_notice_repair import seal_child
                            seal_child(self,record,resource)  # BEFORE any ready-but-deferred return
                        if state not in ('starting', 'ready', 'unknown'):
                            return record['failure'](state, record['observed_host'],
                                report=record['deadline'] - time.monotonic() > REPLY_MARGIN + 1)
                        remaining = record['deadline'] - REPLY_MARGIN - time.monotonic()
                        left = remaining - SETUP_RESERVE
                        # Check current cached readiness, but never spend the setup
                        # reserve: even a previously admitted waiter may wake late.
                        # Equality is allowed; any smaller budget remains finishable.
                        if state == 'ready' and left >= 0:
                            record['cancel'].clear()
                            record['setup_deadline'] = record['deadline']
                            record['stage'] = 'setting_up'
                            break
                        if left <= 0 or (state == 'unknown' and record['observation_error']):
                            return self.starting(record, registered=state == 'ready', unknown=state == 'unknown')
                        self.changed.wait(left)
                with rpc_budget(self.ext, record['deadline'], record['cancel']):
                    return self.complete(record, resource, deferred=False)
        finally:
            with self.changed:
                record['callback_active'] = False
            self.wake.set()

    def complete(self, record, resource, *, deferred):
        from agent_launch_timing import setup_step, setup_problem, typed_problem, error_category, failed
        returned = False
        try:
            with phase(self.ext, 'setup', record['host']['id']):
                answer = record['complete'](resource, deferred=deferred)
            returned = True
            setup_step(record, 'record_confirm')
            if record['cancel'].is_set() or not answer.get('setup_confirmed', True):
                raise VqroError('setup confirmation unavailable', 'unavailable')
            record['stage'] = 'set_up'
        except Exception as error:
            # Report the original observed cause, not the synthetic unavailable
            # used by the existing confirmation guard. This adds no retry/claim.
            previous = record['progress'].get('setup_diagnostic')
            if record['cancel'].is_set():
                problem = setup_problem(record, 'cancelled')
            elif returned and isinstance(previous, dict):
                problem = typed_problem(previous.get('step'), previous.get('category'))
                record['progress']['setup_diagnostic'] = problem
            else:
                problem = setup_problem(record, 'record_unconfirmed' if returned else error_category(error))
            record['stage'] = 'partial'
            # A completed callback may report known post-spawn placement failure. Preserve
            # that evidence/next action when the confirmation guard archives it as partial.
            reported = {key: copy.deepcopy(answer[key]) for key in ('membership', 'placement', 'next')
                        if returned and key in answer}
            state = 'indeterminate' if returned and answer.get('state') == 'indeterminate' else 'partial'
            answer = {'host': record['host']['id'], 'agent': resource['id'], 'outcome': record['outcome'],
                      'ready': False, 'setup_confirmed': False, 'state': state,
                      'notice': 'Setup cut short (' + str(getattr(error, 'kind', 'extension'))
                                + '); some steps may have happened. No setup effect will be replayed.',
                      **copy.deepcopy(record['progress']), **reported}
            if 'notices' in answer or 'notice_required' in record:
                from agent_notices_setup import describe_notices
                describe_notices(answer, required=record.get('notice_required', False))
            answer = self.describe(record, answer)
            with self.changed:
                self._archive(record, answer)
            self.wake.set()
            if not record.get('failure_observed'):
                record['failure_observed'] = True  # lossy offer, never a logging retry
                failed(self.ext, problem, record['host']['id'])
            if not isinstance(error, VqroError) or error.kind not in ('timeout', 'unavailable', 'disconnected'):
                # The original invocation needs the same evidence as its archive,
                # even when the underlying setup error must still escape.
                original_data = copy.deepcopy(getattr(error, 'data', None))
                data = dict(original_data) if isinstance(original_data, dict) else {}
                outcome = 'indeterminate' if data.get('outcome') in ('unknown','indeterminate') else answer['outcome']
                data.update(outcome=outcome, phase='setup', result=copy.deepcopy(answer),
                            finish_notice=copy.deepcopy(answer.get('finish_notice')),
                            next=copy.deepcopy(answer.get('next')),
                            setup_error={'kind':getattr(error, 'kind', 'extension'), 'data':original_data})
                if isinstance(error, VqroError):
                    error.data = data
                    raise
                raise VqroError(str(error), 'extension', data=data) from error
            return answer
        with self.changed:
            self._archive(record, answer)
        self.wake.set()
        return answer

    def completed_reply(self, record, host, deadline):
        answer = copy.deepcopy(record['answer'])
        if self.ext.script_mode() and isinstance(answer.get('client'), dict) and answer['client'].get('popup'):
            # A prior interactive attempt may have cached a recovery popup. Reading its
            # receipt in script mode must not return that chooser or repeat any setup.
            answer['client'].pop('popup', None)
            answer['popup_omitted'] = True
            answer['next'] = {'text': 'inspect the original delivery; do not resend.',
                              'argv': ['vqro', 'call', 'resource.list', json.dumps({'id': host})]}
        def observed_status(message, **fields):
            # Retain the launch-time warning without presenting its gate as a
            # current host/control read when the current status is unavailable.
            prior = answer.get('notice')
            if 'finish_notice' in answer and isinstance(prior, str):
                message += ' Launch-time notice: ' + prior
            return dict(answer, ready=False, notice=message, **fields)
        if deadline - time.monotonic() <= REPLY_MARGIN:
            return observed_status('Already attempted; callback budget exhausted before host status read.')
        try:
            with rpc_budget(self.ext, deadline):
                rows = self.ext.vqro.call('resource.list', {'id': host}).get('resources', [])
            current = next((row for row in rows if row.get('id') == host), None)
        except VqroError:
            return observed_status('Already attempted; current host status is unconfirmed; nothing repeated.')
        state = self.host_state(record['host'], current)
        if state != 'live':
            return observed_status('Host ' + host + ' ' + state + '; nothing repeated.', state=state)
        if record['stage'] == 'set_up':
            answer.update(state='already_set_up')
            if 'finish_notice' in answer:
                from agent_notices_setup import describe_notices
                describe_notices(answer, required=answer['finish_notice'].get('required', False))
            else:
                answer['notice'] = 'already set up'
        return answer

    def finish(self, args):
        from agent_notices_setup import require_notice_result
        answer = self._finish(args)
        with self.changed:
            record = self.records.get(args.get('host')) or self.completed.get(args.get('host'))
            answer = self.describe(record, answer) if record else answer
        return require_notice_result(self.ext, answer)

    def _finish(self, args):
        host = args.get('host')
        if not isinstance(host, str) or not host or len(host) > 256:
            raise VqroError('finish_launch needs a host resource id', 'invalid')
        deadline = command_deadline(self.ext)
        with self.changed:
            record = self.records.get(host) or self.completed.get(host)
            if record is None:
                return {'host': host, 'ready': False, 'state': 'lost', 'notice': 'The launch record for ' + host
                        + ' was lost when ' + self.ext.name + ' restarted or was retired; nothing was set up by this call.'}
            caller = (self.ext.caller() or {}).get('principal')
            original = record['principal']
            if not caller or caller == 'undeclared' or (caller != self.ext.owner() and
                    (not original or original == 'undeclared' or caller != original)):
                raise VqroError('only the authenticated launching principal or workspace owner may finish this launch', 'forbidden')
            completed = copy.deepcopy(record) if host in self.completed else None
            if completed is None and (record['callback_active'] or record['stage'] == 'setting_up'):
                return {'host': host, 'ready': False, 'state': 'setting_up', 'notice': 'The launch callback is still active; nothing repeated.'}
            if completed is None and deadline - time.monotonic() < SETUP_RESERVE + REPLY_MARGIN:
                return self.starting(record, unknown=record['uncertain'])
        if completed is not None:
            return self.completed_reply(completed, host, deadline)
        if record.get('notice_origin'):
            try:
                with rpc_budget(self.ext,deadline):
                    self.await_notice_marker(record,deadline=deadline)
            except VqroError as error:
                if error.kind!='timeout': raise
                with self.changed:
                    if self.records.get(host) is not record or record['stage']!='waiting': raise
                    answer = self.starting(record)
                    answer.update(marker_pending=True,notice='starting: Core spawn completion marker is still pending; '
                        'setup remains unclaimed. Finish only this original host; never relaunch.')
                    record['notification'] = answer['notice']
                    return answer
        with self.changed:
            if self.records.get(host) is not record or record['stage']!='waiting' or record['callback_active']:
                return {'host':host,'ready':False,'state':record['stage'],'notice':'Setup already claimed; nothing repeated.'}
            read_snapshot, read_floor = self.snapshot_generation, self.journal_floor
        with rpc_budget(self.ext, deadline):
            rows = self.ext.vqro.call('resource.list', {'id': host}).get('resources', [])
            current = next((row for row in rows if row.get('id') == host), None)
            state = self.host_state(record['host'], current)
            if state != 'live':
                with self.changed:
                    record['observed_host'] = copy.deepcopy(current)
                    if state in ('ended', 'replaced'):
                        record['terminal'] = state
                        record['cancel'].set()
                self.wake.set()
                return record['failure'](state, current, report=deadline - time.monotonic() > REPLY_MARGIN + 1)
            agents = self.ext.vqro.call('resource.list', {'host': host}).get('resources', [])
            with self.changed:
                if record['stage'] != 'waiting' or host not in self.records:
                    return {'host': host, 'ready': False, 'state': record['stage'], 'notice': 'Setup already claimed; nothing repeated.'}
                if read_snapshot != self.snapshot_generation or read_floor != self.journal_floor:
                    return self.starting(record, unknown=True)
                if record['terminal'] or any(rid == host for _, rid in self.removals):
                    return record['failure'](record['terminal'] or 'ended', record['observed_host'], report=False)
                with self.ext.cache_lock:
                    cached = self.ext.resources.get(host)
                if cached is not None and self.host_state(record['host'], cached) != 'live':
                    return record['failure'](self.host_state(record['host'], cached), cached, report=False)
                found = [row for row in agents if row.get('kind') == 'agent' and row.get('host') == host and row.get('available')]
                if not found:
                    return self.starting(record)
                if record.get('expected_agents') is not None and len(found) != record['expected_agents']:
                    return record['failure']('ambiguous', current, report=False)
                if deadline - time.monotonic() < SETUP_RESERVE + REPLY_MARGIN:
                    return self.starting(record, registered=True)
                record['stage'] = 'setting_up'
                record['setup_deadline'] = deadline
                record['cancel'].clear()
            with rpc_budget(self.ext, deadline, record['cancel']):
                return self.complete(record, found[0], deferred=True)
