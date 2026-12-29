"""Protected, source-scoped notice continuity. No native effects or generic grants.

An owner or evidenced direct launching principal creates intent (AS6 attribution). A verified managed Pi may reserve its exact
then-current incident set and attest one locally witnessed replacement. Original
receipts remain immutable; a source hop applies only to its reserved slots.
"""
import copy

from coordination_engine import digest, nonce
from coordination_policy import PolicyError
from coordination_store import PAGE_ITEMS
from coordination_launch_notices import binding, pin, text, fail

INTENTS = 'restart-intents/'
RESERVATIONS = 'restart-reservations/'
SOURCES = 'restart-sources/'
HEADS = 'restart-heads/'
LINEAGE = 'launch-lineage/'
HOLDING = frozenset(('reserved', 'stopping', 'witnessed', 'unknown', 'failed'))
COMMANDS = ('check', 'prepare', 'reserve', 'stop_admitted', 'spawn_observed', 'attest', 'cancel', 'get')
MAX_HOPS = 128
MAX_CANCELLED_RECORDS = 64


def future_cost(value):
    # Fund bounded witness/lineage/outcome growth before stopping. Later phases
    # spend that funding, rather than needing fresh unreserved quota after exit.
    costs = {'reserved': (128 * 1024, 16), 'stopping': (124 * 1024, 15),
             'witnessed': (96 * 1024, 14), 'active': (0, 0), 'cancelled': (0, 0)}
    size, records = costs.get(value.get('state'), (128 * 1024, 16))
    spent = min(2, len(value.get('funded_notices', [])))
    return max(0, size - spent * 24 * 1024), max(0, records - spent * 4)


def source_key(descriptor):
    return digest(descriptor)


class RestartContinuity:
    def __init__(self, engine):
        self.engine = engine
        from coordination_restart_authority import RestartAuthority
        self.authority = RestartAuthority(self)

    @staticmethod
    def launcher(context, expected='pi'):
        identity = 'extension:' + expected
        if (expected != 'pi' or context.get('verified_extension') != expected
                or context.get('actor') != identity):
            fail('no_grant', 'only the verified admitted Pi launcher may continue this restart')

    @staticmethod
    def owner(context, policy):
        forwarded = (context.get('verified_extension') == 'pi'
                     and context.get('actor') == 'extension:pi')
        if (context.get('principal') != policy.owner or context.get('initiator') != policy.owner
                or context.get('actor') != policy.owner and not forwarded):
            fail('no_grant', 'restart intent requires the live owner callback, direct or verified Pi forwarding')

    @staticmethod
    def runtime(descriptor, providers):
        provider = providers.get(descriptor['provider'], {})
        software = provider.get('software')
        name = software.get('name') if isinstance(software, dict) else None
        if provider.get('role') != 'runtime' or name not in ('vqro-bridge-pi', 'pi-rpc'):
            fail('unsupported', 'continuity requires an observed Pi runtime provider (Pi first)')

    def inventory(self):
        notices = self.engine.launch_notices
        if not notices.current_inventory():
            fail('unavailable', 'restart continuity inventory is degraded')
        return notices.inventory()

    def get(self, key, prefix=RESERVATIONS, work=None):
        text(key, 'protected restart record')
        row = work.get(prefix + key) if work else (self.engine.store.get(prefix + key) or {}).get('value')
        if not isinstance(row, dict) or row.get('v') not in (1, 2):
            fail('not_found', 'no protected restart record')
        if row.get('core_epoch') != self.engine.core_epoch:
            fail('conflict', 'restart belongs to another core epoch; inspect without replay')
        authority = row.get('authority')
        if row.get('v') == 2 and row.get('state') != 'cancelled' and (
                row.get('authority_policy') != 'B' or not isinstance(authority, dict)
                or authority.get('kind') != 'launching_principal'
                or not isinstance(authority.get('principal'), str) or not authority['principal']):
            fail('unsupported', 'unknown protected launcher restart authority policy')
        return copy.deepcopy(row)

    def _rows(self, work=None):
        if work is None:
            return self.engine.store.view()
        rows = dict(work.rows)
        for key, row in work.changes.items():
            if row is None: rows.pop(key, None)
            else: rows[key] = row
        return rows

    @staticmethod
    def compact_cancelled(value, order):
        # Inspection-only audit: no source pin, receipt whitelist or owner grant.
        result = {key: value[key] for key in ('v', 'intent', 'reservation', 'launcher', 'attempt',
                  'owner', 'authorizer', 'reserved_by', 'core_epoch') if key in value}
        result.update(state='cancelled', source_id=value.get('source_id') or value.get('source', {}).get('id'),
                      final_order=value.get('final_order', order))
        return result

    def reclaim(self, work, resources=None, providers=None, budget=PAGE_ITEMS):
        """Bound cancelled audit; retire only unreferenced, positively ended leaves.

        No clock/TTL is evidence. A live successor, downstream association,
        fixed-message reference or uncertain reservation keeps its authority.
        Reclaim leaves first; subsequent sweeps can reclaim their predecessors.
        """
        newest = max((row.get('version', 0) for row in work.rows.values()), default=0) + 1
        reserved_intents = {row['value'].get('intent') for key, row in self._rows(work).items()
                            if key.startswith(RESERVATIONS)}
        # Older persisted cancellations left the intent marked consumed. A
        # protected cancelled reservation is the positive no-effect evidence;
        # never infer this transition from a missing record or elapsed time.
        for key, row in self._rows(work).items():
            if len(work.changes) >= budget:
                return
            value = row['value']
            if (key.startswith(INTENTS) and value.get('state') == 'prepared'
                    and value.get('intent') not in reserved_intents
                    and (isinstance(value.get('core_epoch'), str) and value['core_epoch'] != self.engine.core_epoch
                         or resources is not None and self.engine.launch_notices.retired_proof(
                             resources, value['source'], providers))):
                # Prepared is positive unconsumed state: reserve atomically
                # changes it. Only positive source end or a retired core epoch
                # invalidates a lost launcher's unreserved metadata, never time
                # or an absent/uncertain reservation for a consumed intent.
                work.put(key, self.compact_cancelled(value, work.version(key) or newest))
            elif key.startswith(INTENTS) and value.get('state') == 'consumed':
                reservation = work.get(RESERVATIONS + value.get('reservation', ''))
                if reservation and reservation.get('state') == 'cancelled':
                    work.put(key, self.compact_cancelled(value, reservation.get('final_order',
                             work.version(RESERVATIONS + value['reservation']) or newest)))
        rows = self._rows(work)
        cancelled = [(key, row) for key, row in rows.items()
                     if key.startswith((INTENTS, RESERVATIONS)) and row['value'].get('state') == 'cancelled']
        cancelled.sort(key=lambda item: (item[1]['value'].get('final_order',
                       work.version(item[0]) or newest), item[0]))
        excess = max(0, len(cancelled) - MAX_CANCELLED_RECORDS)
        for index, (key, row) in enumerate(cancelled):
            if len(work.changes) >= budget:
                return
            if index < excess:
                work.delete(key)
            else:
                compact = self.compact_cancelled(row['value'], work.version(key) or newest)
                if compact != row['value']:
                    work.put(key, compact)
        if resources is None:
            return
        rows = self._rows(work)
        held = [row['value'] for key, row in rows.items()
                if key.startswith(RESERVATIONS) and row['value'].get('state') in HOLDING]
        for key, stored in rows.items():
            if not key.startswith(LINEAGE) or len(work.changes) + 4 > budget:
                continue
            link = stored['value']
            if link.get('state') != 'active':
                continue
            source_head = HEADS + source_key(link['before'])
            if (work.get(source_head) != {'lineage': link['lineage']}
                    or work.get(HEADS + source_key(link['after'])) is not None):
                continue
            if not self.engine.launch_notices.retired_proof(resources, link['after'], providers):
                continue
            slots = {tuple(slot) for slot in link['slots']}
            if any(work.get('launch-receipts/' + receipt) is not None
                   or work.get('launch-retired/' + receipt) is not None for receipt, _ in slots):
                continue
            if any(row.get('source') in (link['before'], link['after'])
                   or slots.intersection(tuple(slot) for slot in row.get('slots', [])) for row in held):
                continue
            referenced = False
            for message_key, message in self._rows(work).items():
                if not message_key.startswith('message/'):
                    continue
                notice = message['value'].get('launch_notice') or {}
                if ((notice.get('continuity') or {}).get('lineage') == link['lineage']
                        or link['reservation'] in notice.get('continuity_reservations', [])
                        or notice.get('funded_by') == link['reservation']):
                    referenced = True
                    break
            if referenced:
                continue
            reservation_key = RESERVATIONS + link['reservation']
            reservation = work.get(reservation_key)
            if not reservation or reservation.get('state') != 'active' or reservation.get('lineage') != link['lineage']:
                continue
            work.delete(key)
            work.delete(source_head)
            work.delete(reservation_key)
            work.delete(INTENTS + reservation['intent'])

    def resolve(self, descriptor, receipt, role, work=None):
        """One source hop covers exactly its captured receipt/role whitelist."""
        current = copy.deepcopy(descriptor)
        rows = self._rows(work)
        seen = set()
        for _ in range(MAX_HOPS):
            key = source_key(current)
            head = (rows.get(HEADS + key) or {}).get('value')
            if not head:
                return current
            link = (rows.get(LINEAGE + head.get('lineage', '')) or {}).get('value')
            if (not link or link.get('v') != 1 or link.get('state') != 'active'
                    or link.get('core_epoch') != self.engine.core_epoch
                    or link.get('before') != current):
                fail('unavailable', 'lineage head is not a confirmed active successor')
            if [receipt, role] not in link['slots']:
                return current
            if key in seen:
                fail('conflict', 'restart lineage cycle')
            seen.add(key)
            current = copy.deepcopy(link['after'])
        fail('too_large', 'restart lineage exceeds its bounded traversal')

    def resolve_pin(self, descriptor, point, receipt, role, work=None):
        current, current_pin = copy.deepcopy(descriptor), copy.deepcopy(point)
        rows, seen = self._rows(work), set()
        for _ in range(MAX_HOPS):
            key = source_key(current)
            head = (rows.get(HEADS + key) or {}).get('value')
            if not head:
                return current, current_pin
            link = (rows.get(LINEAGE + head.get('lineage','')) or {}).get('value')
            if (not link or link.get('state') != 'active' or link.get('core_epoch') != self.engine.core_epoch
                    or link.get('before') != current):
                fail('unavailable','notice pin lineage is not active')
            if [receipt,role] not in link['slots']:
                return current, current_pin
            if key in seen or link['before_pin'] != current_pin:
                fail('conflict','notice crossed an unrelated epoch/session/provider generation')
            seen.add(key)
            current, current_pin = copy.deepcopy(link['after']), copy.deepcopy(link['after_pin'])
        fail('too_large','notice pin lineage exceeds bound')

    def association(self, rid, principal, resources, work=None):
        """Resolve an existing parent identity for a NEW authenticated launch.

        This creates no edge/grant and does not add that new edge to an old
        reservation's slot whitelist. The ordinary launch verifier still owns it.
        """
        rows, seen = self._rows(work), set()
        descriptor = None
        for _ in range(MAX_HOPS):
            if rid in seen:
                fail('conflict', 'parent association lineage cycle')
            seen.add(rid)
            candidates = [row['value'] for key, row in rows.items() if key.startswith(LINEAGE)
                          and row['value'].get('state') == 'active'
                          and row['value'].get('core_epoch') == self.engine.core_epoch
                          and row['value']['before']['id'] == rid
                          and row['value']['before']['principal'] == principal
                          and (rows.get(HEADS + source_key(row['value']['before'])) or {}).get('value')
                              == {'lineage': row['value']['lineage']}]
            if not candidates:
                if descriptor is not None and binding(resources, rid) != descriptor:
                    fail('conflict', 'attested parent is not currently observable')
                return rid
            if len(candidates) != 1:
                fail('conflict', 'parent association has contradictory successors')
            descriptor = candidates[0]['after']
            rid = descriptor['id']
        fail('too_large', 'parent association exceeds bounded lineage traversal')

    def frozen_pin(self, descriptor, receipt, role):
        for key, row in self.engine.store.view().items():
            value = row['value']
            if (key.startswith(RESERVATIONS) and value.get('state') in HOLDING
                    and value.get('core_epoch') == self.engine.core_epoch and value['source'] == descriptor
                    and [receipt, role] in value['slots']):
                return copy.deepcopy(value['pin'])
        return None

    def preference(self, original, work=None):
        from agent_notices_setup import preference_key
        current = original['child']
        result = preference_key(self.engine.config(), current['id'])
        rows = self._rows(work)
        for _ in range(MAX_HOPS):
            head = (rows.get(HEADS + source_key(current)) or {}).get('value')
            link = (rows.get(LINEAGE + (head or {}).get('lineage', '')) or {}).get('value')
            if not link or [original['receipt'], 'child'] not in link['slots']:
                return result
            result = link.get('preferences', {}).get(original['receipt'], result)
            current = link['after']
        fail('too_large', 'notice preference lineage exceeds bound')

    def retired_epoch_receipts(self, work=None):
        return {slot[0] for key,row in self._rows(work).items() if key.startswith(LINEAGE)
                and row['value'].get('state') == 'active' and row['value'].get('core_epoch') != self.engine.core_epoch
                for slot in row['value'].get('slots', [])}

    def status(self):
        retired = self.retired_epoch_receipts()
        return {'state':'retired_epoch' if retired else 'current','retired_receipts':len(retired),
                'reason':'Prior-core restart lineage is inspection-only; it authorizes no notice continuation.' if retired else None}

    def explain(self, descriptor, point, work=None):
        """Bounded read-only explanation of a protected, currently attested tail.

        A matching session string alone is not lineage. HEADS, protected ACTIVE
        attestation, current native pin and every captured receipt/role must agree.
        This projects existing evidence; it creates no authority or new state.
        """
        rows, matches = self._rows(work), []
        for key, row in rows.items():
            link = row['value']
            if (not key.startswith(LINEAGE) or link.get('v') != 1 or link.get('state') != 'active'
                    or link.get('core_epoch') != self.engine.core_epoch or link.get('after') != descriptor):
                continue
            try:
                if ((rows.get(HEADS + source_key(link['before'])) or {}).get('value') != {'lineage': link['lineage']}
                        or link.get('after_pin') != point or not link.get('before_pin', {}).get('session')
                        or link['before_pin']['session'] != point['session']):
                    continue
                for receipt, role in link['slots']:
                    original = self.engine.launch_notices.get(receipt)
                    source = original['child'] if role == 'child' else original['launcher']['agent']
                    if (role not in ('child', 'launcher') or self.resolve(source, receipt, role, work) != descriptor
                            or self.resolve_pin(link['before'], link['before_pin'], receipt, role, work) != (descriptor, point)):
                        fail('conflict', 'restart explanation has no exact protected slot/pin chain')
                matches.append(link)
            except (PolicyError, KeyError, TypeError, ValueError):
                continue
        if len(matches) != 1:
            return {'state': 'unknown', 'reason': 'no unique current attested restart lineage'}
        link = matches[0]
        return {'state': 'confirmed', 'meaning': 'same conversation, restarted',
                'predecessor': link['before']['id'], 'successor': descriptor['id'], 'lineage': link['lineage']}

    def effective(self, original, work=None):
        if original['receipt'] in self.retired_epoch_receipts(work):
            fail('conflict','Restart notice continuity is retired after a core epoch change; inspection only.')
        result = copy.deepcopy(original)
        receipt = original['receipt']
        result['child'] = self.resolve(original['child'], receipt, 'child', work)
        result['preference'] = self.preference(original, work)
        if original['launcher'].get('kind') == 'agent':
            result['launcher']['agent'] = self.resolve(original['launcher']['agent'], receipt, 'launcher', work)
            frozen = self.frozen_pin(result['launcher']['agent'], receipt, 'launcher')
            if frozen:
                result['restart_parent'] = frozen
        arm = (self._rows(work).get('launch-notice-arms/' + receipt) or {}).get('value') or {}
        if arm.get('continuity'):
            result['continuity'] = arm['continuity']
        return result

    def holding(self, receipt, role=None, work=None):
        for key, row in self._rows(work).items():
            value = row['value']
            if key.startswith(RESERVATIONS) and value.get('state') in HOLDING:
                if any(slot[0] == receipt and (role is None or slot[1] == role) for slot in value.get('slots', [])):
                    return True
        return False

    def source_held(self, descriptor, work=None):
        rows = self._rows(work)
        index = (rows.get(SOURCES + source_key(descriptor)) or {}).get('value')
        if not index:
            return False
        record = (rows.get(RESERVATIONS + index.get('reservation', '')) or {}).get('value')
        return bool(record and record.get('state') in HOLDING)

    def _exact(self, args, required, optional=()):
        if set(args) != set(required) and not (set(required) <= set(args) <= set(required) | set(optional)):
            fail('invalid', 'restart command has unexpected or missing semantic fields')

    def handle(self, action, args, context):
        if action not in COMMANDS:
            fail('invalid', 'unknown restart continuity command')
        if action == 'check':
            return self.check(args, context)
        if action == 'get':
            if set(args) == {'intent'}:
                return self.get(args['intent'], INTENTS)
            self._exact(args, ('reservation',))
            return self.get(args['reservation'])
        # Check live authority before operation-cache lookup as well as in the
        # atomic writer: cached success is not a substitute for a verified actor.
        if action == 'prepare':
            resources, providers = self.inventory()
            self.authority.evaluate(binding(resources, args.get('source')), context, self.engine.policy(), resources, providers)
        else:
            self.launcher(context)
        return getattr(self, action)(args, context)

    def check(self, args, context):
        """Informational preview or managed exact-scope revalidation, never admission."""
        with self.engine.lock:
            if set(args) == {'source'}:
                resources, providers = self.inventory()
                # Only this read-only source preview accepts the verified Agents
                # forwarding path. No body flag can enable it for restart admission.
                return self.authority.evaluate(binding(resources, args['source']), context,
                                               self.engine.policy(), resources, providers, agents_preview=True)
            self._exact(args, ('intent',))
            self.launcher(context)
            record = self.get(args['intent'], INTENTS)
            if record['state'] == 'consumed':
                record = self.get(record['reservation'])
            if record['state'] in ('prepared', 'reserved'):
                resources, providers = self.inventory()
                self.authority.validate(record, resources, providers)
            return copy.deepcopy(record.get('authority') or {'kind': 'owner', 'principal': record['owner']})

    def prepare(self, args, context):
        self._exact(args, ('op', 'source', 'attempt', 'launcher'), ('guard', 'authority'))
        if args['launcher'] != 'pi':
            fail('unsupported', 'notice restart continuity supports Pi first')
        text(args['attempt'], 'restart attempt')
        def write(work, policy):
            resources, providers = self.inventory()
            source = binding(resources, args['source'])
            authority = self.authority.evaluate(source, context, policy, resources, providers, work)
            if 'authority' in args and authority != args['authority']:
                fail('conflict', 'launch authority changed since preparation; prepare a new request')
            self.runtime(source, providers)
            if not source.get('principal'):
                fail('unavailable', 'source principal is not evidenced')
            observed_pin = pin(resources, source, self.engine.core_epoch)
            guard = {key: source[key] for key in ('provider', 'instance', 'incarnation', 'principal')}
            guard.update(host=(source.get('host') or {}).get('id'), epoch=observed_pin['epoch'], session=observed_pin['session'])
            if 'guard' in args and args['guard'] != guard:
                fail('conflict', 'source changed from the owner-confirmed restart selection')
            intent = nonce('restart:')
            owner = (self.engine.config().get('doc/principals/owner') or {}).get('version', 0)
            value = {'v': 1, 'state': 'prepared', 'intent': intent, 'source': source,
                     'pin': observed_pin, 'launcher': 'pi',
                     'attempt': args['attempt'], 'owner': policy.owner, 'owner_revision': owner,
                     'authorizer': context['author'], 'core_epoch': self.engine.core_epoch}
            if authority['kind'] == 'launching_principal':
                value.update(v=2, authority=authority, authority_policy='B')
            work.put(INTENTS + intent, value)
            return {'state': 'prepared', 'intent': intent, 'source': source['id'], 'guard': guard, 'attempt': args['attempt']}
        return self.engine._mutate('coord.notice.restart.prepare', args, context, write)

    def reserve(self, args, context):
        self._exact(args, ('op', 'intent'))
        def write(work, policy):
            intent = self.get(args['intent'], INTENTS, work)
            self.launcher(context, intent['launcher'])
            if intent['state'] != 'prepared':
                fail('conflict', 'restart intent was already consumed')
            owner = (self.engine.config().get('doc/principals/owner') or {}).get('version', 0)
            if intent['owner'] != policy.owner or owner != intent['owner_revision']:
                fail('conflict', 'confirmed owner changed before restart reservation')
            resources, providers = self.inventory()
            self.authority.validate(intent, resources, providers, work)
            source = intent['source']
            self.runtime(source, providers)
            if pin(resources, source, self.engine.core_epoch) != intent['pin']:
                fail('conflict', 'source changed before continuity reservation')
            if self.source_held(source, work):
                fail('conflict', 'source already has a protected restart reservation')
            if self.engine.native_inflight.get(source['id']):
                fail('busy', 'notice input is still in flight; nothing stopped')
            depth = 1 + max((row['value'].get('depth', 0) for key,row in work.rows.items()
                             if key.startswith(LINEAGE) and row['value'].get('state') == 'active'
                             and row['value'].get('after') == source), default=0)
            if depth >= MAX_HOPS:
                fail('quota','successor traversal capacity exhausted; nothing stopped')
            slots, receipt_versions, preferences = [], {}, {}
            retired = self.retired_epoch_receipts(work)
            for key, row in work.rows.items():
                if not key.startswith('launch-receipts/') or row['value']['receipt'] in retired:
                    continue
                receipt = self.effective(row['value'], work)
                if receipt['child'] == source:
                    slots.append([receipt['receipt'], 'child'])
                    preferences[receipt['receipt']] = receipt['preference']
                    receipt_versions[receipt['receipt']] = row['version']
                if receipt['launcher'].get('agent') == source:
                    slots.append([receipt['receipt'], 'launcher'])
                    receipt_versions[receipt['receipt']] = row['version']
            if len(slots) > 128:
                fail('too_large', 'entire incident relation set exceeds bounded continuity capacity')
            reservation = nonce('reserved:')
            value = dict(intent, state='reserved', reservation=reservation, slots=sorted(slots),
                         reserved_by=context['author'], receipt_versions=receipt_versions, preferences=preferences, depth=depth)
            work.put(RESERVATIONS + reservation, value)
            work.put(SOURCES + source_key(source), {'reservation': reservation})
            self.engine.launch_notices.freeze_pending(work, value)
            intent.update(state='consumed', reservation=reservation)
            work.put(INTENTS + intent['intent'], intent)
            return {'state': 'reserved', 'reservation': reservation, 'relations': len(slots)}
        return self.engine._mutate('coord.notice.restart.reserve', args, context, write)

    def stop_admitted(self, args, context):
        self._exact(args, ('op', 'reservation'))
        def write(work, policy):
            row = self.get(args['reservation'], work=work)
            self.launcher(context, row['launcher'])
            if row['state'] != 'reserved':
                fail('conflict', 'native stop was already admitted or is uncertain')
            resources, providers = self.inventory()
            # Policy B: LAST parent/relation check. This committed transition
            # admits one exact attempt; parent changes afterwards do not revoke it.
            self.authority.validate(row, resources, providers, work)
            self.runtime(row['source'], providers)
            if pin(resources, row['source'], self.engine.core_epoch) != row['pin']:
                fail('conflict', 'source changed before native stop admission')
            owner = (self.engine.config().get('doc/principals/owner') or {}).get('version', 0)
            if row['owner'] != policy.owner or owner != row['owner_revision']:
                fail('conflict', 'confirmed owner changed before native stop admission')
            row['state'] = 'stopping'
            work.put(RESERVATIONS + row['reservation'], row)
            return {'state': 'stopping', 'reservation': row['reservation']}
        return self.engine._mutate('coord.notice.restart.stop_admitted', args, context, write)

    def spawn_observed(self, args, context):
        self._exact(args, ('op', 'reservation', 'spawn', 'effect'))
        text(args['effect'], 'observed spawn effect')
        def write(work, policy):
            row = self.get(args['reservation'], work=work)
            self.launcher(context, row['launcher'])
            if row['state'] != 'stopping':
                fail('conflict', 'spawn needs the admitted stop; no repeated or unadmitted witness')
            resources, providers = self.inventory()
            if not self.engine.launch_notices.retired_proof(resources, row['source'], providers):
                fail('conflict', 'the exact original endpoint is not positively retired')
            host = resources.get(args['spawn'], {})
            if (host.get('kind') != 'terminal' or host.get('bridge') is not True
                    or host.get('available') is not True or host.get('state') == 'finished'
                    or args['spawn'] == (row['source'].get('host') or {}).get('id')):
                fail('no_grant', 'spawn witness does not describe a fresh live bridge host')
            row.update(state='witnessed', witness={'host': args['spawn'], 'effect': args['effect'],
                       'writer': context['author'], 'core_epoch': self.engine.core_epoch},
                       retirement={'source': row['source'], 'pin': row['pin'],
                                   'core_epoch': self.engine.core_epoch, 'observed': True})
            work.put(RESERVATIONS + row['reservation'], row)
            return {'state': 'witnessed', 'reservation': row['reservation']}
        return self.engine._mutate('coord.notice.restart.spawn_observed', args, context, write)

    def attest(self, args, context):
        self._exact(args, ('op', 'reservation', 'child'))
        def write(work, policy):
            row = self.get(args['reservation'], work=work)
            self.launcher(context, row['launcher'])
            if row['state'] != 'witnessed':
                fail('conflict', 'no immediate local observed-spawn witness exists')
            resources, providers = self.inventory()
            if not self.engine.launch_notices.retired_proof(resources, row['source'], providers):
                proof = row.get('retirement')
                expected = {'source': row['source'], 'pin': row['pin'],
                            'core_epoch': self.engine.core_epoch, 'observed': True}
                if proof != expected:
                    fail('conflict', 'no protected positive original-retirement witness')
                try:
                    binding(resources, row['source']['id'])
                except PolicyError as error:
                    if error.kind != 'unavailable':
                        raise
                else:
                    fail('conflict', 'original endpoint returned despite its retirement witness')
            after = binding(resources, args['child'])
            self.runtime(after, providers)
            if (after['id'] == row['source']['id'] or not after.get('host')
                    or after['host']['id'] != row['witness']['host']
                    or after['principal'] != row['source']['principal']):
                fail('no_grant', 'successor is not the witnessed same-principal replacement')
            after_pin = pin(resources, after, self.engine.core_epoch)
            if after_pin['session'] != row['pin']['session'] or after_pin['epoch'] == row['pin']['epoch']:
                fail('conflict', 'successor native session or new epoch is not evidenced')
            for receipt, version in row['receipt_versions'].items():
                if work.version('launch-receipts/' + receipt) != version:
                    fail('conflict', 'a reserved immutable original relation changed or was removed')
            key = source_key(row['source'])
            index = work.get(SOURCES + key)
            if index != {'reservation': row['reservation']} or work.get(HEADS + key) is not None:
                fail('conflict', 'continuity source ownership or head changed')
            # Observe a removal during persistence, as ordinary launch does.
            self.engine.launch_notices.tracked.update((after['id'], after['host']['id']))
            lineage = nonce('lineage:')
            link = {'v': 1, 'state': 'active', 'lineage': lineage, 'before': row['source'], 'after': after, 'depth':row['depth'],
                    'before_pin': row['pin'], 'after_pin': after_pin, 'slots': row['slots'],
                    'reservation': row['reservation'], 'witness': row['witness'], 'preferences': row.get('preferences', {}),
                    'writer': context['author'], 'core_epoch': self.engine.core_epoch}
            work.put(LINEAGE + lineage, link)
            work.put(HEADS + key, {'lineage': lineage})
            work.delete(SOURCES + key)
            row.update(state='active', lineage=lineage, successor=after, successor_pin=after_pin)
            row.pop('receipt_versions', None)  # consumed check; never reusable stop/spawn authority
            work.put(RESERVATIONS + row['reservation'], row)
            self.engine.launch_notices.migrate_pending(work, row, lineage)
            return {'state': 'active', 'reservation': row['reservation'], 'lineage': lineage,
                    'relations': len(row['slots'])}
        return self.engine._mutate('coord.notice.restart.attest', args, context, write)

    def cancel(self, args, context):
        if 'intent' in args:
            self._exact(args, ('op', 'intent'))
            def cancel_intent(work, policy):
                row = self.get(args['intent'], INTENTS, work)
                self.launcher(context, row['launcher'])
                if row['state'] != 'prepared':
                    fail('conflict', 'intent is consumed; inspect its reservation instead')
                order = max((value['version'] for value in work.rows.values()), default=0) + 1
                work.put(INTENTS + row['intent'], self.compact_cancelled(row, order))
                # _mutate adds its result bucket and meta AFTER this callback.
                self.reclaim(work, budget=PAGE_ITEMS - 2)
                return {'state': 'cancelled', 'intent': row['intent']}
            return self.engine._mutate('coord.notice.restart.cancel', args, context, cancel_intent, control=True)
        self._exact(args, ('op', 'reservation'), ('no_effect',))
        def write(work, policy):
            row = self.get(args['reservation'], work=work)
            self.launcher(context, row['launcher'])
            if row['state'] == 'stopping' and (args.get('no_effect') or {}).get('outcome') != 'rejected':
                fail('indeterminate', 'stop is uncertain; continuity remains held, nothing is retried')
            if row['state'] not in ('reserved', 'stopping'):
                fail('conflict', 'cannot cancel a witnessed or final replacement')
            key = SOURCES + source_key(row['source'])
            if work.get(key) != {'reservation': row['reservation']}:
                fail('conflict', 'reservation does not own this continuity hold')
            work.delete(key)
            order = max((value['version'] for value in work.rows.values()), default=0) + 1
            work.put(RESERVATIONS + row['reservation'], self.compact_cancelled(row, order))
            intent = work.get(INTENTS + row['intent'])
            if intent:
                work.put(INTENTS + row['intent'], self.compact_cancelled(dict(intent, reservation=row['reservation']), order))
            # Cleanup may spend only the enclosing transaction's remaining
            # capacity; the existing separate sweep drains historical backlog.
            self.reclaim(work, budget=PAGE_ITEMS - 2)
            return {'state': 'cancelled', 'reservation': row['reservation']}
        return self.engine._mutate('coord.notice.restart.cancel', args, context, write, control=True)
