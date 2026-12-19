"""Real managed launch argv and wrapper exec, private fake bridge/native runtime only."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from agent_fixture import FakeCore
from pi import Pi
from pi_restore import resume_parameters


@unittest.skipIf(os.name == 'nt', 'private POSIX executable fixture; CRT argv has independent tests')
class GuardLaunch(unittest.TestCase):
    def test_new_and_resume_normal_and_named_load_the_native_guard_without_testing_hooks(self):
        node = shutil.which('node')
        self.assertIsNotNone(node)
        fixture = Path(__file__).with_name('fixtures') / 'pi_restart_guard_runtime.mjs'
        with tempfile.TemporaryDirectory(prefix='vqro-guard-launch-') as temporary:
            root = Path(temporary)
            binary = root / 'vqro-bridge-pi'
            trace = root / 'bridge-argv.json'
            # Fake only the Rust process boundary. Its actual attach() argv
            # construction is covered independently in Rust account_alias tests.
            binary.write_text('#!' + sys.executable + '\n' + '''import json,os,subprocess,sys
args=sys.argv[1:]
with open(os.environ['FAKE_BRIDGE_TRACE'],'w') as output:json.dump(args,output)
at=args.index('--')
prefix=args[:at]
native=args[at+1:]
if '--account-extension' in prefix:
    native+=['-e',prefix[prefix.index('--account-extension')+1]]
raise SystemExit(subprocess.call(native,env=dict(os.environ)))
''')
            binary.chmod(0o755)
            ext = FakeCore('pi')
            ext.entries['doc/settings/pi'] = {'version':1, 'value':{'runtimes':[{'name':'pi','argv':[node,str(fixture),'--mode','rpc']}]}}
            account = {'id':'b','label':'B','runtime':'pi','kind':'subscription','provider':'fixture','native_provider':'alias-b'}
            ext.entries['doc/settings/accounts'] = {'version':1, 'value':{'accounts':[account]}}
            ext.providers['fake'] = {'connected':True,'capabilities':{'terminal.spawn':{'env':True}}}
            pi = Pi(ext)
            launches = []
            with patch('pi_testing.rpc_testing_args', return_value=[]), patch('pi.launch', return_value={'ready':False,'outcome':'observed'}) as launch:
                for selected in ('normal', 'b'):
                    pi.new({'runtime':'pi','account':selected,'_account_revision':1})
                    launches.append(('new ' + selected, copy.deepcopy(launch.call_args.args[1])))
            for selected in (None, {'account':'b','ref':{'native_provider':'alias-b'},'revision':1}):
                record = {'configuration':'pi','provider':'fake','principal':'p:original','cwd':str(root),'account':selected,
                          'session':{'id':'native','native':{'file':str(root/'history.jsonl')},
                                     'model':{'id':'fixture-model','effort':'high','native':{'provider':'fixture'}}}}
                launches.append(('resume ' + ('normal' if selected is None else 'b'), resume_parameters(ext, record)))
            for route, params in launches:
                with self.subTest(route=route):
                    env = {'HOME':str(root), 'PATH':str(root)+os.pathsep+os.environ['PATH'],
                           'FAKE_BRIDGE_TRACE':str(trace), **params['env']}
                    result = subprocess.run(params['argv'], cwd=root, env=env, capture_output=True, text=True, timeout=15)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    advertised = json.loads(result.stdout)
                    self.assertIn('vqro-restart-quiesce', advertised['commands'])
                    self.assertIn('--account-extension', json.loads(trace.read_text()))
                    self.assertNotIn('--testing-plugin', json.loads(trace.read_text()))
                    guard = Path(advertised['argv'][advertised['argv'].index('-e') + 1])
                    self.assertEqual(guard, Path(__file__).resolve().parents[1] / 'extensions/pi_accounts/index.mjs')


if __name__ == '__main__': unittest.main()
