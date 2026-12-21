"""Repository presentation is a tree, not git's mutual worktree graph. No live core or backend."""
import copy
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from test_workspace_tabs import Core, load
from test_sidebar_tree import find


def walk(rows):
    for row in rows:
        yield row
        yield from walk(row.get("children", []))


class WorkspaceTree(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "coop"
        self.repo.mkdir()
        self.node = self.root / "coop-p2-node"
        self.models = self.root / "coop-p2-models"
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.root),
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        self.git("init", "-q", "-b", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "fixture")
        for path in (self.node, self.models):
            self.git("worktree", "add", "-q", "-b", path.name, str(path))
        self.core = Core()
        self.core.entries["doc/settings/workspaces"] = {"value": {"open_shell_when_empty": False}, "version": 1}
        self.mods = load(self.core, "workspaces", "sidebar")
        self.ws, self.sidebar = self.mods["workspaces"], self.mods["sidebar"]

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=fixture@localhost", *args],
                              cwd=self.repo, env=self.env, check=True, capture_output=True, text=True).stdout

    def scan(self, *paths):
        self.core.entries[self.ws["LIST"]] = {"value": {"items": [
            {"path": str(p), "name": "Saved " + p.name} for p in paths]}, "version": 1}
        with mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}):
            self.ws["scan"]()
        return self.core.live["workspaces"]["data"]

    def test_real_git_saved_worktrees_publish_once_under_primary_and_switcher_ids_are_unique(self):
        data = self.scan(self.node, self.models, self.repo)
        self.assertEqual([w["path"] for w in data], [str(self.repo)])
        self.assertEqual(len(self.ws["last_data"][0]), 3, "raw saved facts still authorize existing removal behaviour")
        children = {t["path"]: t for t in data[0]["worktrees"]}
        self.assertEqual(set(children), {str(self.node), str(self.models)})
        for path in (self.node, self.models):
            self.assertTrue(children[str(path)]["open"])
            self.assertEqual(children[str(path)]["name"], "Saved " + path.name)
            self.assertEqual(children[str(path)]["layout"], self.ws["layout_name"](str(path)))
        switcher = self.ws["switcher"]()["items"]
        ids = [r["id"] for r in switcher if "id" in r]
        self.assertEqual(len(ids), len(set(ids)))
        nested = next(r for r in switcher if r.get("args", {}).get("path") == str(self.node))
        self.assertIn({"text": "open", "style": "dim"}, nested["badges"])
        self.assertEqual(nested["menu"][0]["args"], {"path": str(self.node)})

    def test_parent_without_saved_primary_is_deterministic_and_aliases_do_not_repeat(self):
        first = self.scan(self.node, self.models)
        second = self.scan(self.models, self.node)
        self.assertEqual(first, second)
        self.assertEqual(first[0]["path"], str(self.models))
        alias = self.root / "node-alias"
        alias.symlink_to(self.node, target_is_directory=True)
        data = self.scan(self.repo, self.node, alias)
        paths = [os.path.realpath(w["path"]) for w in data] + [
            os.path.realpath(t["path"]) for w in data for t in w.get("worktrees", [])]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(len(data), 1)

    def test_registered_children_survive_worktree_filters_limit_and_level_hiding_with_remove_menu(self):
        self.scan(self.repo, self.node, self.models)
        self.core.entries[self.sidebar["PREFS"]] = {"value": {
            "show": {"worktrees": False}, "worktrees": {"limit": 1, "changed_only": True, "hide_detached": True}}, "version": 1}
        rows = self.sidebar["build"]()
        for path in (self.node, self.models):
            row = find(rows, "wt:" + str(path))
            self.assertIsNotNone(row)
            self.assertIn({"text": "open", "style": "dim"}, row["badges"])
            self.assertIn({"label": "Remove from workspaces", "command": "workspaces.remove",
                           "args": {"path": str(path)}}, row["menu"])
        places = [r for r in walk(rows) if r.get("command") == "workspaces.open"]
        self.assertEqual(len(places), 3)
        self.assertEqual(len({r["id"] for r in places}), 3)

    def test_working_counts_are_local_to_each_layout_and_independent_of_child_filters(self):
        self.scan(self.repo, self.node, self.models)
        for i, path in enumerate((self.repo, self.node, self.models), 1):
            layout = self.ws["layout_name"](str(path))
            rid = f"r{i}"
            self.core.resources[rid] = {"id": rid, "kind": "agent", "state": "live", "cwd": str(path),
                                        "name": path.name, "status": {"state": "working"}}
            self.core.entries[f"view/agent-{rid}"] = {"value": {"kind": "panel", "resource": rid}, "version": 1}
            self.core.entries[f"layout/{layout}"] = {"value": {"tabs": [
                {"title": "Agent", "node": {"view": "agent-" + rid}},
                {"title": "Same agent", "node": {"view": "agent-" + rid}}], "active": 0}, "version": 1}
        for prefs in ({}, {"show": {"tabs": False, "panes": False}, "worktrees": {"changed_only": True, "limit": 1}}):
            self.core.entries[self.sidebar["PREFS"]] = {"value": copy.deepcopy(prefs), "version": 1}
            rows = self.sidebar["build"]()
            for prefix, path in (("ws:", self.repo), ("wt:", self.node), ("wt:", self.models)):
                row = find(rows, prefix + str(path))
                self.assertIn({"text": "1 working", "style": "info"}, row["badges"])
                self.assertNotIn({"text": "3 working", "style": "info"}, row["badges"])


if __name__ == "__main__":
    unittest.main()
