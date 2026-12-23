"""Exact sidebar tab replies, using real SDK selectors and pure in-memory producer mocks."""
import copy
import unittest
from unittest import mock

from test_sidebar import load


def stack(identity, entry, view):
    return {"presentation": "stack", "id": identity, "active": 0,
            "tabs": [{"id": entry, "title": entry, "node": {"view": view}}]}


def tabs(first, second):
    return {"active": 1, "tabs": [{"id": "first", "title": "One", "node": first},
                                   {"id": "second", "title": "Two", "node": second}]}


class SidebarTabOccurrence(unittest.TestCase):
    def invoke(self, root, path, tab):
        module = load()
        ext = module["ext"]
        ext.value = lambda key: copy.deepcopy(root) if key == "layout/chosen" else None
        # Two distinct views may alias one resource; the reply must retain view identity, not use resource identity.
        ext.entries = {"view/alias-a": {"value": {"kind": "panel", "resource": "r-shared"}},
                       "view/alias-b": {"value": {"kind": "panel", "resource": "r-shared"}}}
        result = {"txn": 23, "client": {"layout": "chosen"}}
        switching = mock.Mock(return_value=copy.deepcopy(result))
        with mock.patch.dict(module["tab_cmd"].__globals__, {"switch": switching}):
            reply = module["tab_cmd"]({"layout": "chosen", "path": path, "tab": tab})
        switching.assert_called_once_with("sidebar: switch tab", "chosen", path, tab)
        return reply, result

    def assert_target(self, reply, view, entries):
        occurrence = {"view": view, "entries": entries}
        self.assertEqual(reply.get("client", {}).get("focus"), {"view": view, "occurrence": occurrence})
        self.assertEqual(reply.get("client", {}).get("reveal"), {"occurrence": occurrence})
        self.assertEqual(reply["client"]["layout"], "chosen")
        self.assertEqual(reply["txn"], 23)

    def test_distinct_alias_views_on_one_resource_keep_the_chosen_view_selector(self):
        root = {"split": "h", "children": [{"view": "sidebar"}, tabs({"view": "alias-a"}, {"view": "alias-b"})]}
        reply, _ = self.invoke(root, [1], 1)
        self.assert_target(reply, "alias-b", [])

    def test_shared_view_in_different_stack_entries_keeps_selected_qualification(self):
        root = {"split": "h", "children": [{"view": "sidebar"},
                tabs(stack("A", "item", "shared"), stack("B", "item", "shared"))]}
        reply, _ = self.invoke(root, [1], 1)
        self.assert_target(reply, "shared", [{"stack_id": "B", "stack_entry_id": "item"}])

    def test_nested_stack_ancestry_is_preserved_in_full_not_just_the_inner_entry(self):
        group = tabs(stack("inner-a", "item", "shared"), stack("inner-b", "item", "shared"))
        root = {"presentation": "stack", "id": "outer", "tabs": [
            {"id": "outer-entry", "node": {"split": "h", "children": [{"view": "sidebar"}, group]}}]}
        reply, _ = self.invoke(root, [0, 1], 1)
        self.assert_target(reply, "shared", [{"stack_id": "outer", "stack_entry_id": "outer-entry"},
                                               {"stack_id": "inner-b", "stack_entry_id": "item"}])

    def test_changed_group_path_does_not_focus_a_now_unrelated_group(self):
        root = {"split": "h", "children": [tabs({"view": "alias-a"}, {"view": "alias-b"}), {"view": "sidebar"}]}
        reply, result = self.invoke(root, [1], 1)
        self.assertEqual(reply, result)

    def test_same_view_in_plain_tabs_retains_the_documented_ambiguous_selector(self):
        root = tabs({"view": "shared"}, {"view": "shared"})
        reply, _ = self.invoke(root, [], 1)
        # No invented path-qualified selector or first/visible-ordinal targeting. The client
        # retains its protocol-defined picker when this complete selector matches twice.
        self.assert_target(reply, "shared", [])

    def test_empty_selected_tab_has_no_guessed_sibling_focus_or_reveal(self):
        root = tabs({"view": "other"}, {"split": "h", "children": []})
        reply, result = self.invoke(root, [], 1)
        self.assertEqual(reply, result)


if __name__ == "__main__":
    unittest.main()
