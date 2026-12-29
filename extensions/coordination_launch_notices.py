"""Narrow launch-relation authority in the existing protected coordination domain.

Restore documents are never authority. Only a verified managed launcher callback
may attest its local observed spawn result; only the notifier may arm/report it.
No messaging grants are created and no arbitrary content enters this path.
"""
import copy
import json
from coordination_policy import PolicyError
from coordination_engine import Working, digest, nonce, OPEN

LAUNCHERS = frozenset(('pi', 'codex', 'claude-code'))
NOTIFIER = 'agent-notices'
RECEIPTS = 'launch-receipts/'
ARMS = 'launch-notice-arms/'
MAX_RECEIPTS = 128
MAX_PER_LAUNCHER = 32
MAX_NOTICE_ARMS = 32
RETIRED = 'launch-retired/'


def fail(kind, message):
    raise PolicyError(kind, message)


def native(resource):
    value = (resource.get('data') or {}).get('agent')
    return value if isinstance(value, dict) else {}


def text(value, name, empty=False):
    if (not isinstance(value, str) or not empty and not value or len(value.encode()) > 256
            or any(c.isspace() or ord(c) < 32 for c in value)):
        fail('invalid', name + ' is not a bounded identity')
    return value


def binding(resources, rid):
    row = resources.get(rid, {})
    n = native(row)
    if row.get('kind') != 'agent' or row.get('available') is not True or row.get('state') == 'finished' or n.get('lifecycle') == 'ended':
        fail('unavailable', 'agent identity is not currently observable')
    host_id = row.get('host')
    host = resources.get(host_id, {}) if host_id else {}
    if host_id and (host.get('available') is not True or host.get('state') == 'finished'):
        fail('unavailable', 'launch host is not currently observable')
    # Explicit endpoint, core spawn marker or declared native tool-env evidence,
    # never a process/title/cwd guess. Contradictions do not establish a binding.
    principals = {p for p in (row.get('principal'), n.get('principal'), host.get('principal'),
        n.get('tool_principal') if (n.get('caps') or {}).get('agent', {}).get('tool_principal') == 'env' else None)
        if isinstance(p, str) and p not in ('', 'undeclared', 'owner-unset')}
    if len(principals) > 1:
        fail('conflict', 'contradictory launch principal evidence')
    return {'id': text(rid, 'agent'), 'incarnation': text(row.get('incarnation', ''), 'incarnation', True),
            'provider': text(row.get('provider'), 'provider'), 'instance': text(row.get('instance'), 'instance'),
            'principal': next(iter(principals), None),
            'host': ({'id': text(host_id, 'host'), 'incarnation': text(host.get('incarnation', ''), 'host incarnation', True),
                      'provider': text(host.get('provider'), 'host provider'), 'instance': text(host.get('instance'), 'host instance')}
                     if host_id else None)}


def pin(resources, descriptor, core_epoch):
    rid = descriptor['id']
    current = binding(resources, rid)
    if current != descriptor:
        fail('conflict', 'launch incarnation/host/principal changed; a new trusted launch receipt is required')
    row, n = resources[rid], native(resources[rid])
    epoch = text(n.get('epoch'), 'epoch')
    session = text((n.get('session') or {}).get('id'), 'session')
    generation = row.get('provider_generation')
    if type(generation) is not int or generation < 0:
        fail('unavailable', 'provider generation unknown')
    return {'agent': rid, 'incarnation': current['incarnation'], 'epoch': epoch, 'session': session,
            'generation': generation, 'core_epoch': core_epoch}


def observation(resources, child):
    n = native(resources.get(child, {}))
    row = n.get('settled')
    if row is None:
        return 0, None
    if (not isinstance(row, dict) or type(row.get('seq')) is not int or not 0 < row['seq'] < 2**64
            or row.get('session') != (n.get('session') or {}).get('id')
            or row.get('reason') not in ('end_turn', 'cancelled', 'error', 'max_tokens', 'unknown')
            or row.get('state') not in ('idle', 'running', 'requires_action', 'unknown')
            or row.get('native') != 'agent_settled'):
        fail('unsupported', 'settled transition is not evidenced')
    text(row.get('run'), 'run')
    return row['seq'], row


class LaunchNotices:
    def __init__(self, engine):
        self.engine = engine
        from coordination_notice_continuity import NoticeContinuity
        self.continuity = NoticeContinuity(self)
        self.notify = lambda args: fail('unavailable', 'workspace notice publication unavailable')
        self.current_inventory = lambda: True
        self.inventory = lambda: (self.engine.resources(), self.engine.providers())
        self.removed = {}
        self.cleanup_degraded = None
        self.requested_pairs = {}  # bounded by immutable receipt quota; NEVER restored
        # Track retained identities before publication, without claiming an
        # initially absent endpoint was observed alive or positively retired.
        self.tracked = self.referenced()

    def revoke_pairs(self, agents=None):
        selected = None if agents is None else set(agents)
        for receipt, pair in list(self.requested_pairs.items()):
            if selected is None or selected.intersection(pair['endpoints']):
                self.requested_pairs.pop(receipt, None)

    def _pair_blocker(self, receipt, pair):
        engine = self.engine
        if not engine.current or engine.notice_admission_closed:
            return 'admission_fenced'
        if not self.current_inventory():
            engine._fence_notice_pairs()
            return 'inventory_uncertain'
        parent = receipt['launcher'].get('agent')
        if receipt['launcher']['kind'] != 'agent' or not parent:
            return 'no_agent_parent'
        ids = {receipt['child']['id'], parent['id']}
        ids.update(descriptor['host']['id'] for descriptor in (receipt['child'],parent) if descriptor.get('host'))
        if ids.intersection(engine.notice_admission_fences):
            return 'admission_fenced'
        control = (engine.store.get('control') or {}).get('value') or {}
        if (control.get('epoch') != engine.control_epoch or type(control.get('revision')) is not int
                or not isinstance(control.get('gates'),dict) or not isinstance(control.get('gate_marks'),dict)
                or parent['id'] in control.get('gates',{}) and parent['id'] not in control.get('gate_marks',{})):
            engine._fence_notice_pairs([parent['id']])
            return 'gate_provenance_unknown'
        # The marker, NOT its free-text reason, distinguishes explicit owner intent.
        if parent['id'] in control.get('gate_marks', {}) or control.get('gates', {}).get(parent['id'], False):
            return 'explicit_owner_gate'
        if any(control.get('reconciling', {}).get(rid) for rid in ids):
            return 'reconciling'
        if engine.restart_continuity.holding(receipt['receipt']) or receipt.get('continuity') or receipt.get('restart_parent'):
            return 'restart_continuity'
        if pair['control_epoch'] != engine.control_epoch or pair['owner'] != engine.policy().owner:
            return 'control_epoch_changed'
        resources = engine.resources()
        for descriptor, key in ((receipt['child'],'child'),(parent,'parent')):
            row = resources.get(descriptor['id'], {})
            state = native(row)
            if row.get('available') is False or state.get('lifecycle','live') != 'live':
                return 'endpoint_uncertain'
            # Per-turn native state (including temporarily unknown metadata) is
            # NOT endpoint loss; the unchanged busy/idle checks still hold input.
            if pin(resources, descriptor, engine.core_epoch) != pair[key]:
                return 'native_pin_changed'
        if self.preference_stamp(receipt) != pair['preference'] or not pair['preference']['enabled']:
            return 'preference_changed'
        return None

    def install_pair(self, record, requested):
        """Only the first confirmed local registration callback reaches this method."""
        receipt = self.effective(record['receipt'])
        resources = self.engine.resources()
        pair = {'child':pin(resources, receipt['child'], self.engine.core_epoch),
                'parent':copy.deepcopy(requested['pin']), 'control_epoch':self.engine.control_epoch,
                'owner':self.engine.policy().owner,
                'endpoints':[descriptor[key]['id'] if key == 'host' else descriptor['id']
                             for descriptor in (receipt['child'],receipt['launcher']['agent'])
                             for key in ('self','host') if key == 'self' or descriptor.get('host')],
                'preference':self.preference_stamp(receipt)}
        reason = self._pair_blocker(receipt, pair)
        if reason is None:
            self.requested_pairs[receipt['receipt']] = pair
        return {'requested':True,'state':'blocked' if reason else 'eligible','scope':'typed_child_parent',
                'observation':'launch_setup', **({'reason':reason} if reason else {})}

    def pair_status(self, receipt):
        if not receipt.get('requested_finish'):
            return None
        pair = self.requested_pairs.get(receipt['receipt'])
        reason = 'volatile_permission_absent'
        if pair is not None:
            try:
                reason = self._pair_blocker(receipt, pair)
            except (PolicyError, KeyError, TypeError):
                reason = 'current_evidence_unconfirmed'
            if reason:
                self.requested_pairs.pop(receipt['receipt'], None)
        return {'requested':True,'scope':'typed_child_parent','state':'blocked' if reason else 'eligible',
                'observation':'current', **({'reason':reason} if reason else {})}

    def pair_admitted(self, record):
        try:
            notice = record.get('launch_notice') or {}
            if not notice or notice.get('continuity'):
                return False
            pair = self.requested_pairs.get(notice['receipt'])
            if pair is None:
                return False
            receipt = self.effective(notice['receipt'])
            if self._pair_blocker(receipt, pair):
                self.requested_pairs.pop(notice['receipt'], None)
                return False
            # Gate consent supplements, never replaces, exact typed-envelope authorization.
            return self.dispatch_allowed(record)
        except (PolicyError, KeyError, TypeError):
            if (record.get('launch_notice') or {}).get('receipt'):
                self.requested_pairs.pop(record['launch_notice']['receipt'], None)
            return False

    def referenced(self):
        referenced = set()
        retired = self.engine.restart_continuity.retired_epoch_receipts()
        for key, row in self.engine.store.view().items():
            if key.startswith((RECEIPTS, RETIRED)):
                value = (self.engine.restart_continuity.effective(row['value'])
                         if key.startswith(RECEIPTS) and row['value']['receipt'] not in retired else row['value'])
                descriptors = [value['child']]
                if key.startswith(RECEIPTS) and value['launcher'].get('agent'):
                    descriptors.append(value['launcher']['agent'])
                for descriptor in descriptors:
                    referenced.add(descriptor['id'])
                    if descriptor.get('host'): referenced.add(descriptor['host']['id'])
        return referenced

    @staticmethod
    def notifier(context):
        principal = 'extension:' + NOTIFIER
        if (context.get('verified_extension') != NOTIFIER or context.get('principal') != principal
                or context.get('actor') != principal or context.get('initiator') != principal):
            fail('no_grant', 'only the verified notifier may report a launch settlement')

    def departure(self, rid, reason):
        # Serialize event observations with receipt registration and sweep's
        # bounded tracked/removed replacement; otherwise a departure can be lost.
        with self.engine.lock:
            if rid in self.tracked:
                self.removed[rid] = self.removed.get(rid, False) or reason in ('closed', 'replaced')

    def retired_proof(self, resources, descriptor, providers=None):
        rid = descriptor['id']
        row = resources.get(rid)
        if self.removed.get(rid) is True:
            return True  # core retired this id; unlike cache-forget it cannot revive
        if row:
            if (row.get('incarnation', '') != descriptor.get('incarnation', '')
                    or row.get('provider') != descriptor.get('provider') or row.get('instance') != descriptor.get('instance')
                    or row.get('state') == 'finished' or native(row).get('lifecycle') == 'ended'):
                return True
        elif providers is not None:
            provider = providers.get(descriptor.get('provider'), {})
            # Core's synced flag means an authoritative complete inventory was
            # published, not merely that a provider connected. Both facts and
            # resources must come from one cache cut; initial silence is unknown.
            if provider.get('connected') is True and provider.get('synced') is True:
                return True
        host = descriptor.get('host')
        return bool(host and self.retired_proof(resources, host, providers))

    def departed(self, resources, descriptor, providers=None):
        if self.retired_proof(resources, descriptor, providers):
            return True
        if descriptor['id'] not in resources and descriptor['id'] in self.removed:
            return True
        host = descriptor.get('host')
        return bool(host and host['id'] not in resources and host['id'] in self.removed)

    def sweep(self):
        if not self.current_inventory():
            self.engine._fence_notice_pairs()
            return
        with self.engine.lock:
            for receipt in list(self.requested_pairs):
                try:
                    self.pair_status(self.effective(receipt))
                except (PolicyError, KeyError, TypeError):
                    self.requested_pairs.pop(receipt, None)
            resources, providers = self.inventory()
            work = Working(self.engine)
            for key, row in list(work.rows.items()):
                if not key.startswith(RECEIPTS) or len(work.changes) >= 45:
                    continue
                if self.engine.restart_continuity.holding(row['value']['receipt']):
                    continue  # pre-stop reservation retains immutable originals
                retired = row['value']['receipt'] in self.engine.restart_continuity.retired_epoch_receipts(work)
                receipt = row['value'] if retired else self.engine.restart_continuity.effective(row['value'], work)
                if retired and work.get(ARMS + receipt['receipt']) is not None:
                    work.delete(ARMS + receipt['receipt'])
                child, parent = receipt['child'], receipt['launcher'].get('agent')
                if self.departed(resources, child, providers) or parent and self.departed(resources, parent, providers):
                    work.delete(key)
                    if work.get(ARMS + receipt['receipt']) is not None:
                        work.delete(ARMS + receipt['receipt'])
                    # While the old child could return from an explicit cache-forget,
                    # retain a compact non-transfer fence, not the receipt or arm.
                    # Native retirement/replacement later reclaims the fence too.
                    if not self.retired_proof(resources, child, providers):
                        work.put(RETIRED + receipt['receipt'], {'child': child, 'initiator': receipt['initiator']})
            for key, row in list(work.rows.items()):
                if len(work.changes) >= 60:
                    break
                if key.startswith(RETIRED) and self.retired_proof(resources, row['value']['child'], providers):
                    work.delete(key)
                elif key.startswith(ARMS) and work.get(RECEIPTS + key[len(ARMS):]) is None:
                    work.delete(key)
            self.engine.restart_continuity.reclaim(work, resources, providers)
            if work.changes:
                work.commit(control=True)
            referenced = self.referenced()
            self.tracked = referenced
            self.removed = {rid: value for rid, value in self.removed.items() if rid in referenced}

    def get(self, receipt):
        text(receipt, 'receipt')
        row = self.engine.store.get(RECEIPTS + receipt)
        if not row:
            fail('not_found', 'no protected launch receipt')
        record = copy.deepcopy(row['value'])
        if record.get('extension') not in LAUNCHERS or not isinstance(record.get('writer'), str) or not record['writer'].startswith('client:'):
            fail('unavailable', 'launch receipt provenance unknown')
        return record

    def effective(self, receipt):
        return self.engine.restart_continuity.effective(self.get(receipt))

    def listing(self, args, context=None):
        if set(args) - {'children'}:
            fail('invalid', 'notice.list accepts only bounded children')
        children = args.get('children')
        if children is not None and (not isinstance(children, list) or len(children) > 32 or any(not isinstance(r, str) for r in children)):
            fail('invalid', 'at most 32 child resource ids')
        resources = self.engine.resources()
        context = context or {}
        caller = context.get('initiator')
        known = isinstance(caller, str) and caller not in ('','undeclared','owner-unset')
        owner = self.engine.policy().owner
        notifier = context.get('verified_extension') == NOTIFIER and context.get('actor') == 'extension:' + NOTIFIER
        result = []
        retired = self.engine.restart_continuity.retired_epoch_receipts()
        for key, row in self.engine.store.view().items():
            if not key.startswith(RECEIPTS) or row['value']['receipt'] in retired:
                continue
            record = self.engine.restart_continuity.effective(row['value'])
            child = record.get('child', {}).get('id')
            if children is not None and child not in children:
                continue
            try:
                if binding(resources, child) != record['child']:
                    continue
            except PolicyError:
                continue
            projected = copy.deepcopy(record)
            projected.pop('requested_finish', None)  # permission audit is not a public receipt hint
            # Receipt visibility is pre-existing; the NEW gate diagnostic is
            # restricted to its original launcher/owner or verified consumer.
            if notifier or known and caller in (owner, record.get('initiator')):
                projected['delivery_gate'] = self.delivery_gate(record['launcher'])
                permission = self.pair_status(record)
                if permission is not None:
                    projected['notice_permission'] = permission
            result.append(projected)
        if len(result) > 32:
            fail('too_large', 'select at most 32 current launch children')
        return {'receipts': sorted(result, key=lambda r: r['receipt']), 'capacity': MAX_RECEIPTS,
                'continuity': self.engine.restart_continuity.status()}

    def delivery_gate(self, launcher, work=None):
        """Derived control observation only, never receipt authority or consent."""
        if not self.engine.current:
            return {'state':'unknown','reason':'coordinator owner fenced'}
        if launcher.get('kind') == 'owner':
            return {'state':'workspace'}
        parent = (launcher.get('agent') or {}).get('id')
        if not isinstance(parent, str):
            return {'state':'unknown','reason':'protected parent unavailable'}
        control = work.get('control') if work is not None else (self.engine.store.get('control') or {}).get('value')
        if not isinstance(control, dict) or control.get('epoch') != self.engine.control_epoch:
            return {'state':'unknown','reason':'coordination control unavailable'}
        gate = self.engine._gate_state(control, parent)
        if gate['open'] and control.get('reconciling', {}).get(parent):
            return {'state':'unknown','reason':'delivery admission fenced','scope':'agent:' + parent}
        return {'state':'open' if gate['open'] else 'paused','reason':gate['reason'],'scope':'agent:' + parent}

    def parent_matches(self, initiator, policy, resources, current, work, exclude=None):
        """Existing launch authority only: explicit association or protected prior child."""
        matches = {self.engine.restart_continuity.association(rid, initiator, resources, work)
                   for rid in policy._principal_agents.get(initiator, set())}
        protected = set()
        for row in current:
            if row.get('child', {}).get('principal') != initiator:
                continue
            prior = row['child']
            try:
                if binding(resources, prior['id']) == prior:
                    matches.add(prior['id'])
                    protected.add(prior['id'])
            except PolicyError:
                pass
        if exclude is not None:
            matches.discard(exclude)
        return matches, protected

    def parent(self, args, context):
        """Read-only launch-parent evidence; never a grant, reservation or parent claim."""
        if args:
            fail('invalid', 'notice.parent takes no parent or identity arguments')
        if not self.engine.current:
            fail('unavailable', 'coordination owner is fenced')
        if not self.current_inventory():
            fail('unavailable', 'launch observation inventory is degraded')
        policy, resources, work = self.engine.policy(), self.engine.resources(), Working(self.engine)
        initiator = context.get('initiator')
        if not isinstance(initiator, str) or initiator in ('', 'undeclared', 'owner-unset'):
            return {'state':'unbound','reason':'caller has no known original initiator'}
        if initiator == policy.owner:
            return {'state':'owner','reason':'owner launches use workspace notices, not an agent parent'}
        retired = self.engine.restart_continuity.retired_epoch_receipts(work)
        current = [self.engine.restart_continuity.effective(row['value'], work)
                   for key, row in work.rows.items() if key.startswith(RECEIPTS) and row['value']['receipt'] not in retired]
        matches, protected = self.parent_matches(initiator, policy, resources, current, work)
        if len(matches) != 1:
            return {'state':'ambiguous' if len(matches) > 1 else 'unbound',
                    'reason':'caller has no unique current protected endpoint binding'}
        rid = next(iter(matches))
        try:
            descriptor = binding(resources, rid)
            current_pin = pin(resources, descriptor, self.engine.core_epoch)
        except PolicyError as error:
            return {'state':'unsupported','reason':error.kind}
        gate = self.delivery_gate({'kind':'agent','agent':descriptor}, work)
        if self.engine.restart_continuity.source_held(descriptor, work):
            return {'state':'held','reason':'exact restart-continuity hold','parent':descriptor,'pin':current_pin,'delivery_gate':gate}
        retained = [row['value'] for key, row in work.rows.items() if key.startswith((RECEIPTS, RETIRED))]
        count = sum(row.get('initiator') == initiator for row in retained)
        arms = sum(key.startswith(ARMS) for key in work.rows)
        return {'state':'bound','parent':descriptor,'pin':current_pin,'delivery_gate':gate,
                'continuity':self.engine.restart_continuity.explain(descriptor, current_pin, work),
                'source':'protected_launch_receipt' if rid in protected else 'principal_association',
                'capacity':{'available':len(retained) < MAX_RECEIPTS and count < MAX_PER_LAUNCHER and arms < MAX_NOTICE_ARMS,
                            'receipts':len(retained),'limit':MAX_RECEIPTS,'caller_receipts':count,'caller_limit':MAX_PER_LAUNCHER,
                            'arms':arms,'arm_limit':MAX_NOTICE_ARMS}}

    def _repair_proof(self, work, policy, origin, context, resources):
        """Serialized proof of a retained original, never an owner's adoption claim."""
        required = {'core_epoch','manager','original_principal','original_initiator','spawn','parent','parent_pin',
                    'child','child_pin','registration'}
        if not isinstance(origin,dict) or set(origin)!=required or len(json.dumps(origin,sort_keys=True).encode())>16384:
            fail('invalid','repair requires the bounded exact retained-origin shape')
        for key in ('manager','original_principal','original_initiator'):
            text(origin.get(key),key)
        if origin['original_principal'] in ('undeclared','owner-unset') or origin['original_initiator'] in ('undeclared','owner-unset'):
            fail('no_grant','unknown original identity cannot authorize repair')
        if origin['core_epoch']!=self.engine.core_epoch or not self.current_inventory():
            fail('unavailable','old core epoch or uncertain current inventory')
        if context.get('initiator') not in (policy.owner,origin['original_initiator']):
            fail('no_grant','repair requires original initiator or current owner')
        spawn = origin['spawn']
        if not isinstance(spawn,dict) or set(spawn)!={'outcome','effect','host'} or spawn['outcome']!='observed':
            fail('no_grant','repair has no original observed spawn')
        text(spawn['effect'],'spawn effect')
        host_keys = ('id','provider','instance','backend_ref','incarnation')
        if not isinstance(spawn['host'],dict) or set(spawn['host'])!=set(host_keys):
            fail('invalid','repair host witness is incomplete')
        for key in ('id','provider','instance','incarnation'): text(spawn['host'][key],'host '+key)
        host = resources.get(spawn['host']['id'],{})
        if ({key:host.get(key) for key in host_keys}!=spawn['host'] or host.get('available') is not True
                or host.get('state')=='finished' or host.get('kind')!='terminal' or host.get('bridge') is not True):
            fail('conflict','original physical host changed or disappeared')
        child,parent = origin['child'],origin['parent']
        if not isinstance(child,dict) or not isinstance(parent,dict): fail('invalid','missing retained endpoint witness')
        if (binding(resources,child['id'])!=child or binding(resources,parent['id'])!=parent
                or pin(resources,child,self.engine.core_epoch)!=origin['child_pin']
                or pin(resources,parent,self.engine.core_epoch)!=origin['parent_pin']):
            fail('conflict','original endpoint/native pin changed')
        children = [row for row in resources.values() if row.get('kind')=='agent' and row.get('host')==host['id'] and row.get('available') is True]
        if len(children)!=1 or children[0]['id']!=child['id'] or child.get('host',{}).get('id')!=host['id']:
            fail('no_grant','original host no longer has the unique retained child')
        if any(native(resources[rid]).get('lifecycle','live')!='live' for rid in (child['id'],parent['id'])):
            fail('unavailable','retained endpoint is not live')
        if any(self.engine.restart_continuity.source_held(descriptor,work) for descriptor in (child,parent)):
            fail('busy','repair cannot pass a protected restart hold')
        originals = [row['value'] for key,row in work.rows.items() if key.startswith(RECEIPTS)]
        for row in originals:
            if row.get('child')==child:
                if (row.get('launcher')=={'kind':'agent','agent':parent} and row.get('initiator')==origin['original_initiator']
                        and row.get('effect')==spawn['effect'] and row.get('core_epoch')==origin['core_epoch']):
                    self.get(row['receipt'])  # protected provenance check, not ordinary copied data
                    return {'state':'existing','receipt':row['receipt'],'parent':copy.deepcopy(parent)}
                fail('conflict','existing immutable child relation differs from retained origin')
        registration = origin['registration']
        if not isinstance(registration,dict) or set(registration)-{'state','op','args','disposition','kind','receipt'}:
            fail('invalid','invalid retained registration attempt evidence')
        if registration.get('state')=='unattempted':
            if any(registration.get(key) is not None for key in ('op','args','disposition','kind','receipt')):
                fail('no_grant','contradictory never-attempted origin')
            return None
        if registration.get('state')!='attempted' or not isinstance(registration.get('args'),dict):
            fail('no_grant','registration attempt is unknown')
        original = registration['args']
        if (set(original) not in ({'op','child','spawn','effect'},{'op','child','spawn','effect','requested_finish'})
                or original.get('op')!=registration.get('op') or original.get('child')!=child['id']
                or original.get('spawn')!=host['id'] or original.get('effect')!=spawn['effect']):
            fail('no_grant','original operation intent differs from retained spawn')
        if 'requested_finish' in original and original['requested_finish']!={'parent':parent,'pin':origin['parent_pin']}:
            fail('no_grant','original requested parent differs')
        text(registration.get('op'),'original operation')
        saved = self.engine._cached(work,origin['original_principal'],registration['op'])
        if not saved or saved.get('fingerprint')!=digest(['coord.notice.launch',original]):
            fail('unavailable','original operation missing/evicted/unknown or fingerprint mismatch')
        # No prose/coarse local outcome substitutes for exact protected refusal.
        refusal = (saved.get('result') or {}).get('refusal')
        if refusal not in ('no_grant','invalid','conflict','quota','too_large','busy','unsupported'):
            fail('unavailable','original outcome is not a proven definite refusal; inspect only')
        return None

    def repair(self, args, context):
        if set(args)!={'op','origin'} or context.get('verified_extension')!='pi':
            fail('no_grant','only verified Pi may submit retained launch repair')
        return self.register(args,context,_repair=True)

    def register(self, args, context, *, _repair=False):
        mutation_args = args
        origin = args.get('origin') if _repair else None
        if _repair:
            try:
                args = {'op':args['op'],'child':origin['child']['id'],'spawn':origin['spawn']['host']['id'],'effect':origin['spawn']['effect']}
            except (KeyError,TypeError):
                fail('invalid','incomplete retained origin')
        if set(args) not in ({'op','child','spawn','effect'}, {'op','child','spawn','effect','requested_finish'}):
            fail('invalid', 'launch receipt accepts only the local child/spawn result, effect and internal finish request')
        requested = args.get('requested_finish')
        if 'requested_finish' in args and (not isinstance(requested,dict) or set(requested) != {'parent','pin'}
                or context.get('verified_extension') != 'pi'):
            fail('no_grant', 'only the original verified Pi launch callback may request typed finish consent')
        if context.get('verified_extension') not in LAUNCHERS:
            fail('no_grant', 'only a verified launcher callback may register a launch')
        initiator = origin.get('original_initiator') if _repair else context.get('initiator')
        if (not isinstance(initiator, str) or initiator in ('', 'undeclared', 'owner-unset')
                or context.get('actor') != 'extension:' + context['verified_extension']):
            fail('no_grant', 'launch requires its verified extension actor and core-stamped original initiator')
        text(args.get('effect'), 'spawn effect')
        self.sweep()
        def write(work, policy):
            # One immutable current resource cut for proof AND construction.
            # A second read must never turn original provenance into adoption
            # of a replacement child. Later changes only invalidate this old pin.
            resources = self.engine.resources()
            if _repair:
                existing = self._repair_proof(work,policy,origin,context,resources)
                if existing is not None: return existing
            child = binding(resources, args['child'])
            if self.engine.restart_continuity.source_held(child, work):
                fail('busy', 'child has an exact restart-continuity hold')
            originals = [row['value'] for key, row in work.rows.items() if key.startswith(RECEIPTS)]
            retired = self.engine.restart_continuity.retired_epoch_receipts(work)
            current = [self.engine.restart_continuity.effective(row, work) for row in originals
                       if row['receipt'] not in retired]
            # Retired lineage supplies no association/cycle authority. Its
            # immutable original and receipt-id collision fences still apply.
            if (any(row['child'] == child for row in originals + current)
                    or any(row['value']['child'] == child for key, row in work.rows.items() if key.startswith(RETIRED))):
                fail('conflict', 'child already has an immutable original launch relation')
            host = resources.get(args['spawn'], {})
            if child['host'] is None or child['host']['id'] != args['spawn'] or host.get('kind') != 'terminal' or host.get('bridge') is not True:
                fail('no_grant', 'child is not hosted by this callback\'s observed bridge spawn result')
            # The local spawn-result id comes only from the managed launcher code;
            # caller/initiator come only from core callback metadata. No parent argument.
            if initiator == policy.owner:
                launcher = {'kind': 'owner', 'principal': initiator}
            else:
                matches, _ = self.parent_matches(initiator, policy, resources, current, work, exclude=child['id'])
                if len(matches) != 1:
                    fail('no_grant', 'launch initiator has no unique current endpoint binding')
                launcher = {'kind': 'agent', 'agent': binding(resources, next(iter(matches)))}
            if launcher['kind'] == 'agent':
                if self.engine.restart_continuity.source_held(launcher['agent'], work):
                    fail('busy', 'launcher has an exact restart-continuity hold')
                cursor, seen = launcher['agent']['id'], {child['id']}
                parents = {row['child']['id']: row['launcher']['agent']['id']
                           for row in current if row.get('launcher', {}).get('kind') == 'agent'}
                while cursor in parents or cursor in seen:
                    if cursor in seen:
                        fail('invalid', 'launch notice cycle refused')
                    seen.add(cursor)
                    cursor = parents[cursor]
            if requested is not None:
                if (launcher['kind'] != 'agent' or requested['parent'] != launcher['agent']
                        or requested['pin'] != pin(resources, launcher['agent'], self.engine.core_epoch)):
                    fail('conflict', 'prepared parent differs from the protected original launch relation')
            receipt = 'l:' + digest([child['id'], child['incarnation']])
            if work.get(RECEIPTS + receipt) is not None or work.get(RETIRED + receipt) is not None:
                fail('conflict', 'launch receipt is immutable or retired for this child incarnation')
            retained = [row['value'] for key, row in work.rows.items() if key.startswith((RECEIPTS, RETIRED))]
            if len(retained) >= MAX_RECEIPTS:
                fail('quota', 'current launch receipt/fence capacity reached')
            if sum(row.get('initiator') == initiator for row in retained) >= MAX_PER_LAUNCHER:
                fail('quota', 'per-launcher current receipt capacity reached')
            observed_ids = {child['id'], child['host']['id']}
            if launcher.get('agent'):
                observed_ids.add(launcher['agent']['id'])
                if launcher['agent'].get('host'): observed_ids.add(launcher['agent']['host']['id'])
            self.tracked.update(observed_ids)  # include a removal during persistence
            record = {'v': 0, 'receipt': receipt, 'child': child, 'launcher': launcher,
                      'writer': context['author'], 'extension': context['verified_extension'], 'initiator': initiator,
                      'core_epoch': self.engine.core_epoch, 'effect': args['effect']}
            if _repair:
                if launcher!={'kind':'agent','agent':origin['parent']}:
                    fail('no_grant','original initiator no longer resolves to its retained parent')
                record['repair'] = {'by':context.get('initiator'),'writer':context['author'],
                    'original_principal':origin['original_principal'],'original_op':origin['registration'].get('op')}
            if requested is not None:
                record['requested_finish'] = copy.deepcopy(requested)  # audit intent, NEVER live authority
            work.put(RECEIPTS + receipt, record)
            result = {'state':'recorded','receipt':receipt}
            if _repair: result['parent'] = copy.deepcopy(origin['parent'])
            if requested is not None:
                first = {}
                def activate():
                    try:
                        first['notice_permission'] = self.install_pair(record, requested)
                    except (PolicyError, KeyError, TypeError):
                        self.requested_pairs.pop(receipt, None)
                        first['notice_permission'] = {'requested':True,'state':'unavailable','scope':'typed_child_parent',
                            'observation':'launch_setup','reason':'current_evidence_unconfirmed'}
                result.update(notice_permission={'requested':True,'state':'requested','scope':'typed_child_parent',
                              'observation':'launch_setup'}, _after=activate, _first=first)
            return result
        try:
            return self.engine._mutate('coord.notice.repair' if _repair else 'coord.notice.launch', mutation_args, context, write)
        finally:
            self.sweep()  # prune temporary observations even after a refused/uncertain registration

    def freeze_pending(self, work, reservation):
        self.continuity.freeze(work, reservation)

    def migrate_pending(self, work, reservation, lineage):
        self.continuity.migrate(work, reservation, lineage)
        resources = self.engine.resources()
        for receipt in {rid for rid, _ in reservation['slots']}:
            arm = work.get(ARMS + receipt)
            if not arm:
                continue  # current Off/disarm wins; never recreate consent
            original = self.get(receipt)
            current = self.engine.restart_continuity.effective(original, work)
            try:
                child = pin(resources, current['child'], self.engine.core_epoch)
                parent = self.target_pin(current, resources) if current['launcher']['kind'] == 'agent' else None
            except PolicyError:
                continue
            if arm['child'] != child:
                arm['seq'] = observation(resources, current['child']['id'])[0]
            arm.update(child=child,parent=parent,continuity=lineage)
            work.put(ARMS + receipt,arm)

    def preference_stamp(self, receipt):
        from agent_notices_setup import CONFIG
        key = CONFIG + receipt['preference']
        entries = self.engine.config()
        row = entries.get(key) or {}
        declaration = entries.get('extension/agent-notices') or {}
        settings = declaration.get('value') or {}
        value = row.get('value') or {}
        enabled = (isinstance(value, dict) and value.get('enabled', True) is not False
                   and isinstance(settings, dict) and settings.get('enabled', True) is not False)
        return {'key': key, 'version': row.get('version', 0), 'enabled': enabled,
                'extension_revision': declaration.get('version', 0)}

    def target_pin(self, receipt, resources):
        descriptor = receipt['launcher']['agent']
        try:
            return pin(resources, descriptor, self.engine.core_epoch)
        except PolicyError as error:
            frozen = self.engine.restart_continuity.frozen_pin(descriptor, receipt['receipt'], 'launcher')
            if error.kind != 'unavailable' or frozen is None:
                raise
            return frozen  # event validation only; never a live dispatch destination

    def arm(self, args, context):
        if set(args) not in ({'op', 'receipt'}, {'op', 'receipt', 'off'}, {'op', 'receipt', 'continue'}) or ('off' in args and args['off'] is not True):
            fail('invalid', 'notice.arm accepts only a protected receipt and optional off:true')
        self.notifier(context)
        def write(work, policy):
            receipt = self.effective(args['receipt'])
            if args.get('off') is True:
                self.requested_pairs.pop(receipt['receipt'], None)  # uncertain Off also revokes; never reconstitute
                if work.get(ARMS + receipt['receipt']) is not None:
                    work.delete(ARMS + receipt['receipt'])
                return {'state': 'off', 'receipt': receipt['receipt']}
            if self.engine.restart_continuity.holding(receipt['receipt']) and 'continue' not in args:
                fail('busy', 'notice baseline held by exact restart reservation')
            if not self.preference_stamp(receipt)['enabled']:
                fail('no_grant', 'current notice preference is Off')
            if not self.current_inventory():
                fail('unavailable', 'notice inventory is degraded')
            resources = self.engine.resources()
            child_pin = pin(resources, receipt['child'], self.engine.core_epoch)
            n = native(resources[receipt['child']['id']])
            if (n.get('caps') or {}).get('agent.settled', {}).get('v') != 0:
                fail('unsupported', 'runtime settled transition not supported (Pi first)')
            launcher = receipt['launcher']
            parent_pin = self.target_pin(receipt, resources) if launcher['kind'] == 'agent' else None
            seq, _ = observation(resources, receipt['child']['id'])
            prior = work.get(ARMS + receipt['receipt'])
            if 'continue' in args:
                if (not isinstance(args['continue'],str) or not args['continue'] or not prior
                        or prior.get('continuity') != args['continue']
                        or prior['child'] != child_pin or prior['parent'] != parent_pin or seq < prior['seq']):
                    fail('conflict', 'continuity baseline is not the protected current arm')
                prior.pop('continuity', None)
                prior['seq'] = seq  # fresh baseline, never historical transition replay
                work.put(ARMS + receipt['receipt'],prior)
                return {'state':'armed','receipt':receipt['receipt'],'arm':prior['arm'],'after_seq':seq,
                        'child':child_pin,'parent':parent_pin,'launcher':launcher['kind']}
            if work.get(ARMS + receipt['receipt']) is None and sum(k.startswith(ARMS) for k in work.rows) >= MAX_NOTICE_ARMS:
                fail('quota', 'protected active notice arm capacity reached')
            token = nonce('arm:')
            work.put(ARMS + receipt['receipt'], {'arm': token, 'child': child_pin, 'parent': parent_pin, 'seq': seq})
            return {'state': 'armed', 'receipt': receipt['receipt'], 'arm': token, 'after_seq': seq,
                    'child': child_pin, 'parent': parent_pin, 'launcher': launcher['kind']}
        return self.engine._mutate('coord.notice.arm', args, context, write, control=args.get('off') is True)

    def validate(self, work, notice, context, *, advance=False):
        self.notifier(context)
        if not self.current_inventory():
            fail('unavailable', 'notice inventory is degraded')
        receipt = self.effective(notice['receipt'])
        arm = work.get(ARMS + receipt['receipt'])
        if not arm or arm['arm'] != notice['arm']:
            fail('conflict', 'notice arm is no longer current')
        resources = self.engine.resources()
        launcher = receipt['launcher']
        if not self.preference_stamp(receipt)['enabled']:
            fail('no_grant', 'current notice preference is Off')
        if (pin(resources, receipt['child'], self.engine.core_epoch) != arm['child']
                or (self.target_pin(receipt, resources) if launcher['kind'] == 'agent' else None) != arm['parent']):
            fail('conflict', 'notice epoch/session/provider pins changed; a new baseline is required')
        seq, observed = observation(resources, receipt['child']['id'])
        if type(notice['seq']) is not int or seq != notice['seq'] or seq != arm['seq'] + 1:
            fail('conflict', 'settlement already observed or gap; never replay snapshot history')
        if advance:
            arm['seq'] = seq
            work.put(ARMS + receipt['receipt'], arm)
        arm = dict(arm, _observation=copy.deepcopy(observed), _source_descriptor=copy.deepcopy(receipt['child']),
                   _target_descriptor=copy.deepcopy(receipt['launcher'].get('agent')), _preference=self.preference_stamp(receipt))
        return receipt, arm, self.render(receipt, arm, observed)

    @staticmethod
    def render(receipt, arm, observed):
        seq = observed['seq']
        message = (f"agent-notices: {receipt['child']['id']} settled after {observed['run']}; observed state {observed['state']}; "
                   f"reason {observed['reason']}; work completion not asserted. Evidence: resource {receipt['child']['id']}, "
                   f"incarnation {arm['child']['incarnation']}, epoch {arm['child']['epoch']}, session {arm['child']['session']}, "
                   f"item settled/{observed['run']}, seq {seq} (native agent_settled); native queue/background work may be unknown. "
                   "This is an extension observation, not the agent's return report.")
        if receipt['launcher']['kind'] == 'owner':
            message += ' Owner launch: visible in every open window, not private.'
        if len(message.encode()) > 2048:
            fail('too_large', 'settled notice evidence exceeds bound')
        return message

    @staticmethod
    def delivery_record(notice, arm):
        return {'receipt': notice['receipt'], 'arm': notice['arm'], 'source': copy.deepcopy(arm['child']),
                'target': copy.deepcopy(arm['parent']), 'observation': copy.deepcopy(arm['_observation']),
                'source_descriptor': copy.deepcopy(arm.get('_source_descriptor')),
                'target_descriptor': copy.deepcopy(arm.get('_target_descriptor')),
                'preference': copy.deepcopy(arm.get('_preference'))}

    def dispatch_allowed(self, record):
        try:
            if not self.current_inventory():
                return False
            notice = record['launch_notice']
            if notice.get('continuity'):
                return self.continuity.dispatch_allowed(record)
            if self.engine.restart_continuity.holding(notice['receipt']):
                return False
            receipt = self.effective(notice['receipt'])
            preference = self.preference_stamp(receipt)
            if not preference['enabled'] or notice.get('preference',preference) != preference:
                return False
            current = (self.engine.store.get(ARMS + receipt['receipt']) or {}).get('value') or {}
            resources = self.engine.resources()
            target = receipt['launcher'].get('agent')
            return (record['from']['principal'] == 'extension:' + NOTIFIER and receipt['launcher']['kind'] == 'agent'
                    and record['mode'] == 'start' and record.get('strategy') is None
                    and current.get('arm') == notice['arm']
                    and pin(resources, receipt['child'], self.engine.core_epoch) == notice['source']
                    and pin(resources, target, self.engine.core_epoch) == notice['target']
                    and record['to']['agent'] == target['id']
                    and record['content'] == [{'type': 'text', 'text': self.render(receipt, {'child': notice['source']}, notice['observation'])}])
        except (PolicyError, KeyError, TypeError):
            return False

    def settled(self, args, context):
        if set(args) != {'op', 'submission', 'receipt', 'arm', 'seq'}:
            fail('invalid', 'typed settlement accepts no content, sender or target arguments')
        self.notifier(context)
        with self.engine.lock:
            receipt, arm, message = self.validate(Working(self.engine), args, context)
        if receipt['launcher']['kind'] == 'owner':
            def publish(work, policy):
                _, _, text_value = self.validate(work, args, context, advance=True)
                observed = {}
                def after():
                    try:
                        self.notify({'text': text_value, 'style': 'dim'})
                        observed['publication'] = 'offered to every open window; not rendering acknowledgement'
                    except Exception:
                        observed['publication'] = 'unknown; not retried'
                return {'state': 'recorded', 'receipt': receipt['receipt'], '_after': after, '_first': observed}
            return self.engine._mutate('coord.notice.settled', args, context, publish)
        parent = native(self.engine.resources().get(arm['parent']['agent'], {}))
        state = parent.get('state')
        pending = any(r['to']['agent'] == arm['parent']['agent'] and r['from']['principal'] == 'extension:' + NOTIFIER
                      and r['state'] in OPEN for r in self.engine.records())
        queue = parent.get('queue')
        parent_held = self.engine.restart_continuity.frozen_pin(receipt['launcher']['agent'], receipt['receipt'], 'launcher') is not None
        if (not parent_held and (state != 'idle' or isinstance(queue, list) and bool(queue))) or pending:
            why = 'notice skipped: parent state unknown' if state not in ('idle', 'running', 'requires_action') else 'notice skipped: parent busy'
            def skip(work, policy):
                self.validate(work, args, context, advance=True)
                return {'state': 'skipped', 'reason': why, 'receipt': receipt['receipt']}
            return self.engine._mutate('coord.notice.settled', args, context, skip)
        window_args = {'op': args['op'], 'submission': args['submission'], 'mode': 'start', 'priority': 'low',
                       'expires_at_ms': self.engine.clock() + 60000,
                       'to': {'agent': arm['parent']['agent'], 'incarnation': arm['parent']['incarnation'], 'session': arm['parent']['session']},
                       'content': [{'type': 'text', 'text': message}],
                       'guard': {'session': arm['parent']['session']}}
        result = self.engine.send(window_args, context, launch_notice=dict(args))
        if self.engine.restart_continuity.holding(receipt['receipt']):
            result = dict(result, state='held', reason='protected restart continuity; no native attempt')
        return result
