"""Private bounded launcher witnesses, not coordinator policy or a repair command.

Snapshots are assertions by the managed original launcher. The coordinator
independently validates them with its canonical binding/pin and ledger checks.
Shared launchers import this data-only module; only Pi imports pi_notice_repair.
"""
import copy
from vqro_ext import VqroError

HOST_KEYS = ('id','provider','instance','backend_ref','incarnation')


def host_identity(row):
    return {key:row.get(key) for key in HOST_KEYS}


def binding(resources, rid):
    row = resources.get(rid,{})
    native = (row.get('data') or {}).get('agent') or {}
    host = resources.get(row.get('host'),{})
    if (row.get('kind')!='agent' or row.get('available') is not True or row.get('state')=='finished'
            or native.get('lifecycle')=='ended' or row.get('host') and (host.get('available') is not True or host.get('state')=='finished')):
        raise ValueError('endpoint/host witness unavailable')
    principals = {value for value in (row.get('principal'),native.get('principal'),host.get('principal'),
        native.get('tool_principal') if (native.get('caps') or {}).get('agent',{}).get('tool_principal')=='env' else None)
        if isinstance(value,str) and value not in ('','undeclared','owner-unset')}
    if len(principals)>1: raise ValueError('contradictory principal witness')
    result = {key:row.get(key) for key in ('id','incarnation','provider','instance')}
    if any(not isinstance(value,str) or not value for value in result.values()): raise ValueError('incomplete endpoint witness')
    result.update(principal=next(iter(principals),None),host=None)
    if row.get('host'):
        result['host'] = {key:host.get(key) for key in ('id','incarnation','provider','instance')}
        if any(not isinstance(value,str) or not value for value in result['host'].values()): raise ValueError('incomplete host witness')
    return result


def pin(resources, descriptor, core_epoch):
    if binding(resources,descriptor['id'])!=descriptor: raise ValueError('endpoint witness changed')
    row = resources[descriptor['id']]; native = (row.get('data') or {}).get('agent') or {}
    epoch,session,generation = native.get('epoch'),(native.get('session') or {}).get('id'),row.get('provider_generation')
    if any(not isinstance(value,str) or not value for value in (epoch,session,core_epoch)) or type(generation) is not int or generation<0:
        raise ValueError('native witness unavailable')
    return {'agent':descriptor['id'],'incarnation':descriptor['incarnation'],'epoch':epoch,'session':session,
            'generation':generation,'core_epoch':core_epoch}


def capture(manager, record, spawned, parent):
    """Only this original local observed spawn and prepared witness; no reads/effects."""
    try:
        if spawned.get('outcome')!='observed' or not isinstance(spawned.get('effect'),str) or not spawned['effect']: return None
        host = host_identity(spawned['resource'])
        if any(not isinstance(host[key],str) or not host[key] for key in ('id','provider','instance','incarnation')): return None
        if not isinstance(manager.ext.epoch,str) or not isinstance(parent,dict) or set(parent)!={'parent','pin'}: return None
        return {'core_epoch':manager.ext.epoch,'manager':manager.notice_instance,
                'original_principal':record['principal'],'original_initiator':record['initiator'],
                'spawn':{'outcome':'observed','effect':spawned['effect'],'host':host},
                'parent':copy.deepcopy(parent['parent']),'parent_pin':copy.deepcopy(parent['pin']),
                'child':None,'child_pin':None,'first_seen':None,'reservation_observed':False,
                'snapshot_generation':record['snapshot_generation'],
                'ticket_serial':record['ticket_serial'],'notice_snapshot_generation':record['notice_snapshot_generation'],
                'registration':{'state':'unattempted','op':None,'args':None,'disposition':None},
                'repair':{'op':None,'attempted':False,'baseline_attempted':False}}
    except (AttributeError,KeyError,TypeError): return None


def continuous(manager, record, origin):
    # changed -> cache_lock is the established waiter order. Snapshot hooks
    # write their separate generation under cache_lock, never taking changed.
    with manager.ext.cache_lock:
        return (origin and origin['manager']==manager.notice_instance and origin['core_epoch']==manager.ext.epoch
                and origin['snapshot_generation']==manager.snapshot_generation and origin['ticket_serial']>=manager.journal_floor
                and origin['notice_snapshot_generation']==manager.notice_snapshot_generation
                and not manager.ext.degraded and not manager.ext.__dict__.get('_snapshot_replacing',False)
                and not origin.get('invalid') and not record.get('uncertain') and not record.get('terminal'))


def child_observation(row):
    """Fixed scalar facts only: no content, native state blobs or caller authority."""
    if not isinstance(row,dict) or row.get('kind')!='agent' or not isinstance(row.get('host'),str): return None
    host = row['host']
    try:
        native = (row.get('data') or {}).get('agent') or {}
        seen = {key:row.get(key) for key in ('id','incarnation','provider','instance')}
        seen.update(epoch=native.get('epoch'),session=(native.get('session') or {}).get('id'),
                    generation=row.get('provider_generation'),resource_principal=row.get('principal'),
                    native_principal=native.get('principal'),tool_principal=native.get('tool_principal'))
        if len(host)>4096 or any(value is not None and not (isinstance(value,str) and len(value)<=4096
                or key=='generation' and type(value) is int and value>=0) for key,value in seen.items()):
            return {'host':host[:4096],'seen':None,'unknown':True}
        return {'host':host,'seen':seen}
    except (AttributeError,TypeError): return {'host':host[:4096],'seen':None,'unknown':True}


def retain_seen(origin, seen):
    if seen is None or any(not isinstance(seen[key],str) or not seen[key] for key in ('id','incarnation','provider','instance')):
        origin['invalid'] = 'incomplete_first_physical_child'; return
    if origin['first_seen'] is None: origin['first_seen'] = copy.deepcopy(seen)
    else:
        for key,value in seen.items():
            prior = origin['first_seen'].get(key)
            if prior is not None and prior!=value:
                origin['invalid'] = 'first_observed_child_changed'; return
            if value is not None: origin['first_seen'][key] = value


def observe_child(manager, record):
    """Fence even a pre-ready physical predecessor; no authority from partial facts."""
    origin = record.get('notice_origin')
    if not origin: return
    with manager.ext.cache_lock:
        if not continuous(manager,record,origin): return
        host = origin['spawn']['host']['id']
        if not origin['reservation_observed']:
            # The spawn host was unknown while its RPC was in flight. Replay
            # only fixed facts AFTER this reservation and for its verified
            # observed host. An evicted prefix cannot be called empty history.
            if origin['ticket_serial']<manager.notice_observation_floor:
                origin['invalid'] = 'reservation_observation_gap'; return
            for serial,observed in manager.notice_observations:
                if serial<=origin['ticket_serial']: continue
                if observed.get('host')==host: retain_seen(origin,observed['seen'])
                if observed.get('removed') in (host,(origin.get('first_seen') or {}).get('id')) and observed.get('removed') is not None:
                    origin['invalid'] = 'reservation_child_removed'
                if origin.get('invalid'): return
            origin['reservation_observed'] = True
        current_host = manager.ext.resources.get(host,{})
        if origin['child'] is not None and (host_identity(current_host)!=origin['spawn']['host']
                or current_host.get('available') is not True or current_host.get('state')=='finished'):
            origin['invalid'] = 'observed_host_disappeared_or_changed'; return
        rows = [row for row in manager.ext.resources.values() if row.get('kind')=='agent' and row.get('host')==host]
        if len(rows)!=1:
            if rows or origin['first_seen'] is not None: origin['invalid'] = 'observed_child_lost_or_ambiguous'
            return
        if origin['child'] is not None and (rows[0].get('available') is not True or rows[0].get('state')=='finished'):
            origin['invalid'] = 'observed_child_unavailable'; return
        retain_seen(origin,child_observation(rows[0])['seen'])


def seal_child(manager, record, resource):
    origin = record.get('notice_origin')
    if not origin: return
    observe_child(manager,record)
    try:
        # Seal against the SAME cache/continuity cut, not a later callback view.
        with manager.ext.cache_lock:
            if not continuous(manager,record,origin): return
            resources = copy.deepcopy(manager.ext.resources)
            host = resources.get(origin['spawn']['host']['id'],{})
            if host_identity(host)!=origin['spawn']['host'] or host.get('available') is not True:
                origin['invalid'] = 'observed_host_changed'; return
            children = [row for row in resources.values() if row.get('kind')=='agent' and row.get('host')==host['id'] and row.get('available') is True]
            if len(children)!=1 or children[0]['id']!=resource['id']:
                origin['invalid'] = 'ambiguous_child'; return
            child = binding(resources,resource['id']); child_pin = pin(resources,child,origin['core_epoch'])
            observed = dict(resources); observed[resource['id']] = resource
            observed_child = binding(observed,resource['id'])
            if observed_child!=child or pin(observed,observed_child,origin['core_epoch'])!=child_pin:
                origin['invalid'] = 'observed_child_cut_changed'; return
            if child.get('host',{}).get('id')!=host['id']:
                origin['invalid'] = 'child_host_changed'; return
            if origin['child'] is None: origin['child'],origin['child_pin'] = child,child_pin
            elif origin['child']!=child or origin['child_pin']!=child_pin: origin['invalid'] = 'child_changed'
    except Exception: origin['invalid'] = 'child_witness_unavailable'


def receipt_matches(row, origin):
    return (row.get('child')==origin['child'] and row.get('launcher')=={'kind':'agent','agent':origin['parent']}
            and row.get('effect')==origin['spawn']['effect'] and row.get('initiator')==origin['original_initiator']
            and row.get('core_epoch')==origin['core_epoch'])


def refuse(message, kind='unavailable'):
    raise VqroError(message+'; inspect the original effects, never relaunch.',kind,
                   data={'outcome':'rejected','phase':'notice_repair'})
