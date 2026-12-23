"""Opt-in real Pi 1.5.2 bash -> strict pi.new -> child settlement -> parent notice.

Uses pi_new_real_e2e's private runner CLI and lifecycle (--settings is runner
compatibility only). No real model/provider requests; the native provider fixture
emits the real built-in bash tool call. Run only under the team's heavy admission.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys

import pi_new_real_e2e as base
from extension_layout import install_extensions
from pi_provider_e2e import REPO, identity


def parent_completion(row, baseline=None):
    """Native turn completion, not a claim that a separately observed queue is empty."""
    session = (row.get('session') or {}).get('id')
    epoch = row.get('epoch')
    settled = row.get('settled') or {}
    seq = settled.get('seq')
    if (row.get('state') != 'idle' or not isinstance(epoch,str) or not epoch
            or not isinstance(session,str) or not session or settled.get('session') != session
            or type(seq) is not int or seq <= 0):
        return False
    if baseline is None:
        return True
    before = (baseline.get('settled') or {}).get('seq')
    return (epoch == baseline.get('epoch') and session == (baseline.get('session') or {}).get('id')
            and type(before) is int and seq > before)


class ToolNoticeProbe(base.Probe):
    REQUESTED_FINISH = False  # separate explicit-owner-pause/manual-resume regression

    def prepare_parent_gate(self, parent):
        scope = 'agent:' + parent
        preview = self.interactive('coord.scope',{'action':'inspect','scope':scope})
        if self.REQUESTED_FINISH:
            assert preview['gates'][parent]['open'] is False, preview
            assert preview['gates'][parent]['reason'] == 'default_closed', preview
            return
        window = self.interactive('coord.inbox.window')['epoch']
        paused = self.interactive('coord.scope',{'op':window+':fixture-owner-pause','action':'pause',
            'scope':scope,'expect':preview['expect']})
        assert paused['targets'] == [parent], paused

    def prepare_delivery(self, parent, child):
        scope = 'agent:' + parent
        preview = self.interactive('coord.scope',{'action':'inspect','scope':scope})
        window = self.interactive('coord.inbox.window')['epoch']
        if self.REQUESTED_FINISH:
            assert preview['gates'][parent]['open'] is False, preview
            op = window+':ordinary-held-control'
            sent = self.interactive('coord.inbox.send',{'op':op,'submission':op,'to':parent,'mode':'start',
                'content':[{'type':'text','text':'ORDINARY_INPUT_MUST_STAY_HELD'}]})
            return {'scope':scope,'owner_resumed':None,'general_gate':'paused','ordinary':sent['delivery']}
        resumed = self.interactive('coord.scope',{'op':window+':fixture-resume','action':'resume','scope':scope,'expect':preview['expect']})
        assert resumed['targets'] == [parent], resumed
        status = self.script('agent-notices.status',{'agent':child})
        assert status['agents'][child]['delivery_gate']['state'] == 'open', status
        return {'scope':scope,'owner_resumed':scope,'general_gate':'open'}

    def finish_delivery(self, parent, control):
        if not self.REQUESTED_FINISH:
            return control
        scope = self.interactive('coord.scope',{'action':'inspect','scope':control['scope']})
        assert scope['gates'][parent]['open'] is False, scope
        held = self.interactive('coord.inbox.get',{'delivery':control['ordinary']})
        assert held['state'] in ('recorded','held') and not held.get('attempt'), held
        control['ordinary_control'] = {'state':held['state'],'attempt':held.get('attempt')}
        control['general_closed_after_native_turn'] = True
        return control

    def events(self):
        file = self.root/'native-events.jsonl'
        return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []

    def wait_parent_idle(self, parent, label, baseline=None):
        """Retain completion and independent queue knowledge; failure reads never pass it."""
        record = {'parent_idle_check':label,'parent':parent,'samples':0,'last':None,'baseline':copy.deepcopy(baseline)}
        def facts():
            resource = self.resource(parent) or {}
            row = resource.get('data',{}).get('agent',{})
            return copy.deepcopy({'resource_state':resource.get('state'),'available':resource.get('available'),
                'state_reader_declared':'agent.get_state' in (row.get('caps') or {}),
                **{key:row.get(key) for key in ('state','queue','settled','epoch','session')}})
        def predicate():
            row = facts()
            record['samples'] += 1
            record['last'] = row
            queue = row.get('queue')
            record['queue_knowledge'] = ({'state':'known','empty':not queue} if isinstance(queue,list) else {'state':'unknown'})
            return parent_completion(row, baseline)
        try:
            self.wait(predicate, label)  # original default15s; no new timeout or input retry
        except Exception:
            record['result'] = 'FAIL'
            try: record['before_read'] = facts()
            except Exception as error: record['before_read_error'] = repr(error)
            if (record.get('before_read') or {}).get('state_reader_declared'):
                try:
                    record['native_read_attempted'] = True
                    record['native_read'] = self.call('resource.invoke',
                        {'resource':parent,'op':'agent.get_state','args':{'v':0}})
                except Exception as error:
                    record['read_error'] = repr(error)
            else:
                record['native_read_skipped'] = 'agent.get_state is not declared; no alternate/private reader invoked'
            try: record['after_read'] = facts()
            except Exception as error: record['after_read_error'] = repr(error)
            self.log.append(record)
            raise  # even if that read made a later snapshot idle/empty
        record['result'] = 'PASS'
        self.log.append(record)
        return copy.deepcopy(record['last'])

    def launch_toasts(self, cursor, child, confirmed):
        """Observe two distinct public notify events; never repeat a launch."""
        found = {'id':child}
        leading = child + ' started'
        def ready(kind, data):
            if kind != 'notify': return None
            text = data.get('text', '')
            captured = {key:data.get(key) for key in ('text','style','author')}
            if text.partition(' · ')[0] == leading:
                assert text.startswith(leading + ('' if confirmed else ' · setup unconfirmed')), data
                assert data.get('style') == ('ok' if confirmed else 'warn'), data
                assert 'finish notice' not in text and '[runtime ' not in text, data
                found['plain_completion'] = captured
            expected = 'typed-notice permission (general inbox paused)' if self.REQUESTED_FINISH else 'finish notice armed but delivery is paused'
            if text.startswith('Child ' + child + ' exists;') and expected in text:
                assert data.get('style') == 'warn', data
                found['paused_warning'] = captured
            return dict(found) if 'plain_completion' in found and 'paused_warning' in found else None
        _, observed = self.audit_error(cursor, 'observed', 'resource.spawn', ready=ready, timeout=15)
        assert observed['plain_completion']['text'] != observed['paused_warning']['text'], observed
        return observed

    def script(self, name, args):
        return self.command([str(self.args.vqro),'run',name,json.dumps(args)])

    def run(self):
        install_extensions(REPO/'extensions', self.root/'ext', defaults=False,
            include=('*.py','manifests/*.json','pi_bridge/**','pi_accounts/**','tasking_tools/**'))
        self.env.update(VQRO_PRINCIPAL='owner', PI_SKIP_VERSION_CHECK='1')
        # A private allowlist makes the bash tool's bare vqro resolve only to this pin.
        (self.root/'empty/vqro').symlink_to(self.args.vqro)
        self.env['PATH'] = str(self.root/'empty') + ':/usr/bin:/bin'
        self.hc_process = identity(self.hc('server','start')['pid'])
        self.start()
        self.set('view/fixture-empty', {'kind':'panel','items':[]})
        self.set('layout/main', {'tabs':[{'title':'Fixture','node':{'view':'fixture-empty'}}],'active':0})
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
        runtime = lambda name: {'name':name,'argv':[str(wrapper),'--mode','rpc','--provider','tool-launch-local','--model',name],
            'bridge_argv':[str(self.args.bin/'vqro-bridge-pi')]}
        self.set('doc/settings/pi', {'runtimes':[runtime('parent'),runtime('child')]})
        # Explicit OFF, not an absence assumed to mean OFF. No optional managed hooks.
        self.set('extension/test-unit', {'enabled':False,'argv':[sys.executable,str(self.root/'ext/testing_unit.py')]})
        for name, module in (('tabs','tabs'),('panes','panes'),('agents','agents'),('pi','pi'),
                             ('coord','coordination'),('agent-notices','agent_notices'),('accounts','accounts')):
            self.set('extension/'+name, {'enabled':True,'argv':[sys.executable,str(self.root/'ext'/(module+'.py'))]})
        self.wait(lambda: {'pi.new','agents.send','agent-notices.prepare','agent-notices.status','coordination.notice.parent'} <=
            {row['name'] for row in self.call('command.list')['commands'] if row.get('available')}, 'notice launch commands')
        self.wait(lambda:self.interactive('coord.status')['state']=='ready','coord ready')
        grants_before = {key:entry for key,entry in self.snapshot()['entries'].items() if key.startswith('doc/agents/grants/')}
        child_args = {'runtime':'child','model':'tool-launch-local/child','account':'normal','notify_parent':True,'cwd':str(self.root/'work')}
        invoke = 'vqro run --json pi.new ' + shlex.quote(json.dumps(child_args))
        best_effort = 'vqro run --json pi.new ' + shlex.quote(json.dumps({key:value for key,value in child_args.items() if key!='notify_parent'}))
        path = lambda name: shlex.quote(str(self.root/name))
        command = (
            "printf '%s' \"${VQRO_PRINCIPAL-}\" > " + path('tool-principal') + '\n' +
            'vqro run --json agents.context '+shlex.quote('{}')+' > '+path('tool-context.stdout')+'\n' +
            'env -u VQRO_PRINCIPAL -u VQRO_HOST_CONTEXT '+invoke+' > '+path('unbound.stdout')+' 2> '+path('unbound.stderr')+'\n' +
            "printf '%s' $? > " + path('unbound.exit') + '\n' +
            'env -u VQRO_PRINCIPAL -u VQRO_HOST_CONTEXT '+best_effort+' > '+path('best-effort.stdout')+' 2> '+path('best-effort.stderr')+'\n' +
            "printf '%s' $? > " + path('best-effort.exit') + '\n' +
            invoke+' > '+path('child-launch.stdout')+' 2> '+path('child-launch.stderr')+'\n' +
            "printf '%s' $? > " + path('child-launch.exit') + '\n')
        (self.root/'launch-command.sh').write_text(command)
        parent_reply = self.script('pi.new', {'runtime':'parent','account':'normal','cwd':str(self.root/'work')})
        parent = parent_reply['agent']
        self.prepare_parent_gate(parent)
        before = self.snapshot()
        toast_cursor = {key:before[key] for key in ('epoch','seq')}
        self.script('agents.send', {'resource':parent,'mode':'start','text':'Run the private native bash launch fixture.'})
        self.wait(lambda:(self.root/'child-launch.exit').exists(), 'actual parent bash runs CLI child launch', timeout=55)
        assert (self.root/'unbound.exit').read_text() != '0'
        unbound = json.loads((self.root/'unbound.stderr').read_text())['error']
        assert unbound['data']['outcome']=='rejected' and unbound['data']['child_created'] is False, unbound
        assert unbound['data']['next'], unbound
        assert not (self.root/'unbound.stdout').read_text()
        assert (self.root/'child-launch.exit').read_text() == '0', (self.root/'child-launch.stderr').read_text()
        orphan_reply = json.loads((self.root/'best-effort.stdout').read_text())
        orphan = orphan_reply['agent']
        assert (self.root/'best-effort.exit').read_text()=='0', (self.root/'best-effort.stderr').read_text()
        assert orphan_reply['finish_notice']['state']=='not_armed' and 'no finish notice will reach you' in orphan_reply['notice'], orphan_reply
        assert self.script('coordination.notice.list', {'children':[orphan]})['receipts']==[]
        child_reply = json.loads((self.root/'child-launch.stdout').read_text())
        child = child_reply['agent']
        assert child_reply['launch_selection']=={'runtime':'child','source':'explicit','provider':'tool-launch-local'}, child_reply
        assert child_reply['configuration']['requested']['model']=='tool-launch-local/child', child_reply
        assert child_reply.get('outcome') in ('observed','dispatched'), child_reply
        assert child_reply['finish_notice']['state']=='armed' and child_reply['finish_notice']['recipient']=='caller', child_reply
        assert child_reply['finish_notice']['delivery_gate']['state']=='paused', child_reply
        if self.REQUESTED_FINISH:
            assert child_reply['finish_notice']['notice_permission']['state'] == 'eligible', child_reply
            assert 'typed-notice permission (general inbox paused)' in child_reply['notice'], child_reply
        else:
            assert 'finish notice armed but delivery is paused' in child_reply['notice'], child_reply
            assert child_reply['finish_notice']['notice_permission']['state'] == 'blocked', child_reply
        if child_reply.get('setup_confirmed') is False:
            assert 'setup incomplete; finish notice armed' in child_reply['notice'], child_reply
        toasts = self.launch_toasts(toast_cursor, child, child_reply.get('setup_confirmed') is True)
        context = json.loads((self.root/'tool-context.stdout').read_text())
        assert context['notice_binding']['state']=='bound' and context['notice_binding']['parent']['id']==parent, context
        original = self.resource(parent)['data']['agent']['tool_principal']
        assert (self.root/'tool-principal').read_text()==original, context
        assert context['identity']['initiator']==original, context
        status = self.script('agent-notices.status', {'agent':child})
        assert status['agents'][child]['state']=='armed' and status['agents'][child]['parent']==parent, status
        assert status['agents'][child]['delivery_gate']['state']=='paused', status
        parent_baseline = self.wait_parent_idle(parent, 'parent ends its real turn before child settles')
        delivery_control = self.prepare_delivery(parent, child)
        self.script('agents.send', {'resource':orphan,'mode':'start','text':'Settle the unbound best-effort fixture once.'})
        self.wait(lambda:(self.resource(orphan) or {}).get('data',{}).get('agent',{}).get('settled'), 'unbound child genuinely settles')
        assert self.script('coordination.notice.list', {'children':[orphan]})['receipts']==[]
        self.script('agents.send', {'resource':child,'mode':'start','text':'Complete one deterministic private child turn.'})
        self.wait(lambda:any(row.get('role')=='parent' and row.get('kind')=='local_model' and row.get('finish_notice_seen')
                           for row in self.events()), 'real parent receives the child settled notice', timeout=25)
        self.wait_parent_idle(parent, 'parent completes notice-triggered turn', baseline=parent_baseline)
        delivery_control = self.finish_delivery(parent, delivery_control)
        events = self.events()
        child_prompts = [row for row in events if row.get('role')=='child' and row.get('kind')=='local_model']
        assert len(child_prompts)==2 and all(row['system_prompt_bytes']>0 for row in child_prompts)
        assert all(row['system_prompt_source']=='normalized_system_messages' and row['system_messages']>0 for row in child_prompts)
        assert all(row['setup_testing_free'] is True and row['setup_testing_markers']==[] for row in child_prompts), child_prompts
        assert any(row.get('role')=='parent' and row.get('kind')=='tool_execution_start' and row.get('tool')=='bash' for row in events)
        assert sum(row.get('role')=='parent' and row.get('kind')=='local_model' for row in events)==3, events
        assert len([row for row in self.boots() if '--version' not in row['argv']])==3, self.boots()
        final_cut = self.snapshot()
        assert {key:entry for key,entry in final_cut['entries'].items() if key.startswith('doc/agents/grants/')} == grants_before
        bridge_hosts = {row['id'] for row in final_cut['resources'] if row.get('kind')=='terminal' and row.get('bridge') is True}
        assert bridge_hosts == {parent_reply['host'], orphan_reply['host'], child_reply['host']}, bridge_hosts
        for row in self.boots(): self.tracked.append(identity(row['pid']))
        source_files = ('extensions/pi.py','extensions/agent_notices_setup.py','extensions/agent_notices.py',
            'extensions/agent_launch.py','extensions/agent_launch_wait.py','extensions/coordination_launch_notices.py',
            'extensions/coordination_engine.py','extensions/coordination.py',
            'extensions/agent_context.py','extensions/agent_notices_auto.py','tests/pi_tool_launch_notices_e2e.py',
            'tests/fixtures/pi_tool_launch_provider.ts','tests/fixtures/pi_tool_launch_prompt.mjs','tests/pi_requested_finish_e2e.py')
        self.log.append({'changed_path':'real Pi native bash -> strict CLI pi.new required notices -> real child settlement -> parent native turn',
            'parent':parent,'child':child,'best_effort_child':orphan,'tool_principal':original,'native_bash':True,
            'unbound_required_refused_before_spawn':True,'unbound_best_effort_loud_without_receipt':True,
            'no_general_grants_created':True,'observed_bridge_hosts':sorted(bridge_hosts),
            'child_finish_notice':child_reply['finish_notice'],'child_setup_confirmed':child_reply.get('setup_confirmed'),
            'child_launch_selection':child_reply['launch_selection'],'requested_model':child_args['model'],
            'separate_toasts':toasts,
            'launch_delivery_paused':True,'requested_pair_case':self.REQUESTED_FINISH,
            'owner_resumed_only_parent':delivery_control['owner_resumed'],'general_gate_after_delivery':delivery_control['general_gate'],
            'delivery_control':delivery_control,
            'child_system_prompt_setup_testing_free':True,'system_prompt_sha256':[row['system_prompt_sha256'] for row in child_prompts],
            'native_agents':3,'paid_or_network_model_calls':0,'local_provider_calls':5,
            'source_sha256':{name:hashlib.sha256((REPO/name).read_bytes()).hexdigest() for name in source_files},
            'binary_sha256':{name:hashlib.sha256((self.args.bin/name).read_bytes()).hexdigest() for name in ('vqro','vqro-bridge-pi','vqro-herdr')}})


if __name__ == '__main__':
    base.Probe = ToolNoticeProbe
    base.main(entrypoint=__file__)
