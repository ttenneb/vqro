"""tier1 launcher extension (extensions/tier1.py) and its terminal wrapper (extensions/tier1_run.py), with a fake core."""
import copy
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

EXT = Path(os.environ.get("VQRO_TEST_EXTENSIONS_DIR", Path(__file__).resolve().parents[1] / "extensions"))
sys.path.insert(0, str(EXT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tier1  # noqa: E402
import tier1_run  # noqa: E402
from agent_fixture import FakeCore  # noqa: E402
from vqro_ext import VqroError  # noqa: E402

PULL = {"points": {"turn": {"precision": "exact"}, "idle": {"precision": "approximate"}},
        "insert": "context", "evidence": "none"}


class Tier1Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="vq-tier1-")
        root = Path(self.temp.name)
        self.home, self.state = root / "home", root / "state"
        self.home.mkdir()
        self.env = patch.dict(os.environ, {"HOME": str(self.home), "VQRO_STATE_DIR": str(self.state)})
        self.env.start()
        self.hook = root / "vqro-claude-hook"
        self.hook.write_text("import json, sys\n"
            f"pull = {PULL!r}\n"
            "value = {'pull': pull} if sys.argv[1] == 'declaration' else "
            "{'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': sys.argv[2], 'args': ['hook']}]}]}}\n"
            "print(json.dumps(value))\n", encoding="utf-8")
        run_hook = tier1.Tier1.run
        def hook_output(argv):
            self.assertEqual(argv[0], str(self.hook))
            return run_hook([sys.executable, *argv])
        self.core = FakeCore("tier1")
        self.core.apply([{'op': 'set', 'key': 'extension/test-unit', 'value': {'enabled': True}}], 'testing fixture opt-in')
        self.core.make_agent = False
        self.core.epoch = 'core-current'
        self.core.info = {'state_dir': str(self.state)}
        self.file_proof = 'yes'
        self.proof_calls = []
        def shared(resource):
            self.proof_calls.append(resource)
            return self.file_proof
        self.core.files_shared_posix = shared
        self.provider_snapshot = {'epoch': self.core.epoch, 'providers': {
            'private-backend': {'connected': True, 'synced': True, 'generation': 1}}}
        self.core.resources['old'] = {'id': 'old', 'kind': 'terminal', 'state': 'finished', 'available': True,
            'provider': 'private-backend', 'provider_generation': 1, 'machine': {'os_family': 'posix'},
            'files_shared': {'state': 'yes', 'root': str(self.state), 'epoch': self.core.epoch, 'connection': 'probe'}}
        self.snapshot_error = None
        original_call = self.core.call
        def call(method, params):
            if method == 'workspace.snapshot':
                self.core.calls.append((method, copy.deepcopy(params)))
                if self.snapshot_error:
                    raise self.snapshot_error
                snapshot = copy.deepcopy(self.provider_snapshot)
                snapshot.setdefault('resources', copy.deepcopy(list(self.core.resources.values())))
                snapshot.setdefault('entries', copy.deepcopy(self.core.entries))
                return snapshot
            return original_call(method, params)
        self.core.call = call
        self.coord_calls, self.refuse = [], set()
        original = self.core.invoke

        def invoke(name, args=None):
            if name.startswith("coord."):
                self.coord_calls.append((name, dict(args or {})))
                if name in self.refuse:
                    raise VqroError("no_grant: resume needs a grant", "forbidden")
                if name == "coord.inbox.window":
                    return {"epoch": "w:1"}
                if name == "coord.scope" and args.get("action") == "inspect":
                    return {"expect": {"control_revision": 7}}
                return {"state": "accepted"}
            return original(name, args)
        self.core.invoke = invoke
        self.record_patch = patch('agent_restore.tier1_record_launch', create=True)
        self.record_launch = self.record_patch.start()
        self.addCleanup(self.record_patch.stop)
        self.ext = tier1.Tier1(self.core)
        self.ext.run = hook_output  # Instance-local: other suites also reuse this fixture directly.

    def tearDown(self):
        self.record_patch.stop()  # also used by manually managed account-suite fixtures
        self.env.stop()
        self.temp.cleanup()

    def launch(self, runtime, **args):
        return self.core.handlers["tier1." + runtime](args)

    def spawns(self):
        return [params for method, params in self.core.calls if method == "resource.spawn"]

    def configure(self, **value):
        self.core.apply([{"op": "set", "key": tier1.SETTINGS, "value": value}], "settings")

    def test_terminal_worker_keeps_normal_placement_and_discloses_helpers_boundary(self):
        self.core.caller_record = dict.fromkeys(('principal','actor','initiator'), 'p:parent')
        result = self.launch('pi')
        self.assertEqual(result['organization']['state'], 'normal placement')
        self.assertIn('use Add existing', result['organization']['reason'])
        self.assertTrue(any(name == 'tabs.show' for name, _ in self.core.calls))
        self.assertFalse(any(name == 'collections.observe' for name, _ in self.core.calls))
        self.assertTrue(any('not added to Helpers automatically' in text for text, _ in self.core.notices))
        self.assertEqual(len(self.spawns()), 1)

    def test_pi_launch_overrides_are_literal_and_restore_keeps_selected_argv(self):
        self.configure(pi=['pi', '--model', 'old', '--thinking', 'low'])
        before = self.core.value(tier1.SETTINGS)
        result = self.launch('pi', model='anthropic/sonnet', thinking='high')
        spawn, = self.spawns()
        self.assertIn('--model', spawn['argv'])
        index = spawn['argv'].index('--model')
        self.assertEqual(spawn['argv'][index:index+4], ['--model','anthropic/sonnet','--thinking','high'])
        self.assertEqual(self.core.value(tier1.SETTINGS), before)
        self.assertEqual(self.record_launch.call_args.args[4], ['pi','--model','anthropic/sonnet','--thinking','high'])
        self.assertEqual(result['configuration']['state'], 'unconfirmed')
        self.assertEqual(result['configuration']['observed'], {})
        self.assertEqual(result['configuration']['source'], 'terminal-session')

    def test_non_pi_override_and_invalid_pi_value_refuse_before_spawn(self):
        for runtime, args in (('claude',{'model':'model'}), ('claude',{'thinking':'high'}),
                              ('pi',{'model':'bad;value'}), ('pi',{'thinking':'unbounded'})):
            with self.subTest(runtime=runtime, args=args), self.assertRaises(VqroError):
                self.launch(runtime, **args)
        self.assertEqual(self.spawns(), [])

    def test_testing_toggle_after_legacy_preparation_refuses_before_dispatch(self):
        original = self.ext.prepare_spawn
        def handoff(*args, **kwargs):
            result = original(*args, **kwargs)
            self.core.apply([{'op': 'set', 'key': 'extension/test-unit', 'value': {'enabled': False}}], 'off after preparation')
            return result
        with patch.object(self.ext, 'prepare_spawn', side_effect=handoff), self.assertRaisesRegex(VqroError, 'Testing settings changed'):
            self.launch('pi')
        self.assertEqual(self.spawns(), [])

    def test_global_off_omits_injected_testing_argv_and_selectors(self):
        self.core.apply([{'op': 'set', 'key': 'extension/test-unit', 'value': {'enabled': False}}], 'testing off')
        self.core.info = {'socket': '/private/core.sock', 'state_dir': '/private/core-state'}
        with patch('tier1.testing_args', return_value=['-e', '/testing.ts', '--skill', '/testing/SKILL.md']) as select:
            self.launch('pi')
        params = self.spawns()[0]
        self.assertNotIn('/testing.ts', params['argv'])
        self.assertFalse(any(key.startswith('VQRO_TESTING_') for key in params['env']))
        select.assert_not_called()
        self.assertFalse((self.home / '.pi').exists())

    def test_pi_testing_selection_is_per_launch_and_no_profile_is_modified(self):
        self.core.info = {"socket": "/private/core.sock", "state_dir": "/private/core-state", "extension_token": "never-forward"}
        self.launch("pi")
        env = self.spawns()[0]["env"]
        self.assertEqual(env["VQRO_TESTING_SOCKET"], "/private/core.sock")
        self.assertEqual(env["VQRO_TESTING_STATE_DIR"], "/private/core-state")
        self.assertEqual(env["VQRO_TESTING_EXTENSIONS_DIR"], str(tier1.HERE.resolve()))
        self.assertNotIn("VQRO_EXTENSION_TOKEN", env)
        self.assertFalse((self.home / ".pi").exists())

    @unittest.skipUnless(os.name == 'posix', 'sealed restore staging requires protected POSIX directories')
    def test_testing_restore_stages_fixed_runtime_not_forty_installed_suites(self):
        import tier1_assets
        installed = self.home/'installed-extensions'
        installed.mkdir()
        for name in ('testing_unit.py', 'testing_setup.py', 'vqro_testing.py', 'vqro_process.py', 'vqro_transport.py', 'vqro_extension_names.py'):
            shutil.copyfile(EXT/name, installed/name)
        (installed/'manifests').mkdir()
        for i in range(45):
            (installed/'manifests'/f'fixture-{i}.json').write_text('{}')
            suite = installed/'tests'/f'fixture-{i}'
            suite.mkdir(parents=True)
            (suite/'test_installed.py').write_text('# installed setup, not a launch artifact\n')
        selected = tier1.testing_args(EXT)
        params = {'argv': ['python3', str(tier1.RUN), '--', 'pi', '-e', str(tier1.PI_PLUGIN), *selected],
                  'env': {'VQRO_TESTING_EXTENSIONS_DIR': str(installed)}}
        with patch.object(tier1, 'HERE', installed):
            result = self.ext.stage_restore_params(params, 'pi', 'testing-many-suites', self.state,
                                                   None, None, None, 3, selected)
        manifest = json.loads(Path(result['env']['VQRO_TIER1_MANIFEST']).read_text())
        paths = {item['path'] for item in manifest['files']}
        self.assertEqual(tier1_assets.MAX_FILES, 64)
        self.assertLess(len(paths), 64)
        self.assertTrue({'tier1/vqro-testing.ts', 'testing_unit.py', 'testing_setup.py', 'vqro_testing.py',
                         'vqro_process.py', 'vqro_transport.py', 'vqro_extension_names.py'} <= paths)
        self.assertFalse(any(path.startswith(('tests/', 'manifests/')) for path in paths))
        self.assertNotIn('tests.json', paths)
        self.assertEqual(len(paths), 10)
        self.assertFalse((installed/'tests.json').exists())
        self.assertEqual(result['env']['VQRO_TESTING_EXTENSIONS_DIR'], str(installed))
        self.assertEqual(len(list((installed/'tests').iterdir())), 45)
        (installed/'tests/fixture-0/test_installed.py').write_text('# changed after launch\n')
        self.assertNotIn('tests/fixture-0/test_installed.py', paths)
        # Execute the sealed checker with isolated imports, not the source checkout's sys.path.
        import subprocess
        checker = Path(result['env']['VQRO_TIER1_MANIFEST']).parent / 'testing_unit.py'
        probe = subprocess.run([sys.executable, '-I', str(checker), '--help'], cwd=self.home,
                               env={'HOME': str(self.home), 'PATH': os.environ.get('PATH', '')},
                               capture_output=True, text=True, timeout=10)
        self.assertEqual(probe.returncode, 0, probe.stderr)

    def test_pi_missing_testing_asset_does_not_stop_launch_and_warns_once(self):
        with tempfile.TemporaryDirectory(prefix="missing-tier1-testing-") as directory, patch("tier1.HERE", Path(directory)):
            self.launch("pi")
            self.launch("pi")
        self.assertEqual(len(self.spawns()), 2)
        for spawn in self.spawns():
            self.assertNotIn("--skill", spawn["argv"])
            self.assertEqual(spawn["argv"].count("-e"), 1, "only the separate inbox plugin is loaded")
        notices = [text for text, style in self.core.notices if "testing plugin unavailable" in text]
        self.assertEqual(len(notices), 1)

    def test_claude_launch_wires_hooks_for_that_launch_only(self):
        self.configure(claude=["/opt/claude"], hook=str(self.hook))
        result = self.launch("claude", cwd="/work")
        spawn = self.spawns()[0]
        argv = spawn["argv"]
        self.assertEqual(argv[:4], ["python3", str(tier1.RUN), "--", "/opt/claude"])
        self.assertEqual(argv[4], "--settings")
        settings = Path(argv[5])
        self.assertEqual(settings.parent, self.state / "tier1")
        if sys.platform != "win32":  # Windows ACLs are not POSIX mode bits.
            self.assertEqual(stat.S_IMODE(settings.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(settings.parent.stat().st_mode), 0o700)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8"))["hooks"]["Stop"][0]["hooks"][0]["command"], str(self.hook))
        nonce = spawn["env"]["VQRO_TIER1_LAUNCH"]
        self.assertRegex(spawn["env"]["VQRO_PRINCIPAL"], r"^p:[0-9a-f]{32}$")
        self.assertEqual(set(spawn["env"]), {"VQRO_PRINCIPAL", "VQRO_TIER1_LAUNCH"})
        self.assertEqual((spawn["name"], spawn["cwd"]), ("claude-" + nonce, "/work"))
        declared = self.core.value("doc/agents/terminals/r1")
        self.assertEqual((declared["launch"], declared["app"]), (nonce, "claude"))
        self.assertEqual(declared["pull"]["points"]["idle"], {"precision": "approximate"}, "the plugin's own declaration")
        self.assertEqual(self.core.value("doc/agents/request-routes/r1"), {"route": "human"})
        initial = next(ops for ops in self.core.transactions if any(op["key"] == "doc/agents/terminals/r1" for op in ops))
        self.assertEqual([(op["key"], op["expect"]) for op in initial],
                         [("doc/agents/terminals/r1", 0), ("doc/agents/request-routes/r1", 0)],
                         "declaration and route are one creation transaction")
        self.assertIsNone(self.core.value('doc/agents/grants/tier1-restore-r1'))
        self.assertEqual([name for name, _ in self.coord_calls],
                         ["coord.inbox.window", "coord.grants", "coord.scope", "coord.inbox.window", "coord.scope"])
        grant = self.coord_calls[1][1]
        self.assertEqual((grant["id"], grant["expect"], grant["value"]),
                         ("tier1-r1", 0, {"who": spawn["env"]["VQRO_PRINCIPAL"], "on": "agent:r1", "can": ["receive"]}))
        resume = self.coord_calls[4][1]
        self.assertEqual((resume["action"], resume["scope"], resume["expect"]), ("resume", "agent:r1", {"control_revision": 7}))
        self.assertTrue(resume["op"].startswith("w:1:tier1:"))
        self.assertIn(("tabs.show", {"resource": "r1"}), self.core.calls)
        self.assertEqual((result["resource"], result["principal"]), ("r1", spawn["env"]["VQRO_PRINCIPAL"]))
        self.assertEqual(self.core.notices[-1][1], "ok")
        self.assertEqual(len(self.spawns()), 1)
        self.assertFalse((self.home / ".claude").exists() or (self.home / ".pi").exists(), "global config untouched")

    def test_pi_launch_loads_the_plugin_with_its_own_declaration(self):
        self.launch("pi")
        argv = self.spawns()[0]["argv"]
        self.assertEqual(argv[3:], ["pi", "-e", str(tier1.PI_PLUGIN), *tier1.testing_args(tier1.HERE)])
        self.assertTrue(tier1.PI_PLUGIN.is_file())
        declared = self.core.value("doc/agents/terminals/r1")
        self.assertEqual(declared["pull"], tier1.pi_declaration())
        self.assertEqual(declared["pull"]["points"]["idle"], {"precision": "exact"})
        self.assertEqual(declared["app"], "pi")
        self.assertFalse(list((self.state / "tier1").glob("*.json")), "no per-launch file for Pi")

    def test_named_claude_subscription_refuses_before_any_hook_or_spawn(self):
        account={'id':'a','label':'A','runtime':'claude','kind':'subscription',
                 'host':'synthetic-host','secret_ref':'a'*32}
        self.core.apply([{'op':'set','key':'doc/settings/accounts','value':{'accounts':[account]}}],'metadata')
        with patch('tier1.find_hook') as hook,self.assertRaises(VqroError) as caught:
            self.launch('claude',account=account['id'])
        self.assertEqual(caught.exception.kind,'unsupported')
        self.assertEqual(str(caught.exception),'account choice is not available for this launcher yet')
        hook.assert_not_called();self.assertEqual(self.spawns(),[])

    def test_named_pi_launch_loads_native_alias_before_pull_with_explicit_flag(self):
        account={'id':'b','label':'B','runtime':'pi','kind':'subscription',
                 'provider':'fake-base','native_provider':'vqro_b'}
        self.core.apply([{'op':'set','key':'doc/settings/accounts','value':{'accounts':[account]}}],'metadata')
        self.launch('pi',account=account['id'])
        spawn=self.spawns()[0];argv=spawn['argv']
        alias=str(tier1.HERE / 'pi_accounts' / 'index.mjs')
        self.assertIn(alias,argv)
        self.assertEqual(argv[argv.index(alias)-1],'-e')
        self.assertLess(argv.index(alias),argv.index(str(tier1.PI_PLUGIN)))
        metadata=json.loads(argv[argv.index('--vqro-account')+1])
        self.assertEqual(metadata,{key:account[key] for key in ('id','label','provider','native_provider')})
        self.assertEqual(json.loads(spawn['env']['VQRO_PI_ACCOUNT']),metadata)
        self.assertNotIn('--vqro-account-login',argv)

    def test_each_launch_has_a_fresh_principal_and_nonce(self):
        self.core.shells = []
        self.launch("pi")
        self.core.entries.pop("doc/agents/terminals/r1")
        self.launch("pi")
        first, second = self.spawns()
        self.assertNotEqual(first["env"]["VQRO_PRINCIPAL"], second["env"]["VQRO_PRINCIPAL"])
        self.assertNotEqual(first["env"]["VQRO_TIER1_LAUNCH"], second["env"]["VQRO_TIER1_LAUNCH"])

    def test_refused_resume_leaves_the_inbox_paused_and_says_why(self):
        self.refuse.add("coord.scope")
        result = self.launch("pi")
        self.assertEqual(result["resource"], "r1")
        text, style = self.core.notices[-1]
        self.assertEqual(style, "warn")
        self.assertIn("inbox left paused", text)
        self.assertIn("forbidden", text)
        self.assertIsNotNone(self.core.value("doc/agents/terminals/r1"), "the declaration is still recorded")

    def test_a_launch_by_someone_other_than_the_owner_records_no_route(self):
        self.core.caller_record = {"author": "client:2", "actor": "lead", "principal": "p:lead", "initiator": "p:lead"}
        self.launch("pi")
        self.assertIsNotNone(self.core.value("doc/agents/terminals/r1"))
        self.assertIsNone(self.core.value("doc/agents/request-routes/r1"), "missing means human; no coordinator guess")
        self.assertIn("request route not recorded", self.core.notices[-1][0])
        self.assertIsNone(self.core.value('doc/agents/grants/tier1-restore-r1'))

    def test_an_existing_route_is_never_rewritten_and_the_failure_is_named(self):
        self.core.entries["doc/agents/request-routes/r1"] = {"value": {"route": "coordinator"}, "version": 3}
        result = self.launch("pi")
        self.assertEqual(result["resource"], "r1")
        self.assertEqual(self.core.value("doc/agents/request-routes/r1"), {"route": "coordinator"})
        self.assertIn("declaration / request route not recorded (conflict)", self.core.notices[-1][0])
        self.assertEqual(len(self.spawns()), 1, "no spawn replay")

    def test_claude_without_its_hook_refuses_before_spawning(self):
        with patch.object(tier1, "find_hook", return_value=None), self.assertRaises(VqroError) as caught:
            self.launch("claude")
        self.assertEqual(caught.exception.kind, "unavailable")
        self.assertEqual(self.spawns(), [])

    def record(self, runtime='pi', **changes):
        return {'resource': 'old', 'runtime': 'tier1-' + runtime, 'argv': [runtime], 'cwd': '/launch/project', 'provider': 'private-backend',
                'session': {'id': 'native-session', 'cwd': '/native/project', 'file': '/native/session.jsonl'}, **changes}

    def restore(self, record):
        self.core.entries['doc/agent-restore/views/term-old'] = {'version': 1, 'value': record}
        return self.core.handlers['tier1.restore']({'view': 'term-old', 'record': record})

    def test_launch_records_launcher_before_ephemeral_wiring_and_bound_pane(self):
        self.launch('pi', cwd='/launch/project')
        declared = self.core.value('doc/agents/terminals/r1')
        self.assertEqual(declared['launcher'], {'runtime': 'pi', 'argv': ['pi'], 'cwd': '/launch/project', 'account': None})
        self.record_launch.assert_called_once_with(self.core, {'id': 'r1'}, 'term-r1', 'pi', ['pi'], '/launch/project', account=None)

    def test_reservation_precedes_tab_show_even_when_tab_show_fails(self):
        self.core.fail_tabs = True
        self.record_launch.side_effect = lambda *a, **kw: self.assertFalse(any(name == 'tabs.show' for name, _ in self.core.calls))
        self.launch('pi')
        self.record_launch.assert_called_once()

    def test_record_failure_is_visible_without_replaying_spawn(self):
        self.record_launch.side_effect = VqroError('store failed', 'io')
        self.launch('pi')
        self.assertIn('restore record not saved (io)', self.core.notices[-1][0])
        self.assertEqual(len(self.spawns()), 1)

    def test_legacy_restore_obeys_global_and_saved_testing_matrix_without_rewriting_record(self):
        for on, saved in ((on, saved) for on in (True, False) for saved in (True, False, None)):
            with self.subTest(global_on=on, saved=saved):
                case = Tier1Tests()
                case.setUp()
                try:
                    case.configure(pi=['pi'])
                    case.core.apply([{'op': 'set', 'key': 'extension/test-unit', 'value': {'enabled': on}}], 'matrix global flag')
                    record = case.record()
                    if saved is not None:
                        record['testing_enabled'] = saved
                    before = copy.deepcopy(record)
                    with patch.object(case.ext, 'confirm_restore', return_value={'outcome': 'resumed', 'session': record['session']}):
                        result = case.restore(record)
                    params = case.spawns()[0]
                    selected = any('vqro-testing.ts' in arg for arg in params['argv'])
                    self.assertEqual(selected, on and saved is True)
                    self.assertNotIn('_testing_selected', params)
                    self.assertEqual(record, before)
                    if not on:
                        self.assertIn('Testing is off; hooks not restored', result.get('notice', ''))
                    elif saved is None:
                        self.assertIn('testing hooks not restored: original setting unknown', result.get('notice', ''))
                finally:
                    case.tearDown()
                    case.doCleanups()

    def test_restore_wires_fresh_native_resume_without_tabs_input_or_inbox_resume(self):
        for runtime in ('pi', 'claude'):
            with self.subTest(runtime=runtime):
                self.configure(**{runtime: [runtime]}, hook=str(self.hook))
                self.core.calls.clear()
                self.core.entries.pop('doc/agents/terminals/r1', None)
                self.coord_calls.clear()
                with patch.object(self.ext, 'confirm_restore', return_value={'outcome': 'resumed', 'session': self.record(runtime)['session']}):
                    result = self.restore(self.record(runtime))
                self.assertEqual(result['outcome'], 'resumed')
                spawn = self.spawns()[0]
                self.assertEqual(spawn['provider'], 'private-backend')
                self.assertEqual(spawn['cwd'], '/native/project')
                expected = ['--resume', 'native-session'] if runtime == 'claude' else ['--session', '/native/session.jsonl']
                self.assertEqual(spawn['argv'][3:6], [runtime, *expected])
                self.assertIn('--settings' if runtime == 'claude' else '-e', spawn['argv'])
                self.assertEqual(self.core.value('doc/agents/terminals/r1')['launcher'],
                                 {'runtime': runtime, 'argv': [runtime], 'cwd': '/native/project', 'account': None})
                self.assertEqual(self.coord_calls, [], 'restore never mints receive or resumes the inbox')
                self.assertIsNone(self.core.value('doc/agents/grants/tier1-restore-r1'))
                self.assertFalse(any(name in ('tabs.show', 'terminal.input', 'resource.invoke') for name, _ in self.core.calls))
                self.assertEqual(result['principal'], spawn['env']['VQRO_PRINCIPAL'])
                self.assertEqual(spawn['env']['VQRO_TIER1_RESTORE'], '1')
        self.record_launch.assert_not_called()

    def test_restore_rejects_unsupported_startup_prompts_and_session_options_before_spawn(self):
        bad = {'pi': [['hello'], ['@prompt.txt'], ['--', 'hello'], ['--print'], ['--mode', 'rpc'],
                      ['--resume'], ['--continue'], ['--session', 'other'], ['--session-id', 'other'],
                      ['--fork', 'other'], ['--no-session'], ['--model'], ['--model', '--print'], ['--unknown']],
               'claude': [['hello'], ['--', 'hello'], ['-p', 'hello'], ['--resume', 'other'], ['--continue'],
                          ['--fork-session'], ['--session-id', 'other'], ['--output-format', 'json'], ['--unknown']]}
        for runtime, options in bad.items():
            for option in options:
                with self.subTest(runtime=runtime, option=option), self.assertRaises(VqroError) as refused:
                    self.restore(self.record(runtime, argv=[runtime, *option]))
                self.assertEqual(refused.exception.kind, tier1.PRE_SPAWN_REFUSED)
        self.assertEqual(self.spawns(), [])

    def test_restore_safe_configuration_flags_are_retained(self):
        for runtime, argv in [('pi', ['pi', '--model', 'fake/model', '--thinking', 'high', '--offline']),
                              ('claude', ['claude', '--model', 'fake-model', '--permission-mode', 'default'])]:
            tier1.validate_restore_argv(runtime, argv)

    def test_restore_rejects_unknown_native_session_folder_or_named_account(self):
        for changes in ({'session': {}}, {'session': {'id': 'id'}}, {'session': {'id': '-bad', 'file': '-bad'}},
                        {'cwd': None, 'session': {'id': 'id', 'file': '/session'}}, {'account': {'account': 'named'}}):
            with self.subTest(changes=changes), self.assertRaises(VqroError) as refused:
                self.restore(self.record(**changes))
            self.assertEqual(refused.exception.kind, tier1.PRE_SPAWN_REFUSED)
        self.assertEqual(self.spawns(), [])

    def test_restore_confirmation_requires_live_terminal_and_exact_native_report(self):
        self.core.resources['r1'] = {'id': 'r1', 'state': 'live', 'available': True}
        key = 'doc/agents/terminals/r1'
        self.core.entries[key] = {'version': 1, 'value': {'session': {'id': 'wrong'}}}
        with patch.object(tier1, 'RESTORE_CONFIRM_S', 0):
            self.assertEqual(self.ext.confirm_restore('r1', 'requested'), {'outcome': 'unknown'})
            self.core.entries[key]['value']['session'] = {'id': 'requested', 'cwd': '/observed'}
            self.assertEqual(self.ext.confirm_restore('r1', 'requested'), {'outcome': 'unknown'})
            self.core.entries[key]['value'].update(launch='fresh',
                artifacts={'v': 1, 'launch': 'fresh', 'bundle_sha256': 'a' * 64})
            self.assertEqual(self.ext.confirm_restore('r1', 'requested', bundle='a' * 64, launch='fresh'),
                             {'outcome': 'resumed', 'session': {'id': 'requested', 'cwd': '/observed'}})
            self.core.resources['r1']['available'] = False
            self.assertEqual(self.ext.confirm_restore('r1', 'requested'), {'outcome': 'unknown'})
            self.core.resources['r1']['state'] = 'finished'
            self.assertEqual(self.ext.confirm_restore('r1', 'requested'), {'outcome': 'failed'})
        with patch.object(self.core, 'call', side_effect=VqroError('disconnected', 'unavailable')):
            self.assertEqual(self.ext.confirm_restore('r1', 'requested'), {'outcome': 'unknown'})

    def test_restore_spawn_without_native_confirmation_is_unknown_not_resumed(self):
        with patch.object(tier1, 'RESTORE_CONFIRM_S', 0):
            result = self.restore(self.record())
        self.assertEqual(result['outcome'], 'unknown')
        self.assertEqual(result['resource'], 'r1')
        self.assertEqual(len(self.spawns()), 1)

    def test_restore_observed_exit_is_failed_and_preserves_resource_for_fallback(self):
        self.core.resources['r1'] = {'id': 'r1', 'state': 'finished', 'available': True}
        result = self.restore(self.record())
        self.assertEqual((result['outcome'], result['resource']), ('failed', 'r1'))
        self.assertEqual(len(self.spawns()), 1)

    def test_restore_refuses_source_or_native_session_that_may_still_be_running(self):
        for kind, state in (('source', 'live'), ('source', 'disconnected'), ('other', 'live'), ('structured', 'live')):
            with self.subTest(kind=kind, state=state):
                original = self.core.vqro.call
                rid = 'old' if kind == 'source' else 'other'
                resource = {'id': rid, 'kind': 'agent' if kind == 'structured' else 'terminal', 'state': state}
                if kind == 'structured':
                    resource['data'] = {'agent': {'session': {'id': 'native-session'}}}
                self.core.entries['doc/agents/terminals/other'] = {'version': 1, 'value': {'session': {'id': 'native-session'}}}

                def observed(method, params):
                    if method == 'workspace.snapshot':
                        return dict(original(method, params), resources=[resource])
                    return original(method, params)

                with patch.object(self.core.vqro, 'call', side_effect=observed), self.assertRaises(VqroError) as error:
                    self.restore(self.record())
                self.assertEqual(error.exception.kind, 'conflict')
                self.assertFalse(self.spawns())

    def test_restore_allows_observed_finished_source_without_duplicate_live_session(self):
        original = self.core.vqro.call

        def observed(method, params):
            if method == 'workspace.snapshot':
                return dict(original(method, params), resources=[copy.deepcopy(self.core.resources['old'])])
            return original(method, params)

        with patch.object(self.core.vqro, 'call', side_effect=observed), \
                patch.object(self.ext, 'confirm_restore', return_value={'outcome': 'resumed', 'session': self.record()['session']}):
            result = self.restore(self.record())
        self.assertEqual(result['outcome'], 'resumed')
        self.assertEqual(len(self.spawns()), 1)

    def test_restore_validates_durable_record_and_refuses_repeat_uncertain_launch(self):
        record = self.record()
        with self.assertRaises(VqroError):
            self.core.handlers['tier1.restore']({'view': 'missing', 'record': record})
        with patch.object(tier1, 'RESTORE_CONFIRM_S', 0):
            self.restore(record)
            with self.assertRaises(VqroError) as caught:
                self.restore(record)
        self.assertEqual(caught.exception.kind, 'conflict')
        self.assertEqual(len(self.spawns()), 1)

    def test_restore_named_pi_uses_same_account_alias_and_environment(self):
        account = {'id': 'b', 'label': 'B', 'runtime': 'pi', 'kind': 'subscription',
                   'provider': 'fake-base', 'native_provider': 'vqro_b'}
        self.core.apply([{'op': 'set', 'key': 'doc/settings/accounts', 'value': {'accounts': [account]}}], 'accounts')
        descriptor = tier1.account_descriptor(self.core, account)
        with patch.object(self.ext, 'confirm_restore', return_value={'outcome': 'resumed', 'session': self.record()['session']}):
            result = self.restore(self.record(account=descriptor))
        self.assertEqual(result['outcome'], 'resumed')
        spawn = self.spawns()[0]
        self.assertEqual(json.loads(spawn['env']['VQRO_PI_ACCOUNT'])['native_provider'], 'vqro_b')
        self.assertEqual(spawn['argv'][3:8], ['pi', '--provider', 'fake-base', '--session', '/native/session.jsonl'])
        self.assertTrue(any(arg.endswith('/pi_accounts/index.mjs') and arg.startswith(str(self.state)) for arg in spawn['argv']))
        self.assertEqual(self.core.value('doc/agents/terminals/r1')['launcher']['account'], descriptor)
        self.assertEqual(self.core.value('doc/agents/terminals/r1')['launcher']['argv'], ['pi'])

    def test_restore_named_pi_never_falls_back_to_shared_login_when_binding_changes(self):
        account = {'id': 'b', 'label': 'B', 'runtime': 'pi', 'kind': 'subscription',
                   'provider': 'fake-base', 'native_provider': 'vqro_b'}
        self.core.apply([{'op': 'set', 'key': 'doc/settings/accounts', 'value': {'accounts': [account]}}], 'accounts')
        descriptor = tier1.account_descriptor(self.core, account)
        for rows in ([], [{**account, 'native_provider': 'vqro_changed'}], [{**account, 'provider': 'other'}]):
            self.core.apply([{'op': 'set', 'key': 'doc/settings/accounts', 'value': {'accounts': rows}}], 'changed')
            with self.subTest(rows=rows), self.assertRaises(VqroError) as caught:
                self.restore(self.record(account=descriptor))
            self.assertIn('account b unavailable', str(caught.exception))
            self.assertEqual(caught.exception.kind, tier1.PRE_SPAWN_REFUSED)
        self.assertEqual(self.spawns(), [])

    def test_restore_missing_named_pi_plugin_is_known_pre_spawn_refusal(self):
        account = {'id': 'b', 'label': 'B', 'runtime': 'pi', 'kind': 'subscription',
                   'provider': 'fake-base', 'native_provider': 'vqro_b'}
        self.core.apply([{'op': 'set', 'key': 'doc/settings/accounts', 'value': {'accounts': [account]}}], 'accounts')
        descriptor = tier1.account_descriptor(self.core, account)
        with tempfile.TemporaryDirectory(prefix='missing-tier1-account-') as directory, \
                patch.object(tier1, 'HERE', Path(directory)), self.assertRaises(VqroError) as caught:
            self.restore(self.record(account=descriptor))
        self.assertEqual(caught.exception.kind, tier1.PRE_SPAWN_REFUSED)
        self.assertIn('account extension unavailable', str(caught.exception))
        self.assertFalse(self.spawns())

    def test_restore_absent_receive_is_warning_not_native_resume_failure(self):
        self.refuse.add('coord.grants')
        with patch.object(self.ext, 'confirm_restore', return_value={'outcome': 'resumed', 'session': self.record()['session']}):
            result = self.restore(self.record())
        self.assertEqual(result['outcome'], 'resumed')
        self.assertIn('inbox default-denied', result['problems'][0])
        self.assertEqual(self.coord_calls, [])

    def test_restore_provider_must_be_authoritatively_connected_and_synced_before_fencing(self):
        self.core.providers['private-backend'] = {'connected': True, 'synced': True}  # stale cache is not authority
        for row in (None, {'connected': False, 'synced': False}, {'connected': True, 'synced': False},
                    {'connected': False, 'synced': True}, {'connected': 1, 'synced': True}):
            self.provider_snapshot['providers'] = {} if row is None else {'private-backend': row}
            with self.subTest(row=row), self.assertRaises(VqroError) as deferred:
                self.restore(self.record())
            self.assertEqual(deferred.exception.kind, tier1.PROVIDER_NOT_READY)
            self.assertEqual(deferred.exception.data['provider'], 'private-backend')
            self.assertEqual(deferred.exception.data['epoch'], 'core-current')
            self.assertEqual(self.ext.restore_attempted, set())
            self.assertEqual(self.spawns(), [])
        self.provider_snapshot['providers'] = {'private-backend': {'connected': True, 'synced': True, 'generation': 1}}
        self.core.providers['private-backend'] = {'connected': False, 'synced': False}  # current snapshot wins
        with patch.object(self.ext, 'confirm_restore', return_value={'outcome': 'resumed', 'session': self.record()['session']}):
            self.assertEqual(self.restore(self.record())['outcome'], 'resumed')
        self.assertEqual(len(self.spawns()), 1)
        self.assertEqual(self.ext.restore_attempted, {('pi', 'native-session')})

    def test_restore_checks_source_and_same_session_after_ready_inventory_arrives(self):
        for kind in ('original', 'terminal', 'structured'):
            with self.subTest(kind=kind):
                ready_seen = False
                original = self.core.vqro.call
                resource = {'id': 'old' if kind == 'original' else 'other',
                            'kind': 'agent' if kind == 'structured' else 'terminal', 'state': 'live'}
                if kind == 'structured':
                    resource['data'] = {'agent': {'session': {'id': 'native-session'}}}
                self.core.entries['doc/agents/terminals/other'] = {'version': 1,
                    'value': {'session': {'id': 'native-session'}}}

                def arriving(method, params):
                    nonlocal ready_seen
                    if method == 'workspace.snapshot':
                        ready_seen = True
                        snapshot = original(method, params)
                        return dict(snapshot, resources=[resource])
                    if method == 'resource.list':
                        return {'resources': [resource] if ready_seen else []}
                    return original(method, params)

                with patch.object(self.core.vqro, 'call', side_effect=arriving), self.assertRaises(VqroError) as caught:
                    self.restore(self.record())
                self.assertEqual(caught.exception.kind, 'conflict')
                self.assertTrue(ready_seen)
                self.assertEqual(self.ext.restore_attempted, set())
                self.assertFalse(self.spawns())

    def test_restore_honors_live_source_in_synced_snapshot_not_another_empty_list(self):
        for kind in ('original', 'terminal', 'structured'):
            with self.subTest(kind=kind):
                original = self.core.vqro.call
                resource = {'id': 'old' if kind == 'original' else 'other',
                            'kind': 'agent' if kind == 'structured' else 'terminal', 'state': 'live'}
                if kind == 'structured':
                    resource['data'] = {'agent': {'session': {'id': 'native-session'}}}
                self.core.entries['doc/agents/terminals/other'] = {'version': 1,
                    'value': {'session': {'id': 'native-session'}}}

                def coherent(method, params):
                    if method == 'workspace.snapshot':
                        return dict(original(method, params), resources=[resource])
                    if method == 'resource.list':
                        return {'resources': []}
                    return original(method, params)

                with patch.object(self.core.vqro, 'call', side_effect=coherent), \
                        patch.object(self.ext, 'confirm_restore', return_value={'outcome': 'resumed'}), \
                        self.assertRaises(VqroError) as caught:
                    self.restore(self.record())
                self.assertEqual(caught.exception.kind, 'conflict')
                self.assertFalse(self.spawns())
                self.assertEqual(self.ext.restore_attempted, set())

    def test_windows_restore_refuses_before_any_record_read_or_spawn(self):
        self.core.calls.clear()
        with patch.object(tier1.sys, 'platform', 'win32'), self.assertRaises(VqroError) as caught:
            self.ext.restore({'view': 'term-old', 'record': self.record()})
        self.assertEqual(caught.exception.kind, tier1.PRE_SPAWN_REFUSED)
        self.assertEqual(str(caught.exception), 'tier-1 restore is not supported on Windows yet')
        self.assertEqual(self.core.calls, [])
        self.assertEqual(self.ext.restore_attempted, set())

    def test_windows_has_no_resume_registration_or_launch_reservation(self):
        self.core.handlers.pop('tier1.restore')  # the fixture was initially constructed on this test host
        self.record_launch.reset_mock()
        with patch.object(tier1.sys, 'platform', 'win32'):
            tier1.Tier1(self.core)
            self.assertNotIn('tier1.restore', self.core.handlers)
            self.launch('pi')  # ordinary explicit initial launches remain unchanged
        self.record_launch.assert_not_called()
        self.assertEqual(len(self.spawns()), 1)
        self.assertTrue('tier1.pi' in self.core.handlers and 'tier1.claude' in self.core.handlers)

    def test_restore_provider_snapshot_unavailable_does_not_dispatch_or_fence_and_can_retry(self):
        for kind in ('unavailable', 'timeout', 'indeterminate'):
            self.snapshot_error = VqroError('snapshot unavailable', kind)
            with self.subTest(kind=kind), self.assertRaises(VqroError) as deferred:
                self.restore(self.record())
            self.assertEqual(deferred.exception.kind, tier1.PROVIDER_NOT_READY)
            self.assertEqual(deferred.exception.data,
                             {'provider': 'private-backend', 'epoch': None, 'connected': False, 'synced': False})
            self.assertEqual(self.ext.restore_attempted, set())
            self.assertEqual(self.spawns(), [])
        self.snapshot_error = None
        with patch.object(self.ext, 'confirm_restore', return_value={'outcome': 'resumed', 'session': self.record()['session']}):
            self.assertEqual(self.restore(self.record())['outcome'], 'resumed')
        self.assertEqual(len(self.spawns()), 1)

    def test_restore_provider_snapshot_must_match_current_epoch_when_known(self):
        for epoch in ('previous-core', None):
            self.provider_snapshot['epoch'] = epoch
            with self.subTest(epoch=epoch), self.assertRaises(VqroError) as deferred:
                self.restore(self.record())
            self.assertEqual(deferred.exception.kind, tier1.PROVIDER_NOT_READY)
            self.assertEqual(deferred.exception.data['epoch'], epoch)
            self.assertEqual(self.ext.restore_attempted, set())
        self.assertEqual(self.spawns(), [])
        self.provider_snapshot['epoch'] = self.core.epoch
        with patch.object(self.ext, 'confirm_restore', return_value={'outcome': 'resumed', 'session': self.record()['session']}):
            self.assertEqual(self.restore(self.record())['outcome'], 'resumed')
        self.assertEqual(len(self.spawns()), 1)

    def test_restore_both_helper_marker_collisions_after_dispatch_are_indeterminate_and_fenced(self):
        original = self.core.call
        for marker in (tier1.PRE_SPAWN_REFUSED, tier1.PROVIDER_NOT_READY):
            def call(method, params):
                if method == 'resource.spawn':
                    self.core.calls.append((method, params))
                    raise VqroError('colliding provider reply after dispatch', marker)
                return original(method, params)
            record = self.record(session={'id': marker, 'cwd': '/project', 'file': '/session.jsonl'})
            self.provider_snapshot['providers'] = {'private-backend': {'connected': True, 'synced': True, 'generation': 1}}
            with self.subTest(marker=marker), patch.object(self.core, 'call', side_effect=call):
                with self.assertRaises(VqroError) as uncertain:
                    self.restore(record)
                self.assertEqual(uncertain.exception.kind, 'indeterminate')
                self.assertEqual(uncertain.exception.data['native_kind'], marker)
                self.provider_snapshot['providers'] = {}  # not-ready cannot erase an already uncertain dispatch
                with self.assertRaises(VqroError) as repeated:
                    self.restore(record)
                self.assertEqual(repeated.exception.kind, 'conflict')
        self.assertEqual(len(self.spawns()), 2, 'one dispatch per session; neither marker authorizes replay')

    def test_initial_launch_does_not_use_restore_provider_readiness(self):
        self.provider_snapshot['providers'] = {}
        self.launch('pi')
        self.assertEqual(len(self.spawns()), 1)
        self.assertFalse(any(method == 'workspace.snapshot' for method, _ in self.core.calls))

    def test_restore_missing_hook_is_explicit_pre_spawn_refusal(self):
        with patch.object(tier1, 'find_hook', return_value=None), self.assertRaises(VqroError) as caught:
            self.restore(self.record('claude'))
        self.assertEqual(caught.exception.kind, tier1.PRE_SPAWN_REFUSED)
        self.assertEqual(self.spawns(), [])

    def test_restore_preparation_errors_prove_no_spawn_but_initial_launch_errors_unchanged(self):
        for error in (VqroError('preparation unavailable', 'unavailable'), OSError('cannot write private settings'),
                      ValueError('bad declaration'), KeyError('pull')):
            with self.subTest(error=error), patch.object(self.ext, 'prepare_spawn', side_effect=error):
                with self.assertRaises(VqroError) as refused:
                    self.ext.spawn('pi', ['pi'], {}, '/project', None, restoring=True)
                self.assertEqual(refused.exception.kind, tier1.PRE_SPAWN_REFUSED)
                with self.assertRaises(type(error)) as initial:
                    self.ext.spawn('pi', ['pi'], {}, '/project', None)
                self.assertIs(initial.exception, error)
        self.assertEqual(self.spawns(), [])

    def test_restore_spawn_error_is_never_relabelled_as_pre_effect_refusal(self):
        original = self.core.call
        for kind in ('unavailable', 'timeout', 'indeterminate'):
            error = VqroError('spawn reply unknown', kind)
            def call(method, params):
                if method == 'resource.spawn':
                    self.core.calls.append((method, params))
                    raise error
                return original(method, params)
            record = self.record(session={'id': kind, 'cwd': '/project', 'file': '/session.jsonl'})
            with self.subTest(kind=kind), patch.object(self.core, 'call', side_effect=call):
                with self.assertRaises(VqroError) as caught:
                    self.restore(record)
                self.assertIs(caught.exception, error)
                self.assertEqual(caught.exception.kind, kind)
                with self.assertRaises(VqroError) as repeated:
                    self.restore(record)
                self.assertEqual(repeated.exception.kind, 'conflict')
        self.assertEqual(len(self.spawns()), 3, 'one uncertain dispatch per session, no replay')

    def test_restore_post_spawn_declaration_failure_remains_unknown(self):
        with patch.object(self.core, 'apply', side_effect=VqroError('declaration reply lost', 'unavailable')), \
                patch.object(self.ext, 'confirm_restore', return_value={'outcome': 'unknown'}):
            result = self.restore(self.record())
        self.assertEqual(result['outcome'], 'unknown')
        self.assertEqual(result['resource'], 'r1')
        self.assertEqual(len(self.spawns()), 1)

    def test_grant_failure_does_not_resume_initial_inbox(self):
        self.refuse.add('coord.grants')
        self.launch('pi')
        self.assertFalse(any(name == 'coord.scope' for name, _ in self.coord_calls))

    def test_sweep_removes_settings_files_of_ended_launches_only(self):
        folder = tier1.state_dir()
        live, ended, fresh = (folder / f"claude-{n}.json" for n in ("live", "ended", "fresh"))
        for path in (live, ended, fresh):
            path.write_text("{}")
        old = time.time() - 120
        os.utime(live, (old, old))
        os.utime(ended, (old, old))
        self.core.resources["r5"] = {"id": "r5", "state": "live"}
        self.core.entries["doc/agents/terminals/r5"] = {"value": {"launch": "live"}, "version": 1}
        self.ext.sweep()
        self.assertTrue(live.exists(), "a live terminal's settings stay")
        self.assertFalse(ended.exists(), "an ended launch's settings go")
        self.assertTrue(fresh.exists(), "a launch whose declaration is not recorded yet keeps its file")


class FakeLink:
    def __init__(self, rows, entries):
        self.rows, self.entries, self.calls = rows, entries, []

    def call(self, method, params):
        self.calls.append(method)
        if method == "resource.list":
            return {"resources": self.rows}
        return self.entries.get(params["key"])

    def close(self):
        pass


class WrapperTests(unittest.TestCase):
    def test_resolves_its_terminal_once_declared_and_granted(self):
        link = FakeLink([{"id": "r9", "name": "claude-abc"}, {"id": "r7", "name": "pi-zzz"}],
                        {"doc/agents/terminals/r9": {"value": {"launch": "abc"}}, "doc/agents/grants/tier1-r9": {"value": {}}})
        self.assertEqual(tier1_run.resolve(link, "abc"), "r9")

    def test_a_missing_grant_or_other_nonce_times_out(self):
        with patch.object(tier1_run, "DEADLINE_S", 0.3):
            link = FakeLink([{"id": "r9", "name": "claude-abc"}], {"doc/agents/terminals/r9": {"value": {"launch": "abc"}}})
            self.assertIsNone(tier1_run.resolve(link, "abc"))
            link = FakeLink([{"id": "r9", "name": "claude-abc"}],
                            {"doc/agents/terminals/r9": {"value": {"launch": "other"}}, "doc/agents/grants/tier1-r9": {"value": {}}})
            self.assertIsNone(tier1_run.resolve(link, "abc"))

    def test_exec_gets_the_agent_and_drops_the_nonce(self):
        link = FakeLink([{"id": "r9", "name": "pi-abc"}],
                        {"doc/agents/terminals/r9": {"value": {"launch": "abc"}}, "doc/agents/grants/tier1-r9": {"value": {}}})
        with patch.dict(os.environ, {"VQRO_TIER1_LAUNCH": "abc", "VQRO_SOCKET": "/x"}), \
                patch.object(tier1_run, "Core", return_value=link), patch.object(tier1_run.os, "execvpe") as execvpe:
            tier1_run.main(["--", "pi", "-e", "plugin.ts"])
        program, argv, env = execvpe.call_args[0]
        self.assertEqual((program, argv), ("pi", ["pi", "-e", "plugin.ts"]))
        self.assertEqual(env["VQRO_AGENT"], "r9")
        self.assertNotIn("VQRO_TIER1_LAUNCH", env)

    def test_restore_reports_native_endpoint_without_receive_authority(self):
        link = FakeLink([{'id': 'r9', 'name': 'pi-abc'}], {'doc/agents/terminals/r9': {'value': {'launch': 'abc'}}})
        self.assertEqual(tier1_run.resolve(link, 'abc', require_grant=False), 'r9')
        with patch.dict(os.environ, {'VQRO_TIER1_LAUNCH': 'abc', 'VQRO_SOCKET': '/x', 'VQRO_TIER1_RESTORE': '1'}), \
                patch.object(tier1_run, 'verify_bundle', return_value={'v': 1, 'launch': 'abc', 'bundle_sha256': '0' * 64}), \
                patch.object(tier1_run, 'Core', return_value=link), patch.object(tier1_run.os, 'execvpe') as execute:
            tier1_run.main(['--', 'pi', '--session', '/native/session.jsonl'])
        self.assertEqual(execute.call_args[0][2]['VQRO_AGENT'], 'r9')
        self.assertNotIn('VQRO_TIER1_RESTORE', execute.call_args[0][2])

    def test_never_blocks_the_human_when_the_core_is_away(self):
        with patch.dict(os.environ, {"VQRO_TIER1_LAUNCH": "abc", "VQRO_SOCKET": "/nonexistent", "VQRO_AGENT": "stale-endpoint"}), \
                patch.object(tier1_run.os, "execvpe") as execvpe, patch("sys.stderr"):
            tier1_run.main(["--", "claude"])
        self.assertNotIn("VQRO_AGENT", execvpe.call_args[0][2])


if __name__ == "__main__":
    unittest.main()
