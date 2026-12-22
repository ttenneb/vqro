"""Removal authority on a private real repository with three linked checkouts."""
import copy
import unittest

from test_workspace_tabs import VqroError
import test_workspace_tree as tree


class WorkspaceRemove(unittest.TestCase):
    setUp = tree.WorkspaceTree.setUp
    git = tree.WorkspaceTree.git
    scan = tree.WorkspaceTree.scan

    def layouts(self, *paths):
        for i, path in enumerate(paths):
            name = self.ws["layout_name"](str(path))
            self.core.apply([
                {"op": "set", "key": f"view/v{i}", "value": {"kind": "terminal", "resource": f"r{i}"}},
                {"op": "set", "key": f"layout/{name}", "value": {"tabs": [
                    {"title": path.name, "node": {"view": f"v{i}"}}], "active": 0}},
                {"op": "set", "key": f"doc/layout/{name}", "value": {"cwd": str(path)}}], "fixture")

    def remove(self, path, **args):
        return self.core.handlers["workspaces.remove"]({"path": str(path), **args})

    def test_duplicate_removal_preserves_repo_and_all_three_worktree_layouts(self):
        third = self.root / "coop-third"
        self.git("worktree", "add", "-q", "-b", "third", str(third))
        self.scan(self.repo, self.node)
        self.layouts(self.repo, self.node, self.models, third)
        before = copy.deepcopy(self.core.entries)
        self.remove(self.node)
        for key, value in before.items():
            if key.startswith(("layout/", "doc/layout/", "view/")):
                self.assertEqual(self.core.entries.get(key), value, key)
        self.assertEqual(self.core.value(self.ws["LIST"])["items"], [
            {"path": str(self.repo), "name": "Saved " + self.repo.name}])

    def test_primary_repo_requires_confirmation_and_cancel_is_default(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        before = copy.deepcopy(self.core.entries)
        result = self.remove(self.repo)
        self.assertEqual(result["client"]["popup"]["view"], self.ws["REMOVE_CONFIRM"])
        self.assertEqual(self.core.entries, before)
        popup = self.core.live[self.ws["REMOVE_CONFIRM"]]
        self.assertIn("Remove coop and the tabs of its 2 worktrees (3 tabs)?", popup["items"][0]["text"])
        self.assertNotIn("layouts", popup["items"][0]["text"])
        self.assertEqual(popup["items"][-1]["text"], "Remove")
        self.assertIn("Programs keep running", popup["items"][0]["text"])
        cancel, confirm = popup["items"][1:]
        self.assertEqual(cancel["text"], "Cancel")
        self.core.handlers[cancel["command"]](cancel["args"])
        self.assertEqual(self.core.entries, before)
        self.core.handlers[confirm["command"]](confirm["args"])
        for path in (self.repo, self.node, self.models):
            self.assertIsNone(self.core.value("layout/" + self.ws["layout_name"](str(path))))
        self.assertEqual(self.core.calls, [])

    def test_standalone_linked_worktree_confirms_before_removing_siblings(self):
        self.scan(self.node)
        self.layouts(self.repo, self.node, self.models)
        self.remove(self.node)
        popup = self.core.live[self.ws["REMOVE_CONFIRM"]]
        self.assertIn("2 worktrees (3 tabs)", popup["items"][0]["text"])
        for path in (self.repo, self.node, self.models):
            self.assertIsNotNone(self.core.value("layout/" + self.ws["layout_name"](str(path))))
        self.core.handlers["workspaces.remove"](popup["items"][-1]["args"])
        for path in (self.repo, self.node, self.models):
            self.assertIsNone(self.core.value("layout/" + self.ws["layout_name"](str(path))))

    def test_primary_repo_script_confirmation(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        self.remove(self.repo, confirm=True)
        self.assertEqual(self.core.value(self.ws["LIST"]), {"items": []})
        self.assertFalse(any(k.startswith("layout/") for k in self.core.entries))
        self.assertFalse(any(k.startswith("doc/layout/") for k in self.core.entries))

    def test_remaining_duplicate_owns_primary_and_siblings_too(self):
        self.scan(self.repo, self.node)
        self.layouts(self.repo, self.node, self.models)
        before = copy.deepcopy(self.core.entries)
        self.remove(self.repo)
        for key, value in before.items():
            if key.startswith(("layout/", "doc/layout/", "view/")):
                self.assertEqual(self.core.entries[key], value)

    def test_plain_and_missing_folder_remove_only_own_layout(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                folder = self.root / ("missing" if missing else "plain")
                if not missing:
                    folder.mkdir()
                self.scan(folder)
                self.layouts(folder)
                self.remove(folder)
                self.assertIsNone(self.core.value("layout/" + self.ws["layout_name"](str(folder))))
                self.assertEqual(self.core.value(self.ws["LIST"]), {"items": []})

    def test_active_layout_retained_without_main_and_selected_main_when_available(self):
        folder = self.root / "plain"
        folder.mkdir()
        for main in (False, True):
            with self.subTest(main=main):
                self.scan(folder)
                self.layouts(folder)
                name = self.ws["layout_name"](str(folder))
                ops = [{"op": "set", "key": "workspace/active", "value": {"layout": name}}]
                if main:
                    ops.append({"op": "set", "key": "layout/main", "value": {"tabs": [], "active": 0}})
                self.core.apply(ops, "fixture")
                self.remove(folder)
                self.assertEqual(self.core.value("workspace/active")["layout"], "main" if main else name)
                self.assertEqual(self.core.value("layout/" + name) is None, main)

    def test_confirmation_refuses_changed_layout_or_membership(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        self.remove(self.repo)
        args = self.core.live[self.ws["REMOVE_CONFIRM"]]["items"][-1]["args"]
        name = self.ws["layout_name"](str(self.node))
        self.core.apply([{"op": "set", "key": "layout/" + name,
                          "value": self.core.value("layout/" + name)}], "concurrent edit")
        with self.assertRaises(VqroError) as error:
            self.core.handlers["workspaces.remove"](args)
        self.assertEqual(error.exception.kind, "conflict")
        self.assertIsNotNone(self.core.value("layout/" + name))

    def test_stale_scan_does_not_lose_new_remaining_owner(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        self.core.apply([{"op": "set", "key": self.ws["LIST"], "value": {"items": [
            {"path": str(self.repo)}, {"path": str(self.node)}]}}], "new owner after scan")
        self.remove(self.repo)
        for path in (self.repo, self.node, self.models):
            self.assertIsNotNone(self.core.value("layout/" + self.ws["layout_name"](str(path))))

    def test_unlisted_path_cannot_delete_layout(self):
        self.layouts(self.repo)
        with self.assertRaises(VqroError):
            self.remove(self.repo, confirm=True)
        self.assertIsNotNone(self.core.value("layout/" + self.ws["layout_name"](str(self.repo))))


if __name__ == "__main__":
    unittest.main()
