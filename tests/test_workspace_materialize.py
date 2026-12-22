"""Unopened real worktrees acquire an intentional empty-group placeholder, never a shell.

The lightweight Core checks CAS/references, NOT the production store's layout schema;
the companion real-core/Pi E2E is required (a literal zero-tab draft passed Core but failed store).
"""
import copy
import unittest

import test_workspace_tree as tree
from test_workspace_tabs import LaggingCore, VqroError, load
from vqro_empty_tabs import EMPTY_PANEL, placeholder_tab


class WorkspaceMaterialize(unittest.TestCase):
    def setUp(self):
        tree.WorkspaceTree.setUp(self)
        load(self.core, "tabs")

    git = tree.WorkspaceTree.git
    scan = tree.WorkspaceTree.scan

    def assert_only_placeholder_calls(self, core):
        for method, params in core.calls:
            self.assertEqual((method, params), ("command.invoke", {"name": "tabs.placeholder", "args": {}}))

    def test_unopened_worktree_materializes_placeholder_and_metadata_without_navigation(self):
        self.scan(self.repo)
        self.core.apply([
            {"op": "set", "key": "layout/main", "value": {"tabs": [placeholder_tab()], "active": 0}},
            {"op": "set", "key": "workspace/active", "value": {"layout": "main"}}], "fixture")
        main = copy.deepcopy(self.core.entries["layout/main"])
        active = copy.deepcopy(self.core.entries["workspace/active"])
        result = self.core.handlers["workspaces.open"]({"path": str(self.node), "materialize": True,
                                                       "context": {"layout": "main"}})
        self.assert_only_placeholder_calls(self.core)
        name = self.ws["layout_name"](str(self.node))
        self.assertEqual(self.core.value("layout/" + name), {"tabs": [placeholder_tab()], "active": 0})
        self.assertEqual(self.core.value("view/tabs-empty"), dict(EMPTY_PANEL, owner=self.core.name))
        self.assertEqual(self.core.value("doc/layout/" + name), {"cwd": str(self.node), "title": self.node.name})
        self.assertEqual(self.core.entries["layout/main"], main)
        self.assertEqual(self.core.entries["workspace/active"], active)
        self.assertEqual(result["layout"], name)
        self.assertTrue(result["created"])
        self.assertNotIn("client", result)
        self.assertEqual([key for key in self.core.entries if key == "view/tabs-empty"], ["view/tabs-empty"])

    def test_repeat_keeps_existing_tabs_settings_and_versions_without_calling_tabs(self):
        args = {"path": str(self.node), "materialize": True}
        first = self.core.handlers["workspaces.open"](args)
        name = first["layout"]
        self.core.apply([
            {"op": "set", "key": "view/existing", "value": {"kind": "panel", "items": []}},
            {"op": "set", "key": "layout/" + name, "value": {"tabs": [
                {"title": "Keep", "node": {"view": "existing"}}], "active": 0}},
            {"op": "set", "key": "doc/layout/" + name, "value": {"cwd": "custom", "title": "Keep custom"}}], "edit")
        before, notes, calls = copy.deepcopy(self.core.entries), list(self.core.notes), list(self.core.calls)
        repeat = self.core.handlers["workspaces.open"](args)
        self.assertEqual(repeat, {"layout": name, "created": False})
        self.assertEqual(self.core.entries, before)
        self.assertEqual(self.core.notes, notes)
        self.assertEqual(self.core.calls, calls)

    def test_concurrent_creator_wins_without_overwrite_or_spawn(self):
        core = LaggingCore()
        core.apply([{"op": "set", "key": "doc/settings/workspaces", "value": {
            "open_shell_when_empty": False}}], "fixture")
        ws = load(core, "tabs", "workspaces")["workspaces"]
        name = ws["layout_name"](str(self.node))
        apply = core.apply
        competing = {"tabs": [{"title": "Concurrent", "node": {"view": "winner"}}], "active": 0}
        settings = {"cwd": "concurrent", "title": "Concurrent"}
        raced = []

        def race(ops, note, **kwargs):
            if not raced and any(op["key"] == "layout/" + name for op in ops):
                raced.append(True)
                apply([
                    {"op": "set", "key": "view/winner", "value": {"kind": "panel", "items": []}},
                    {"op": "set", "key": "layout/" + name, "value": competing},
                    {"op": "set", "key": "doc/layout/" + name, "value": settings}], "concurrent creator")
            return apply(ops, note, **kwargs)
        core.apply = race
        result = core.handlers["workspaces.open"]({"path": str(self.node), "materialize": True})
        core.fresh()
        self.assertEqual(result, {"layout": name, "created": False})
        self.assertEqual(core.value("layout/" + name), competing)
        self.assertEqual(core.value("doc/layout/" + name), settings)
        self.assert_only_placeholder_calls(core)
        self.assertTrue(raced)

    def test_back_to_back_calls_with_lagging_cache_do_not_rewrite(self):
        core = LaggingCore()
        core.apply([{"op": "set", "key": "doc/settings/workspaces", "value": {
            "open_shell_when_empty": False}}], "fixture")
        load(core, "tabs", "workspaces")
        args = {"path": str(self.node), "materialize": True}
        first = core.handlers["workspaces.open"](args)
        before = copy.deepcopy(core.store)
        repeat = core.handlers["workspaces.open"](args)
        self.assertTrue(first["created"])
        self.assertFalse(repeat["created"])
        self.assertEqual(core.store, before)
        self.assert_only_placeholder_calls(core)

    def test_materialization_without_any_selected_layout_does_not_set_default(self):
        result = self.core.handlers["workspaces.open"]({"path": str(self.node), "materialize": True})
        self.assertIsNone(self.core.value("workspace/active"))
        self.assertNotIn("client", result)
        self.assert_only_placeholder_calls(self.core)

    def test_materialization_uses_normal_frame_policy_without_borrowing_terminals(self):
        self.core.apply([
            {"op": "set", "key": "view/sidebar", "value": {"kind": "panel", "items": []}},
            {"op": "set", "key": "view/old", "value": {"kind": "terminal", "resource": "old"}},
            {"op": "set", "key": "layout/main", "value": {"split": "h", "children": [
                {"view": "sidebar"}, {"tabs": [{"title": "old", "node": {"view": "old"}}], "active": 0}]}}], "fixture")
        result = self.core.handlers["workspaces.open"]({"path": str(self.node), "materialize": True,
                                                       "context": {"layout": "main"}})
        root = self.core.value("layout/" + result["layout"])
        self.assertEqual(root["children"], [{"view": "sidebar"}, {"tabs": [placeholder_tab()], "active": 0}])
        self.assert_only_placeholder_calls(self.core)

    def test_normal_open_race_replaces_a_materialized_placeholder_not_real_tabs(self):
        self.core.name = "tabs"  # the shared fake Core otherwise labels every extension as fake
        load(self.core, "tabs")
        name = self.ws["layout_name"](str(self.node))
        self.core.handlers["workspaces.open"]({"path": str(self.node), "materialize": True})
        # open_layout already observed/spawned its first shell when a concurrent materializer won.
        self.core.apply(self.ws["add_tab"](name, {"id": "observed-shell", "argv": ["sh"]}), "open race")
        root = self.core.value("layout/" + name)
        self.assertEqual(len(root["tabs"]), 1)
        self.assertEqual(root["tabs"][0]["node"], {"view": "term-observed-shell"})
        real = copy.deepcopy(root["tabs"][0])
        self.core.apply(self.ws["add_tab"](name, {"id": "second-shell", "argv": ["sh"]}), "next observed shell")
        self.assertEqual(self.core.value("layout/" + name)["tabs"][0], real)
        self.assertEqual(len(self.core.value("layout/" + name)["tabs"]), 2)
        self.assert_only_placeholder_calls(self.core)

    def test_normal_open_and_explicit_false_still_spawn_and_select(self):
        for path, flag in ((self.node, {}), (self.models, {"materialize": False})):
            result = self.core.handlers["workspaces.open"]({"path": str(path), **flag})
            name = self.ws["layout_name"](str(path))
            self.assertEqual(result["client"]["layout"], name)
            self.assertEqual(self.core.value("workspace/active"), {"layout": name})
            self.assertEqual(len(self.core.value("layout/" + name)["tabs"]), 1)
        self.assertEqual([method for method, _ in self.core.calls], ["resource.spawn", "resource.spawn"])

    def test_invalid_flag_or_missing_folder_has_no_effect(self):
        for args in ({"path": str(self.node), "materialize": "true"},
                     {"path": str(self.root / "absent"), "materialize": True}):
            before = copy.deepcopy(self.core.entries)
            with self.assertRaises(VqroError):
                self.core.handlers["workspaces.open"](args)
            self.assertEqual(before, self.core.entries)
            self.assertEqual(self.core.calls, [])


if __name__ == "__main__":
    unittest.main()
