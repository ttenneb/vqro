"""Renamed command spellings are the same handlers, never a replay/forwarding provider."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

EXT = Path(os.environ.get("VQRO_TEST_EXTENSIONS_DIR", Path(__file__).resolve().parents[1] / "extensions"))
sys.path.insert(0, str(EXT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_fixture import FakeCore
from test_coordination_service import FakeExtension
from coordination import CoordinationService
import restore
import tier1


class BundledNameCommandsTests(unittest.TestCase):
    def test_saved_tier1_keymap_and_canonical_command_share_one_launch_handler(self):
        ext=FakeCore("tier1")
        with patch.object(tier1.Tier1,"sweep"):
            launcher=tier1.Tier1(ext)
        binding={"key":"a","command":"tier1.claude"}
        for suffix in ("claude","pi", *([] if sys.platform=="win32" else ["restore"])):
            self.assertIs(ext.handlers["tier1."+suffix],ext.handlers["terminal-agents."+suffix])
        with patch.object(launcher,"launch",return_value={"accepted":"fixture-only"}) as launch:
            self.assertEqual(ext.handlers[binding["command"]]({"cwd":"fixture"}),{"accepted":"fixture-only"})
            self.assertEqual(ext.handlers["terminal-agents.claude"]({"cwd":"fixture"}),{"accepted":"fixture-only"})
            self.assertEqual(launch.call_count,2,"one call per explicit invocation, no retry/forwarder")

    def test_coordination_aliases_use_the_same_core_callback_proof_and_route(self):
        ext=FakeExtension();service=CoordinationService(ext,defer_bootstrap=True)
        self.addCleanup(service.pool.shutdown,wait=True)
        service.engine=type("Engine",(),{})()
        proof={"principal":"p:fixture","actor":"p:fixture","author":"client:fixture:7","caller":"client:fixture:7"}
        with patch.object(service,"resources",return_value={}),patch.object(service,"route",return_value={"fixture":True}) as route:
            for prefix in ("coord.","coordination."):
                self.assertEqual(service.handle("command.invoke",{"name":prefix+"scope","args":{"action":"inspect"},**proof}),{"fixture":True})
            self.assertEqual(route.call_args_list[0],route.call_args_list[1])
            self.assertEqual(route.call_args.args[2]["principal"],"p:fixture")

    def test_shell_restore_saved_command_and_new_command_are_same_toggle(self):
        ext=FakeCore("restore")
        ext.run=lambda:None
        with patch.object(restore,"Extension",return_value=ext),patch.object(restore,"Records"),patch.object(restore,"Restore"),patch.object(restore.threading.Thread,"start"):
            restore.main()
        self.assertIs(ext.handlers["restore.toggle"],ext.handlers["shell-restore.toggle"])
        ext.handlers["restore.toggle"]({})
        self.assertFalse(ext.value(restore.SETTINGS)["enabled"])
        ext.handlers["shell-restore.toggle"]({})
        self.assertTrue(ext.value(restore.SETTINGS)["enabled"])


if __name__ == "__main__":
    unittest.main()
