"""Stack organization policy over the shipped group picker; no sockets or processes."""
import copy
import unittest
from unittest import mock

from test_tab_workspace_move import MoveCore, leaf, tab, group
from test_workspace_tabs import load, VqroError


def stack(name, *entries, active=0):
    return dict(group(*[dict(entry, id=entry.get("id", f"entry-{i}"))
                       for i, entry in enumerate(entries)], active=active),
                presentation="stack", id=name, title=name, future={"keep": True})


class StackGroups(unittest.TestCase):
    def setUp(self):
        self.core = MoveCore()
        self.original = group(tab("one"), tab("destination", group(tab("dest"))), tab("three"), active=1)
        self.original["future"] = {"keep": True}
        self.original["tabs"][0]["future"] = [1, 2]
        self.core.apply([
            *[{"op": "set", "key": "view/" + v, "value": {"kind": "panel", "title": v}}
              for v in ("one", "dest", "three")],
            {"op": "set", "key": "layout/main", "value": self.original},
            {"op": "set", "key": "workspace/active", "value": {"layout": "main"}},
        ], "fixture")
        self.module = load(self.core, "tabs")["tabs"]
        self.core.transactions.clear()

    def context(self, **extra):
        return dict(layout="main", layout_version=self.core.version("layout/main"), **extra)

    def invoke(self, command, context=None, **args):
        return self.core.invoke(command, dict(args, **({"context": context} if context is not None else {})))

    def root(self):
        return self.core.value("layout/main")

    def set_root(self, root):
        self.core.apply([{"op": "set", "key": "layout/main", "value": root}], "fixture")
        self.core.transactions.clear()

    def undo(self):
        self.assertEqual(len(self.core.transactions), 1)
        before, ops, _ = self.core.transactions[0]
        self.core.apply([dict(op="set", key=op["key"], value=before[op["key"]]["value"],
                              expect=self.core.version(op["key"])) if op["key"] in before else
                         dict(op="delete", key=op["key"], expect=self.core.version(op["key"])) for op in ops], "Undo")

    def no_effects(self):
        self.assertFalse([c for c in self.core.calls if c[0].startswith("resource.")])

    def test_conversion_is_explicit_single_cas_and_exact_undo(self):
        self.assertEqual(self.root(), self.original, "extension startup never migrates existing tabs")
        self.invoke("tabs.convert_to_stack", self.context(tab_path=[]))
        result = self.root()
        self.assertEqual(result["presentation"], "stack")
        self.assertTrue(result["id"])
        self.assertEqual(result["active"], 1)
        self.assertEqual(result["future"], self.original["future"])
        self.assertEqual(result["tabs"][0]["future"], [1, 2])
        self.assertEqual([e["node"] for e in result["tabs"]], [e["node"] for e in self.original["tabs"]])
        self.assertEqual(len({e["id"] for e in result["tabs"]}), 3)
        self.assertEqual(self.core.transactions[0][1][0]["expect"], 1)
        self.undo()
        self.assertEqual(self.root(), self.original)
        self.no_effects()

    def test_conversion_creates_one_explicit_collection_profile_with_exact_undo(self):
        before = copy.deepcopy(self.core.entries)
        self.invoke("tabs.convert_to_stack", self.context(tab_path=[]))
        result = self.root()
        key = "doc/collections/profiles/" + result["id"]
        self.assertEqual(result["profiles"]["agent-view"], key)
        self.assertEqual(self.core.value(key), {"values": {"tools": "summary", "thinking": "hide", "history": "show"}})
        ops = self.core.transactions[0][1]
        self.assertEqual({o["key"] for o in ops}, {"layout/main", key})
        self.assertEqual(next(o["expect"] for o in ops if o["key"] == key), 0)
        self.undo()
        self.assertEqual({k: v["value"] for k, v in self.core.entries.items()}, {k: v["value"] for k, v in before.items()})
        self.no_effects()

    def test_conversion_keeps_an_existing_explicit_profile_and_its_preferences(self):
        profile = {"values": {"tools": "show", "thinking": "show", "history": "hide"}, "future": 1}
        root = copy.deepcopy(self.original)
        root["profiles"] = {"agent-view": "doc/existing-profile", "other": "doc/other-profile"}
        self.core.apply([{"op": "set", "key": "doc/existing-profile", "value": profile}], "fixture")
        self.set_root(root)
        self.invoke("tabs.convert_to_stack", self.context(tab_path=[]))
        self.assertEqual(self.root()["profiles"], root["profiles"])
        self.assertEqual(self.core.value("doc/existing-profile"), profile)
        self.assertEqual(len(self.core.transactions[0][1]), 1)
        self.undo()
        self.assertEqual(self.root(), root)
        self.no_effects()

    def test_profile_creation_conflict_refuses_the_whole_conversion_without_retry(self):
        apply = self.core.apply
        concurrent = {"values": {"tools": "show"}}
        attempts = []
        def conflict(ops, note):
            attempts.append(ops)
            profile = next(o for o in ops if o["key"].startswith("doc/collections/profiles/"))
            self.core.entries[profile["key"]] = {"version": 1, "value": concurrent}
            return apply(ops, note)
        with mock.patch.object(self.core, "apply", side_effect=conflict):
            with self.assertRaises(VqroError) as error:
                self.invoke("tabs.convert_to_stack", self.context(tab_path=[]))
        self.assertEqual(error.exception.kind, "conflict")
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.root(), self.original)
        self.assertEqual(self.core.value(attempts[0][1]["key"]), concurrent)
        self.no_effects()

    def test_malformed_explicit_profile_bindings_refuse_without_partial_changes(self):
        for profiles in ([], {"agent-view": None}, {"agent-view": "view/not-a-profile"}):
            root = dict(self.original, profiles=profiles)
            self.set_root(root)
            before = copy.deepcopy(self.core.entries)
            with self.assertRaises(VqroError) as error:
                self.invoke("tabs.convert_to_stack", self.context(tab_path=[]))
            self.assertEqual(error.exception.kind, "invalid")
            self.assertEqual(self.core.entries, before)
        self.no_effects()

    def test_tabs_conversion_retains_all_stack_metadata_and_exact_undo(self):
        original = stack("s", dict(tab("one"), expanded=False, size={"cells": 12}, min_rows=6), tab("three"), active=1)
        original["profiles"] = {"example": "doc/profile/s"}
        self.set_root(original)
        self.invoke("tabs.convert_to_tabs", self.context(stack_path=[], stack_id="s"))
        expected = copy.deepcopy(original)
        del expected["presentation"]
        self.assertEqual(self.root(), expected)
        self.undo()
        self.assertEqual(self.root(), original)
        self.no_effects()

    def test_migration_picker_converts_one_chosen_group_not_other_groups(self):
        before = copy.deepcopy(self.core.entries)
        reply = self.invoke("tabs.migrate_to_stack")
        self.assertEqual(self.core.entries, before)
        self.assertFalse(self.core.transactions)
        rows = self.core.live[reply["client"]["popup"]["view"]]["items"]
        row = next(r for r in rows if r.get("args", {}).get("_conversion_target", {}).get("tab_path") == [1])
        self.assertIn("destination", row["text"])
        # Real clients supply their current pane context, not necessarily the chosen target group.
        self.core.invoke(row["command"], dict(row["args"], context=self.context(tab_path=[])))
        self.assertNotIn("presentation", self.root())
        self.assertEqual(self.root()["tabs"][1]["node"]["presentation"], "stack")
        self.undo()
        self.assertEqual(self.root(), self.original)
        self.no_effects()

    def test_stale_conversion_and_wrong_stack_identity_refuse_without_retry(self):
        ctx = dict(self.context(tab_path=[]), layout_version=0)
        with self.assertRaises(VqroError) as error:
            self.invoke("tabs.convert_to_stack", ctx)
        self.assertEqual(error.exception.kind, "conflict")
        self.set_root(stack("s", tab("one")))
        with self.assertRaises(VqroError):
            self.invoke("tabs.convert_to_tabs", self.context(stack_path=[], stack_id="wrong"))
        with mock.patch.object(self.core, "apply", side_effect=VqroError("outcome unknown", "indeterminate")) as apply:
            with self.assertRaises(VqroError) as error:
                self.invoke("tabs.convert_to_tabs", self.context(stack_path=[], stack_id="s"))
            self.assertEqual(error.exception.kind, "indeterminate")
            self.assertEqual(apply.call_count, 1)
        self.no_effects()

    def test_move_stack_child_uses_same_picker_and_preserves_complete_entry(self):
        moving = dict(tab("one", group(tab("one"), tab("three"), active=1)), expanded=False,
                      size={"cells": 14}, min_rows=6, unknown={"keep": 1})
        original = stack("s", moving, tab("destination", group(tab("dest"))), active=1)
        self.set_root(original)
        ctx = self.context(stack_path=[], stack_id="s", stack_entry_id="entry-0", view="three")
        reply = self.invoke("tabs.move_stack_child", ctx)
        rows = self.core.live[reply["client"]["popup"]["view"]]["items"]
        row = next(r for r in rows if r.get("args", {}).get("destination_path") == [1])
        self.core.invoke(row["command"], row["args"])
        result = self.root()
        self.assertEqual(result["id"], "s")
        self.assertEqual(result["tabs"][0]["node"]["tabs"][-1], original["tabs"][0])
        self.undo()
        self.assertEqual(self.root(), original)
        self.no_effects()

    def test_move_into_stack_rekeys_collision_only_and_empty_source_is_recovery(self):
        source = stack("s", dict(tab("one"), id="same", expanded=False, unknown=4))
        destination = stack("d", dict(tab("dest"), id="same"))
        self.set_root({"split": "h", "sizes": [1, 2], "children": [source, destination]})
        before = self.root()
        self.invoke("tabs.move_stack_child", self.context(stack_path=[0], stack_id="s", stack_entry_id="same"),
                    destination="main", destination_version=self.core.version("layout/main"), destination_path=[1], destination_stack_id="d")
        after = self.root()
        self.assertNotEqual(after["children"][1]["tabs"][-1]["id"], "same")
        self.assertEqual(after["children"][1]["tabs"][-1]["unknown"], 4)
        self.assertFalse(after["children"][1]["tabs"][-1]["expanded"])
        self.assertEqual(after["children"][0]["tabs"][0]["node"], leaf("tabs-empty"))
        self.assertEqual(after["sizes"], [1, 2])
        self.undo()
        self.assertEqual(self.root(), before)
        self.no_effects()

    def test_stack_picker_stale_versions_identity_and_cross_window_source_refuse(self):
        self.set_root(stack("s", tab("one"), tab("three"), tab("destination", group(tab("dest")))))
        ctx = self.context(stack_path=[], stack_id="s", stack_entry_id="entry-0")
        reply = self.invoke("tabs.move_stack_child", ctx)
        rows = self.core.live[reply["client"]["popup"]["view"]]["items"]
        row = next(r for r in rows if r.get("args", {}).get("destination_path") == [2])
        before = copy.deepcopy(self.core.entries)
        changed = dict(ctx, stack_entry_id="entry-1")
        for args in (dict(row["args"], context=changed),
                     dict(row["args"], destination_version=0),
                     dict(row["args"], context=dict(ctx, layout_version=0)),
                     dict(row["args"], context=dict(ctx, stack_id="wrong"))):
            with self.assertRaises(VqroError) as error:
                self.core.invoke(row["command"], args)
            self.assertEqual(error.exception.kind, "conflict")
            self.assertEqual(self.core.entries, before)
        self.no_effects()

    def test_stack_move_self_descendant_and_unknown_outcome_never_retry(self):
        self.set_root(stack("s", tab("nested", group(tab("one"))), tab("three")))
        ctx = self.context(stack_path=[], stack_id="s", stack_entry_id="entry-0")
        for path in ([], [0]):
            with self.assertRaises(VqroError) as error:
                self.invoke("tabs.move_stack_child", ctx, destination="main", destination_path=path,
                            destination_version=ctx["layout_version"])
            self.assertIn("itself or a descendant", str(error.exception))
        self.core.apply([{"op": "set", "key": "layout/other", "value": group(tab("dest"))}], "fixture")
        for kind in ("conflict", "indeterminate"):
            with mock.patch.object(self.core, "apply", side_effect=VqroError("refused", kind)) as apply:
                with self.assertRaises(VqroError) as error:
                    self.invoke("tabs.move_stack_child", ctx, destination="other", destination_path=[], destination_version=1)
                self.assertEqual(error.exception.kind, kind)
                self.assertEqual(apply.call_count, 1)
                if kind == "indeterminate":
                    self.assertNotIn("nothing moved", str(error.exception))
        self.no_effects()

    def test_move_tab_to_explicit_stack_keeps_old_default_discovery_separate(self):
        destination = stack("d", tab("dest"))
        self.set_root(group(tab("one"), tab("destination", destination), tab("three")))
        self.assertEqual([path for path, _ in self.module["group_paths"](self.root())], [[]])
        ctx = self.context(tab_path=[], tab_index=0)
        reply = self.invoke("tabs.move_to_group", ctx)
        rows = self.core.live[reply["client"]["popup"]["view"]]["items"]
        row = next(r for r in rows if r.get("args", {}).get("destination_path") == [1])
        self.assertIn("Stack: d", row["text"])
        self.assertEqual(row["args"]["destination_stack_id"], "d")
        with self.assertRaises(VqroError):
            self.core.invoke(row["command"], dict(row["args"], destination_stack_id="wrong"))
        self.core.invoke(row["command"], row["args"])
        moved = self.root()["tabs"][0]["node"]["tabs"][-1]
        self.assertTrue(moved["id"])
        self.assertEqual(moved["node"], leaf("one"))
        self.no_effects()

    def test_normal_groups_nested_inside_stack_remain_real_move_sources(self):
        original = stack("s", tab("nested", group(tab("one"))), tab("destination", group(tab("dest"))))
        self.set_root(original)
        self.invoke("tabs.move_to_group", self.context(tab_path=[0], tab_index=0, stack_path=[], stack_id="s", stack_entry_id="entry-0"),
                    destination="main", destination_path=[1], destination_version=self.core.version("layout/main"))
        self.assertEqual(self.root()["tabs"][1]["node"]["tabs"][-1], tab("one"))
        self.assertEqual(self.root()["tabs"][0]["id"], "entry-0")
        self.undo()
        self.assertEqual(self.root(), original)
        self.no_effects()

    def test_repeated_view_move_does_not_focus_another_occurrence_by_view_id(self):
        self.set_root(stack("s", tab("one"), tab("destination", group(tab("one"))), tab("three")))
        result = self.invoke("tabs.move_stack_child", self.context(stack_path=[], stack_id="s", stack_entry_id="entry-0", view="one"),
                             destination="main", destination_path=[1], destination_version=self.core.version("layout/main"))
        self.assertNotIn("focus", result.get("client", {}))
        self.no_effects()

    def test_repeated_views_in_distinct_entries_focus_only_the_moved_occurrence(self):
        nested = stack("destination", tab("one"))
        self.set_root(stack("source", tab("one"), tab("destination", nested)))
        result = self.invoke("tabs.move_stack_child", self.context(stack_path=[], stack_id="source", stack_entry_id="entry-0", view="one"),
                             destination="main", destination_path=[1], destination_stack_id="destination",
                             destination_version=self.core.version("layout/main"))
        moved = self.root()["tabs"][0]["node"]["tabs"][-1]
        self.assertEqual(result["client"]["focus"], {"view": "one", "occurrence": {"view": "one", "entries": [
            {"stack_id": "source", "stack_entry_id": "entry-1"},
            {"stack_id": "destination", "stack_entry_id": moved["id"]}]}})
        self.assertEqual(result["client"]["reveal"], {"occurrence": result["client"]["focus"]["occurrence"]})
        self.no_effects()

    def test_structural_stack_title_does_not_invent_a_first_descendant_focus(self):
        self.set_root(stack("s", tab("moving", group(tab("one"))), tab("destination", group(tab("dest")))))
        result = self.invoke("tabs.move_stack_child", self.context(stack_path=[], stack_id="s", stack_entry_id="entry-0"),
                             destination="main", destination_path=[1], destination_version=self.core.version("layout/main"))
        self.assertNotIn("focus", result.get("client", {}))
        self.no_effects()

    def test_stack_actions_use_frozen_generic_menu_surfaces(self):
        self.assertEqual(self.core.value("menu/tabs.stack-to-tabs")["where"], "stack")
        self.assertEqual(self.core.value("menu/tabs.stack-to-tabs")["command"], "tabs.convert_to_tabs")
        self.assertEqual(self.core.value("menu/tabs.move-stack-child")["where"], "stack_child")
        self.assertEqual(self.core.value("menu/tabs.move-stack-child")["command"], "tabs.move_stack_child")
        self.no_effects()

    def test_conversion_preserves_existing_ids_and_rekeys_only_duplicates(self):
        root = copy.deepcopy(self.original)
        root.update(id="container", title="Named")
        root["tabs"][0].update(id="same", expanded=False, size={"cells": 12})
        root["tabs"][1]["id"] = "same"
        root["tabs"][2]["id"] = "unique"
        self.set_root(root)
        self.invoke("tabs.convert_to_stack", self.context(tab_path=[]))
        result = self.root()
        self.assertEqual(result["id"], "container")
        self.assertEqual(result["title"], "Named")
        self.assertEqual(result["tabs"][0], root["tabs"][0])
        self.assertNotEqual(result["tabs"][1]["id"], "same")
        self.assertEqual(result["tabs"][2]["id"], "unique")
        self.undo()
        self.assertEqual(self.root(), root)

    def test_migration_selection_is_version_fenced_and_never_lists_stacks_as_groups(self):
        self.set_root(stack("s", tab("destination", group(tab("dest")))))
        reply = self.invoke("tabs.migrate_to_stack")
        rows = self.core.live[reply["client"]["popup"]["view"]]["items"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["args"]["_conversion_target"]["tab_path"], [0])
        self.set_root(self.root())  # A new version, even with identical contents, retires the selection.
        with self.assertRaises(VqroError) as error:
            self.core.invoke(row["command"], row["args"])
        self.assertEqual(error.exception.kind, "conflict")
        self.assertFalse(self.core.transactions)
        self.no_effects()

    def test_stack_move_malformed_context_refuses_before_any_write(self):
        self.set_root(stack("s", tab("one")))
        ctx = self.context(stack_path=[], stack_id="s", stack_entry_id="entry-0")
        for field, value in (("stack_path", "0"), ("stack_path", [True]), ("stack_id", ""),
                             ("stack_entry_id", 1), ("layout_version", True)):
            with self.subTest(field=field, value=value):
                with self.assertRaises(VqroError) as error:
                    self.invoke("tabs.move_stack_child", dict(ctx, **{field: value}))
                self.assertEqual(error.exception.kind, "invalid")
        missing = dict(ctx)
        del missing["layout_version"]
        with self.assertRaises(VqroError) as error:
            self.invoke("tabs.move_stack_child", missing)
        self.assertIn("missing context.layout_version", str(error.exception))
        self.assertFalse(self.core.transactions)
        self.no_effects()

    def test_unlabelled_legacy_workspace_move_cannot_append_an_idless_stack_child(self):
        self.core.apply([{"op": "set", "key": "layout/other", "value": stack("d", tab("dest"))}], "fixture")
        with self.assertRaises(VqroError) as error:
            self.invoke("tabs.move_to_workspace", self.context(tab_path=[], tab_index=0),
                        destination="other", destination_path=[], destination_version=1)
        self.assertEqual(error.exception.kind, "conflict")
        self.no_effects()

    def test_close_ended_preserves_a_stack_even_inside_an_ended_enclosing_tab(self):
        self.core.resources["ended"] = {"id": "ended", "kind": "terminal", "state": "finished"}
        self.core.apply([{"op": "set", "key": "view/one", "value": {"kind": "terminal", "resource": "ended"}}], "fixture")
        original = group(tab("enclosing", stack("s", tab("one"))))
        self.set_root(original)
        self.invoke("tabs.close_ended")
        self.assertEqual(self.root(), original)
        self.assertFalse(self.core.transactions)
        self.no_effects()

    def test_legacy_close_cannot_stop_a_stack_child_or_prune_it_implicitly(self):
        original = stack("s", tab("one"))
        self.set_root(original)
        with self.assertRaises(VqroError) as error:
            self.invoke("tabs.close", self.context(tab_path=[], tab_index=0), keep=True)
        self.assertIn("Stack", str(error.exception))
        self.invoke("tabs.close_ended")
        self.assertEqual(self.root(), original)
        self.no_effects()


if __name__ == "__main__":
    unittest.main()
