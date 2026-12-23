import json
import os
import subprocess
import tempfile
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

EXT = Path(os.environ.get("VQRO_TEST_EXTENSIONS_DIR", Path(__file__).resolve().parents[1] / "extensions"))
sys.path.insert(0, str(EXT))
from pi import Pi, DEFAULTS, EXTENSIONS, LEGACY, SETTINGS, default_bridge, runtimes
from vqro_ext import VqroError
from agent_fixture import FakeCore


class PiTests(unittest.TestCase):
    def setUp(self):
        self.core = FakeCore("pi")
        # Positive testing fixtures opt in explicitly; production defaults are off.
        self.core.apply([{'op': 'set', 'key': 'extension/test-unit', 'value': {'enabled': True}}], 'testing fixture opt-in')
        self.pi = Pi(self.core)

    def command(self, name, **args):
        return self.core.handlers["pi."+name](args)

    def native(self):
        return [(m, p) for m, p in self.core.calls if m == "resource.spawn"]

    def test_registered_trial_example_launches_only_the_fake_runtime(self):
        args = json.loads(self.core.titles['pi.new'].split(' Example: ', 1)[1])
        self.assertEqual(args, {'model': 'anthropic/claude-sonnet-4-5', 'account': 'normal'})
        result = self.command('new', **args)
        self.assertEqual(result['agent'], 'r2')
        self.assertEqual(len(self.native()), 1)
        self.assertEqual(self.native()[0][1]['argv'][-4:],
                         ['--provider', 'anthropic', '--model', 'claude-sonnet-4-5'])
        self.assertEqual(result['launch_selection'],
                         {'runtime': 'pi', 'source': 'provider_neutral', 'provider': 'anthropic'})

    def test_defaults_and_owned_launcher_only(self):
        self.assertEqual(self.core.value(SETTINGS), DEFAULTS)
        self.assertEqual(self.core.value("binding/pi.new")["key"], "a")
        self.assertEqual(self.core.value("menu/pi.new")["owner"], "pi")
        self.assertNotIn("agents.prompt", self.core.handlers)
        self.assertEqual(self.native(), [])

    def test_new_spawns_once_with_literal_argv_then_public_agents_show(self):
        self.core.apply([{"op": "set", "key": SETTINGS, "value": {"runtimes": [{"name": "custom", "argv": ["/node", "literal $(not-a-shell)", "--mode", "rpc"]}]}}], "settings")
        result = self.command("new", cwd="/private/project")
        self.assertEqual((result["outcome"], result["agent"]), ("observed", "r2"))
        spawn = self.native()[0][1]
        self.assertTrue(spawn["bridge"])
        self.assertEqual(spawn["argv"][:3], default_bridge())
        self.assertEqual(spawn["argv"][3:], ["--", "/node", "literal $(not-a-shell)", "--mode", "rpc"])
        self.assertRegex(spawn["env"]["VQRO_PRINCIPAL"], r"^p:[0-9a-f]{32}$")
        self.assertEqual(set(spawn["env"]), {"VQRO_PRINCIPAL"})
        self.assertEqual(spawn["cwd"], "/private/project")
        self.assertIn(("agents.show", {"resource": "r2"}), self.core.calls)
        self.assertIn(('resource.list', {'id': 'r2'}), self.core.calls)  # optional notice setup follows the observed launch
        self.assertEqual(len(self.native()), 1)

    def test_rpc_missing_assets_keep_notice_without_native_injection(self):
        self.core.info = {"socket": "/private/core.sock", "state_dir": "/private/state", "extension_token": "never-forward"}
        with tempfile.TemporaryDirectory(prefix="missing-rpc-testing-") as directory, patch("pi.EXTENSIONS", directory):
            self.command("new")
        env = self.native()[0][1]["env"]
        self.assertFalse(any(key.startswith("VQRO_TESTING_") for key in env))
        self.assertNotIn("-e", self.native()[0][1]["argv"])
        self.assertNotIn("--skill", self.native()[0][1]["argv"])
        self.assertTrue(any("installed RPC testing assets are missing" in text and "NOT VERIFIED" in text for text, _ in self.core.notices))
        self.assertNotIn("VQRO_SOCKET", env)
        self.assertNotIn("VQRO_EXTENSION_TOKEN", env)

    def test_rpc_missing_testing_asset_does_not_stop_pi_launch_and_warns_once(self):
        with tempfile.TemporaryDirectory(prefix="missing-pi-testing-") as directory, patch("pi.EXTENSIONS", directory):
            self.command("new")
            self.command("new")
        self.assertEqual(len(self.native()), 2)
        self.assertTrue(all("-e" not in params["argv"] and "--skill" not in params["argv"] for _, params in self.native()))
        notices = [text for text, style in self.core.notices if "installed RPC testing assets are missing" in text]
        self.assertEqual(len(notices), 1)
        self.assertIn("NOT VERIFIED", notices[0])

    def test_installed_testing_uses_one_bridge_field_and_only_two_selectors(self):
        self.core.apply([{"op": "set", "key": SETTINGS, "value": {"runtimes": [{"name": "pi", "argv": ["pi1"],
                         "bridge_env": {"VQRO_TESTING_SOCKET": "wrong-ambient", "VQRO_TESTING_STATE_DIR": "wrong-ambient"}}]}}], "configured spoof")
        self.core.info = {"socket": "/private/core.sock", "state_dir": "/private/state", "extension_token": "never-forward"}
        with tempfile.TemporaryDirectory(prefix="installed-rpc-testing-") as directory, patch("pi.EXTENSIONS", directory):
            root = Path(directory)
            plugin = root / "tier1/vqro-testing.ts"
            skill = root / "tier1/skills/vqro-setup-testing/SKILL.md"
            skill.parent.mkdir(parents=True)
            plugin.write_text("plugin")
            skill.write_text("skill")
            result = self.command("new")
            params = self.native()[0][1]
            self.assertEqual(params["argv"][3:6], ["--testing-plugin", str(plugin), "--"])
            self.assertNotIn("-e", params["argv"])
            self.assertNotIn("--skill", params["argv"])
            self.assertEqual({key for key in params["env"] if key.startswith("VQRO_TESTING_")},
                             {"VQRO_TESTING_SOCKET", "VQRO_TESTING_STATE_DIR"})
            self.assertNotIn("VQRO_EXTENSION_TOKEN", params["env"])
            self.assertEqual(params["env"]["VQRO_TESTING_SOCKET"], "/private/core.sock")
            self.assertEqual(params["env"]["VQRO_TESTING_STATE_DIR"], "/private/state")
            self.assertEqual(result["testing_plugin"]["state"], "unverified")  # argv alone is never loading evidence.
            self.assertIs(self.core.value('doc/agent-restore/views/agents-r2')['testing_enabled'], True)
            self.assertEqual(len(self.native()), 1)
            self.core.info = {}
            self.command("new")
            unbound = self.native()[1][1]
            self.assertNotIn("--testing-plugin", unbound["argv"])
            self.assertFalse(any(key.startswith("VQRO_TESTING_") for key in unbound["env"]))
            self.assertIs(self.core.value('doc/agent-restore/views/agents-r4')['testing_enabled'], False)
            self.assertEqual(len(self.native()), 2, "each request launches once, never retries a downgrade")
            self.core.info = {"socket": "/private/core.sock", "state_dir": "/private/state"}
            host_launcher = ["py", "-3", "-I", str(root / "pi_bridge/launch.py")]
            self.core.apply([{"op": "set", "key": SETTINGS, "value": {"runtimes": [{"name": "host", "argv": ["pi"], "bridge_argv": host_launcher}]}}], "host interpreter")
            self.command("new")
            self.assertEqual(self.native()[2][1]["argv"][:6], [*host_launcher, "--testing-plugin", str(plugin)])
            self.assertEqual(len(self.native()), 3)

    def test_new_testing_uses_fresh_global_declaration_not_cached_selection(self):
        call = self.core.call
        self.core.info = {'socket': 'private.sock', 'state_dir': '/private/state'}
        for global_on in (False, True, False):
            with self.subTest(global_on=global_on):
                def fresh(method, args):
                    if method == 'workspace.get' and args.get('key') == 'extension/test-unit':
                        return {'version': 1, 'value': {'enabled': global_on}}
                    return call(method, args)
                def selected(_ext, _root, _launcher, _default, env):
                    return ['--testing-plugin', '/installed/testing.ts'], dict(env,
                        VQRO_TESTING_SOCKET='private.sock', VQRO_TESTING_STATE_DIR='/private/state')
                with patch.object(self.core, 'call', side_effect=fresh), patch('pi.rpc_testing_launch', side_effect=selected) as select:
                    result = self.command('new')
                params = self.native()[-1][1]
                self.assertEqual('--testing-plugin' in params['argv'], global_on)
                self.assertEqual(any(key.startswith('VQRO_TESTING_') for key in params['env']), global_on)
                self.assertEqual(select.call_count, int(global_on))
                saved = self.core.value('doc/agent-restore/views/agents-' + result['agent'])
                self.assertIs(saved['testing_enabled'], global_on)
                if not global_on:
                    self.assertNotIn('testing_plugin', result)

    def test_testing_toggle_during_shared_placement_handoff_refuses_before_spawn(self):
        import agent_launch
        original = agent_launch.prepare_placement
        def handoff(ext, choices):
            result = original(ext, choices)
            self.core.apply([{'op': 'set', 'key': 'extension/test-unit', 'value': {'enabled': False}}], 'off at handoff')
            return result
        with patch('pi.rpc_testing_launch', side_effect=lambda _ext, _root, _launcher, _default, env:
                   (['--testing-plugin', '/installed/testing.ts'], dict(env, VQRO_TESTING_SOCKET='private'))), patch(
                'agent_launch.prepare_placement', side_effect=handoff), self.assertRaisesRegex(VqroError, 'Testing settings changed'):
            self.command('new')
        self.assertEqual(self.native(), [])

    def test_testing_flag_read_failure_refuses_before_any_native_launch(self):
        call = self.core.call
        def unavailable(method, args):
            if method == 'workspace.get' and args.get('key') == 'extension/test-unit':
                raise VqroError('current testing declaration unavailable', 'disconnected')
            return call(method, args)
        with patch.object(self.core, 'call', side_effect=unavailable), self.assertRaises(VqroError):
            self.command('new')
        self.assertEqual(self.native(), [])

    def test_testing_notice_cannot_unload_dispatched_hooks_or_undo_an_observed_resume(self):
        from pi_testing import restore_notice
        self.core.apply([{'op': 'set', 'key': 'extension/test-unit', 'value': {'enabled': False}}], 'off after dispatch')
        requested = {'argv': ['bridge', '--testing-plugin', '/installed/plugin.ts', '--', 'pi']}
        self.assertIsNone(restore_notice(self.core, {'testing_enabled': True}, requested))
        self.assertIsNone(restore_notice(self.core, {'testing_enabled': True}), 'recovery without argv cannot claim hooks were dropped')
        with patch.object(self.core, 'call', side_effect=VqroError('lost presentation read', 'disconnected')):
            self.assertIsNone(restore_notice(self.core, {'testing_enabled': True}, {'argv': ['bridge', '--', 'pi']}))

    def test_three_testing_extensions_are_off_in_fresh_defaults(self):
        specs = {row['name']: row for row in json.loads((Path(EXTENSIONS) / 'defaults.json').read_text())['extensions']}
        for name in ('test-unit', 'test-integration', 'test-perf'):
            with self.subTest(name=name):
                self.assertIs(specs[name].get('enabled', True), False)
        for name in ('pi', 'agents', 'agent-restore', 'accounts', 'session-observer'):
            self.assertIs(specs[name].get('enabled', True), True)

    def test_new_uses_only_scoped_reads_even_for_source_cwd(self):
        self.core.resources["r88"]={"id":"r88","cwd":"/private/source"}
        with patch.object(self.core,"fresh",side_effect=AssertionError("full snapshot is not a scoped launch read")):
            self.command("new",context={"resource":"r88"})
        self.assertIn(("workspace.get",{"key":SETTINGS}),self.core.calls)
        self.assertIn(("resource.list",{"id":"r88"}),self.core.calls)
        self.assertNotIn(("resource.list",{"host":"r1"}),self.core.calls, 'launch waits on its resource event cache')
        self.assertEqual(self.native()[0][1]["cwd"],"/private/source")

    def test_event_cache_wait_does_not_poll_or_repeat_spawn(self):
        original=self.core.call;reads=[]
        def call(method,params):
            if method=="resource.list" and "host" in params:
                reads.append(params)
                if len(reads)==1:raise VqroError("busy","overloaded")
            return original(method,params)
        with patch.object(self.core,"call",side_effect=call):
            result=self.command("new")
        self.assertEqual(result["agent"],"r2");self.assertEqual(len(reads),0);self.assertEqual(len(self.native()),1)

    def test_unavailable_status_poll_does_not_skip_setup_for_cached_registration(self):
        original=self.core.call
        def call(method,params):
            if method=="resource.list" and "host" in params:raise VqroError("busy","overloaded")
            return original(method,params)
        with patch.object(self.core,"call",side_effect=call):
            result=self.command("new")
        self.assertEqual((result["outcome"],result["host"],result["ready"]),("observed","r1",True))
        self.assertEqual(len(self.native()),1)
        self.assertTrue(result['request_route']['confirmed'])

    def test_post_spawn_ui_failure_preserves_host_and_agent_result(self):
        original=self.core.invoke
        def invoke(name,args=None):
            if name=="agents.show":raise VqroError("busy","overloaded")
            return original(name,args)
        with patch.object(self.core,"invoke",side_effect=invoke):
            result=self.command("new")
        self.assertEqual((result["outcome"],result["host"],result["agent"]),("observed","r1","r2"))
        self.assertIn(("tabs.show",{"resource":"r1"}),self.core.calls);self.assertEqual(len(self.native()),1)

    def test_default_does_not_infer_bridge_host_from_core_platform(self):
        with patch("pi.sys.platform", "win32"):
            self.assertEqual(default_bridge(), ["python3", "-I", str(Path(EXTENSIONS)/"pi_bridge"/"launch.py")])
        value = {"runtimes": [{"name": "windows host", "argv": ["pi1"], "bridge_argv": ["py", "-3", "-m", "pi_bridge"]}]}
        self.assertEqual(runtimes(value)[0]["bridge_argv"], ["py", "-3", "-m", "pi_bridge"])

    @unittest.skipIf(sys.platform == "win32", "bridge stand-in uses a POSIX shebang; native exe launch has separate controls")
    def test_default_bridge_never_imports_project_or_pythonpath_shadow_modules(self):
        for shadow in ("uuid.py", "queue.py", "pi_bridge/__init__.py"):
            with self.subTest(shadow=shadow), tempfile.TemporaryDirectory(prefix="bridge-import-") as project:
                source=Path(project)/shadow;source.parent.mkdir(parents=True,exist_ok=True)
                source.write_text("open('shadow-executed','w').write('bad')\nraise SystemExit('project module executed')\n")
                binary=Path(project)/"bin"/"vqro-bridge-pi";binary.parent.mkdir();binary.write_text("#!/bin/sh\nexit 0\n");binary.chmod(0o755)
                env={"HOME":project,"PATH":str(binary.parent),"PYTHONPATH":os.pathsep.join([project,EXTENSIONS])}
                result=subprocess.run([sys.executable,*default_bridge()[1:],"--help"],cwd=project,env=env,capture_output=True,text=True,timeout=5)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertFalse((Path(project)/"shadow-executed").exists())

    def test_invalid_host_launcher_is_rejected_before_spawn(self):
        for extra in ({"bridge_argv": "python -m pi_bridge"}, {"bridge_env": {"PYTHONPATH": None}}):
            with self.assertRaises(VqroError):
                runtimes({"runtimes": [{"name": "bad", "argv": ["pi1"], **extra}]})
        self.assertEqual(self.native(), [])

    def test_bridge_interpreter_is_resolved_on_terminal_host(self):
        self.command("new")
        self.assertEqual(self.native()[0][1]["argv"][0], "python3")

    def test_configured_host_launcher_and_environment_are_literal(self):
        self.core.apply([{"op": "set", "key": SETTINGS, "value": {"runtimes": [{"name": "remote", "argv": ["pi-host", "--mode", "rpc"],
            "bridge_argv": ["/Host Tools/python", "-m", "pi_bridge"], "bridge_env": {"PYTHONPATH": "/Host Modules"}}]}}], "host")
        self.command("new")
        spawn = self.native()[0][1]
        self.assertEqual(spawn["argv"], ["/Host Tools/python", "-m", "pi_bridge", "--", "pi-host", "--mode", "rpc"])
        self.assertEqual(spawn["env"]["PYTHONPATH"], "/Host Modules")
        self.assertRegex(spawn["env"]["VQRO_PRINCIPAL"], r"^p:[0-9a-f]{32}$")

    def test_custom_host_launcher_does_not_inject_core_module_path(self):
        self.core.apply([{"op": "set", "key": SETTINGS, "value": {"runtimes": [{"name": "host", "argv": ["pi-host"],
            "bridge_argv": ["vqro-bridge-pi"]}]}}], "host")
        self.command("new")
        self.assertEqual(set(self.native()[0][1]["env"]), {"VQRO_PRINCIPAL"})

    def test_multiple_launches_name_the_bridge_not_the_interpreter(self):
        self.command("new")
        self.command("new")
        spawns = [params for method, params in self.native() if method == "resource.spawn"]
        self.assertEqual(len(spawns), 2)
        self.assertNotEqual(spawns[0]["env"]["VQRO_PRINCIPAL"],spawns[1]["env"]["VQRO_PRINCIPAL"])
        self.assertTrue(all(params["name"].startswith("pi-bridge-") for params in spawns))
        self.assertNotEqual(spawns[0]["name"], spawns[1]["name"])

    def test_agents_disabled_falls_back_to_real_terminal_without_respawning(self):
        self.core.fail_agents = True
        result = self.command("new")
        self.assertEqual(result["outcome"], "observed")
        self.assertIn(("tabs.show", {"resource": "r1"}), self.core.calls)
        self.assertEqual(len(self.native()), 1)

    def test_runtime_picker_does_not_spawn_before_selection(self):
        self.core.apply([{"op": "set", "key": SETTINGS, "value": {"runtimes": [{"name": "one", "argv": ["/one"]}, {"name": "two", "argv": ["/two"]}]}}], "settings")
        result = self.command("new", context={"layout":"main"})
        self.assertEqual(result["client"]["popup"]["view"], "pi-runtimes")
        self.assertEqual(self.native(), [])
        self.command("new", runtime="two")
        self.assertEqual(self.native()[0][1]["argv"][-1], "/two")

    def test_late_agent_retains_observed_terminal_and_never_repeats_spawn(self):
        self.core.make_agent = False
        self.core.command_deadline = lambda **_: time.monotonic() + 5
        result = self.command("new")
        self.assertFalse(result["ready"])
        self.assertEqual(result["outcome"], "observed")
        self.assertEqual(len(self.native()), 1)

    def test_migration_copies_legacy_runtime_once_and_preserves_source(self):
        core = FakeCore("pi")
        old = {"runtimes": [{"name": "saved", "argv": ["/saved"]}], "other": "preserve"}
        core.apply([{"op": "set", "key": LEGACY, "value": old}], "legacy")
        Pi(core)
        self.assertEqual(core.value(SETTINGS), {"runtimes": old["runtimes"]})
        self.assertEqual(core.value(LEGACY), old)
        core.contributed = False
        core.apply([{"op": "set", "key": LEGACY, "value": DEFAULTS}], "legacy changed")
        Pi(core)
        self.assertEqual(core.value(SETTINGS)["runtimes"][0]["name"], "saved")

    def test_existing_destination_is_never_overwritten(self):
        core = FakeCore("pi")
        core.apply([{"op": "set", "key": SETTINGS, "value": {"runtimes": [{"name": "new", "argv": ["/new"]}]}},
                    {"op": "set", "key": LEGACY, "value": DEFAULTS}], "existing")
        Pi(core)
        self.assertEqual(core.value(SETTINGS)["runtimes"][0]["name"], "new")

    def test_configuration_validates_before_write_or_launch(self):
        for value in ({}, {"runtimes": []}, {"runtimes": [{"name": "x", "argv": "shell string"}]},
                      {"runtimes": [{"name": "x", "argv": ["ok"]}, {"name": "x", "argv": ["again"]}]}):
            with self.assertRaises(VqroError):
                runtimes(value)
        before = self.core.value(SETTINGS)
        with self.assertRaises(VqroError):
            self.command("configure", text="not JSON")
        self.assertEqual(self.core.value(SETTINGS), before)
        self.command("configure", text='[{"name":"fake","argv":["/python","fixture"]}]')
        self.assertEqual(self.core.value(SETTINGS)["runtimes"][0]["name"], "fake")
        self.assertEqual(self.native(), [])


if __name__ == "__main__":
    unittest.main()
