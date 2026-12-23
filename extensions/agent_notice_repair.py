"""Private original-launch witnesses; continuity is a positive journal proof.

The protected coordinator independently validates canonical endpoint pins and
ledger evidence. No caller/restore data can construct this private origin.
"""
import copy
from vqro_ext import VqroError
from agent_notice_continuity import prove,resource_observation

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
    try:
        if spawned.get('outcome')!='observed' or not isinstance(spawned.get('effect'),str) or not spawned['effect']: return None
        host = host_identity(spawned['resource'])
        if any(not isinstance(host[key],str) or not host[key] for key in ('id','provider','instance','incarnation')): return None
        if not isinstance(manager.ext.epoch,str) or not isinstance(parent,dict) or set(parent)!={'parent','pin'}: return None
        if not record.get('notice_baseline'): return None
        return {'core_epoch':manager.ext.epoch,'manager':manager.notice_instance,
                'original_principal':record['principal'],'original_initiator':record['initiator'],
                'spawn':{'outcome':'observed','effect':spawned['effect'],'host':host},
                'birth_principal':spawned['resource'].get('principal'),'birth_cut':record['notice_birth_cut'],
                'parent':copy.deepcopy(parent['parent']),'parent_pin':copy.deepcopy(parent['pin']),
                'baseline':[dict(fact) for fact in record['notice_baseline']],
                'child':None,'child_pin':None,'first_seen':None,'snapshot_generation':record['snapshot_generation'],
                'ticket_serial':record['ticket_serial'],'notice_snapshot_generation':record['notice_snapshot_generation'],
                'registration':{'state':'unattempted','op':None,'args':None,'disposition':None},
                'repair':{'op':None,'attempted':False,'baseline_attempted':False}}
    except (AttributeError,KeyError,TypeError): return None


def _view_continuous(manager, record, origin):
    return (origin and origin['manager']==manager.notice_instance and origin['core_epoch']==manager.ext.epoch
            and origin['snapshot_generation']==manager.snapshot_generation and origin['ticket_serial']>=manager.journal_floor
            and origin['notice_snapshot_generation']==manager.notice_snapshot_generation
            and not manager.ext.degraded and not manager.ext.__dict__.get('_snapshot_replacing',False)
            and not origin.get('invalid') and not record.get('uncertain') and not record.get('terminal'))


def continuous(manager, record, origin):
    # All API/dispatch cuts require a COMPLETE positive certificate. A child
    # not yet born may wait, but cannot authorize repair or original setup.
    with manager.ext.cache_lock:
        if not _view_continuous(manager,record,origin): return False
        result = prove(manager,origin)
        if result is False: origin['invalid'] = 'continuity_not_proven'
        return result is True


def child_observation(row):
    # Existing manager journal hook; now includes BOTH agent and terminal facts.
    return resource_observation(row)


def observe_child(manager, record):
    origin = record.get('notice_origin')
    if not origin: return
    with manager.ext.cache_lock:
        if _view_continuous(manager,record,origin) and prove(manager,origin) is False:
            origin['invalid'] = 'continuity_not_proven'


def seal_child(manager, record, resource):
    origin = record.get('notice_origin')
    if not origin: return
    try:
        with manager.ext.cache_lock:
            if not continuous(manager,record,origin): return
            resources = copy.deepcopy(manager.ext.resources)
            child = binding(resources,resource['id']); child_pin = pin(resources,child,origin['core_epoch'])
            observed = dict(resources); observed[resource['id']] = resource
            observed_child = binding(observed,resource['id'])
            if observed_child!=child or pin(observed,observed_child,origin['core_epoch'])!=child_pin:
                origin['invalid'] = 'observed_child_cut_changed'; return
            if child.get('host',{}).get('id')!=origin['spawn']['host']['id']:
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
