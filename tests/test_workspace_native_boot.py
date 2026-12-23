"""The real-Pi audit distinguishes RPC ownership from harmless metadata execs, without native runs."""
import unittest

from e2e_workspace_materialize import native_boot


class NativeBootAudit(unittest.TestCase):
    def setUp(self):
        self.rpc = {"pid": 7, "argv": ["/usr/bin/node", "/private/cli.js", "--mode", "rpc"]}
        self.version = {"pid": 8, "argv": [*self.rpc["argv"], "--version"]}

    def test_one_rpc_child_is_selected_while_version_probe_is_still_alive(self):
        self.assertEqual(native_boot([self.rpc, self.version], ["7", "8"]), (self.rpc, [self.version]))

    def test_completed_version_probe_is_still_evidence_not_a_second_rpc_launch(self):
        self.assertEqual(native_boot([self.rpc, self.version], ["7"]), (self.rpc, [self.version]))

    def test_extra_rpc_exec_is_rejected_even_if_it_already_exited(self):
        duplicate = dict(self.rpc, pid=9)
        with self.assertRaises(AssertionError):
            native_boot([self.rpc, duplicate, self.version], ["7"])

    def test_rpc_boot_must_match_a_live_bridge_child(self):
        with self.assertRaises(AssertionError):
            native_boot([self.rpc, self.version], ["8"])

    def test_unknown_exec_is_not_accepted_as_a_version_probe_or_rpc(self):
        unknown = {"pid": 9, "argv": ["/usr/bin/node", "/private/cli.js", "--help"]}
        for boots in ([self.rpc, unknown], [unknown]):
            with self.subTest(boots=boots), self.assertRaises(AssertionError):
                native_boot(boots, ["7", "9"])

    def test_version_probes_alone_are_not_a_real_rpc_launch(self):
        with self.assertRaises(AssertionError):
            native_boot([self.version], ["8"])


if __name__ == "__main__":
    unittest.main()
