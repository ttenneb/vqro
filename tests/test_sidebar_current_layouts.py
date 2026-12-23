"""Collapsed places retain bounded per-window current membership, without publishing their children."""
import copy
import unittest
from unittest import mock

from test_sidebar import load


class CollapsedCurrentLayouts(unittest.TestCase):
    def test_closed_place_keeps_own_layout_and_descendant_membership_without_children(self):
        module = load()
        row = {"id": "ws:root", "text": "Root", "expanded": True,
               "current_when": {"layout": "root"}, "children": [
                   {"id": "a", "current_when": {"layout": "worktree-a"}},
                   {"id": "again", "current_when": {"layout": "worktree-a"}},
                   {"id": "own", "current_when": {"layout": "root"}},
                   {"id": "group", "children": [
                       {"id": "b", "current_when": {"layout": "worktree-b"}}]},
                   {"id": "unknown", "current_when": {"layout": None}}]}
        original = copy.deepcopy(row)
        closed = module["collapse"]([row], {row["id"]})[0]
        self.assertNotIn("children", closed)
        self.assertFalse(closed["expanded"])
        self.assertTrue(closed["has_children"])
        self.assertEqual(closed["current_when"].get("layout"), "root")
        self.assertEqual(closed["current_when"].get("layouts", []), ["worktree-a", "worktree-b"])
        self.assertEqual(row, original, "the open tree and legacy own-layout predicate are untouched")

    def test_live_projection_keeps_reselection_token_and_bounded_collapsed_membership(self):
        module = load()
        limit = module["WORKTREES_DEFAULT"]["limit"]
        row = {"id": "ws:root", "text": "Root", "current_when": {"layout": "root"},
               "children": [{"id": str(i), "current_when": {"layout": f"wt-{i}"}}
                            for i in range(limit + 5)]}
        closed = module["collapse"]([row], {row["id"]})
        publish = module["publish_snapshot"]
        module["ext"].published.clear()  # exclude the loader's initial publication from this action
        with mock.patch.dict(publish.__globals__, {
                "build": lambda: closed, "fit": lambda items: (items, len(items)),
                "toolbar": lambda: [], "view_panel": lambda: {},
                "settings_page": lambda: {}, "status_counts": lambda: {}}):
            for token in (71, 72):
                module["workspace_focus"][0] = token
                publish()
        projections = [value for name, value in module["ext"].published if name == "sidebar"]
        self.assertEqual([value["workspace_focus"] for value in projections], [71, 72],
                         "same-row reselection must still publish the transient relay130 token")
        self.assertEqual(projections[0]["items"], projections[1]["items"])
        item = projections[-1]["items"][0]
        self.assertNotIn("children", item)
        self.assertEqual(item["current_when"], {"layout": "root",
                         "layouts": [f"wt-{i}" for i in range(limit)]})
        self.assertEqual(module["ext"].entries, {}, "live hints are not persisted workspace data")

    def test_open_place_keeps_specific_child_marks_and_does_not_gain_group_aliases(self):
        module = load()
        row = {"id": "ws:root", "text": "Root", "current_when": {"layout": "root"},
               "children": [{"id": "a", "current_when": {"layout": "worktree-a"}}]}
        opened = module["collapse"]([row], set())[0]
        self.assertEqual(opened["current_when"], {"layout": "root"})
        self.assertEqual(opened["children"], row["children"])

    def test_descendant_cap_has_explicit_non_guessing_overflow_behavior(self):
        module = load()
        limit = module["WORKTREES_DEFAULT"]["limit"]
        row = {"id": "ws:root", "text": "Root", "current_when": {"layout": "root"},
               "children": [{"id": str(i), "current_when": {"layout": f"worktree-{i}"}}
                            for i in range(limit + 5)]}
        closed = module["collapse"]([row], {row["id"]})[0]
        aliases = closed["current_when"].get("layouts", [])
        self.assertEqual(aliases, [f"worktree-{i}" for i in range(limit)])
        self.assertNotIn(f"worktree-{limit}", aliases, "past the cap is not declared or guessed")
        opened = module["collapse"]([row], set())[0]
        self.assertEqual(opened["children"][limit]["current_when"], {"layout": f"worktree-{limit}"},
                         "explicit expansion restores the specific target's declaration")

    def test_scale_many_closed_places_keep_one_small_bounded_row_each(self):
        module = load()
        limit = module["WORKTREES_DEFAULT"]["limit"]
        places = [{"id": f"ws:{n}", "text": f"Workspace {n}", "current_when": {"layout": f"root-{n}"},
                   "children": [{"id": f"{n}:{i}", "text": "Hidden detail " * 20,
                                 "current_when": {"layout": f"wt-{n}-{i}"}}
                                for i in range(100)]} for n in range(250)]
        closed = module["collapse"](places, {row["id"] for row in places})
        self.assertEqual(len(closed), 250)
        for row in closed:
            self.assertNotIn("children", row)
            self.assertEqual(len(row["current_when"].get("layouts", [])), limit)
            self.assertLess(module["encoded"](row), 1024, "a closed place stays small at sidebar scale")


if __name__ == "__main__":
    unittest.main()
