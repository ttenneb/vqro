"""Easy groups use existing trees, one CAS and no implicit execution. No sockets/processes."""
import copy
import json
import unittest
from unittest import mock

from test_tab_workspace_move import MoveCore, leaf, tab, group
from test_workspace_tabs import load, VqroError


class TabGroups(unittest.TestCase):
    def setUp(self):
        self.core = MoveCore()
        self.source = group(tab("one"), tab("destination", group(tab("dest"))), tab("three"), active=0)
        self.core.apply([
            *[{"op": "set", "key": "view/" + v, "value": {"kind": "panel", "title": v}}
              for v in ("one", "dest", "three", "other")],
            {"op": "set", "key": "layout/main", "value": self.source},
            {"op": "set", "key": "layout/other", "value": leaf("other")},
            {"op": "set", "key": "workspace/active", "value": {"layout": "main"}},
        ], "fixture")
        self.modules = load(self.core, "tabs", "panes")
        self.core.transactions.clear()

    def root(self, name="main"):
        return self.core.value("layout/" + name)

    def args(self, **extra):
        return {"context": {"layout": "main", "layout_version": self.core.version("layout/main"),
                            "tab_path": [], "tab_index": 0, "view": "one"}, **extra}

    def move_args(self, **extra):
        return self.args(destination="main", destination_version=self.core.version("layout/main"),
                         destination_path=[1], **extra)

    def invoke(self, name, args):
        return self.core.invoke(name, args)

    def no_effects(self):
        self.assertFalse([c for c in self.core.calls if c[0].startswith("resource.")])

    def refused(self, args, text="select again; nothing moved"):
        before = copy.deepcopy(self.core.entries)
        with self.assertRaises(VqroError) as error:
            self.invoke("tabs.move_to_group", args)
        self.assertEqual(error.exception.kind, "conflict")
        self.assertIn(text, str(error.exception))
        self.assertEqual(self.core.entries, before)
        self.no_effects()

    def test_make_group_wraps_only_leaf_keeps_focus_without_spawn(self):
        args = {"context": {"layout": "main", "layout_version": 1, "path": [0], "view": "one"}}
        result = self.invoke("panes.make_group", args)
        root = self.root()
        self.assertEqual(root["tabs"][0]["node"], group(tab("one")))
        self.assertEqual(root["tabs"][1:], self.source["tabs"][1:])
        self.assertEqual(result["client"]["focus"], {"view": "one"})
        self.assertEqual(len(self.core.transactions), 1)
        self.assertEqual(self.core.transactions[0][1][0]["expect"], 1)
        self.no_effects()
        self.assertEqual(self.core.value("menu/panes.make-group")["command"], "panes.make_group")

    def test_make_group_root_and_stale_selection(self):
        self.core.apply([{"op": "set", "key": "layout/main", "value": leaf("one")}], "root pane")
        args = {"context": {"layout": "main", "layout_version": 2, "path": [], "view": "one"}}
        self.invoke("panes.make_group", args)
        self.assertEqual(self.root(), group(tab("one")))
        with self.assertRaises(VqroError) as error:
            self.invoke("panes.make_group", args)
        self.assertEqual(error.exception.kind, "conflict")
        self.no_effects()

    def test_new_tab_in_group_pins_existing_launch_path_and_version(self):
        context = {"layout": "main", "layout_version": 1, "tab_path": [1]}
        with mock.patch.dict(self.core.handlers, {"tabs.open": lambda args: args, "pi.new": lambda args: args}):
            reply = self.invoke("tabs.new_in_group", {"context": context})
            rows = self.core.live[reply["client"]["popup"]["view"]]["items"]
            self.assertEqual([r["text"] for r in rows], ["New shell", "New Pi agent"])
            for row in rows:
                self.assertEqual(row["args"]["placement"], {"where": "tab", "layout": "main", "path": [1], "expect": 1})
                result = self.invoke(row["command"], row["args"])
                self.assertEqual(result["placement"], row["args"]["placement"])
                self.assertEqual(result["context"], context)
            with self.assertRaises(VqroError):
                self.invoke(rows[0]["command"], dict(rows[0]["args"], context=dict(context, tab_path=[])))
        self.assertEqual(self.core.value("menu/tabs.new")["command"], "tabs.new_in_group")
        self.no_effects()

    def test_new_tab_rejects_stale_before_launch(self):
        args = self.args()
        args["context"]["layout_version"] = 0
        with self.assertRaises(VqroError) as error:
            self.invoke("tabs.new_in_group", args)
        self.assertEqual(error.exception.kind, "conflict")
        self.no_effects()

    def test_same_layout_resolves_destination_before_pop_shifts_index(self):
        original = copy.deepcopy(self.core.entries)
        result = self.invoke("tabs.move_to_group", self.move_args())
        root = self.root()
        self.assertEqual([t["title"] for t in root["tabs"]], ["destination", "three"])
        destination = root["tabs"][0]["node"]
        self.assertEqual([t["title"] for t in destination["tabs"]], ["dest", "one"])
        self.assertEqual((root["active"], destination["active"]), (0, 1))
        self.assertEqual(result["client"]["focus"], {"view": "one", "occurrence": {"entries": [], "view": "one"}})
        self.assertEqual(len(self.core.transactions), 1)
        ops = self.core.transactions[0][1]
        self.assertEqual([(o["key"], o["expect"]) for o in ops], [("layout/main", 1)])
        inverse = [{"op": "set", "key": o["key"], "value": original[o["key"]]["value"],
                    "expect": self.core.version(o["key"])} for o in ops]
        self.core.apply(inverse, "one Undo")
        self.assertEqual(self.root(), self.source)
        self.no_effects()

    def test_destination_ancestor_and_empty_nested_source_recovery(self):
        root = group(tab("nested", group(tab("one"))), tab("dest"), active=0)
        self.core.apply([{"op": "set", "key": "layout/main", "value": root}], "nested")
        args = self.args(destination="main", destination_version=2, destination_path=[])
        args["context"].update(tab_path=[0])
        self.invoke("tabs.move_to_group", args)
        result = self.root()
        self.assertEqual(result["tabs"][0]["node"], group(tab("No tabs", leaf("tabs-empty"))))
        self.assertEqual(result["tabs"][-1], tab("one"))
        self.assertEqual(result["active"], 2)
        self.no_effects()

    def test_whole_group_move_keeps_inner_selection_and_sizes(self):
        nested = {"split": "h", "sizes": [3, {"cells": 8}], "children": [leaf("one"), leaf("three")]}
        source = {"split": "v", "sizes": [2, 1], "children": [group(tab("nested", nested), tab("three"), active=1), group(tab("dest"))]}
        self.core.apply([{"op": "set", "key": "layout/main", "value": source}], "split")
        args = self.args(destination="main", destination_version=2, destination_path=[1], group=True)
        args["context"].update(tab_path=[0], view="three")
        self.invoke("tabs.move_to_group", args)
        self.assertEqual(self.root()["children"][1]["tabs"][-1]["node"], source["children"][0])
        self.assertEqual(self.root()["sizes"], [2, 1])
        self.assertEqual(self.root()["children"][0]["tabs"][0]["node"], leaf("tabs-empty"))
        self.no_effects()

    def test_refuses_current_group_and_moving_into_descendant(self):
        for group_mode, path in ((False, []), (True, []), (True, [1])):
            with self.subTest(group=group_mode, path=path):
                args = self.move_args()
                args.update(group=group_mode, destination_path=path)
                self.refused(args, "itself or a descendant")
        args = self.move_args()
        args["context"]["tab_index"] = 1
        self.refused(args, "itself or a descendant")

    def test_cross_layout_root_normalization_is_one_multi_key_transaction(self):
        args = self.args(destination="other", destination_version=1)
        self.invoke("tabs.move_to_group", args)
        self.assertEqual(self.root("other"), group(tab("main", leaf("other")), tab("one"), active=1))
        self.assertEqual({o["key"] for o in self.core.transactions[0][1]}, {"layout/main", "layout/other"})
        self.assertEqual(len(self.core.transactions), 1)
        self.no_effects()

    def test_stale_source_and_destination_versions_refused(self):
        for side in ("source", "target"):
            args = self.move_args()
            if side == "source":
                args["context"]["layout_version"] = 0
            else:
                args["destination_version"] = 0
            self.refused(args)

    def test_cas_conflict_is_not_retried_even_if_selected_tree_is_unchanged(self):
        count = []
        def conflict(ops, note):
            count.append(ops)
            raise VqroError("changed", "conflict")
        with mock.patch.object(self.core, "apply", side_effect=conflict):
            self.refused(self.move_args())
        self.assertEqual(len(count), 1)

    def test_picker_breadcrumbs_disabled_current_and_original_context(self):
        reply = self.invoke("tabs.move_to_group", self.args())
        rows = self.core.live[reply["client"]["popup"]["view"]]["items"]
        here = next(r for r in rows if r.get("disabled"))
        self.assertIn("current group", here["text"])
        row = next(r for r in rows if r.get("args", {}).get("destination_path") == [1])
        self.assertIn("destination", row["text"])
        self.assertEqual(row["args"]["context"], self.args()["context"])
        self.assertEqual(row["args"]["destination_version"], 1)
        self.assertTrue(self.invoke("tabs.move_to_group", row["args"])["client"]["close"])
        self.refused(row["args"])

    def test_shared_picker_cannot_retarget_source_from_another_window(self):
        first = self.args()
        second = self.args()
        second["context"]["tab_index"] = 2
        self.invoke("tabs.move_to_group", first)
        reply = self.invoke("tabs.move_to_group", second)
        rows = self.core.live[reply["client"]["popup"]["view"]]["items"]
        row = next(r for r in rows if r.get("command"))
        self.refused(dict(row["args"], context=first["context"]))

    def test_deep_shift_and_unmoved_active_tab_selection(self):
        root = group(tab("one"), tab("branch", {"split": "h", "sizes": [1, 2], "children": [
            leaf("three"), group(tab("hidden", group(tab("dest"))), active=0)]}), tab("three"), active=2)
        self.core.apply([{"op": "set", "key": "layout/main", "value": root}], "deep")
        args = self.args(destination="main", destination_version=2, destination_path=[1, 1, 0])
        self.invoke("tabs.move_to_group", args)
        result = self.root()
        nested = result["tabs"][0]["node"]["children"][1]
        self.assertEqual(result["active"], 0)
        self.assertEqual(nested["active"], 0)
        self.assertEqual(nested["tabs"][0]["node"], group(tab("dest"), tab("one"), active=1))
        self.assertEqual(result["tabs"][0]["node"]["sizes"], [1, 2])
        self.no_effects()

    def test_cross_layout_cas_conflict_does_not_retry_an_unchanged_target_group(self):
        self.core.apply([{"op": "set", "key": "layout/other", "value": group(tab("other"))}], "target")
        calls = []
        def interfere(ops):
            calls.append(ops)
            self.core.before_move = None
            root = self.root("other")
            root["tabs"].append(tab("three"))
            self.core.apply([{"op": "set", "key": "layout/other", "value": root}], "concurrent append")
        self.core.before_move = interfere
        with self.assertRaises(VqroError) as error:
            self.invoke("tabs.move_to_group", self.args(destination="other", destination_path=[], destination_version=2))
        self.assertIn("select again; nothing moved", str(error.exception))
        self.assertEqual(self.root(), self.source)
        self.assertEqual(self.root("other"), group(tab("other"), tab("three")))
        self.assertEqual(len(calls), 1)
        self.no_effects()

    def test_unknown_move_outcome_does_not_claim_no_move_or_retry(self):
        with mock.patch.object(self.core, "apply", side_effect=VqroError("outcome unknown", "indeterminate")) as apply:
            with self.assertRaises(VqroError) as error:
                self.invoke("tabs.move_to_group", self.move_args())
        self.assertEqual(error.exception.kind, "indeterminate")
        self.assertNotIn("nothing moved", str(error.exception))
        self.assertEqual(apply.call_count, 1)

    def test_move_arguments_and_source_version_are_required_before_effects(self):
        args = self.move_args()
        del args["context"]["layout_version"]
        for changed in (args, dict(self.move_args(), destination_version=True),
                        dict(self.move_args(), destination_path=[True]), dict(self.move_args(), group="yes")):
            with self.assertRaises(VqroError) as error:
                self.invoke("tabs.move_to_group", changed)
            self.assertEqual(error.exception.kind, "invalid")
        args = self.move_args()
        del args["destination_version"]
        with self.assertRaises(VqroError) as error:
            self.invoke("tabs.move_to_group", args)
        self.assertIn("missing destination_version", str(error.exception))
        self.no_effects()

    def test_group_launch_calls_existing_shell_once_at_exact_nested_target(self):
        context = {"layout": "main", "layout_version": 1, "tab_path": [1]}
        reply = self.invoke("tabs.new_in_group", {"context": context})
        row = self.core.live[reply["client"]["popup"]["view"]]["items"][0]
        result = self.invoke(row["command"], row["args"])
        root = self.root()
        self.assertEqual(root["tabs"][0], self.source["tabs"][0])
        self.assertEqual(root["active"], 1)
        self.assertEqual(len(root["tabs"][1]["node"]["tabs"]), 2)
        self.assertEqual(root["tabs"][1]["node"]["tabs"][-1]["node"], leaf("term-" + result["resource"]))
        self.assertEqual(len([c for c in self.core.calls if c[0] == "resource.spawn"]), 1)
        with self.assertRaises(VqroError):
            self.invoke(row["command"], row["args"])
        self.assertEqual(len([c for c in self.core.calls if c[0] == "resource.spawn"]), 1)

    def test_tab_menu_move_focuses_visible_selected_leaf_not_a_hidden_tab(self):
        moving = group(tab("hidden", leaf("three")), tab("selected", leaf("one")), active=1)
        source = group(tab("moving", moving), tab("destination", group(tab("dest"))))
        self.core.apply([{"op": "set", "key": "layout/main", "value": source}], "selected nested tab")
        args = self.move_args()
        del args["context"]["view"]  # Tab-menu contexts do not contain a focused pane identity.
        result = self.invoke("tabs.move_to_group", args)
        self.assertEqual(result["client"]["focus"], {"view": "one", "occurrence": {"entries": [], "view": "one"}})
        self.assertEqual(self.root()["tabs"][0]["node"]["tabs"][-1]["node"], moving)
        self.no_effects()

    def test_root_last_tab_cannot_empty_into_a_same_layout_target(self):
        root = group(tab("only", group(tab("dest"))))
        self.core.apply([{"op": "set", "key": "layout/main", "value": root}], "only root tab")
        self.core.transactions.clear()
        # Every possible destination is either the source group or inside the moving tree.
        # Thus replace_at(root, [], recovery) cannot detach a legal same-layout target.
        for whole_group in (False, True):
            for destination_path in ([], [0]):
                args = self.args(destination="main", destination_version=2,
                                 destination_path=destination_path, group=whole_group)
                self.refused(args, "itself or a descendant")
        self.assertFalse(self.core.transactions)
        self.assertEqual(self.root(), root)

    def test_registered_examples_execute_on_the_fixture(self):
        fixture = copy.deepcopy(self.core.entries)
        for name in ("tabs.move_to_group", "panes.make_group", "tabs.new_in_group"):
            self.core.entries = copy.deepcopy(fixture)
            args = json.loads(self.core.titles[name].split(" Example: ", 1)[1])
            self.invoke(name, args)
        self.no_effects()


if __name__ == "__main__":
    unittest.main()
