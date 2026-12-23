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
    def test_resume_selects_the_actual_parent_after_spawn_before_first_prompt(self):
        class FirstPrompt(Exception): pass
        with tempfile.TemporaryDirectory(prefix='notice-control-') as directory:
            root = Path(directory); (root/'empty').mkdir()
            probe = object.__new__(tool.ToolNoticeProbe)
            probe.root, probe.env = root, {}
            probe.args = SimpleNamespace(vqro=Path('/bin/false'),bin=root/'bin',pi_cli=root/'never-run.js')
            probe.hc = mock.Mock(return_value={'pid':os.getpid()})
            probe.start = probe.set = probe.wait = mock.Mock()
            probe.snapshot = mock.Mock(return_value={'entries':{}})
            timeline = []
            def script(name,args):
                timeline.append((name,args))
                if name == 'pi.new': return {'agent':'fixture-parent'}
                if name == 'agents.send': raise FirstPrompt()
                raise AssertionError(name)
            def interactive(name,args=None):
                timeline.append((name,args))
                if name.endswith('window'): return {'epoch':'fixture-window'}
                if name == 'coord.scope' and args['action']=='inspect': return {'expect':{'revision':1}}
                if name == 'coord.scope': return {'state':'accepted','targets':['fixture-parent']}
                raise AssertionError(name)
            probe.script, probe.interactive = script, interactive
            with mock.patch.object(tool,'install_extensions'), self.assertRaises(FirstPrompt): probe.run()
            resumes = [(i,args) for i,(name,args) in enumerate(timeline) if name=='coord.scope' and args['action']=='resume']
            self.assertEqual(len(resumes),1)
            index, args = resumes[0]
            self.assertEqual(args['scope'],'agent:fixture-parent')
            self.assertEqual(args['expect'],{'revision':1})
            self.assertGreater(index,next(i for i,(name,_) in enumerate(timeline) if name=='pi.new'))
            self.assertLess(index,next(i for i,(name,_) in enumerate(timeline) if name=='agents.send'))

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
