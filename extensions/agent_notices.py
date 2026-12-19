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
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vqro_ext import Extension, VqroError
from coordination_policy import Policy, PolicyError, OWNER, GRANTS, MEMBERS, NAMES, MEMBERSHIP_REVISION, TERMINALS
from agent_notices_setup import CONFIG, RESTORE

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
        for name in ('arm', 'disarm', 'status'):
            ext.command('agent-notices.' + name, 'Optional runtime notice: ' + name)(getattr(self, name))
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
                row['data']['agent']['caps'] = {'agent.settled': copy.deepcopy((native.get('caps') or {}).get('agent.settled'))}
                row['_notice_provider_generation'] = provider.get('generation')
                row['_notice_provider_connected'] = provider.get('connected')
                row['_notice_core_epoch'] = self.ext.epoch
                resources[rid] = row
            entries = {key: copy.deepcopy(value) for key, value in self.ext.entries.items()
                       if key in (OWNER, MEMBERSHIP_REVISION) or key.startswith((GRANTS, MEMBERS, NAMES, TERMINALS, CONFIG, RESTORE))}
            return resources, entries

    def authorize(self, target, resources, entries):
        caller = self.ext.caller() or {}
        principal = caller.get('principal')
        # Same evidence rule as agents.send_origin: forwarding/delegation/shared
        # bindings never establish that this caller is the parent or owner.
        if (not principal or principal in ('undeclared', 'owner-unset')
                or caller.get('actor') != principal or caller.get('initiator') != principal):
            raise VqroError('owner or uniquely bound parent must arm notices directly', 'forbidden')
        owner = (entries.get('doc/principals/owner') or {}).get('value')
        associated = [rid for rid, row in resources.items() if row.get('kind') == 'agent'
                      and (row.get('principal') or facts(row).get('principal')) == principal]
        if principal != owner and associated != [target]:
            raise VqroError('only owner or exact parent may configure this notice', 'forbidden')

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
        self.authorize(to['agent'], resources, entries)
        resources, entries = self.refresh_cut()
        self.authorize(to['agent'], resources, entries)
        return self.activate(args, resources, entries)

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
                        arm['seq'], _ = transition(facts(resources[rid]))
                        arm['outcome'] = 'snapshot baseline advanced; pending observations skipped; no replay'
                    except VqroError as error:
                        arm.update(active=False, outcome=error.kind + ': ' + str(error))
                return resources, entries
            except Exception:
                self.skip_gap()
                raise

    def activate(self, args, resources, entries):
        # Manual commands authorize their caller; automatic policy reaches this
        # only through recorded parent/preference configuration, never impersonation.
        to = args['to']
        source, target = resources.get(args['agent'], {}), resources.get(to['agent'], {})
        source_pin, target_pin = pin(source), pin(target)
        if (to['incarnation'], to['session']) != (target_pin[1], target_pin[5]):
            raise VqroError('parent address changed', 'conflict')
        capability = facts(source).get('caps', {}).get('agent.settled')
        if not isinstance(capability, dict) or capability.get('v') != 0:
            raise VqroError('runtime settled observation not supported (Pi first; Claude/Codex unsupported)', 'unsupported')
        seq, _ = transition(facts(source))
        # Opt-in provisioning is deliberately narrower than generic grant containment:
        # no wildcard subject/right, workspace/project/team scope, or borrowed identity.
        principal = self.ext.info['principal']
        if not any(isinstance(entry.get('value'), dict)
                   and entry['value'].get('who') == principal
                   and entry['value'].get('on') == 'agent:' + to['agent']
                   and entry['value'].get('can') == ['send:start']
                   for key, entry in entries.items() if key.startswith(GRANTS)):
            raise VqroError('an exact extension-to-parent send:start grant is required', 'no_grant')
        try:
            Policy(entries, resources, int(time.time() * 1000)).require(
                self.ext.info['principal'], 'send:start', to['agent'])
        except PolicyError as error:
            raise VqroError(str(error), error.kind) from error
        with self.lock:
            if args['agent'] not in self.arms and len(self.arms) >= MAX_ARMS:
                raise VqroError('notice arm capacity reached', 'overloaded')
            # Prevent notification-generated parent turns from forming a cycle.
            seen, cursor = {args['agent']}, to['agent']
            while cursor in self.arms or cursor in seen:
                if cursor in seen:
                    raise VqroError('notice routing cycle refused', 'invalid')
                seen.add(cursor)
                cursor = self.arms[cursor]['to']['agent']
            self.queue = deque(job for job in self.queue if job[0] != args['agent'])
            self.arms[args['agent']] = {'source': source_pin, 'target': target_pin, 'to': copy.deepcopy(to),
                                      'seq': seq, 'active': True, 'outcome': 'armed; no history replay'}
        return {'state': 'armed', 'agent': args['agent'], 'to': copy.deepcopy(to), 'after_seq': seq}

    def disarm(self, args):
        resources, entries = self.capture()
        with self.lock:
            arm = self.arms.get(args.get('agent'))
            if arm:
                self.authorize(arm['to']['agent'], resources, entries)
                del self.arms[args['agent']]
                self.queue = deque(job for job in self.queue if job[0] != args['agent'])
        return {'state': 'disarmed'}

    def status(self, args):
        resources, entries = self.capture()
        result = []
        with self.lock:
            for rid, arm in self.arms.items():
                if args.get('agent') not in (None, rid):
                    continue
                try:
                    self.authorize(arm['to']['agent'], resources, entries)
                except VqroError:
                    continue
                result.append({'agent': rid, 'to': copy.deepcopy(arm['to']), 'active': arm['active'],
                               'after_seq': arm['seq'], 'outcome': arm['outcome']})
        return {'arms': result, 'agents': {rid: self.auto.detail(rid) for rid in self.auto.states
                                          if args.get('agent') in (None, rid)},
                'capacity': MAX_ARMS, 'queued': len(self.queue), 'persistent': False,
                'preferences_persistent': True}

    def valid(self, rid, arm, resources):
        return (pin(resources.get(rid, {})) == arm['source']
                and pin(resources.get(arm['to']['agent'], {})) == arm['target'])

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
                    self.auto.reconcile('event stream gap', force=True)
                return
            for rid, arm in self.arms.items():
                if not arm['active']:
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
                    if seq == arm['seq']:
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
        self.auto.reconcile('live resource identity changed')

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
                    source = captured['source']
                    text = (f"agent-notices: {rid} settled after {row['run']}; observed state {row['state']}; "
                            f"reason {row['reason']}; work completion not asserted. "
                            f"Evidence: resource {rid}, incarnation {source[1]}, epoch {source[4]}, "
                            f"session {source[5]}, item settled/{row['run']}, seq {row['seq']} "
                            f"(native {row['native']}); native queue/background work may be unknown. "
                            "This is an extension observation, not the agent's return report.")
                    if len(text.encode()) > 2048:
                        raise VqroError('notice evidence exceeds bound', 'too_large')
                    window = self.ext.invoke('coordination.inbox.window', {})
                    op = window['epoch'] + ':agent-notice:' + uuid.uuid4().hex
                    if getattr(self.ext, 'degraded', None):
                        self.skip_gap()
                        return
                    arm['outcome'] = {'state': 'unknown', 'op': op, 'meaning': 'single send attempt; inspect, never replay'}
                    result = self.ext.invoke('coordination.inbox.send', {
                        'op': op, 'submission': op, 'to': captured['to'], 'mode': 'start', 'priority': 'low',
                        'expires_at_ms': int(time.time() * 1000) + EXPIRY_MS,
                        'content': [{'type': 'text', 'text': text}]})
                    arm['outcome'] = {'state': result.get('state', 'unknown'), 'delivery': result.get('delivery'),
                                      'op': op, 'meaning': 'inbox observation only; not arrival or work completion'}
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
    ext = Extension('agent-notices', event_types=['entries', 'resource', 'resource.removed', 'provider'])
    service = AgentNotices(ext)
    def ready():
        service.auto.start()
        threading.Thread(target=service.run_worker, daemon=True, name='agent-notices').start()
    ext.run(on_ready=ready)


if __name__ == '__main__':
    main()
