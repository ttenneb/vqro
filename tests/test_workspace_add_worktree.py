"""Already displayed worktrees cannot be added a second time, including aliases and stale scans."""
import copy
import unittest
from unittest import mock

from test_workspace_tabs import VqroError
import test_workspace_tree as tree


class WorkspaceAddWorktree(unittest.TestCase):
    setUp = tree.WorkspaceTree.setUp
    git = tree.WorkspaceTree.git
    scan = tree.WorkspaceTree.scan

    def test_listed_worktree_is_refused_before_mkdir_or_list_mutation(self):
        self.scan(self.repo)
        alias = self.root / "alias"
        alias.symlink_to(self.node, target_is_directory=True)
        for path in (self.node, alias):
            before = copy.deepcopy(self.core.entries)
            with mock.patch("os.mkdir") as mkdir:
                with self.assertRaises(VqroError) as error:
                    self.core.handlers["workspaces.add"]({"path": str(path)})
            self.assertEqual(error.exception.kind, "conflict")
            refusal = error.exception
            self.assertEqual(str(refusal), "already listed as a worktree of coop — nothing added")
            self.assertEqual(set(refusal.data), {"impact", "next", "confirm_args", "kind", "outcome"})
            self.assertEqual(refusal.data['outcome'], 'rejected')
            self.assertEqual(refusal.data['next']['argv'][:3], ['vqro','run','workspaces.open'])
            self.assertIsNone(refusal.data["confirm_args"])
            self.assertEqual(str(refusal).count("next:"), 0)
            self.assertNotIn("\n", str(refusal))
            self.assertEqual(before, self.core.entries)
            mkdir.assert_not_called()
        self.assertIn("already listed", self.core.titles["workspaces.add"])

    def test_fresh_list_not_timer_projection_controls_refusal(self):
        self.scan()
        self.core.apply([{"op": "set", "key": self.ws["LIST"],
                          "value": {"items": [{"path": str(self.repo)}]}}], "new owner")
        with self.assertRaises(VqroError):
            self.core.handlers["workspaces.add"]({"path": str(self.models)})

    def test_standalone_worktree_can_still_be_added(self):
        self.core.handlers["workspaces.add"]({"path": str(self.node)})
        self.assertEqual(self.core.value(self.ws["LIST"]), {"items": [{"path": str(self.node)}]})

    def test_new_worktree_is_detected_without_waiting_for_scan(self):
        self.scan(self.repo)
        third = self.root / "third"
        self.git("worktree", "add", "-q", "-b", "third", str(third))
        with self.assertRaises(VqroError):
            self.core.handlers["workspaces.add"]({"path": str(third)})


if __name__ == "__main__":
    unittest.main()
