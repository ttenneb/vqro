"""Removal authority on a private real repository with three linked checkouts."""
import copy
import unittest
from unittest import mock

from test_workspace_tabs import VqroError
import test_workspace_tree as tree


class WorkspaceRemove(unittest.TestCase):
    def setUp(self):
        tree.WorkspaceTree.setUp(self)
        self.core.caller = mock.Mock(return_value={"author": "client:epoch:17"})
        call = self.core.call
        self.core.call = mock.Mock(side_effect=lambda method, params=None: {"clients": [
            {"actual_author": "client:epoch:17", "profiles": ["base"]}]} if method == "client.list" else call(method, params))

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
        self.assertEqual(popup["items"][0]["text"], "would also remove the tabs of 2 worktrees (3 tabs total); programs keep running")
        self.assertNotIn("layouts", popup["items"][0]["text"])
        self.assertEqual(popup["items"][-1]["text"], "Remove")
        self.assertIn("programs keep running", popup["items"][0]["text"])
        self.assertEqual(popup["items"][0]["text"].count("next:"), 0)
        self.assertNotIn("\n", popup["items"][0]["text"])
        cancel, unregister, confirm = [row for row in popup['items'] if row.get('command')]
        self.assertEqual(unregister['text'], 'Unregister only')
        self.assertEqual(result['client']['popup']['reveal'], cancel['id'])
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
        self.assertIn("2 worktrees (3 tabs total)", popup["items"][0]["text"])
        for path in (self.repo, self.node, self.models):
            self.assertIsNotNone(self.core.value("layout/" + self.ws["layout_name"](str(path))))
        self.core.handlers["workspaces.remove"](popup["items"][-1]["args"])
        for path in (self.repo, self.node, self.models):
            self.assertIsNone(self.core.value("layout/" + self.ws["layout_name"](str(path))))

    def test_script_gets_structured_refusal_even_with_ui_shaped_context(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        self.core.caller.return_value = {"author": "client:epoch:18"}
        self.core._command_context.interaction = 'script'
        before = copy.deepcopy(self.core.entries)
        with self.assertRaises(VqroError) as error:
            self.remove(self.repo, context={"layout": "main"})
        refusal = error.exception
        self.assertEqual(refusal.kind, "conflict")
        self.assertEqual(set(refusal.data), {"impact", "next", "confirm_args", "kind", "outcome"})
        self.assertEqual(refusal.data['outcome'], 'rejected')
        self.assertEqual(str(refusal).count("next:"), 0)
        self.assertNotIn("\n", str(refusal))
        self.assertIn("programs keep running", refusal.data["impact"])
        self.assertIn('unregister only', refusal.data['next']['text'])
        self.assertEqual(refusal.data['next']['argv'][:3], ['vqro','run','workspaces.remove'])
        self.assertTrue(str(refusal).endswith('nothing removed.'))
        self.assertNotIn(self.ws["REMOVE_CONFIRM"], self.core.live)
        self.assertEqual(self.core.entries, before)
        self.core.handlers["workspaces.remove"](refusal.data["confirm_args"])
        self.assertEqual(self.core.value(self.ws["LIST"]), {"items": []})

    def test_script_control_is_independent_of_unknown_or_nonrendering_client(self):
        self.core._command_context.interaction = 'script'
        for caller, reply in ((None, {}), ({"author": "client:epoch:17"}, {"clients": [
                {"actual_author": "client:epoch:17", "profiles": None}]})):
            with self.subTest(caller=caller):
                self.scan(self.repo)
                self.layouts(self.repo, self.node, self.models)
                self.core.caller.return_value = caller
                self.core.call = mock.Mock(return_value=reply)
                with self.assertRaises(VqroError) as error:
                    self.remove(self.repo)
                self.assertEqual(error.exception.kind, "conflict")
                self.assertNotIn(self.ws["REMOVE_CONFIRM"], self.core.live)

    def test_primary_repo_script_confirmation(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        self.core._command_context.interaction = 'script'
        with self.assertRaises(VqroError) as error:
            self.remove(self.repo)
        self.core.handlers['workspaces.remove'](error.exception.data['confirm_args'])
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
