"""Notice fixture controls only: no Pi/core/backend, no network or native launches."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import pi_tool_launch_notices_e2e as tool


class FixtureControls(unittest.TestCase):
    def test_paused_launch_is_observed_then_only_parent_resumes_before_children_settle(self):
        class ChildPrompt(Exception): pass
        with tempfile.TemporaryDirectory(prefix='notice-control-') as directory:
            root = Path(directory); (root/'empty').mkdir()
            probe = object.__new__(tool.ToolNoticeProbe)
            probe.root, probe.env = root, {}
            probe.args = SimpleNamespace(vqro=Path('/bin/false'),bin=root/'bin',pi_cli=root/'never-run.js')
            probe.hc = mock.Mock(return_value={'pid':os.getpid()})
            probe.start = probe.set = probe.wait = mock.Mock()
            probe.snapshot = mock.Mock(return_value={'entries':{},'epoch':'fixture','seq':0})
            probe.launch_toasts = mock.Mock(return_value={'id':'child','plain_completion':{},'paused_warning':{}})
            probe.wait_parent_idle = mock.Mock()  # this control never runs a native parent
            probe.resource = mock.Mock(return_value={'data':{'agent':{'tool_principal':'fixture-principal'}}})
            timeline = []
            def resumed(): return any(name=='coord.scope' and args['action']=='resume' for name,args in timeline)
            def script(name,args):
                timeline.append((name,args))
                if name == 'pi.new': return {'agent':'fixture-parent'}
                if name == 'agents.send':
                    if args['resource']!='fixture-parent': raise ChildPrompt()
                    self.assertFalse(resumed(),'the real launch must observe the default paused gate')
                    self.assertIn('"model": "tool-launch-local/child"',(root/'launch-command.sh').read_text())
                    # Unit-only captured artifacts. No CLI, native process or core
                    # is invoked; the real producer gets these from actual bash.
                    files = {'unbound.exit':'1','unbound.stdout':'','best-effort.exit':'0','child-launch.exit':'0',
                        'unbound.stderr':json.dumps({'error':{'data':{'outcome':'rejected','child_created':False,'next':{'text':'inspect'}}}}),
                        'best-effort.stdout':json.dumps({'agent':'orphan','finish_notice':{'state':'not_armed'},'notice':'no finish notice will reach you'}),
                        'child-launch.stdout':json.dumps({'agent':'child','finish_notice':{'state':'armed','recipient':'caller','delivery_gate':{'state':'paused'},
                            'notice_permission':{'state':'blocked','scope':'typed_child_parent'}},
                            'launch_selection':{'runtime':'child','source':'explicit','provider':'tool-launch-local'},
                            'configuration':{'requested':{'model':'tool-launch-local/child'}},
                            'outcome':'observed','notice':'finish notice armed but delivery is paused · child'}),
                        'tool-context.stdout':json.dumps({'notice_binding':{'state':'bound','parent':{'id':'fixture-parent'}},'identity':{'initiator':'fixture-principal'}}),
                        'tool-principal':'fixture-principal'}
                    for filename,text in files.items(): (root/filename).write_text(text)
                    return {}
                if name=='coordination.notice.list': return {'receipts':[]}
                if name=='agent-notices.status': return {'agents':{'child':{'state':'armed','parent':'fixture-parent',
                    'delivery_gate':{'state':'open' if resumed() else 'paused'}}}}
                raise AssertionError(name)
            def interactive(name,args=None):
                timeline.append((name,args))
                if name.endswith('window'): return {'epoch':'fixture-window'}
                if name == 'coord.scope' and args['action']=='inspect': return {'expect':{'revision':1}}
                if name == 'coord.scope': return {'state':'accepted','targets':['fixture-parent']}
                raise AssertionError(name)
            probe.script, probe.interactive = script, interactive
            with mock.patch.object(tool,'install_extensions'), self.assertRaises(ChildPrompt): probe.run()
            resumes = [(i,args) for i,(name,args) in enumerate(timeline) if name=='coord.scope' and args['action']=='resume']
            self.assertEqual(len(resumes),1)
            pauses = [i for i,(name,args) in enumerate(timeline) if name=='coord.scope' and args['action']=='pause']
            self.assertEqual(len(pauses),1)
            index, args = resumes[0]
            self.assertEqual(args['scope'],'agent:fixture-parent')
            self.assertEqual(args['expect'],{'revision':1})
            prompts = [i for i,(name,_) in enumerate(timeline) if name=='agents.send']
            self.assertLess(pauses[0],prompts[0])  # explicit owner pause denies the pair before original launch
            self.assertGreater(index,prompts[0])
            self.assertLess(index,prompts[1])

    def test_public_toast_reader_requires_two_distinct_events(self):
        for confirmed in (True,False):
            with self.subTest(confirmed=confirmed):
                probe = object.__new__(tool.ToolNoticeProbe)
                completion = 'child started' + ('' if confirmed else ' · setup unconfirmed') + ' · child'
                messages = [{'text':completion,'style':'ok' if confirmed else 'warn'},
                            {'text':'Child child exists; finish notice armed but delivery is paused','style':'warn'}]
                def audit(cursor,outcome,method,*,ready,timeout):
                    self.assertEqual((cursor,outcome,method),({'epoch':'fixture','seq':1},'observed','resource.spawn'))
                    self.assertIsNone(ready('notify',messages[0]))
                    result = ready('notify',messages[1])
                    self.assertIsNotNone(result)
                    return {},result
                probe.audit_error = audit
                result = probe.launch_toasts({'epoch':'fixture','seq':1},'child',confirmed)
                self.assertNotEqual(result['plain_completion']['text'],result['paused_warning']['text'])

    def test_public_toast_reader_rejects_merged_or_wrong_style(self):
        for text,style in (('child started · Child child exists; finish notice armed but delivery is paused','ok'),
                           ('child started · child','warn')):
            with self.subTest(text=text,style=style):
                probe = object.__new__(tool.ToolNoticeProbe)
                def audit(cursor,outcome,method,*,ready,timeout):
                    return {},ready('notify',{'text':text,'style':style})
                probe.audit_error = audit
                with self.assertRaises(AssertionError): probe.launch_toasts({},'child',True)

    @unittest.skipUnless(shutil.which('node'),'Node needed for the private prompt helper')
    def test_provider_capture_uses_normalized_system_messages_and_sections(self):
        module = Path(__file__).with_name('fixtures')/'pi_tool_launch_prompt.mjs'
        program = '''import assert from 'node:assert/strict';
import {requestPromptFacts} from MODULE;
let rendered=[];
const render = message => {rendered.push(message); return message.content+'\\n'+Object.values(message.sections??{}).filter(value=>typeof value==='string').join('\\n');};
const facts=requestPromptFacts({systemPrompt:'setup-testing: stale shorthand must not be observed',messages:[
 {role:'system',content:'Actual request prompt',sections:{policy:'Ordinary instructions'}},
 {role:'user',content:'vqro-testing appears only in a user message'}]},render);
assert.equal(rendered.length,1);
assert.equal(facts.system_prompt_source,'normalized_system_messages');
assert.equal(facts.system_messages,1);
assert.ok(facts.system_prompt_bytes>0);
assert.equal(facts.setup_testing_free,true);
const marked=requestPromptFacts({messages:[{role:'system',content:'base',sections:{policy:'vqro-testing'}}]},render);
assert.equal(marked.setup_testing_free,false);
assert.deepEqual(marked.setup_testing_markers,['vqro-testing']);
const empty=requestPromptFacts({systemPrompt:'not normalized',messages:[]},render);
assert.equal(empty.system_prompt_bytes,0);
assert.equal(empty.setup_testing_free,false);
'''.replace('MODULE',json.dumps(module.resolve().as_uri()))
        with tempfile.TemporaryDirectory(prefix='notice-prompt-') as home:
            result = subprocess.run([shutil.which('node'),'--input-type=module','-e',program],
                env={'HOME':home,'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'},capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)


if __name__ == '__main__': unittest.main()
