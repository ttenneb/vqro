"""Atomic cross-layout tab/group moves through extension/public transaction policy; no processes."""
import copy
import json
import unittest
from test_workspace_tabs import Core, VqroError, load, vqro_ext


def leaf(view):
    return {"view": view}


def tab(name, node=None):
    return {"title": name, "node": node or leaf(name)}


def group(*tabs, active=0):
    return {"tabs": list(tabs), "active": active}


class MoveCore(Core):
    retrying = vqro_ext.Extension.retrying

    def __init__(self):
        super().__init__()
        self.transactions, self.before_move, self.refreshes = [], None, 0

    def fresh(self):
        self.refreshes += 1

    def apply(self, ops, note, **kwargs):
        if note == "tabs: move to workspace" and self.before_move:
            self.before_move(ops)
        before = copy.deepcopy(self.entries)
        result = super().apply(ops, note, **kwargs)
        self.transactions.append((before, copy.deepcopy(ops), note))
        return result


class TabWorkspaceMove(unittest.TestCase):
    def setUp(self):
        self.core = MoveCore()
        self.source = {"split": "h", "sizes": [{"cells": 25}, 4], "children": [leaf("side"), group(
            tab("one", {"split": "v", "sizes": [2, 1], "children": [leaf("a"), group(tab("b"), tab("c"), active=1)]}),
            tab("two"), tab("three"), active=1)]}
        self.destination = {"split": "h", "sizes": [1, 3], "children": [leaf("side"), group(tab("dest"))]}
        ops = [{"op": "set", "key": "view/" + v, "value": {"kind": "panel", "title": v}}
               for v in ("side", "a", "b", "c", "two", "three", "dest", "new")]
        ops += [{"op": "set", "key": "layout/" + name, "value": root}
                for name, root in (("main", self.source), ("other", self.destination))]
        ops += [{"op": "set", "key": "workspace/active", "value": {"layout": "main"}},
                {"op": "set", "key": "doc/layout/other", "value": {"title": "Other workspace", "cwd": "/fixture"}}]
        self.core.apply(ops, "fixture")
        self.module = load(self.core, "tabs")["tabs"]
        self.core.transactions.clear()

    def args(self, index=0, **extra):
        return {"destination": "other", "context": {"layout": "main", "layout_version": self.core.version("layout/main"),
                "tab_path": [1], "tab_index": index}, **extra}

    def move(self, args=None):
        return self.core.invoke("tabs.move_to_workspace", self.args() if args is None else args)

    def root(self, name="main"):
        return self.core.value("layout/" + name)

    def error(self, args, kind, text):
        before = copy.deepcopy(self.core.entries)
        with self.assertRaises(VqroError) as error:
            self.move(args)
        self.assertEqual(error.exception.kind, kind)
        self.assertIn(text, str(error.exception))
        self.assertEqual(self.core.entries, before, "a rejected move has no partial changes")
        self.assertFalse([c for c in self.core.calls if c[0].startswith("resource.")])

    def test_declared_recovery_view_exists_at_startup_without_a_move(self):
        value = self.core.value("view/tabs-empty")
        self.assertIsNotNone(value, "a concrete manifest-declared view must be contributed at startup")
        self.assertEqual(value, dict(self.module["EMPTY_PANEL"], owner=self.core.name))
        self.assertEqual(value["items"][-1]["command"], "tabs.open")
        self.assertFalse([c for c in self.core.calls if c[0].startswith("resource.")])
        self.assertFalse(self.core.transactions, "startup contributes the view before any move transaction")

    def test_complete_multiview_tab_moves_once_with_both_versions_and_one_undo(self):
        before = copy.deepcopy(self.core.entries)
        source_tab = copy.deepcopy(self.source["children"][1]["tabs"][0])
        result = self.move(self.args(destination_version=1))
        self.assertEqual(len(self.core.transactions), 1)
        _, ops, note = self.core.transactions[0]
        self.assertEqual(note, "tabs: move to workspace")
        self.assertEqual({op["key"]: op["expect"] for op in ops}, {"layout/main": 1, "layout/other": 1})
        self.assertEqual(self.root("other")["children"][1]["tabs"][-1], source_tab)
        self.assertEqual([t["title"] for t in self.root()["children"][1]["tabs"]], ["two", "three"])
        self.assertEqual(self.root()["children"][1]["active"], 0, "unmoved active tab stays shown")
        self.assertEqual(self.root("other")["children"][1]["active"], 1, "destination shows moved tab")
        self.assertEqual(self.core.value("workspace/active"), {"layout": "main"})
        self.assertEqual(result.get("client", {}).get("layout"), None, "stay in source window")
        self.assertFalse([c for c in self.core.calls if c[0].startswith("resource.")])
        for key in before:
            if not key.startswith("layout/"):
                self.assertEqual(self.core.entries[key], before[key], key)
        # Reverting the one transaction restores BOTH exact layout values. Real core revert is also
        # checked in e2e_workspace_tabs.py; this fixture does not emulate core undo attribution/history.
        inverse = [{"op": "set", "key": op["key"], "value": before[op["key"]]["value"],
                    "expect": self.core.version(op["key"])} for op in ops]
        self.core.apply(inverse, "one revert")
        self.assertEqual(self.root(), self.source)
        self.assertEqual(self.root("other"), self.destination)

    def test_active_removal_chooses_previous_or_next_without_invalid_index(self):
        for index, active, expected in ((1, 1, 0), (0, 0, 0), (2, 0, 0), (1, 2, 1)):
            with self.subTest(index=index, active=active):
                root = copy.deepcopy(self.source)
                root["children"][1]["active"] = active
                self.core.apply([{"op": "set", "key": "layout/main", "value": root}], "reset")
                self.move(self.args(index))
                self.assertEqual(self.root()["children"][1]["active"], expected)

    def test_last_tab_leaves_recovery_not_a_spawn_or_empty_layout(self):
        root = copy.deepcopy(self.source)
        root["children"][1] = group(tab("one", leaf("a")))
        self.core.apply([{"op": "set", "key": "layout/main", "value": root}], "one tab")
        self.core.transactions.clear()
        recovery = copy.deepcopy(self.core.entries["view/tabs-empty"])
        self.move()
        self.assertEqual({op["key"] for op in self.core.transactions[0][1]}, {"layout/main", "layout/other"})
        self.assertEqual(self.core.entries["view/tabs-empty"], recovery, "moves never rewrite startup content")
        source = self.root()
        self.assertEqual(source["sizes"], root["sizes"])
        self.assertEqual(source["children"][0], leaf("side"))
        remaining = source["children"][1]
        self.assertEqual(len(remaining["tabs"]), 1)
        self.assertEqual(remaining["active"], 0)
        self.assertEqual(remaining["tabs"][0]["node"], leaf("tabs-empty"))
        self.assertIsNotNone(self.core.value("view/tabs-empty"))
        self.assertEqual(len(self.core.transactions), 1, "both layouts are one undo unit; recovery is startup content")
        self.assertFalse([c for c in self.core.calls if c[0].startswith("resource.")])
        self.core.invoke("tabs.show", {"view": "new", "context": {"layout": "main"}})
        remaining = self.root()["children"][1]
        self.assertEqual([t["node"] for t in remaining["tabs"]], [leaf("new")], "new tab replaces recovery")

    def test_empty_source_does_not_trigger_automatic_scratch_spawn_and_break_undo(self):
        workspaces = load(self.core, "workspaces")["workspaces"]
        self.move(self.args(group=True))
        after_move = copy.deepcopy(self.core.entries)
        workspaces["bootstrap"]()  # the real extension runs this after a layout/main entries event
        self.assertFalse([c for c in self.core.calls if c[0] == "resource.spawn"],
                         "moving the last Scratch group is not a request for an automatic shell")
        self.assertEqual(self.core.entries, after_move, "automatic startup must not overwrite the move's Undo versions")

    def test_whole_group_preserves_nested_selection_and_multiview_tree(self):
        original = copy.deepcopy(self.source["children"][1])
        self.move(self.args(group=True))
        moved = self.root("other")["children"][1]["tabs"][-1]
        self.assertEqual(moved["node"], original)
        self.assertEqual(vqro_ext.views_in(moved["node"]), ["a", "b", "c", "two", "three"])
        self.assertEqual(self.root()["children"][1]["tabs"][0]["node"], leaf("tabs-empty"))

    def test_destination_without_tabs_wraps_existing_content(self):
        self.core.apply([{"op": "set", "key": "layout/other", "value": leaf("dest")}], "no tabs")
        self.move()
        destination = self.root("other")
        self.assertEqual(destination["tabs"][0]["node"], leaf("dest"))
        self.assertEqual(destination["active"], 1)

    def test_explicit_destination_group_activates_ancestors(self):
        root = group(tab("dest"), tab("nested", group(tab("new"))), active=0)
        self.core.apply([{"op": "set", "key": "layout/other", "value": root}], "nested destination")
        self.move(self.args(destination_path=[1]))
        destination = self.root("other")
        self.assertEqual(destination["active"], 1)
        self.assertEqual(destination["tabs"][1]["node"]["active"], 1)
        self.assertEqual(len(destination["tabs"][1]["node"]["tabs"]), 2)

    def test_missing_and_malformed_arguments_are_invalid_not_stale(self):
        self.error({}, "invalid", "missing context.layout, context.tab_path, context.tab_index")
        for field, value in (("destination", ""), ("destination", 5), ("destination_version", True),
                             ("destination_version", -1), ("destination_path", "1"), ("destination_path", [True]),
                             ("group", "yes")):
            self.error(self.args(**{field: value}), "invalid", "invalid " + field)

    def test_missing_stale_and_same_layout_destinations_are_precise(self):
        self.error(self.args(destination="missing"), "conflict", "destination layout 'missing' does not exist")
        self.error(self.args(destination="main"), "invalid", "same layout")
        self.error(self.args(destination_version=0), "conflict", "destination layout changed")
        self.error(self.args(destination_path=[0]), "conflict", "destination tab group")
        args = self.args()
        args["context"]["layout_version"] = 0
        self.error(args, "conflict", "source layout changed")
        args = self.args()
        args["context"]["tab_index"] = 9
        self.error(args, "conflict", "that tab is gone")

    def test_picker_menu_palette_and_checked_example(self):
        self.assertEqual(self.core.value("menu/tabs.move-workspace")["command"], "tabs.move_to_workspace")
        args = self.args()
        del args["destination"]
        reply = self.move(args)
        picker = reply["client"]["popup"]["view"]
        row = next(r for r in self.core.live[picker]["items"] if r.get("command") == "tabs.move_to_workspace")
        self.assertIn("Other workspace", row["text"])
        self.assertEqual(row["args"]["context"], args["context"], "picker pins original tab and version")
        self.assertEqual(row["args"]["destination_version"], self.core.version("layout/other"))
        self.assertTrue(self.move(row["args"])["client"]["close"])
        title = self.core.titles["tabs.move_to_workspace"]
        example = json.loads(title.split(" Example: ", 1)[1])
        # Reset the documented source/destination fixtures, then execute the exact registered JSON.
        self.core.apply([{"op": "set", "key": "layout/main", "value": self.source},
                         {"op": "set", "key": "layout/other", "value": self.destination}], "reset")
        self.move(example)

    def test_shared_picker_update_cannot_retarget_another_windows_source(self):
        original = self.args()
        del original["destination"]
        self.move(original)
        other = self.args(index=1)
        del other["destination"]
        self.move(other)  # live picker content is shared between clients
        row = next(r for r in self.core.live["tabs.move-workspace"]["items"] if r.get("command"))
        # Rendering clients attach the context of the popup that THIS window opened, overriding
        # row.args.context (src/tui/mod.rs, WindowLayout.invocation_context).
        click = dict(row["args"], context=original["context"])
        self.error(click, "conflict", "source picker changed")

    def test_picker_rejects_stale_click_instead_of_moving_next_tab(self):
        args = self.args()
        del args["destination"]
        self.move(args)
        row = next(r for r in self.core.live["tabs.move-workspace"]["items"] if r.get("command"))
        self.move()
        self.error(row["args"], "conflict", "source layout changed")

    def test_conflict_recomputes_both_layouts_without_losing_concurrent_destination_tab(self):
        def interfere(ops):
            self.core.before_move = None
            root = self.root("other")
            root["children"][1]["tabs"].append(tab("new"))
            self.core.apply([{"op": "set", "key": "layout/other", "value": root}], "concurrent append")
        self.core.before_move = interfere
        self.move()
        self.assertEqual([t["title"] for t in self.root("other")["children"][1]["tabs"]], ["dest", "new", "one"])
        self.assertGreaterEqual(self.core.refreshes, 2)
        ops = self.core.transactions[-1][1]
        self.assertEqual({o["key"]: o["expect"] for o in ops}, {"layout/main": 1, "layout/other": 2})

    def test_explicit_destination_path_cannot_rebind_after_conflict(self):
        root = group(tab("dest"), tab("nested", group(tab("new"))), active=0)
        self.core.apply([{"op": "set", "key": "layout/other", "value": root}], "nested destination")
        def interfere(ops):
            self.core.before_move = None
            changed = self.root("other")
            changed["tabs"][1]["node"] = group(tab("b"))
            self.core.apply([{"op": "set", "key": "layout/other", "value": changed}], "replace target group")
        self.core.before_move = interfere
        with self.assertRaises(VqroError) as error:
            self.move(self.args(destination_path=[1]))
        self.assertEqual(error.exception.kind, "conflict")
        self.assertIn("destination tab group changed", str(error.exception))
        self.assertEqual(self.root(), self.source)
        self.assertEqual(self.root("other")["tabs"][1]["node"], group(tab("b")))

    def test_fresh_source_retry_keeps_unrelated_changes_and_new_active_tab(self):
        def interfere(ops):
            self.core.before_move = None
            root = self.root()
            root["children"][1]["tabs"].append(tab("new"))
            root["children"][1]["active"] = 3
            self.core.apply([{"op": "set", "key": "layout/main", "value": root}], "concurrent append source")
        self.core.before_move = interfere
        self.move()
        tabs = self.root()["children"][1]
        self.assertEqual([t["title"] for t in tabs["tabs"]], ["two", "three", "new"])
        self.assertEqual(tabs["active"], 2)

    def test_source_reorder_during_cas_never_moves_a_different_tab(self):
        def interfere(ops):
            self.core.before_move = None
            root = self.root()
            root["children"][1]["tabs"].reverse()
            self.core.apply([{"op": "set", "key": "layout/main", "value": root}], "concurrent reorder")
        self.core.before_move = interfere
        with self.assertRaises(VqroError) as error:
            self.move()
        self.assertEqual(error.exception.kind, "conflict")
        self.assertIn("source tab changed", str(error.exception))
        self.assertEqual(self.root("other"), self.destination)
        self.assertEqual([t["title"] for t in self.root()["children"][1]["tabs"]], ["three", "two", "one"])

    def test_continuous_cas_conflict_is_bounded_and_never_partial(self):
        attempts = []
        def interfere(ops):
            attempts.append(ops)
            raise VqroError("changed", "conflict")
        self.core.before_move = interfere
        before = copy.deepcopy(self.core.entries)
        with self.assertRaises(VqroError) as error:
            self.move()
        self.assertEqual(error.exception.kind, "conflict")
        self.assertIn("nothing moved", str(error.exception))
        self.assertEqual(len(attempts), 3)
        self.assertEqual(self.core.entries, before)

    def test_uncertain_apply_is_not_replayed(self):
        calls = []
        def uncertain(ops):
            calls.append(ops)
            raise VqroError("inspect history", "durability_unconfirmed")
        self.core.before_move = uncertain
        with self.assertRaises(VqroError) as error:
            self.move()
        self.assertEqual(error.exception.kind, "durability_unconfirmed")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("nothing moved", str(error.exception))


if __name__ == "__main__":
    unittest.main()
