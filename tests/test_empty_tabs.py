"""Tabs and generic placement share one owner-qualified empty-group replacement policy."""
import copy
import unittest

from test_workspace_tabs import Core, VqroError, load
from vqro_empty_tabs import EMPTY_PANEL, EMPTY_VIEW, placeholder_tab
from vqro_placement import place


class EmptyTabs(unittest.TestCase):
    def setUp(self):
        self.core = Core()
        self.core.name = "tabs"
        self.tabs = load(self.core, "tabs")["tabs"]
        self.core.apply([{"op": "set", "key": "view/real", "value": {"kind": "panel"}}], "fixture")

    def append(self, group, caller):
        if caller == "tabs":
            self.tabs["append_tab"](group, {"title": "New", "node": {"view": "real"}})
            return group
        self.core.apply([{"op": "set", "key": "layout/main", "value": group}], "fixture")
        place(self.core, "real", "New", None, {"placement": {
            "where": "tab", "layout": "main", "path": [], "expect": self.core.version("layout/main")}})
        return self.core.value("layout/main")

    def test_both_callers_replace_only_a_sole_tabs_owned_placeholder(self):
        for caller in ("tabs", "placement"):
            with self.subTest(caller=caller):
                group = self.append({"tabs": [placeholder_tab()], "active": 0}, caller)
                self.assertEqual(group["tabs"], [{"title": "New", "node": {"view": "real"}}])
                self.assertEqual(group["active"], 0)

    def test_both_callers_never_replace_real_tabs_or_mixed_groups(self):
        real = {"title": "Real", "node": {"view": "real"}, "custom": "keep"}
        for caller in ("tabs", "placement"):
            for originals in ([real], [placeholder_tab(), real]):
                with self.subTest(caller=caller, originals=originals):
                    group = self.append({"tabs": copy.deepcopy(originals), "active": 0}, caller)
                    self.assertEqual(group["tabs"][:-1], originals)

    def test_both_callers_keep_foreign_owned_or_modified_lookalikes(self):
        for caller in ("tabs", "placement"):
            for value in (dict(EMPTY_PANEL, owner="foreign"), dict(EMPTY_PANEL, owner="tabs", title="User changed")):
                with self.subTest(caller=caller, value=value):
                    self.core.apply([{"op": "set", "key": "view/" + EMPTY_VIEW, "value": value}], "fixture")
                    group = self.append({"tabs": [placeholder_tab()], "active": 0}, caller)
                    self.assertEqual(group["tabs"][0], placeholder_tab())
                    self.assertEqual(len(group["tabs"]), 2)

    def test_tabs_is_the_only_owner_and_placeholder_command_does_not_navigate(self):
        self.assertEqual(EMPTY_PANEL["items"][0]["text"], "No tabs yet.")
        before = copy.deepcopy(self.core.entries)
        result = self.core.handlers["tabs.placeholder"]({})
        self.assertEqual(result, {"tab": placeholder_tab()})
        self.assertEqual(self.core.entries, before)
        self.core.apply([{"op": "delete", "key": "view/" + EMPTY_VIEW}], "fixture")
        self.core.handlers["tabs.placeholder"]({})
        self.assertEqual(self.core.value("view/" + EMPTY_VIEW), dict(EMPTY_PANEL, owner="tabs"))
        self.assertEqual(self.core.calls, [])
        self.assertIsNone(self.core.value("workspace/active"))

    def test_placeholder_command_refuses_to_overwrite_foreign_or_modified_views(self):
        self.core.apply([{"op": "set", "key": "view/" + EMPTY_VIEW,
                          "value": dict(EMPTY_PANEL, owner="foreign")}], "fixture")
        before = copy.deepcopy(self.core.entries)
        with self.assertRaises(VqroError):
            self.core.handlers["tabs.placeholder"]({})
        self.assertEqual(self.core.entries, before)

    def test_generic_placement_resolves_the_tabs_backing_owner(self):
        self.core.apply([
            {"op": "set", "key": "doc/vqro/extension-names", "value": {"version": 1, "entries": [
                {"id": "vqro.tabs", "backing": "backing-tabs", "aliases": ["tabs"]}]}},
            {"op": "set", "key": "view/" + EMPTY_VIEW, "value": dict(EMPTY_PANEL, owner="backing-tabs")}], "fixture")
        group = self.append({"tabs": [placeholder_tab()], "active": 0}, "placement")
        self.assertEqual(len(group["tabs"]), 1)
        self.assertEqual(group["tabs"][0]["node"], {"view": "real"})


if __name__ == "__main__":
    unittest.main()
