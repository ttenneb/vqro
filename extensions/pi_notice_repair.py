"""Explicit Pi-only repair command; shared origin capture never invokes this path."""
import copy
import contextlib
import json
import uuid
from vqro_ext import VqroError
from agent_notice_repair import binding,pin,host_identity,continuous,receipt_matches,refuse


@contextlib.contextmanager
def submission_guard(manager,record,origin,request='relation'):
    """Valid at submission + coordinator current-cut validation, not through commit.

    Loss after send may precede receiver processing; same-pin revival can still
    record a relation. This guard never spans receipt waiting or cancels effects.
    """
    with manager.changed,manager.ext.cache_lock:
        host = origin['spawn']['host']['id']
        retained = manager.records.get(host) or manager.completed.get(host)
        if retained is not record or retained.get('notice_origin') is not origin or not continuous(manager,record,origin):
            raise VqroError('Original continuity changed before '+request+' submission; this request was not written.','unavailable',
                           data={'outcome':'rejected','sent':False,'phase':'notice_repair_submission','request':request})
        yield


def repair(manager, args):
    args = {key:value for key,value in args.items() if key!='context'}
    if set(args)!={'host'} or not isinstance(args['host'],str) or not args['host'] or len(args['host'])>256:
        refuse('repair_launch_notices accepts only the original host id','invalid')
    host = args['host']; ext = manager.ext
    with manager.changed:
        record = manager.records.get(host) or manager.completed.get(host)
        if not record: refuse('Trusted original launch record is lost or evicted')
        origin = record.get('notice_origin')
        caller = (ext.caller() or {}).get('initiator')
        if not origin:
            refuse('Retained launch provenance is missing, old or uncertain')
        if not isinstance(caller,str) or caller in ('','undeclared','owner-unset') or caller not in (origin['original_initiator'],ext.owner()):
            refuse('Only the original initiator or workspace owner may repair notices','forbidden')
        if record.get('callback_active') or record.get('stage')=='setting_up' or origin['repair'].get('busy'):
            refuse('Original setup or another repair callback is active','busy')
        manager.await_notice_marker(record)
        retained = manager.records.get(host) or manager.completed.get(host)
        if retained is not record or record.get('callback_active') or record.get('stage')=='setting_up' or origin['repair'].get('busy'):
            refuse('Original setup/record changed while waiting for the Core marker; inspect it','busy')
        if not continuous(manager,record,origin):
            refuse('Retained launch provenance is missing, old or uncertain')
        if origin['child'] is None: refuse('Finish this original host to observe its unique child before repair')
        origin['repair']['busy'] = True
    evidence = {'host':host,'agent':origin['child']['id'],'parent':copy.deepcopy(origin['parent']),
                'receipt':None,'state':'unconfirmed','registration':{key:origin['registration'].get(key) for key in ('state','op','disposition')}}
    try:
        rows = ext.vqro.call('resource.list',{'id':host}).get('resources',[])
        current_host = next((row for row in rows if row.get('id')==host),{})
        children = ext.vqro.call('resource.list',{'host':host}).get('resources',[])
        children = [row for row in children if row.get('kind')=='agent' and row.get('available') is True]
        parent_rows = ext.vqro.call('resource.list',{'id':origin['parent']['id']}).get('resources',[])
        with ext.cache_lock: resources = copy.deepcopy(ext.resources)
        resources.update({row['id']:row for row in [current_host,*children,*parent_rows] if row.get('id')})
        with manager.changed:
            if not continuous(manager,record,origin) or origin.get('invalid') or host_identity(current_host)!=origin['spawn']['host']:
                refuse('Host or observation continuity changed')
            if current_host.get('available') is not True or current_host.get('state')=='finished' or len(children)!=1:
                refuse('Original host/unique child is unavailable or ambiguous')
            if (binding(resources,children[0]['id'])!=origin['child']
                    or pin(resources,origin['child'],origin['core_epoch'])!=origin['child_pin']
                    or pin(resources,origin['parent'],origin['core_epoch'])!=origin['parent_pin']):
                refuse('Original child or parent native identity changed')
        listed = ext.invoke('coordination.notice.list',{'children':[origin['child']['id']]})
        receipts = listed.get('receipts') if isinstance(listed,dict) else None
        if not isinstance(receipts,list): refuse('Protected receipt inspection is unavailable')
        if receipts and (len(receipts)!=1 or not receipt_matches(receipts[0],origin)):
            refuse('Existing protected relation differs from the original launch','conflict')
        receipt = receipts[0]['receipt'] if receipts else None
        if receipt is None:
            registration = origin['registration']
            if registration['state']=='attempted' and registration.get('disposition')!='refused':
                refuse('Original registration is unknown or lost; absent state is not permission to retry')
            if origin['repair']['attempted']:
                refuse('The retained repair attempt is already consumed; inspect it, never allocate another op')
            window = ext.invoke('coordination.inbox.window',{})
            op = window['epoch']+':notice-repair:'+uuid.uuid4().hex
            with manager.changed:
                if not continuous(manager,record,origin): refuse('Observation continuity changed')
                origin['repair'].update(op=op,attempted=True,outcome='unknown',principal=(ext.caller() or {}).get('principal'))
                proof = {key:copy.deepcopy(origin[key]) for key in ('core_epoch','manager','original_principal',
                    'original_initiator','spawn','parent','parent_pin','child','child_pin','registration')}
            try:
                writer = getattr(ext.vqro,'guarded_call',None)
                if not callable(writer): refuse('Guarded submission is unavailable','unsupported')
                registered = writer('command.invoke',{'name':'coordination.notice.repair','args':{'op':op,'origin':proof}},
                                    lambda:submission_guard(manager,record,origin))
            except VqroError as error:
                from agent_notices_setup import effect_unknown
                origin['repair']['outcome'] = 'unknown' if effect_unknown(error) else 'rejected'
                raise
            if not isinstance(registered,dict) or registered.get('state') not in ('recorded','existing'):
                refuse('Protected repair is unconfirmed')
            receipt = registered.get('receipt')
            if not isinstance(receipt,str): refuse('Protected repair receipt is unavailable')
            origin['repair'].update(outcome='observed',receipt=receipt)
        evidence.update(receipt=receipt,state='relation_observed')
        with manager.changed:
            if not continuous(manager,record,origin):
                refuse('Continuity changed after submission; inspect the observed receipt, no baseline attempted')
        status = ext.invoke('agent-notices.status',{'agent':origin['child']['id']})
        detail = (status.get('agents') or {}).get(origin['child']['id']) if isinstance(status,dict) else None
        if not isinstance(detail,dict): refuse('Current notice status is unavailable')
        with manager.changed:
            if not continuous(manager,record,origin):
                refuse('Continuity changed after status read; inspect the observed relation, no baseline attempted')
        if detail.get('state')=='off': refuse('Notice preference is Off','no_grant')
        if detail.get('state')!='armed':
            with manager.changed:
                if origin['repair']['baseline_attempted']:
                    refuse('Baseline attempt is unconfirmed; inspect current status rather than rebaseline again')
                origin['repair']['baseline_attempted'] = True
            writer = getattr(ext.vqro,'guarded_call',None)
            if not callable(writer): refuse('Guarded baseline submission is unavailable','unsupported')
            detail = writer('command.invoke',{'name':'agent-notices.setup','args':{'resource':origin['child']['id']}},
                            lambda:submission_guard(manager,record,origin,'baseline'))
        return {'state':'repaired' if detail.get('state')=='armed' else 'unconfirmed','host':host,
                'agent':origin['child']['id'],'parent':copy.deepcopy(origin['parent']),'recipient':'original_parent',
                'receipt':receipt,'notices':dict(detail,parent=origin['parent']['id'],recipient='original_parent'),
                'notice':'Original parent relation/current baseline only; no typed-pair permission or general resume was created.'}
    except VqroError as error:
        data = copy.deepcopy(error.data) if isinstance(error.data,dict) else {}
        outcome = ('observed' if evidence['receipt'] else origin['repair'].get('outcome','unknown')
                   if origin['repair']['attempted'] else data.get('outcome','rejected'))
        evidence['repair'] = {key:origin['repair'].get(key) for key in ('op','outcome','baseline_attempted')}
        evidence['notices'] = {'state':'unknown','reason':'repair/baseline observation incomplete'}
        data.update(outcome=outcome,phase='notice_repair',result=evidence,
                    next={'text':'inspect current notice status; never repeat launch',
                          'argv':['vqro','run','agent-notices.status',json.dumps({'agent':origin['child']['id']})]})
        raise VqroError(str(error),error.kind,data=data) from error
    except (KeyError,TypeError,ValueError) as error:
        evidence['repair'] = {key:origin['repair'].get(key) for key in ('op','outcome','baseline_attempted')}
        outcome = 'observed' if evidence['receipt'] else origin['repair'].get('outcome','unknown') if origin['repair']['attempted'] else 'rejected'
        raise VqroError('Current identity/protected evidence is unavailable; never relaunch.','unavailable',
                       data={'outcome':outcome,'phase':'notice_repair','result':evidence}) from error
    finally:
        with manager.changed: origin['repair']['busy'] = False
