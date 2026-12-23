#!/usr/bin/env python3
"""Heavy-gated real Pi repair: actual deferred spawn, no registration, no late pair."""
import hashlib
import json
import os
import shlex
import sys
from extension_layout import install_extensions
from pi_provider_e2e import REPO,identity
from pi_tool_launch_notices_e2e import ToolNoticeProbe,base


class NoticeRepairProbe(ToolNoticeProbe):
    def run(self):
        install_extensions(REPO/'extensions',self.root/'ext',defaults=False,
            include=('*.py','manifests/*.json','pi_bridge/**','pi_accounts/**','tasking_tools/**'))
        self.env.update(VQRO_PRINCIPAL='owner',PI_SKIP_VERSION_CHECK='1')
        (self.root/'empty/vqro').symlink_to(self.args.vqro)
        self.env['PATH'] = str(self.root/'empty')+':/usr/bin:/bin'
        self.hc_process = identity(self.hc('server','start')['pid'])
        self.start()
        self.set('view/fixture-empty',{'kind':'panel','items':[]})
        self.set('layout/main',{'tabs':[{'title':'Fixture','node':{'view':'fixture-empty'}}],'active':0})
        fixture = REPO/'tests/fixtures/pi_tool_launch_provider.ts'
        wrapper = self.root/'pi1'
        wrapper.write_text('#!'+sys.executable+'\nimport json,os,sys\nfrom pathlib import Path\n'
            'argv=sys.argv[1:]\nrole=argv[argv.index("--model")+1] if "--model" in argv else "parent"\n'
            'root=Path('+repr(str(self.root))+')\nagent=root/("native-"+role+"-"+str(os.getpid()))\n'
            'if "--version" not in argv:\n agent.mkdir(exist_ok=True)\n'
            ' (agent/"settings.json").write_text(json.dumps({"retry":{"enabled":False},"compaction":{"enabled":False}}))\n'
            'with (root/"native-boots.jsonl").open("a") as out: out.write(json.dumps({"pid":os.getpid(),"argv":argv})+"\\n")\n'
            'env={k:v for k,v in os.environ.items() if k not in ("AWS_PROFILE","AWS_BEARER_TOKEN_BEDROCK")}\n'
            'env.update(PI_CODING_AGENT_DIR=str(agent),PI_TOOL_LAUNCH_TEST_ROOT=str(root),PI_TOOL_LAUNCH_TEST_ROLE=role)\n'
            'os.execve("/usr/bin/node",["/usr/bin/node",'+repr(str(self.args.pi_cli))+',"--extension",'+repr(str(fixture))+']+argv,env)\n')
        wrapper.chmod(0o700)
        runtime = lambda role:{'name':role,'argv':[str(wrapper),'--mode','rpc','--provider','tool-launch-local','--model',role],
                              'bridge_argv':[str(self.args.bin/'vqro-bridge-pi')]}
        self.set('doc/settings/pi',{'runtimes':[runtime('parent'),runtime('child')]})
        self.set('extension/test-unit',{'enabled':False,'argv':[sys.executable,str(self.root/'ext/testing_unit.py')]})
        configs = {}
        for name,module in (('tabs','tabs'),('panes','panes'),('agents','agents'),('pi','pi'),
                             ('coord','coordination'),('agent-notices','agent_notices'),('accounts','accounts')):
            configs[name] = {'enabled':True,'argv':[sys.executable,str(self.root/'ext'/(module+'.py'))]}
            self.set('extension/'+name,configs[name])
        self.wait(lambda:{'pi.new','pi.finish_launch','pi.repair_launch_notices','agent-notices.prepare','coordination.notice.repair'} <=
            {row['name'] for row in self.call('command.list')['commands'] if row.get('available')},'repair commands')
        self.wait(lambda:self.interactive('coord.status')['state']=='ready','coord ready')
        grants_before = {key:value for key,value in self.snapshot()['entries'].items() if key.startswith('doc/agents/grants/')}
        child_args = {'runtime':'child','model':'tool-launch-local/child','account':'normal','notify_parent':True,'cwd':str(self.root/'work')}
        # Public bounded command deadline selects the real existing deferred path:
        # 5s < Launches' unchanged 10s setup reserve. No monkeypatch or replay.
        helper = self.root/'repair-from-native.py'
        helper.write_text('import json,subprocess\nfrom pathlib import Path\nroot=Path('+repr(str(self.root))+')\n'
            'def invoke(name,args,deadline=None):\n'
            ' body={"name":name,"args":args,"interaction":"script"}\n'
            ' if deadline is not None: body["deadline_ms"]=deadline\n'
            ' argv=["vqro","call","command.invoke",json.dumps(body)] if deadline is not None else ["vqro","run","--json",name,json.dumps(args)]\n'
            ' run=subprocess.run(argv,capture_output=True,text=True,timeout=35)\n'
            ' (root/(name+".stdout")).write_text(run.stdout); (root/(name+".stderr")).write_text(run.stderr)\n'
            ' return json.loads(run.stdout) if run.returncode==0 else {"error":json.loads(run.stderr)["error"]}\n'
            'start=invoke("pi.new",'+repr(child_args)+',5000)\n'
            'assert start["state"]=="starting" and start["outcome"]=="observed",start\n'
            '(root/"child-starting.json").write_text(json.dumps(start))\n'
            'with (root/"child-ready.fifo").open() as ready: assert ready.readline()=="ready\\n"\n'
            'finish=invoke("pi.finish_launch",{"host":start["host"]})\n'
            'assert finish["error"]["data"]["kind"]=="notice_incomplete",finish\n'
            'child=finish["error"]["data"]["result"]["agent"]\n'
            'before=invoke("coordination.notice.list",{"children":[child]})\n'
            'assert before["receipts"]==[],before\n'
            '(root/"before-repair.json").write_text(json.dumps(before))\n'
            'repair=invoke("pi.repair_launch_notices",{"host":start["host"]})\n'
            'assert repair["state"]=="repaired" and repair["notices"]["state"]=="armed",repair\n'
            '(root/"child-launch.stdout").write_text(json.dumps(repair))\n'
            '(root/"repair-done").write_text("done")\n')
        (self.root/'launch-command.sh').write_text(shlex.quote(sys.executable)+' '+shlex.quote(str(helper)))
        ready_path = self.root/'child-ready.fifo'
        os.mkfifo(ready_path,0o600)
        ready_fd = os.open(ready_path,os.O_RDWR|os.O_NONBLOCK)
        try:
            parent_reply = self.script('pi.new',{'runtime':'parent','account':'normal','cwd':str(self.root/'work')})
            parent = parent_reply['agent']
            self.prepare_parent_gate(parent)  # explicit owner pause, never an inferred default
            self.script('agents.send',{'resource':parent,'mode':'start','text':'Run the private native repair fixture.'})
            self.wait(lambda:(self.root/'child-starting.json').exists(),'native bash observes its deferred original host',timeout=15)
            original = json.loads((self.root/'child-starting.json').read_text())
            # Readiness only, no fabricated origin/registration and no partial-callback retry.
            self.wait(lambda:len([row for row in self.call('resource.list')['resources']
                if row.get('kind')=='agent' and row.get('host')==original['host'] and row.get('available')])==1,
                'unique original child registered before its FIRST finish callback',timeout=15)
            os.write(ready_fd,b'ready\n')
        finally:
            os.close(ready_fd)
        self.wait(lambda:(self.root/'repair-done').exists(),'native bash repairs original never-registered child',timeout=35)
        repaired = json.loads((self.root/'child-launch.stdout').read_text()); child = repaired['agent']
        assert repaired['parent']['id']==parent and repaired['recipient']=='original_parent',repaired
        relation = self.script('coordination.notice.list',{'children':[child]})['receipts']
        assert len(relation)==1 and relation[0]['launcher']=={'kind':'agent','agent':repaired['parent']},relation
        assert relation[0]['repair']['original_op'] is None and 'requested_finish' not in relation[0],relation
        status = self.script('agent-notices.status',{'agent':child})['agents'][child]
        assert status['state']=='armed' and status['delivery_gate']['state']=='paused',status
        assert (status.get('notice_permission') or {}).get('state')!='eligible',status
        baseline = self.wait_parent_idle(parent,'native parent completes repair tool turn')
        assert not any(row.get('finish_notice_seen') for row in self.events()),'repair replayed a historical notice'
        control = self.prepare_delivery(parent,child)  # explicit owner resume of general gate ONLY
        self.script('agents.send',{'resource':child,'mode':'start','text':'Complete one fresh private child turn after repair baseline.'})
        self.wait(lambda:any(row.get('role')=='parent' and row.get('kind')=='local_model' and row.get('finish_notice_seen')
                             for row in self.events()),'repaired notice reaches NEXT actual parent turn',timeout=25)
        self.wait_parent_idle(parent,'parent completes repaired notice turn',baseline=baseline)
        # Lose the private launch manager while keeping original child/receipt alive.
        # Even owner repair refuses: protected rows are not reconstructed origins.
        before_loss = self.script('coordination.notice.list',{'children':[child]})['receipts']
        self.set('extension/pi',dict(configs['pi'],enabled=False))
        self.wait(lambda:not any(row['name']=='pi.repair_launch_notices' and row.get('available')
                                for row in self.call('command.list')['commands']),'private Pi launcher disabled')
        self.set('extension/pi',configs['pi'])
        self.wait(lambda:any(row['name']=='pi.repair_launch_notices' and row.get('available')
                             for row in self.call('command.list')['commands']),'fresh private Pi manager')
        failed = self.command([str(self.args.vqro),'run','--json','pi.repair_launch_notices',json.dumps({'host':repaired['host']})],allow_error=True)
        assert failed.returncode!=0,failed.stdout
        lost = json.loads(failed.stderr)
        assert lost['error']['data']['kind']=='unavailable' and lost['error']['data']['outcome']=='rejected',lost
        immutable = lambda rows:[{key:value for key,value in row.items() if key not in ('delivery_gate','notice_permission')} for row in rows]
        assert immutable(self.script('coordination.notice.list',{'children':[child]})['receipts'])==immutable(before_loss)
        boots = [row for row in self.boots() if '--version' not in row['argv']]
        assert len(boots)==2,boots
        assert sum(row.get('kind')=='local_model' for row in self.events())==4,self.events()
        final = self.snapshot()
        assert {key:value for key,value in final['entries'].items() if key.startswith('doc/agents/grants/')}==grants_before
        for row in self.boots(): self.tracked.append(identity(row['pid']))
        files = ('extensions/pi.py','extensions/agent_notice_repair.py','extensions/pi_notice_repair.py',
                 'extensions/agent_launch.py','extensions/agent_launch_wait.py','extensions/agent_notices_setup.py',
                 'extensions/coordination.py','extensions/coordination_launch_notices.py','tests/pi_notice_repair_e2e.py',
                 'tests/fixtures/pi_tool_launch_provider.ts','tests/fixtures/pi_tool_launch_prompt.mjs')
        self.log.append({'changed_path':'real Pi native bash -> observed deferred pi.new -> never-registered finish -> explicit repair -> fresh child settlement -> NEXT parent turn',
            'parent':parent,'child':child,'native_bash':True,'original_receipts_before_repair':[],
            'repair':repaired,'status_before_owner_resume':status,'delivery_control':control,
            'typed_pair_reconstructed':False,'historical_notice_replay':False,'lost_manager_refusal':lost,
            'owner_resumed_only_parent':control['owner_resumed'],'no_general_grants_created':True,
            'native_agents':2,'local_provider_calls':4,'paid_or_network_model_calls':0,
            'source_sha256':{name:hashlib.sha256((REPO/name).read_bytes()).hexdigest() for name in files},
            'binary_sha256':{name:hashlib.sha256((self.args.bin/name).read_bytes()).hexdigest() for name in ('vqro','vqro-bridge-pi','vqro-herdr')}})


if __name__=='__main__':
    base.Probe = NoticeRepairProbe
    base.main(entrypoint=__file__)
