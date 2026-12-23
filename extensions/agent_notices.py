#!/usr/bin/env python3
"""Optional extension-authored runtime observations. Never an agent work report.

Arms are deliberately process-local: restart, event loss and identity changes revoke
consent instead of reconstructing/replaying notices. Pi's settled seam is the ONLY
transition detector; status, transcript content and completion are not detectors.
"""
import copy
from collections import deque
from pathlib import Path
import sys
import threading
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vqro_ext import Extension, VqroError, command_payload
from agent_notices_setup import OWNER, CONFIG, RESTORE

MAX_ARMS = 32
MAX_QUEUE = 32
EXPIRY_MS = 60000


def facts(resource):
    return (resource.get('data') or {}).get('agent') or {}


def pin(resource):
    native = facts(resource)
    if (resource.get('kind') != 'agent' or resource.get('available') is not True
            or resource.get('stale') or resource.get('state') == 'finished' or native.get('lifecycle') == 'ended'
            or not isinstance(native.get('epoch'), str)
            or not isinstance((native.get('session') or {}).get('id'), str)
            or resource.get('_notice_provider_connected') is not True
            or type(resource.get('_notice_provider_generation')) is not int):
        raise VqroError('fresh agent epoch/session/provider unavailable', 'unavailable')
    return (resource.get('id'), resource.get('incarnation', ''), resource.get('provider'),
            resource['_notice_provider_generation'], native['epoch'], native['session']['id'],
            resource.get('principal') or native.get('principal'), resource.get('_notice_core_epoch'))


def transition(native):
    row = native.get('settled')
    if row is None:
        return 0, None
    if (not isinstance(row, dict) or type(row.get('seq')) is not int or not 0 < row['seq'] < 2**64
            or not isinstance(row.get('run'), str) or not 0 < len(row['run'].encode()) <= 128
            or row.get('native') != 'agent_settled' or row.get('session') != (native.get('session') or {}).get('id')
            or row.get('state') not in ('idle', 'running', 'requires_action', 'unknown')
            or row.get('reason') not in ('end_turn', 'cancelled', 'error', 'max_tokens', 'unknown')):
        raise VqroError('unrecognized settled evidence; no inference', 'unsupported')
    return row['seq'], copy.deepcopy(row)


class AgentNotices:
    def __init__(self, ext):
        self.ext = ext
        self.lock = threading.RLock()
        self.arms = {}
        self.queue = deque()
        self.wake = threading.Event()
        for name in ('arm', 'disarm', 'status', 'prepare'):
            ext.command('agent-notices.' + name, 'Optional runtime notice: ' + name,
                        execution={'script':True} if name in ('status','prepare') else None)(getattr(self, name))
        ext.on_event(self.on_event)
        from agent_notices_auto import AutomaticNotices
        self.auto = AutomaticNotices(self)

    def capture(self):
        with self.ext.cache_lock:
            # Project identity/settlement only, not full resource catalogs, errors or session paths.
            resources = {}
            for rid, resource in self.ext.resources.items():
                if resource.get('kind') != 'agent':
                    continue
                native = facts(resource)
                provider = self.ext.providers.get(resource.get('provider'), {})
                row = {key: resource.get(key) for key in ('id', 'kind', 'principal', 'available', 'stale', 'state', 'provider', 'incarnation')}
                row['data'] = {'agent': {key: copy.deepcopy(native.get(key)) for key in ('v', 'epoch', 'principal', 'settled', 'lifecycle')}}
                row['data']['agent']['session'] = {'id': (native.get('session') or {}).get('id')}
                caps = native.get('caps') if isinstance(native.get('caps'), dict) else {}
                send = caps.get('agent.send') if isinstance(caps.get('agent.send'), dict) else {}
                modes = send.get('modes') if isinstance(send.get('modes'), dict) else {}
                row['data']['agent']['caps'] = {'agent.settled':copy.deepcopy(caps.get('agent.settled')),
                    'agent.send':{'modes':{'start':{}} if 'start' in modes else {}}}
                row['_notice_provider_generation'] = provider.get('generation')
                row['_notice_provider_connected'] = provider.get('connected')
                row['_notice_core_epoch'] = self.ext.epoch
                resources[rid] = row
            entries = {key: copy.deepcopy(value) for key, value in self.ext.entries.items()
                       if key == OWNER or key.startswith((CONFIG, RESTORE, 'layout/'))}
            return resources, entries

    def prepare(self, args):
        """Read-only required-launch preflight; a ready observation is not a reservation."""
        if command_payload(args):
            raise VqroError('notice preparation takes no parent or identity arguments', 'invalid')
        with self.lock, self.ext.cache_lock:
            entry = self.ext.entries.get('extension/agent-notices') or {}
            if (entry.get('value') or {}).get('enabled', True) is False:
                raise VqroError('parent notices are disabled', 'unavailable')
            if getattr(self.ext, 'degraded', None):
                raise VqroError('notice inventory has an event gap', 'unavailable')
            if len(self.arms) >= MAX_ARMS or len(self.queue) >= MAX_QUEUE:
                raise VqroError('notice capacity reached', 'overloaded')
        resolved = self.ext.invoke('coordination.notice.parent', {})
        if not isinstance(resolved, dict) or resolved.get('state') != 'bound':
            return resolved if isinstance(resolved, dict) else {'state':'unknown','reason':'parent evidence unavailable'}
        if (resolved.get('capacity') or {}).get('available') is not True:
            raise VqroError('protected launch notice capacity reached', 'overloaded')
        if getattr(self.ext, 'degraded', None):
            raise VqroError('notice inventory changed during preparation', 'unavailable')
        resources, _ = self.capture()
        if len(resources) >= MAX_ARMS:
            raise VqroError('notice inventory capacity reached', 'overloaded')
        parent, expected = resolved.get('parent') or {}, resolved.get('pin') or {}
        current = pin(resources.get(parent.get('id'), {}))
        observed = (current[0],current[1],current[2],current[3],current[4],current[5],current[7])
        required = (expected.get('agent'),expected.get('incarnation'),parent.get('provider'),expected.get('generation'),
                    expected.get('epoch'),expected.get('session'),expected.get('core_epoch'))
        if observed != required:
            raise VqroError('parent identity changed during notice preparation', 'conflict')
        modes = (facts(resources[parent['id']]).get('caps', {}).get('agent.send') or {}).get('modes', {})
        if not isinstance(modes, dict) or 'start' not in modes:
            raise VqroError('parent cannot receive a native start observation', 'unsupported')
        return dict(resolved, state='ready')

    def arm(self, args):
        with self.lock:
            return self._arm(args)

    def _arm(self, args):
        if not isinstance(args, dict) or set(args) != {'agent', 'to'}:
            raise VqroError('arm requires agent and exact to {agent,incarnation,session}', 'invalid')
        to = args['to']
        if (not isinstance(args['agent'], str) or not isinstance(to, dict)
                or set(to) != {'agent', 'incarnation', 'session'}
                or any(not isinstance(to[key], str) or len(to[key].encode()) > 128 for key in to)):
            raise VqroError('to must pin agent, incarnation and session', 'invalid')
        resources, entries = self.capture()
        self.auto.refresh_receipts(resources)
        self.auto.authorized(args['agent'], resources, entries)
        resources, entries = self.refresh_cut()
        self.auto.refresh_receipts(resources)
        receipt = self.auto.receipts.get(args['agent'])
        target = ((receipt or {}).get('launcher') or {}).get('agent') or {}
        if to['agent'] != target.get('id'):
            raise VqroError('recipient must be the protected receipt launcher', 'forbidden')
        target_pin = pin(resources.get(to['agent'], {}))
        if (to['incarnation'], to['session']) != (target_pin[1], target_pin[5]):
            raise VqroError('parent address changed', 'conflict')
        self.auto.reconcile('explicit arm baseline', force=True, only=args['agent'], reset_history=True)
        detail = self.auto.detail(args['agent'])
        if detail['state'] != 'armed':
            raise VqroError(detail.get('reason', 'notice arm unavailable'), 'unsupported' if 'not supported' in detail.get('reason', '') else 'unavailable')
        return dict(detail, agent=args['agent'], to=copy.deepcopy(to))

    def refresh_cut(self):
        # EVERY cache refresh advances the SDK event watermark. Baseline all arms,
        # including unrelated sources, before any future live event can offer.
        with self.lock:
            if getattr(self.ext, 'degraded', None):
                self.skip_gap()
                raise VqroError('notice skipped: event stream gap; re-arm after recovery', 'unavailable')
            try:
                self.ext.fresh()
                resources, entries = self.capture()
                self.queue.clear()
                for rid, arm in self.arms.items():
                    if not arm['active']:
                        continue
                    try:
                        if not self.valid(rid, arm, resources):
                            raise VqroError('identity changed at snapshot', 'conflict')
                        seq, _ = transition(facts(resources[rid]))
                        if seq > arm['seq']:
                            arm['seq'] = seq
                            arm['_needs_baseline'] = True
                            arm['outcome'] = 'snapshot baseline advanced; pending observations skipped; no replay'
                    except VqroError as error:
                        arm.update(active=False, outcome=error.kind + ': ' + str(error))
                return resources, entries
            except Exception:
                self.skip_gap()
                raise

    def parent_pin(self, receipt, resources):
        if receipt['launcher']['kind'] != 'agent':
            return None
        descriptor = receipt['launcher']['agent']
        try:
            return pin(resources.get(descriptor['id'], {}))
        except VqroError:
            frozen = receipt.get('restart_parent')
            if (not isinstance(frozen, dict) or frozen.get('agent') != descriptor['id']
                    or frozen.get('incarnation') != descriptor.get('incarnation', '')
                    or frozen.get('core_epoch') != self.ext.epoch):
                raise
            return (frozen['agent'],frozen['incarnation'],descriptor['provider'],frozen['generation'],
                    frozen['epoch'],frozen['session'],descriptor.get('principal'),frozen['core_epoch'])

    def activate(self, args, resources, entries):
        rid = args['agent']
        receipt = self.auto.receipts.get(rid)
        if not receipt:
            raise VqroError('no protected launch receipt', 'not_found')
        launcher = receipt['launcher']
        parent = (launcher.get('agent') or {}).get('id')
        source_pin = pin(resources.get(rid, {}))
        target_pin = self.parent_pin(receipt, resources) if parent else None
        capability = facts(resources[rid]).get('caps', {}).get('agent.settled')
        if not isinstance(capability, dict) or capability.get('v') != 0:
            raise VqroError('runtime settled transition not supported (Pi first; Claude/Codex unsupported)', 'unsupported')
        with self.lock:
            if rid not in self.arms and len(self.arms) >= MAX_ARMS:
                raise VqroError('notice arm capacity reached', 'overloaded')
            seen, cursor = {rid}, parent
            while cursor in self.arms or cursor in seen:
                if cursor in seen:
                    raise VqroError('notice routing cycle refused', 'invalid')
                seen.add(cursor)
                cursor = self.arms[cursor]['to'].get('agent')
            window = self.auto.own_invoke('coordination.inbox.window', {})
            result = self.auto.own_invoke('coordination.notice.arm', {
                'op': window['epoch'] + ':notice-arm:' + uuid.uuid4().hex, 'receipt': receipt['receipt'],
                **({'continue':args['continue']} if args.get('continue') else {})})
            if (result.get('state') != 'armed' or not isinstance(result.get('arm'), str)
                    or type(result.get('after_seq')) is not int):
                raise VqroError('protected notice baseline unconfirmed; no retry', 'indeterminate')
            to = {'agent': parent, 'incarnation': target_pin[1], 'session': target_pin[5]} if parent else {'kind': 'owner'}
            self.queue = deque(job for job in self.queue if job[0] != rid)
            self.arms[rid] = {'source': source_pin, 'target': target_pin, 'to': to, 'automatic': True,
                              'receipt': receipt['receipt'], 'arm': result['arm'], 'seq': result['after_seq'],
                              'active': True, 'outcome': 'armed; no history replay'}
        return {'state': 'armed', 'agent': rid, 'to': copy.deepcopy(to), 'after_seq': result['after_seq']}

    def disarm(self, args):
        self.auto.toggle({'resource': args.get('agent'), 'value': False})
        return {'state': 'disarmed'}

    def status(self, args):
        resources, entries = self.capture()
        result, agents = [], {}
        with self.lock:
            # Refresh only bounded protected read projections: never reconcile,
            # refresh_cut, re-arm or clear pending offers in a status command.
            self.auto.refresh_receipts(resources)
            for rid in dict.fromkeys((*self.arms, *self.auto.states)):
                if args.get('agent') not in (None, rid):
                    continue
                try:
                    self.auto.authorized(rid, resources, entries)
                except VqroError:
                    continue
                if rid in self.auto.states:
                    agents[rid] = self.auto.detail(rid)
                arm = self.arms.get(rid)
                if arm:
                    result.append({'agent': rid, 'to': copy.deepcopy(arm['to']), 'active': arm['active'],
                                   'after_seq': arm['seq'], 'outcome': arm['outcome'],
                                   'delivery_gate':copy.deepcopy(self.auto.detail(rid)['delivery_gate'])})
        return {'arms': result, 'agents': agents,
                'capacity': MAX_ARMS, 'queued': len(self.queue), 'persistent': False,
                'preferences_persistent': True}

    def valid(self, rid, arm, resources):
        receipt = self.auto.receipts.get(rid)
        target = self.parent_pin(receipt, resources) if receipt and arm['target'] is not None else None
        return pin(resources.get(rid, {})) == arm['source'] and target == arm['target']

    def skip_gap(self):
        """Idempotent status notice, even before the SDK can deliver its missed callback."""
        self.queue.clear()
        for rid, arm in self.arms.items():
            if arm['active']:
                arm.update(active=False, outcome='notice skipped: event stream gap; awaiting fresh baseline')
                if hasattr(self, 'auto'):
                    self.auto.log('notice skipped: event stream gap', rid)
        if hasattr(self, 'auto'):
            self.auto.publish()

    def on_event(self, kind, data):
        if kind == 'operational':
            self.auto.observe_outcomes(data)
            if data.get('domain') == 'coord' and any(str(change.get('key', '')).startswith((
                    'operational/coord/launch-receipts/', 'operational/coord/launch-lineage/',
                    'operational/coord/restart-reservations/'))
                                                    for change in data.get('changes', []) if isinstance(change, dict)):
                self.auto.reconcile('protected launch receipt observed', refresh=True)
            return
        if kind == 'entries':
            self.auto.reconcile('configuration changed')
            return
        if kind not in ('resource', 'resource.removed', 'provider', 'missed'):
            return
        resources, _ = self.capture()
        with self.lock:
            if kind == 'missed' or getattr(self.ext, 'degraded', None):
                self.skip_gap()
                if kind == 'missed' and not getattr(self.ext, 'degraded', None):
                    self.auto.reconcile('event stream gap', force=True, refresh=True)
                return
            for rid, arm in self.arms.items():
                if not arm['active'] or arm.get('_needs_baseline'):
                    continue
                try:
                    if not self.valid(rid, arm, resources):
                        raise VqroError('identity changed', 'conflict')
                    # Only THIS live resource publication can carry a fresh seam observation.
                    # Unrelated events, partial status-only updates and snapshots are not transitions.
                    if (kind != 'resource' or data.get('id') != rid
                            or 'settled' not in facts(data)):
                        continue
                    seq, row = transition(facts(data))
                    if seq <= arm['seq']:
                        continue
                    if seq != arm['seq'] + 1:
                        raise VqroError('transition gap; re-arm explicitly', 'conflict')
                    arm['seq'] = seq  # consume BEFORE queue/send, including dropped offers
                    if len(self.queue) >= MAX_QUEUE:
                        raise VqroError('notice queue full; re-arm explicitly', 'overloaded')
                    self.queue.append((rid, copy.deepcopy(arm), row))
                    self.wake.set()
                except VqroError as error:
                    arm.update(active=False, outcome=error.kind + ': ' + str(error))
        self.auto.reconcile('live resource identity changed', refresh=data.get('kind') == 'terminal')

    def pump(self):
        # Only called by the single autonomous worker, never from command context.
        for _ in range(MAX_QUEUE):
            resources, _ = self.capture()
            with self.lock:
                if getattr(self.ext, 'degraded', None):
                    self.skip_gap()
                    return
                if not self.queue:
                    return
                rid, captured, row = self.queue.popleft()
                arm = self.arms.get(rid)
                if not arm or not arm['active'] or arm['source'] != captured['source']:
                    continue
                try:
                    if not self.valid(rid, arm, resources):
                        raise VqroError('identity changed before send', 'conflict')
                    window = self.auto.own_invoke('coordination.inbox.window', {})
                    op = window['epoch'] + ':agent-notice:' + uuid.uuid4().hex
                    if getattr(self.ext, 'degraded', None):
                        self.skip_gap()
                        return
                    arm['outcome'] = {'state': 'unknown', 'op': op, 'meaning': 'single send attempt; inspect, never replay'}
                    result = self.auto.own_invoke('coordination.notice.settled', {
                        'op': op, 'submission': op, 'receipt': captured['receipt'], 'arm': captured['arm'], 'seq': row['seq']})
                    arm['outcome'] = {'state': result.get('state', 'unknown'), 'delivery': result.get('delivery'),
                                      'op': op, 'publication': result.get('publication'), 'reason': result.get('reason'),
                                      'meaning': 'workspace offer or inbox admission only; not arrival or work completion'}
                    if result.get('state') == 'skipped':
                        self.auto.report_skip(rid, arm, row['seq'], result.get('reason', 'notice skipped: native refusal'))
                    elif row['seq'] > arm.get('_skip_seq', 0):
                        arm.pop('last_skip', None)
                except Exception as error:
                    # NO automatic retry, including clean refusal and unknown effect.
                    arm.update(active=False, outcome={'state': getattr(error, 'kind', 'unknown'),
                               'op': arm['outcome'].get('op') if isinstance(arm['outcome'], dict) else None,
                               'meaning': 'no retry; inspect original operation; re-arm discards history'})
                self.auto.publish()

    def run_worker(self):
        while True:
            self.wake.wait()
            self.wake.clear()
            self.pump()


def main():
    ext = Extension('agent-notices', event_types=['entries', 'operational', 'resource', 'resource.removed', 'provider'])
    service = AgentNotices(ext)
    def ready():
        service.auto.start()
        threading.Thread(target=service.run_worker, daemon=True, name='agent-notices').start()
    ext.run(on_ready=ready)


if __name__ == '__main__':
    main()
