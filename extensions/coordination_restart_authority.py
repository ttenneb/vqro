"""Restart-only policy over protected launch relations; AS6 attribution, not process auth.

Policy B checks parent permission LAST at stop_admitted. Later phases consume
that exact admission, never recheck parent liveness or mint another attempt.
"""
from coordination_policy import PolicyError
from coordination_engine import nonce
from coordination_launch_notices import binding, pin, fail, text, RECEIPTS


class RestartAuthority:
    def __init__(self, flow):
        self.flow, self.engine = flow, flow.engine
        self.instance, self.generation = nonce('restart-observer:'), 0

    def discontinuity(self):
        # Called under engine.lock for an observed missed/degraded-recovery event.
        # Ordinary fresh current snapshots are not claimed as historical pins.
        self.generation += 1

    def caller(self, context, policy, *, agents_preview=False):
        principal = context.get('principal')
        forwarded = (context.get('verified_extension') == 'pi' and context.get('actor') == 'extension:pi')
        forwarded = forwarded or (agents_preview and context.get('verified_extension') == 'agents'
                                   and context.get('actor') == 'extension:agents')
        if (not isinstance(principal, str) or principal in ('', 'undeclared', 'owner-unset')
                or principal.startswith(('extension:', 'host:', 'system:')) or principal == 'system'
                or context.get('initiator') != principal
                or context.get('actor') != principal and not forwarded):
            fail('no_grant', 'restart requires the configured requester or verified Pi forwarding (AS6 attribution)')
        text(principal, 'requester principal')
        return principal

    @staticmethod
    def complete(descriptor):
        host = descriptor.get('host')
        if not descriptor.get('incarnation') or not host or not host.get('incarnation'):
            fail('unavailable', 'launch relationship requires nonempty agent and host incarnations')

    def terminal_pin(self, original, receipt, role, resources, work):
        # The ORIGINAL has no launch-time native pin. A protected restart link,
        # if present for this role, has a recorded baseline and exact after_pin.
        from coordination_restart_continuity import HEADS, LINEAGE, source_key
        rows = self.flow._rows(work)
        head = (rows.get(HEADS + source_key(original)) or {}).get('value') or {}
        link = (rows.get(LINEAGE + head.get('lineage', '')) or {}).get('value') or {}
        descriptor = self.flow.resolve(original, receipt, role, work)
        current = pin(resources, descriptor, self.engine.core_epoch)
        linked = [receipt, role] in link.get('slots', [])
        if linked:
            resolved, expected = self.flow.resolve_pin(original, link.get('before_pin'), receipt, role, work)
            if resolved != descriptor or expected != current:
                fail('conflict', 'protected successor native pin changed; no historical pin backfill')
        return descriptor, current

    def relation(self, source, principal, resources, providers, work=None):
        rows = self.flow._rows(work)
        matches = []
        retired = self.flow.retired_epoch_receipts(work)
        for key, row in rows.items():
            if not key.startswith(RECEIPTS):
                continue
            original = row['value']
            if original.get('receipt') in retired or original.get('core_epoch') != self.engine.core_epoch:
                continue  # a current snapshot never refreshes registration epoch
            if original.get('launcher', {}).get('kind') != 'agent':
                continue
            if original['launcher']['agent'].get('principal') != principal:
                continue
            try:
                # get() checks protected registration provenance, not a doc copy.
                original = self.engine.launch_notices.get(original['receipt'])
                child, child_pin = self.terminal_pin(original['child'], original['receipt'], 'child', resources, work)
                if child != source:
                    continue
                parent, parent_pin = self.terminal_pin(original['launcher']['agent'], original['receipt'], 'launcher', resources, work)
            except PolicyError:
                # Retired or contradictory evidence cannot grant this relation.
                continue
            self.complete(child)
            self.complete(parent)
            if parent.get('principal') != principal:
                fail('no_grant', 'protected launcher principal does not match requester')
            for descriptor in (parent, child):
                provider = providers.get(descriptor['provider'], {})
                if provider.get('connected') is not True or provider.get('synced') is not True:
                    fail('unavailable', 'launch relationship provider inventory is not current')
            if self.flow.source_held(parent, work):
                fail('busy', 'launching parent has a restart hold before child stop admission')
            associated = []
            for rid, row in resources.items():
                if row.get('kind') != 'agent':
                    continue
                native = (row.get('data') or {}).get('agent') or {}
                try:
                    descriptor = binding(resources, rid)
                except PolicyError as error:
                    host = resources.get(row.get('host'), {})
                    declared_tool = native.get('tool_principal') if ((native.get('caps') or {}).get('agent') or {}).get('tool_principal') == 'env' else None
                    if error.kind == 'conflict' and principal in (row.get('principal'), native.get('principal'),
                            declared_tool, host.get('principal')):
                        fail('conflict', 'contradictory observed launcher principal association')
                    continue
                if descriptor.get('principal') == principal:
                    associated.append(descriptor)
            if associated != [parent]:
                fail('no_grant', 'launching principal has no unique current endpoint association')
            matches.append({'kind': 'launching_principal', 'principal': principal,
                'relationship_evidence': 'launch_descriptor', 'native_pin_origin': 'restart_prepare',
                'receipt': original['receipt'], 'receipt_version': rows[key]['version'],
                'parent': parent, 'parent_pin': parent_pin, 'child_pin': child_pin,
                'observation': {'instance': self.instance, 'generation': self.generation},
                # Freeze only this receipt's traversed heads, not unrelated churn.
                'lineage': self.heads(original, work)})
        if len(matches) != 1:
            fail('no_grant', 'no unique current protected direct-launch relationship for this agent')
        return matches[0]

    def heads(self, original, work):
        from coordination_restart_continuity import HEADS, LINEAGE, MAX_HOPS, source_key
        rows, result = self.flow._rows(work), {}
        for role, descriptor in (('child', original['child']), ('launcher', original['launcher']['agent'])):
            for _ in range(MAX_HOPS):
                key = HEADS + source_key(descriptor)
                head = rows.get(key)
                if not head:
                    result[key] = 0
                    break
                result[key] = head['version']
                link_key = LINEAGE + head['value']['lineage']
                link = rows.get(link_key)
                if not link or [original['receipt'], role] not in link['value']['slots']:
                    break
                result[link_key] = link['version']
                descriptor = link['value']['after']
        return result

    def evaluate(self, source, context, policy, resources, providers, work=None, *, agents_preview=False):
        principal = self.caller(context, policy, agents_preview=agents_preview)
        if principal == policy.owner:
            if not (agents_preview and context.get('verified_extension') == 'agents'
                    and context.get('actor') == 'extension:agents'):
                self.flow.owner(context, policy)
            return {'kind': 'owner', 'principal': principal}
        return self.relation(source, principal, resources, providers, work)

    def validate(self, record, resources, providers, work=None):
        expected = record.get('authority')
        if not expected or expected.get('kind') == 'owner':
            return  # old v1 owner intent semantics stay unchanged
        actual = self.relation(record['source'], expected['principal'], resources, providers, work)
        if actual != expected:
            fail('conflict', 'launch authority changed before stop admission; prepare a new request')
