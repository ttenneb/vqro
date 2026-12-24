#!/usr/bin/env python3
"""Real Pi1.5.2 offline A->B/thinking -> durable record -> idle retire -> owner Reopen B.

Use pi_new_real_e2e's private user/network namespace/lifetime/receipt harness with
--model-routing (no human settings), --bin IMMUTABLE_EXACT_PIN_BIN and --pi-cli1.5.2.
One native seed turn persists a real conversation; no turn/input is replayed on Reopen.
"""
import copy
import hashlib
import json
import os
import selectors
import sys
import time
from pathlib import Path
from extension_layout import install_extensions
from pi_provider_e2e import REPO,identity
from vqro_testing import SandboxClient
import pi_new_real_e2e as base


class ModelRestoreProbe(base.Probe):
    def script(self,name,args=None):
        return self.command([str(self.args.vqro),'run','--json',name,json.dumps(args or {})])

    def native_events(self):
        path=self.root/'native-model-events.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def panel(self,observer,view):
        end=time.monotonic()+10
        while True:
            note=observer.next_event(end)
            event=note.get('params') or {}
            data=event.get('data') or {}
            if event.get('type')=='view.content' and data.get('view')==view:
                return data.get('content') or {}

    def restore_completion(self,observer,view,key,target):
        """Endpoint startup is NOT async restore/presentation completion."""
        operation=observer.call('operational.get',{'domain':'agent-restore','key':'operational/agent-restore/'+view})
        attempt=((operation or {}).get('entry') or {}).get('value') or {}
        if (attempt.get('resource')!=target or not (attempt.get('state')=='resumed'
                or attempt.get('confirmed_restore') is True)):
            return None
        saved=observer.call('workspace.get',{'key':key})
        record=(saved or {}).get('value') or {}
        pane=observer.call('workspace.get',{'key':'view/'+view})
        if record.get('resource')!=target or not pane:
            return None
        if attempt.get('state')=='resumed' and pane['value'].get('resource')!=target:
            return None
        return {'attempt':attempt,'record':record,'pane':pane['value']}

    def run(self):
        install_extensions(REPO/'extensions',self.root/'ext',defaults=False,
            include=('*.py','manifests/*.json','pi_bridge/**','pi_accounts/**','tasking_tools/**'))
        self.env['PI_SKIP_VERSION_CHECK']='1'
        self.hc_process=identity(self.hc('server','start')['pid']); self.start()
        owner=self.call('workspace.get',{'key':'doc/principals/owner'})
        if not owner:
            self.call('workspace.owner.bootstrap',{'principal':'p:model-restore-owner'})
            owner=self.call('workspace.get',{'key':'doc/principals/owner'})
        self.env['VQRO_PRINCIPAL']=owner['value']
        self.set('view/fixture-empty',{'kind':'panel','items':[]})
        self.set('layout/main',{'tabs':[{'title':'Fixture','node':{'view':'fixture-empty'}}],'active':0})
        provider=REPO/'tests/fixtures/pi_model_restore_provider.ts'
        wrapper=self.root/'pi1'
        wrapper.write_text('#!'+sys.executable+'\nimport json,os,sys\nfrom pathlib import Path\n'
            'root=Path('+repr(str(self.root))+'); argv=sys.argv[1:]\n'
            'agent=root/("native-"+str(os.getpid()))\n'
            'if "--version" not in argv:\n agent.mkdir(exist_ok=True)\n'
            ' (agent/"settings.json").write_text(json.dumps({"retry":{"enabled":False},"compaction":{"enabled":False}}))\n'
            ' with (root/"native-boots.jsonl").open("a") as out: out.write(json.dumps({"pid":os.getpid(),"argv":argv})+"\\n")\n'
            'env={k:v for k,v in os.environ.items() if k not in ("AWS_PROFILE","AWS_BEARER_TOKEN_BEDROCK")}\n'
            'env.update(PI_CODING_AGENT_DIR=str(agent),PI_MODEL_RESTORE_ROOT=str(root))\n'
            'os.execve("/usr/bin/node",["/usr/bin/node",'+repr(str(self.args.pi_cli))+',"--extension",'
            +repr(str(self.root/'ext/pi_accounts/index.mjs'))+',"--extension",'+repr(str(provider))+']+argv,env)\n')
        wrapper.chmod(0o700)
        profile='cheap profile A'
        self.set('doc/settings/pi',{'runtimes':[{'name':profile,'argv':[str(wrapper),'--mode','rpc',
            '--provider','model-restore-local','--model','model-a','--thinking','low'],
            'bridge_argv':[str(self.args.bin/'vqro-bridge-pi')]}]})
        self.set('extension/test-unit',{'enabled':False,'argv':[sys.executable,str(self.root/'ext/testing_unit.py')]})
        for name,module in (('tabs','tabs'),('panes','panes'),('agents','agents'),('pi','pi'),
                            ('coord','coordination'),('accounts','accounts'),('agent-restore','agent_restore')):
            self.set('extension/'+name,{'enabled':True,'argv':[sys.executable,str(self.root/'ext'/(module+'.py'))]})
        required={'pi.new','agents.configure','agent-restore.reopen','agent-restore.reopen.confirm'}
        self.wait(lambda:required<={x['name'] for x in self.call('command.list')['commands'] if x.get('available')},'model/restore commands')
        self.wait(lambda:self.interactive('coord.status')['state']=='ready','coord ready')
        launched=self.script('pi.new',{'runtime':profile,'account':'normal','cwd':str(self.root/'work')})
        rid,host=launched['agent'],launched['host']
        self.script('agents.send',{'resource':rid,'mode':'start','text':'One private native seed turn for durable session persistence.'})
        self.wait(lambda:sum(x.get('kind')=='local_model' for x in self.native_events())==1,'one offline native seed')
        self.wait(lambda:(self.resource(rid) or {}).get('data',{}).get('agent',{}).get('state')=='idle','seed settled')
        entries=self.snapshot()['entries']
        keys=[key for key,row in entries.items() if key.startswith('doc/agent-restore/views/') and row['value'].get('resource')==rid]
        assert len(keys)==1,keys
        key=keys[0]; view=key.rsplit('/',1)[1]
        before=self.call('workspace.get',{'key':key})['value']
        original_session=before['session']['id']; native_file=before['session']['native']['file']
        assert Path(native_file).resolve().is_relative_to(self.root.resolve()) and Path(native_file).is_file(),native_file
        assert before['model']['id']=='model-a' and before['configuration']==profile,before
        resource=self.resource(rid)
        option=next(x for x in resource['data']['agent']['config'] if x['id']=='model')
        choice=next(x for x in option['choices'] if 'Offline B' in x.get('label',''))
        self.script('agents.configure',{'resource':rid,'id':'model','value':choice['value']})
        self.wait(lambda:(self.resource(rid) or {}).get('data',{}).get('agent',{}).get('session',{}).get('model',{}).get('id')=='model-b','native B readback')
        resource=self.resource(rid)
        option=next(x for x in resource['data']['agent']['config'] if x['id']=='thinking_level')
        choice=next(x for x in option['choices'] if x.get('value')=='high')
        self.script('agents.configure',{'resource':rid,'id':'thinking_level','value':choice['value']})
        def saved_b():
            row=self.call('workspace.get',{'key':key})
            model=row['value'].get('model') or {}
            return row if model.get('id')=='model-b' and model.get('effort')=='high' else None
        saved=self.wait(saved_b,'real observer persists native model B/thinking')
        record=saved['value']; current=self.resource(rid); facts=current['data']['agent']; native=record['session']
        assert record['model']==native['model']==facts['session']['model'],(record,facts)
        assert native['id']==original_session and native['native']['file']==native_file
        for field in ('configuration','title','account','provider','principal','cwd'):
            assert record[field]==before[field],(field,record,before)
        assert record['resume_current_model'] is True,record
        self.log.append({'changed_phase':'native B/high observed and persisted before retirement',
            'original_record':before,'observed_B':record,'actual_native_model':facts['session']['model']})
        # Private native dirs do not inherit the human's installed extension list.
        # Load the shipped guard above, and positively observe its public command.
        current=self.wait(lambda:(row if (row:=self.resource(rid)) and any(
            command.get('name')=='vqro-restart-quiesce' for command in row.get('data',{}).get('agent',{}).get('commands',[])) else None),
            'shipped native guarded-stop command advertised')
        facts=current['data']['agent']
        # Stop ONLY our actual native process with its existing exact idle/session/model guard.
        boots=self.boots(); assert len(boots)==1,boots
        old=identity(boots[0]['pid']); assert old is not None,boots
        self.tracked.append(old)
        fd=os.pidfd_open(old['pid'])
        request={'session':native['id'],'file':native_file,'provider':record['model']['native']['provider'],
                 'model':'model-b','thinking':'high'}
        stop_error=None
        try:
            try:
                stop=self.call('resource.invoke',{'resource':rid,'op':'agent.command','args':{
                    'v':0,'caps_rev':facts['caps']['rev'],'epoch':facts['epoch'],'guard':{'session':native['id']},
                    'name':'vqro-restart-quiesce','args':json.dumps(request,separators=(',',':'))}})
            except Exception as error:
                stop={}; stop_error=str(error)  # unknown shutdown reply is not replayed
            with selectors.DefaultSelector() as selector:
                selector.register(fd,selectors.EVENT_READ); assert selector.select(15),'owned native PID did not exit'
        finally: os.close(fd)
        self.wait(lambda:(self.resource(host) or {}).get('state')=='finished','owned bridge terminal ended')
        layout=self.call('workspace.get',{'key':'layout/main'})
        index=next(i for i,item in enumerate(layout['value']['tabs']) if item.get('node',{}).get('view')==view)
        self.script('tabs.close',{'context':{'layout':'main','layout_version':layout['version'],'tab_path':[],'tab_index':index}})
        self.wait(lambda:self.call('workspace.get',{'key':'view/'+view}) is None,'normal close removes owned pane, not its record')
        # Normal retention primitives on owned, positively exited endpoints; no native stop/input replay.
        for target in (rid,host):
            row=self.resource(target)
            if row is None: continue
            if row.get('available') is not True:
                self.call('resource.forget_cached',{'resource':target})
            else:
                assert row.get('state')=='finished',row
                self.call('resource.forget',{'resource':target})
        assert self.call('workspace.get',{'key':key})['value']['model']['id']=='model-b'
        def resumed():
            rows=self.call('resource.list')['resources']
            return next((x for x in rows if x.get('id')!=rid and x.get('kind')=='agent' and x.get('available')
                and x.get('data',{}).get('agent',{}).get('session',{}).get('id')==original_session
                and x.get('data',{}).get('agent',{}).get('state')=='idle'),None)
        observer=SandboxClient(self.env['VQRO_SOCKET'],self.root)
        live_panels={}
        def observe_panel(note,_received):
            event=note.get('params') or {}; data=event.get('data') or {}
            if event.get('type')=='view.content': live_panels[data.get('view')]=data.get('content')
        observer.event_observer=observe_panel
        try:
            observer.call('hello',{'client':'private-model-reopen-owner','identity':{'kind':'principal','principal':owner['value']}})
            observer.call('events.subscribe',{'types':['view.content','entries','resource']})
            picker_reply=observer.invoke('agent-restore.reopen',{})
            picker=self.panel(observer,picker_reply['client']['popup']['view'])
            actions=[x for x in picker['items'] if x.get('command')=='agent-restore.reopen']
            chosen=next(x for x in actions if x['args']['view']==view)
            assert 'model-b' in chosen['text'] and 'Last recorded thinking' in str(picker) and profile in str(picker),picker
            prepared=observer.invoke('agent-restore.reopen',{'view':view,'context':{'layout':'main'}})
            confirmation=self.panel(observer,prepared['client']['popup']['view'])
            actions=[x for x in confirmation['items'] if x.get('command')]
            assert actions[0]['text']=='Cancel' and actions[1]['text']=='Reopen in vqro',confirmation
            for value in ('Last recorded model','model-b','high','Launch profile',profile): assert value in str(confirmation),confirmation
            confirmed=observer.invoke(actions[1]['command'],actions[1]['args'],timeout=35)
            replacement=self.wait(resumed,'actual owner Reopen same native session idle')
            actual=replacement['data']['agent']['session']
            assert actual['native']['file']==native_file and actual['model']['id']=='model-b' and actual['model']['effort']=='high',actual
            completion=self.wait(lambda:self.restore_completion(observer,view,key,replacement['id']),
                'protected restore completed AND saved record/presentation handed to replacement',timeout=25)
            final_record=completion['record']
            assert final_record['model']==final_record['session']['model']==actual['model'],completion
            assert final_record['session']['id']==original_session and final_record['session']['native']['file']==native_file,completion
            for field in ('configuration','title','account','provider','principal','cwd'):
                assert final_record[field]==before[field],(field,completion,before)
            actual_presentation=copy.deepcopy(live_panels.get(view))
            if completion['attempt'].get('state')!='resumed':
                assert completion['attempt'].get('confirmed_restore') is True,completion
                for value in ('Last recorded model','model-b','Last recorded thinking','high','Launch profile',profile):
                    assert value in str(actual_presentation),(value,actual_presentation,completion)
            self.log.append({'changed_phase':'protected async restore and record/presentation completion observed',
                'completion':completion,'actual_paused_card_or_native_panel':actual_presentation})
        finally: observer.close()
        gate=self.script('coordination.scope',{'action':'inspect','scope':'agent:'+replacement['id']})
        assert gate['gates'][replacement['id']]['open'] is False,gate
        assert sum(x.get('kind')=='local_model' for x in self.native_events())==1,self.native_events()
        assert sum(x.get('kind')=='agent_start' for x in self.native_events())==1,self.native_events()
        assert len(self.boots())==2,self.boots()
        for boot in self.boots():
            process=identity(boot['pid'])
            if process: self.tracked.append(process)
        self.log.append({'changed_path':'actual native A->B/thinking -> observed record -> guarded owned retirement -> owner Reopen B',
            'original_record':before,'observed_B':record,'picker':picker,'confirmation':confirmation,'confirm_result':confirmed,
            'actual_reopened_session':actual,'restore_completion':completion,
            'actual_paused_card_or_native_panel':actual_presentation,'default_denied_gate':gate,'old_native_pid_exit_observed':old,
            'guarded_stop_reply':stop,'guarded_stop_unknown_if_any':stop_error,'local_model_calls':1,'native_seed_turns':1,
            'input_or_turn_replay':False,'native_agents':2,'paid_or_external_model_calls':0,
            'source_sha256':{name:hashlib.sha256((REPO/name).read_bytes()).hexdigest() for name in (
                'extensions/agent_restore.py','extensions/pi_restore.py','extensions/pi_accounts/index.mjs',
                'tests/pi_model_restore_e2e.py','tests/fixtures/pi_model_restore_provider.ts')}})


if __name__=='__main__':
    base.Probe=ModelRestoreProbe
    base.main(entrypoint=__file__)
