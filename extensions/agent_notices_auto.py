"""Automatic notice policy consumes ONLY protected coordination launch receipts.

Mutable restore documents select preference presentation keys, never recipients or
permission. Every new arm discards history; coordination owns the immutable launch
relation, current endpoint fences and constructed settlement wording.
"""
import copy
import json
from vqro_ext import VqroError
from agent_notices_setup import CONFIG, RESTORE, OWNER, preference_key, effect_unknown


class AutomaticNotices:
    def __init__(self, service):
        self.service, self.ext = service, service.ext
        self.states, self.signatures, self.receipts = {}, {}, {}
        self.discovery = None
        self.receipts_error = None
        self.last_publication, self.publish_failed = None, False
        for name in ('setup', 'toggle'):
            self.ext.command('agent-notices.' + name, 'Parent runtime notices: ' + name,
                             **({'execution': {'script': True}} if name == 'setup' else {}))(getattr(self, name))

    def own_invoke(self, name, args):
        # Same mechanism as CoordinationService.rpc: deliberately act as this
        # verified extension, not on behalf of an owner/agent callback. This can
        # invoke ONLY coordination's narrow, receipt-checked notifier operations.
        context = getattr(getattr(self.ext, 'vqro', None), '_command_context', None)
        proof = getattr(context, 'invocation', None)
        if context is not None:
            context.invocation = None
        try:
            return self.ext.invoke(name, args)
        finally:
            if context is not None:
                context.invocation = proof

    def log(self, *args):
        log = getattr(self.ext, 'log', None)
        if log:
            log('agent-notices:', *args)

    def start(self):
        self.ext.contribute({'view/agent-notices': {'kind': 'panel', 'title': 'Parent runtime notices', 'items': []}})
        self.reconcile('restart baseline', force=True, refresh=True)

    def refresh_receipts(self, resources):
        try:
            response = self.own_invoke('coordination.notice.list', {'children': sorted(resources)[:32]})
            rows = response.get('receipts')
            if not isinstance(rows, list) or len(rows) > 32:
                raise VqroError('protected launch receipt projection unavailable', 'unavailable')
            receipts = {}
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get('child'), dict) or not isinstance(row.get('launcher'), dict):
                    raise VqroError('protected launch receipt is malformed', 'unavailable')
                rid = row['child']['id']
                if rid in receipts:
                    raise VqroError('multiple current launch receipts for one child', 'conflict')
                receipts[rid] = copy.deepcopy(row)
            self.receipts, self.receipts_error = receipts, None
            return True
        except Exception as error:
            self.receipts_error = getattr(error, 'kind', 'unknown')
            return False

    def routes(self, resources, entries):
        routes = {}
        records = [(key[len(RESTORE):], row['value']) for key, row in entries.items()
                   if key.startswith(RESTORE) and isinstance(row.get('value'), dict)]
        for rid in sorted(resources)[:32]:
            bound = [(view, record) for view, record in records if record.get('resource') == rid]
            receipt = self.receipts.get(rid)
            key = (receipt or {}).get('preference') or preference_key(entries, rid)
            preference = (entries.get(CONFIG + key) or {}).get('value') or {}
            launcher = receipt['launcher'] if receipt else {}
            parent = (launcher.get('agent') or {}).get('id') if launcher.get('kind') == 'agent' else None
            routes[rid] = {'key': key, 'parent': parent, 'owner': launcher.get('kind') == 'owner',
                           'receipt': receipt.get('receipt') if receipt else None,
                           # Restore documents affect only explanatory presentation,
                           # never the recipient or permission to arm a notice.
                           'restored': any(record.get('pause_reason') == 'restart' for _, record in bound),
                           'enabled': preference.get('enabled', True) is not False,
                           'version': (entries.get(CONFIG + key) or {}).get('version', 0)}
        return routes

    def authorized(self, rid, resources, entries):
        context = self.ext.caller() or {}
        # Forwarded controls retain their managed actor, just like launch callbacks.
        # The original initiator is core-stamped; never a command argument.
        caller = context.get('initiator')
        receipt = self.receipts.get(rid)
        owner = (entries.get(OWNER) or {}).get('value')
        if (not isinstance(caller, str) or caller in ('', 'undeclared', 'owner-unset')
                or not context.get('actor') or not context.get('principal')
                or (caller != owner and (not receipt or caller != receipt.get('initiator')))):
            raise VqroError('only owner or protected receipt launcher may change notices', 'forbidden')

    def setup(self, args):
        rid = args.get('resource')
        with self.service.lock:
            resources, entries = self.service.capture()
            # Include the just-spawned resource in the bounded receipt query even
            # before its inventory notification reaches this extension.
            query = dict(resources)
            if isinstance(rid, str): query.setdefault(rid, {'id': rid})
            self.refresh_receipts(query)
            self.authorized(rid, resources, entries)
            self.service.refresh_cut()
            self.reconcile('launch baseline', force=True, only=rid, refresh=True)
            return self.detail(rid)

    def toggle(self, args):
        rid = args.get('resource')
        with self.service.lock:
            resources, entries = self.service.capture()
            self.refresh_receipts(resources)
            self.authorized(rid, resources, entries)
            resources, entries = self.service.refresh_cut()
            route = self.routes(resources, entries).get(rid)
            if route is None:
                raise VqroError('agent notice capacity or resource unavailable', 'unavailable')
            self.authorized(rid, resources, entries)
            enabled = args.get('value', not route['enabled'])
            if type(enabled) is not bool:
                raise VqroError('notice toggle value must be boolean', 'invalid')
            key = CONFIG + route['key']
            if route['version'] == 0 and len([k for k in entries if k.startswith(CONFIG)]) >= 32:
                raise VqroError('notice preference capacity reached', 'overloaded')
            if enabled != route['enabled'] or route['version'] == 0:
                value = {'enabled': enabled}
                self.ext.apply([{'op': 'set', 'key': key, 'expect': route['version'], 'value': value}],
                               'agent-notices: Notify parent when idle ' + ('on' if enabled else 'off'))
                with self.ext.cache_lock:
                    self.ext.entries[key] = {'version': route['version'] + 1, 'value': value}
            self.service.arms.pop(rid, None)
            self.service.queue = type(self.service.queue)(job for job in self.service.queue if job[0] != rid)
            self.reconcile('explicit toggle baseline', force=True, only=rid, refresh=True)
            return self.detail(rid)

    def report_skip(self, rid, arm, seq, reason):
        if type(seq) is not int or seq <= arm.get('_skip_seq', 0):
            return
        arm['_skip_seq'] = seq
        arm['last_skip'] = reason
        self.log(rid, reason, 'seq', seq, 'one attempt; never retried')

    def observe_outcomes(self, event):
        if event.get('domain') != 'coord':
            return
        with self.service.lock:
            for change in event.get('changes', []):
                if not isinstance(change, dict) or not str(change.get('key', '')).startswith('operational/coord/message/'):
                    continue
                value = change.get('value')
                if not isinstance(value, dict) or (value.get('from') or {}).get('principal') != 'extension:agent-notices':
                    continue
                notice, result = value.get('launch_notice') or {}, value.get('result') or {}
                reason = result.get('notice') or ('notice skipped: parent busy' if value.get('reason') == 'notice_skipped_parent_busy' else None)
                if not isinstance(reason, str) or not reason.startswith('notice skipped:'):
                    continue
                for rid, arm in self.service.arms.items():
                    if notice.get('receipt') == arm.get('receipt') and notice.get('arm') == arm.get('arm'):
                        self.report_skip(rid, arm, (notice.get('observation') or {}).get('seq'), reason)
            self.publish()

    def detail(self, rid):
        result = copy.deepcopy(self.states.get(rid, {'state': 'not set up', 'reason': 'no protected launch receipt or notice capacity reached', 'enabled': True}))
        arm = self.service.arms.get(rid)
        if arm and arm.get('last_skip') and result.get('enabled'):
            result.update(state=arm['last_skip'].removeprefix('notice '), reason=arm['last_skip'])
        elif arm and not arm.get('active') and result.get('enabled'):
            outcome = arm.get('outcome')
            result.update(state='skipped: gap' if 'gap' in str(outcome) else 'not set up', reason=str(outcome)[:512])
        gate = (self.receipts.get(rid) or {}).get('delivery_gate')
        if self.receipts_error or not isinstance(gate, dict) or gate.get('state') not in ('open','paused','workspace','unknown'):
            gate = {'state':'unknown','reason':'current delivery gate unavailable'}
        result['delivery_gate'] = copy.deepcopy(gate)
        permission = (self.receipts.get(rid) or {}).get('notice_permission')
        if isinstance(permission,dict):
            result['notice_permission'] = (copy.deepcopy(permission) if not self.receipts_error else
                {'requested':True,'state':'unavailable','scope':'typed_child_parent','reason':'current_projection_unavailable'})
        return result

    def publish(self):
        publish = getattr(self.ext, 'publish', None)
        if not publish: return
        agents = {rid: self.detail(rid) for rid in self.states}
        for detail in agents.values():
            detail.pop('delivery_gate', None)  # cached live view is not a current control read
            detail.pop('notice_permission', None)
        content = {'data': {'default': True, 'agents': agents},
                   'items': [{'type': 'text', 'text': 'Runtime settlement observations; never work completion. Armed is not delivery permission; read agent-notices.status for the current gate.'}]}
        if content == self.last_publication: return
        try:
            publish('agent-notices', content)
            self.last_publication, self.publish_failed = content, False
        except Exception:
            if not self.publish_failed: self.log('live notice status unavailable; native delivery unchanged')
            self.publish_failed = True

    def revoke(self, receipt):
        window = self.own_invoke('coordination.inbox.window', {})
        import uuid
        return self.own_invoke('coordination.notice.arm', {'op': window['epoch'] + ':notice-off:' + uuid.uuid4().hex,
                                                         'receipt': receipt, 'off': True})

    def reconcile(self, reason, *, force=False, only=None, refresh=False, reset_history=False):
        from agent_notices import pin
        with self.service.lock:
            if getattr(self.ext, 'degraded', None):
                self.service.skip_gap(); self.publish(); return
            resources, entries = self.service.capture()
            discovery = tuple((rid, resource.get('available'), resource.get('_notice_provider_generation'),
                               tuple((resource.get('data') or {}).get('agent', {}).get('session', {}).items()),
                               (resource.get('data') or {}).get('agent', {}).get('epoch'), resource.get('_notice_core_epoch'))
                              for rid, resource in sorted(resources.items())[:32])
            if refresh or self.discovery != discovery:
                if self.refresh_receipts(resources): self.discovery = discovery
            routes = self.routes(resources, entries)
            for rid in list(self.signatures):
                if rid not in routes:
                    self.service.arms.pop(rid, None); self.signatures.pop(rid, None); self.states.pop(rid, None)
            for rid, route in routes.items():
                arm = self.service.arms.get(rid)
                try:
                    identity = (pin(resources.get(rid, {})), pin(resources.get(route['parent'], {})) if not route['owner'] else None)
                except VqroError:
                    identity = discovery
                signature = json.dumps([route, identity], sort_keys=True, default=str)
                transition_gap = arm and not arm.get('active') and isinstance(arm.get('outcome'), str) and 'transition gap' in arm['outcome']
                needs_baseline = arm and arm.get('_needs_baseline')
                reset = force and (only is None or only == rid)
                if not reset and not transition_gap and not needs_baseline and self.signatures.get(rid) == signature:
                    continue  # in particular, do not retry an unknown send on unchanged pins
                if arm and arm.get('active') and route['enabled'] and not reset and (self.receipts.get(rid) or {}).get('restart_parent'):
                    try:
                        if self.service.valid(rid,arm,resources):
                            self.signatures[rid] = signature
                            self.states[rid] = dict(self.states.get(rid,{}), state='armed', reason='exact parent restart hold', enabled=True)
                            continue  # preserve the live child cursor/queue, not a snapshot replay
                    except VqroError:
                        pass
                self.signatures[rid] = signature
                self.service.queue = type(self.service.queue)(job for job in self.service.queue if job[0] != rid)
                self.service.arms.pop(rid, None)
                state = {'enabled': route['enabled'], 'parent': route['parent'], 'owner': route['owner'],
                         'state': 'not set up', 'reason': 'no protected launch receipt'}
                try:
                    if not route['enabled']:
                        state.update(state='off', reason='off')
                        if route['receipt']: self.revoke(route['receipt'])
                    elif not route['receipt']:
                        if self.receipts_error:
                            state['reason'] = 'protected launch receipt unavailable (' + self.receipts_error + ')'
                        elif route['restored']:
                            state['reason'] = 'after restore: no launch evidence for ' + rid
                    elif self.receipts_error:
                        state['reason'] = 'protected launch receipt read unconfirmed (' + self.receipts_error + ')'
                    else:
                        marker = (self.receipts.get(rid) or {}).get('continuity')
                        self.service.activate({'agent': rid, **({'continue':marker} if marker and not reset_history and 'gap' not in reason else {})}, resources, entries)
                        state.update(state='armed', reason='baseline; no replay', after_seq=self.service.arms[rid]['seq'])
                        if 'gap' in reason or transition_gap: state['skipped'] = 'gap'
                        self.log('auto-arm baseline', rid, 'launcher', route['parent'] or 'owner/every open window', reason, 'after_seq', state['after_seq'])
                except Exception as error:
                    state['reason'] = getattr(error, 'kind', 'unknown') + ': ' + str(error)[:256]
                    state['outcome'] = 'unknown' if effect_unknown(error) else 'rejected'
                    if not route['enabled']: state['reason'] = 'off; prior offer revocation unconfirmed; not retried'
                self.states[rid] = state
                if state['state'] != 'armed': self.log(rid, state['state'] + ': ' + state['reason'])
            self.publish()
