"""Only never-attempted fixed notices follow protected endpoint lineage.

Use the existing inbox, identity guards, expiry and dispatch accounting. No new
queue, sender attribution, generic handover grant or native retry is introduced.
"""
import copy
from coordination_engine import PENDING
from coordination_launch_notices import pin
from coordination_policy import PolicyError


class NoticeContinuity:
    def __init__(self, notices):
        self.notices, self.engine = notices, notices.engine

    def fixed(self, record, work=None):
        n = record.get('launch_notice')
        if (not isinstance(n, dict) or record.get('mode') != 'start' or record.get('strategy') is not None
                or any(record.get('from', {}).get(key) != 'extension:agent-notices' for key in ('principal','actor','initiator'))):
            return None
        try:
            if (record['to']['agent'] != n['target']['agent']
                    or record['to']['incarnation'] != n['target']['incarnation']
                    or record['to']['session'] != n['target']['session']):
                return None  # a newer ordinary handover is not this narrow migration
            original = self.notices.get(n['receipt'])
            current = self.engine.restart_continuity.effective(original, work)
            arm = (self.engine.restart_continuity._rows(work).get('launch-notice-arms/' + n['receipt']) or {}).get('value') or {}
            if not isinstance(n.get('arm'),str) or not n['arm'] or arm.get('arm') != n['arm']:
                return None  # explicit re-arm/Off never revives old intent
            if not n.get('continuity') and (arm.get('child') != n.get('source') or arm.get('parent') != n.get('target')):
                # The opposite endpoint may already have rebased this same arm.
                # Only its previously validated, protected fixed intent survives;
                # token, preference and every before/after pin chain still check.
                if n.get('held_arm') != {'arm':n['arm'],'source':n['source'],'target':n['target']}:
                    return None
            source = n.get('source_descriptor') or current['child']
            target = n.get('target_descriptor') or current['launcher'].get('agent')
            if not target or source['id'] != n['source']['agent']:
                return None
            rendered = self.notices.render(dict(current, child=source), {'child':n['source']}, n['observation'])
            if record.get('content') != [{'type':'text','text':rendered}]:
                return None
            for descriptor, point, role, endpoint in (
                    (source,n['source'],'child',current['child']),
                    (target,n.get('original_target',n['target']),'launcher',current['launcher'].get('agent'))):
                resolved, expected_pin = self.engine.restart_continuity.resolve_pin(descriptor,point,n['receipt'],role,work)
                if resolved != endpoint:
                    return None
                try:
                    actual_pin = pin(self.engine.resources(),resolved,self.engine.core_epoch)
                except PolicyError as error:
                    actual_pin = self.engine.restart_continuity.frozen_pin(resolved,n['receipt'],role)
                    if error.kind != 'unavailable' or actual_pin is None:
                        return None
                if actual_pin != expected_pin:
                    return None
            preference = n.get('preference') or self.notices.preference_stamp(current)
            if preference != self.notices.preference_stamp(current) or not preference.get('enabled'):
                return None
            n.update(source_descriptor=copy.deepcopy(source),target_descriptor=copy.deepcopy(target),preference=preference)
            return current
        except (PolicyError,KeyError,TypeError):
            return None

    def fund(self, work, record, reservations):
        n = record['launch_notice']
        if reservations:
            n.setdefault('held_arm',{'arm':n['arm'],'source':copy.deepcopy(n['source']),'target':copy.deepcopy(n['target'])})
        scopes = n.setdefault('continuity_reservations', [])
        for rid in reservations:
            if rid not in scopes: scopes.append(rid)
        if len(scopes) > 128:
            raise PolicyError('too_large','notice continuity exceeds bounded lineage')
        if n.get('funded_by') or not reservations:
            return
        rid = reservations[0]
        key = 'restart-reservations/' + rid
        row = work.get(key)
        funded = row.setdefault('funded_notices', [])
        if record['delivery'] not in funded:
            if len(funded) >= 2:
                raise PolicyError('quota','bounded held-notice funding exhausted')
            funded.append(record['delivery'])
        work.put(key,row)
        n['funded_by'] = rid

    def matching(self, work, record):
        n = record['launch_notice']
        result = []
        for key, row in self.engine.restart_continuity._rows(work).items():
            value = row['value']
            if not key.startswith('restart-reservations/') or value.get('state') not in ('reserved','stopping','witnessed','unknown','failed'):
                continue
            roles = [role for receipt,role in value['slots'] if receipt == n['receipt']]
            if any((n['source'] if role == 'child' else n['target']) == value['pin'] for role in roles):
                result.append(value['reservation'])
            elif n.get('continuity') and roles:
                # A previously migrated, still-unattempted event may cross the
                # next captured slot, never a newly created unrelated relation.
                result.append(value['reservation'])
        return sorted(result)

    def freeze(self, work, reservation):
        for key, row in work.rows.items():
            if not key.startswith('message/'):
                continue
            record = copy.deepcopy(row['value'])
            if record.get('state') not in PENDING or record.get('attempt') is not None or not self.fixed(record,work):
                continue
            scopes = self.matching(work,record)
            if reservation['reservation'] in scopes:
                self.fund(work,record,scopes)
                work.put(key,record)

    def created(self, work, record):
        if record.get('launch_notice'):
            self.fund(work,record,self.matching(work,record))

    def migrate(self, work, reservation, lineage):
        ids = {receipt for receipt,_ in reservation['slots']}
        rows = self.engine.restart_continuity._rows(work)
        for key, row in list(rows.items()):
            if not key.startswith('message/'):
                continue
            record = copy.deepcopy(row['value'])
            n = record.get('launch_notice') or {}
            if (n.get('receipt') not in ids or reservation['reservation'] not in n.get('continuity_reservations', [])
                    or record.get('attempt') is not None or record.get('state') not in PENDING
                    or self.engine.restart_continuity.holding(n['receipt'],work=work)):
                continue
            current = self.fixed(record,work)
            if current is None:
                continue
            try:
                target = pin(self.engine.resources(),current['launcher']['agent'],self.engine.core_epoch)
            except PolicyError:
                continue
            # Original typed observation, content, attribution, delivery and expiry
            # remain untouched. Only this never-attempted destination is advanced.
            n.setdefault('original_target',copy.deepcopy(n['target']))
            n['target'] = target
            n['continuity'] = {'lineage':lineage,'core_epoch':self.engine.core_epoch}
            record['to'].update(agent=target['agent'],incarnation=target['incarnation'],session=target['session'])
            record['guard'] = {'session':target['session']}
            work.put(key,record)

    def dispatch_allowed(self, record):
        n = record.get('launch_notice') or {}
        if (n.get('continuity') or {}).get('core_epoch') != self.engine.core_epoch:
            return False
        current = self.fixed(copy.deepcopy(record))
        if current is None or self.engine.restart_continuity.holding(n['receipt']):
            return False
        try:
            target = pin(self.engine.resources(),current['launcher']['agent'],self.engine.core_epoch)
            return (n['target'] == target and record['to']['agent'] == target['agent']
                    and record['to']['incarnation'] == target['incarnation'] and record['to']['session'] == target['session'])
        except (PolicyError,KeyError,TypeError):
            return False
