"""Workspaces own their tabs: one layout per workspace, layout settings, sidebar tabs. No sockets/processes."""
import copy
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

EXT = Path(os.environ.get("VQRO_TEST_EXTENSIONS_DIR", Path(__file__).resolve().parents[1] / "extensions"))
sys.path.insert(0, str(EXT))
import vqro_ext  # noqa: E402
from vqro_ext import VqroError  # noqa: E402


class Core:
    """The public surface the extensions use, over an in-memory workspace with the store's reference checks."""

    def __init__(self, *_, **__):
        self.entries, self.live, self.resources, self.handlers = {}, {}, {}, {}
        self.inputs, self.titles = {}, {}
        self.cache_lock = threading.RLock()
        self._command_context = threading.local()
        self.calls, self.notes, self.next_id = [], [], 1
        self.vqro, self.name = self, "fake"

    # caches and helpers, as vqro_ext.Extension
    value = vqro_ext.Extension.value
    version = vqro_ext.Extension.version
    active_layout = vqro_ext.Extension.active_layout
    layout_settings = vqro_ext.Extension.layout_settings
    layout_folder = vqro_ext.Extension.layout_folder
    invocation_layout = vqro_ext.Extension.invocation_layout
    context_layout = vqro_ext.Extension.context_layout

    def apply(self, ops, note, *, durability=None, preconditions=None):
        for fence in preconditions or []:
            if self.version(fence['key'])!=fence['expect']:raise VqroError('precondition changed','conflict')
        candidate = copy.deepcopy(self.entries)
        for op in ops:
            if op.get("expect") is not None and op["expect"] != candidate.get(op["key"], {}).get("version", 0):
                raise VqroError("changed", "conflict")
            if op["op"] == "delete":
                candidate.pop(op["key"], None)
            else:
                candidate[op["key"]] = {"value": copy.deepcopy(op["value"]), "version": candidate.get(op["key"], {}).get("version", 0)+1}
        for key, e in candidate.items():
            if key.startswith("layout/"):
                missing = [v for v in vqro_ext.views_in(e["value"]) if "view/"+v not in candidate]
                if missing:
                    raise VqroError(f"{key} references missing view {missing}", "invalid")
        active = candidate.get("workspace/active")
        if active and "layout/"+active["value"]["layout"] not in candidate:
            raise VqroError("active layout missing", "invalid")
        self.entries = candidate
        self.notes.append(note)
        return {"changes": [{"key": op["key"]} for op in ops]}

    def call(self, method, params=None):
        self.calls.append((method, copy.deepcopy(params)))
        if method == "command.list":
            return {"commands": [{"name": name, "available": True} for name in self.handlers]}
        if method == "resource.spawn":
            rid = f"r{self.next_id}"; self.next_id += 1
            self.resources[rid] = {"id": rid, "kind": "terminal", "argv": ["sh"], "state": "live", **params,
                                   "observation": "bound" if params.get("observation") else "unknown"}
            return {"outcome": "observed", "resource": dict(self.resources[rid])}
        if method == "resource.kill":  # closing a pane or tab ends its program (batch 6)
            self.resources[params["resource"]]["state"] = "finished"
            return {"outcome": "observed"}
        return {}

    def retrying(self, fn, attempts=3):
        return fn()

    def fresh(self): pass
    command = vqro_ext.Extension.command
    script_mode = vqro_ext.Extension.script_mode
    refuse = vqro_ext.Extension.refuse
    def on_event(self, fn): return fn
    def publish(self, view, content): self.live[view] = copy.deepcopy(content)
    def notify(self, *_): pass
    def log(self, *_): pass
    def run(self): pass

    def contribute(self, entries, exclusive=None):
        self.apply([{"op": "set", "key": k, "value": dict(v, owner=self.name)} for k, v in entries.items()], "contribute")

    def popup_result(self, result):
        """Publishing live content does not declare a popup view (the real client needs both)."""
        popup = (result.get('client') or {}).get('popup') if isinstance(result, dict) else None
        if isinstance(popup, dict) and isinstance(popup.get('view'), str):
            if self.value('view/' + popup['view']) is None:
                raise VqroError('undeclared popup view: ' + popup['view'], 'invalid')
        return result

    def invoke(self, name, args=None):
        self.calls.append(("command.invoke", {"name": name, "args": copy.deepcopy(args or {})}))
        return self.popup_result(self.handlers[name](args or {}))


def load(core, *names):
    """Run extensions against one shared fake core (they meet only through it)."""
    fake = types.SimpleNamespace(**{k: getattr(vqro_ext, k) for k in ("VqroError", "node_at", "replace_at", "first_tabs", "is_stack", "stack_ancestor", "layout_occurrences", "select_occurrence", "views_in", "spawn_shell")},
                                 Extension=lambda *a, **k: core)
    modules = {}
    with mock.patch.dict(sys.modules, {"vqro_ext": fake}), mock.patch.object(threading, "Thread"):
        for name in names:
            modules[name] = runpy.run_path(str(EXT / f"{name}.py"))
    return modules


def active(core):
    return core.value("workspace/active")["layout"]


def tab_titles(core, layout):
    """The resource each tab shows (its first view's)."""
    root = core.value(f"layout/{layout}")
    tabs = next(n for n in walk(root) if "tabs" in n)
    return [core.value("view/"+vqro_ext.views_in(t["node"])[0])["resource"] for t in tabs["tabs"]]


def walk(n):
    yield n
    for c in n.get("children", []):
        yield from walk(c)
    for t in n.get("tabs", []):
        yield from walk(t["node"])


class WorkspaceTabs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.a, self.b = (os.path.join(self.dir.name, n) for n in ("alpha", "beta"))
        os.mkdir(self.a); os.mkdir(self.b)
        self.core = Core()
        # An existing main layout with the sidebar beside its tabs and a terminal split next to them.
        self.core.apply([
            {"op": "set", "key": "view/sidebar", "value": {"kind": "panel", "items": []}},
            {"op": "set", "key": "view/term-r0", "value": {"kind": "terminal", "resource": "r0"}},
            {"op": "set", "key": "view/term-side", "value": {"kind": "terminal", "resource": "r0"}},
            {"op": "set", "key": "layout/main", "value": {"split": "h", "sizes": [1, 3, 2], "children": [
                {"view": "sidebar"}, {"tabs": [{"title": "sh", "node": {"view": "term-r0"}}], "active": 0}, {"view": "term-side"}]}},
            {"op": "set", "key": "workspace/active", "value": {"layout": "main"}}], "setup")
        self.mods = load(self.core, "tabs", "panes", "workspaces", "sidebar")
        self.ws = self.mods["workspaces"]

    def tearDown(self):
        self.dir.cleanup()

    def spawns(self):
        return [p for m, p in self.core.calls if m == "resource.spawn"]

    def test_navigation_defers_only_existing_view_selection(self):
        with mock.patch.object(self.core, "apply", wraps=self.core.apply) as apply:
            self.mods["tabs"]["show"]("term-r0", "existing")
            self.assertEqual(apply.call_args.kwargs, {"durability": "deferred"})
        with mock.patch.object(self.core, "apply", wraps=self.core.apply) as apply:
            self.mods["tabs"]["show"]("term-r0", "existing", view_value={"kind": "terminal", "resource": "r0", "title": "changed"})
            self.assertNotEqual(apply.call_args.kwargs.get("durability"), "deferred", "mixed view-content writes must remain durable")
        self.core.apply([{"op": "set", "key": "view/new", "value": {"kind": "panel"}}], "setup")
        with mock.patch.object(self.core, "apply", wraps=self.core.apply) as apply:
            self.mods["tabs"]["show"]("new", "new tab")
            self.assertNotEqual(apply.call_args.kwargs.get("durability"), "deferred", "tab creation must remain durable")

    def test_tab_commands_name_a_missing_context_argument_and_separate_a_stale_selection(self):
        target = self.mods["tabs"]["tab_target"]
        with self.assertRaises(VqroError) as missing:
            target({"context": {"layout": "main"}})
        self.assertEqual(missing.exception.kind, "invalid")
        self.assertIn("missing context.tab_path, context.tab_index", str(missing.exception))
        self.assertNotIn("no tab here", str(missing.exception))
        with self.assertRaises(VqroError) as none:
            target({})
        self.assertIn("missing context.layout, context.tab_path, context.tab_index", str(none.exception))
        for stale in ({"layout": "main", "tab_path": [0], "tab_index": 0},      # not a tabs node
                      {"layout": "main", "tab_path": [1], "tab_index": 7}):     # index past the tabs
            with self.assertRaises(VqroError) as gone:
                target({"context": stale})
            self.assertEqual(gone.exception.kind, "conflict", stale)
            self.assertIn("that tab is gone", str(gone.exception))
        with self.assertRaises(VqroError) as layout:
            target({"context": {"layout": "nope", "tab_path": [1], "tab_index": 0}})
        self.assertEqual(layout.exception.kind, "conflict")
        self.assertIn("layout 'nope' does not exist", str(layout.exception))
        self.assertEqual(target({"context": {"layout": "main", "tab_path": [1], "tab_index": 0}})[4], 0)

    def test_required_pane_context_is_invalid_but_a_stale_selection_is_conflict(self):
        for name in ('split', 'rename', 'close', 'swap', 'rotate', 'break', 'move', 'resize', 'layout'):
            with self.subTest(name=name):
                with self.assertRaises(VqroError) as error:
                    self.core.invoke('panes.' + name, {})
                self.assertEqual(error.exception.kind, 'invalid')
                self.assertIn('missing context.layout, context.path', str(error.exception))
        for context, field in (({'layout': 1, 'path': []}, 'layout'),
                               ({'layout': 'main', 'path': '1'}, 'path'),
                               ({'layout': 'main', 'path': [True]}, 'path')):
            with self.assertRaises(VqroError) as error:
                self.mods['panes']['target']({'context': context})
            self.assertEqual(error.exception.kind, 'invalid')
            self.assertIn('invalid context.' + field, str(error.exception))
        for context in ({'layout': 'missing', 'path': []}, {'layout': 'main', 'path': [99]},
                        {'layout': 'main', 'path': [2], 'view': 'different'}):
            with self.assertRaises(VqroError) as error:
                self.mods['panes']['target']({'context': context})
            self.assertEqual(error.exception.kind, 'conflict')
        self.assertFalse(self.spawns())

    def test_missing_command_arguments_are_named_before_effects(self):
        for command, field in (('sidebar.kill', 'resource'), ('panes.show', 'picked'),
                               ('panes.kill', 'context.resource'), ('workspaces.open', 'path'),
                               ('workspaces.shell', 'path'), ('workspaces.remove', 'path')):
            with self.subTest(command=command):
                with self.assertRaises(VqroError) as error:
                    self.core.invoke(command, {})
                self.assertEqual(error.exception.kind, 'invalid')
                self.assertIn('missing ' + field, str(error.exception))
        self.assertFalse(self.spawns())

    def test_tab_context_shape_errors_are_not_stale_selections(self):
        for field, value in (('layout', 2), ('tab_path', '1'), ('tab_path', [-1]),
                             ('tab_index', True), ('tab_index', '0')):
            ctx = {'layout': 'main', 'tab_path': [1], 'tab_index': 0, field: value}
            with self.assertRaises(VqroError) as error:
                self.mods['tabs']['tab_target']({'context': ctx})
            self.assertEqual(error.exception.kind, 'invalid')
            self.assertIn('invalid context.' + field, str(error.exception))

    def test_trial_registration_examples_execute_on_private_fixtures(self):
        # These are the examples callers see in command.list, not a parallel recipe.
        self.core.resources['r0'] = {'id': 'r0', 'kind': 'terminal', 'state': 'live', 'argv': ['sh']}
        for name in ('workspaces.add', 'workspaces.open', 'workspaces.switch', 'tabs.show', 'tabs.close'):
            with self.subTest(name=name):
                title = self.core.titles[name]
                args = json.loads(title.split(' Example: ', 1)[1])
                if name in ('workspaces.add', 'workspaces.open'):
                    # The documented path is an illustrative existing folder, never a live effect.
                    self.assertEqual(args['path'], './project')
                    args['path'] = self.a
                self.core.invoke(name, args)
        self.assertEqual(self.core.live['workspaces.switch']['title'], 'Switch workspace')

    def test_structured_discovery_examples_match_the_already_checked_trial_arguments(self):
        for name in ('tabs.close', 'workspaces.switch'):
            metadata = self.core.command_metadata[name]
            expected = json.loads(self.core.titles[name].split(' Example: ', 1)[1])
            self.assertEqual(metadata['examples'][0]['args'], expected)
            self.assertEqual(metadata['args_schema']['type'], 'object')
            self.assertIn('description', metadata)
        context = self.core.command_metadata['tabs.close']['args_schema']['properties']['context']
        self.assertEqual(context['required'], ['layout', 'tab_path', 'tab_index'])

    def test_declared_placeholder_text_does_not_claim_the_extension_is_stopped(self):
        for name in ("workspaces.switch", "sidebar.view", "sidebar.search"):
            text = " ".join(i.get("text", "") for i in self.core.value("view/" + name)["items"])
            self.assertNotIn("stopped", text, name)
            self.assertIn("No live content available", text, name)

    def test_sidebar_switch_defers_but_sidebar_structure_stays_durable(self):
        self.core.apply([{"op": "set", "key": "layout/other", "value": {"view": "term-r0"}}], "setup")
        with mock.patch.object(self.core, "apply", wraps=self.core.apply) as apply:
            self.mods["sidebar"]["switch"]("switch test", "other")
            self.assertEqual(apply.call_args.kwargs, {"durability": "deferred"})
        with mock.patch.object(self.core, "apply", wraps=self.core.apply) as apply:
            self.core.invoke("sidebar.toggle", {})
            self.assertNotEqual(apply.call_args.kwargs.get("durability"), "deferred")

    def test_sidebar_selection_cannot_pair_an_old_tree_with_a_new_version(self):
        key = "layout/main"
        root = self.core.value(key)
        first_tabs = vqro_ext.first_tabs
        first_tabs(root)["tabs"].append({"title": "second", "node": {"view": "term-side"}})
        self.core.apply([{"op": "set", "key": key, "value": root, "expect": self.core.version(key)}], "setup second tab")
        sidebar = self.mods["sidebar"]
        original = sidebar["first_tabs_path"]
        inserted = False

        def add_tab_after_selection_snapshot(copied_root, path=()):
            nonlocal inserted
            if not inserted:
                inserted = True
                concurrent = self.core.value(key)
                first_tabs(concurrent)["tabs"].append({"title": "concurrent", "node": {"view": "new-tab"}})
                self.core.apply([
                    {"op": "set", "key": "view/new-tab", "value": {"kind": "panel"}},
                    {"op": "set", "key": key, "value": concurrent, "expect": self.core.version(key)},
                ], "durable concurrent tab creation")
            return original(copied_root, path)

        # This hook is after root capture but before operation construction, outside the snapshot
        # lock. A pre-existing race paired the old tree with the just-created tab's new version.
        with mock.patch.dict(sidebar["select_ops"].__globals__, {"first_tabs_path": add_tab_after_selection_snapshot}):
            try:
                sidebar["switch"]("select second", "main", [1], 1)
            except VqroError as error:
                self.assertEqual(error.kind, "conflict")
        self.assertTrue(inserted)
        tabs = first_tabs(self.core.value(key))["tabs"]
        self.assertEqual([tab["title"] for tab in tabs], ["sh", "second", "concurrent"],
                         "navigation must not remove a durably-created concurrent tab")

    def test_required_text_commands_hint_but_optional_and_picker_commands_do_not(self):
        self.assertEqual(self.core.inputs["workspaces.add"], "Folder path, or a new folder name")
        self.assertIn("Branch name", self.core.inputs["workspaces.worktree"])
        self.assertEqual(self.core.inputs["tabs.rename"], "Tab name")
        self.assertEqual(self.core.inputs["panes.rename"], "Pane name")
        self.assertEqual(self.core.inputs["sidebar.search"], "Search text")
        for name in ("panes.move", "tabs.open", "tabs.move", "workspaces.switch", "sidebar.view"):
            self.assertIsNone(self.core.inputs[name], name)

    def test_each_workspace_gets_its_own_tabs_started_in_its_folder(self):
        self.core.handlers["workspaces.open"]({"path": self.a})
        la = self.ws["layout_name"](self.a)
        self.assertEqual(active(self.core), la)
        self.assertEqual(self.spawns(), [{"cwd": self.a, "observation": True}])
        self.assertEqual(self.core.value(f"doc/layout/{la}"), {"cwd": self.a, "title": "alpha"})
        # The sidebar panel carries over; the main layout's terminal beside the tabs does not.
        root = self.core.value(f"layout/{la}")
        self.assertEqual(root["split"], "h"); self.assertEqual(root["children"][0], {"view": "sidebar"})
        self.assertEqual(root["sizes"], [{"cells": 30}, 3]); self.assertNotIn("term-side", vqro_ext.views_in(root))
        # A new tab (and a split) in this workspace starts in its folder; main keeps its own tabs.
        self.core.handlers["tabs.open"]({})
        self.core.handlers["panes.split"]({"context": {"layout": la, "layout_version": self.core.version(f"layout/{la}"), "path": [1, 0]}})
        self.assertEqual([s.get("cwd") for s in self.spawns()], [self.a, self.a, self.a])
        self.assertEqual(tab_titles(self.core, "main"), ["r0"])
        # Second workspace: separate tabs; switching back restores the first one's tabs without spawning.
        self.core.handlers["workspaces.open"]({"path": self.b})
        lb = self.ws["layout_name"](self.b)
        self.assertNotEqual(la, lb); self.assertEqual(active(self.core), lb)
        self.assertEqual(len(tab_titles(self.core, lb)), 1)
        before = len(self.spawns())
        self.core.handlers["workspaces.open"]({"path": self.a})
        self.assertEqual(active(self.core), la); self.assertEqual(len(self.spawns()), before)
        self.assertEqual(len(tab_titles(self.core, la)), 2)
        # The layout name is stable for the folder, however it is written.
        self.assertEqual(self.ws["layout_name"](self.a + "/"), la)

    def test_shell_adds_a_tab_main_switches_back_and_replies_name_the_window_layout(self):
        reply = self.core.handlers["workspaces.shell"]({"path": self.a})  # creates: one shell, not two
        la = self.ws["layout_name"](self.a)
        self.assertEqual(reply["client"]["layout"], la)
        self.assertEqual(len(tab_titles(self.core, la)), 1)
        # Asked from a window showing main, the new tab still goes to the workspace.
        reply = self.core.handlers["workspaces.shell"]({"path": self.a, "context": {"layout": "main"}})
        self.assertEqual(reply["client"]["layout"], la)
        self.assertEqual(len(tab_titles(self.core, la)), 2)
        self.assertEqual(tab_titles(self.core, "main"), ["r0"])
        self.assertEqual(self.core.handlers["workspaces.main"]({})["client"]["layout"], "main")
        self.assertEqual(active(self.core), "main")
        self.assertEqual(len(self.spawns()), 2)
        # Switching to the workspace already shared still tells this window to show it.
        self.assertEqual(self.core.handlers["workspaces.main"]({"context": {"layout": la}})["client"]["layout"], "main")
        # The status bar names each window's own workspace from its context, not shared live content.
        status = self.core.value("menu/workspaces.current")
        self.assertEqual((status["label_context"], status["label"]), ("layout_title", ""))
        self.assertNotIn("workspaces.current", self.core.live)

    def test_closing_a_workspace_last_tab_or_only_pane_opens_the_new_shell_in_its_folder(self):
        self.core.handlers["workspaces.open"]({"path": self.a})
        la = self.ws["layout_name"](self.a)
        ctx = {"layout": la, "layout_version": self.core.version(f"layout/{la}"), "tab_path": [1], "tab_index": 0}
        self.core.handlers["tabs.close"]({"context": ctx})
        self.assertEqual(self.spawns()[-1], {"cwd": self.a, "observation": True})
        ctx = {"layout": la, "layout_version": self.core.version(f"layout/{la}"), "path": [1, 0]}
        self.core.handlers["panes.close"]({"context": ctx})
        self.assertEqual(self.spawns()[-1], {"cwd": self.a, "observation": True})

    def test_main_is_created_with_a_shell_when_missing(self):
        self.core.handlers["workspaces.open"]({"path": self.a})
        self.core.apply([{"op": "delete", "key": "layout/main"}], "drop main")
        self.core.handlers["workspaces.main"]({})
        self.assertEqual(active(self.core), "main")
        self.assertEqual(self.spawns()[-1], {"observation": True})
        self.assertIsNone(self.core.value("doc/layout/main"))

    def test_remove_drops_the_layout_and_views_but_never_programs(self):
        self.core.handlers["workspaces.add"]({"text": self.a})
        self.core.handlers["workspaces.open"]({"path": self.a})
        la = self.ws["layout_name"](self.a)
        view = next(v for v in vqro_ext.views_in(self.core.value(f"layout/{la}")) if v.startswith("term-"))
        self.core.handlers["workspaces.remove"]({"path": self.a})
        self.assertEqual(active(self.core), "main")
        for key in (f"layout/{la}", f"doc/layout/{la}", f"view/{view}"):
            self.assertIsNone(self.core.value(key), key)
        self.assertIsNotNone(self.core.value("view/sidebar"))
        self.assertEqual(self.core.value("doc/workspaces/list"), {"items": []})
        self.assertFalse(any(m == "resource.kill" for m, _ in self.core.calls))

    def test_sidebar_lists_tabs_switches_and_works_without_workspace_data(self):
        sb = self.mods["sidebar"]
        self.core.handlers["workspaces.open"]({"path": self.a})
        self.core.handlers["tabs.open"]({})
        la = self.ws["layout_name"](self.a)
        # Without the workspaces extension's data: every layout with its tabs, titled by its settings.
        self.core.live.pop("workspaces", None)
        rows = sb["build"]()
        layouts = {r["args"]["layout"]: r for r in rows if r.get("id", "").startswith("layout:")}
        self.assertEqual(set(layouts), {"main", la})
        self.assertEqual(layouts[la]["text"], "alpha")
        # Shared content: each window marks the layout it shows itself.
        self.assertEqual(layouts[la]["current_when"], {"layout": la})
        self.assertNotIn("badges", layouts[la])
        tabs = layouts[la]["children"]
        self.assertEqual([t["icon"] for t in tabs], ["○", "●"])
        # Click main's tab: main becomes active, that tab shown.
        main_tab = layouts["main"]["children"][0]
        self.assertEqual(self.core.handlers[main_tab["command"]](main_tab["args"])["client"]["layout"], "main")
        self.assertEqual(active(self.core), "main")
        client = self.core.handlers["sidebar.tab"](dict(tabs[0]["args"]))["client"]
        focus = client["focus"]["view"]
        self.assertEqual((active(self.core), client["layout"]), (la, la))
        self.assertEqual(focus, vqro_ext.views_in(next(n for n in walk(self.core.value(f"layout/{la}")) if "tabs" in n)["tabs"][0]["node"])[0])
        self.assertEqual(next(n for n in walk(self.core.value(f"layout/{la}")) if "tabs" in n)["active"], 0)
        # With workspace data: the workspace row holds its tabs; only main stays under Layouts.
        self.core.live["workspaces"] = {"data": [{"path": self.a, "name": "alpha", "layout": la}]}
        rows = sb["build"]()
        ws = next(r for r in rows if r.get("id") == "ws:"+self.a)
        self.assertEqual([r["id"] for r in ws["children"][:2]], [f"tab:{la}:0", f"tab:{la}:1"])
        self.assertEqual([r["args"]["layout"] for r in rows if r.get("id", "").startswith("layout:")], ["main"])

    def test_commands_act_on_the_invoking_window_layout(self):
        self.core.handlers["workspaces.open"]({"path": self.a})
        la = self.ws["layout_name"](self.a)
        # The shared default is la; a window showing main opens a tab in main, in main's (no) folder.
        self.core.handlers["tabs.open"]({"context": {"layout": "main"}})
        self.assertEqual(len(tab_titles(self.core, "main")), 2)
        self.assertEqual(len(tab_titles(self.core, la)), 1)
        self.assertEqual(self.spawns()[-1], {"observation": True})
        # A window showing la toggles by la: the sidebar there is shown, so hide it everywhere.
        has = self.mods["sidebar"]["has_sidebar"]
        self.core.handlers["sidebar.toggle"]({"context": {"layout": la}})
        self.assertFalse(has(self.core.value(f"layout/{la}")))
        # A new workspace opened from the window showing main frames itself on main's panels.
        self.core.handlers["sidebar.toggle"]({"context": {"layout": "main"}})
        self.core.handlers["workspaces.open"]({"path": self.b, "context": {"layout": "main"}})
        self.assertTrue(has(self.core.value(f"layout/{self.ws['layout_name'](self.b)}")))

    def test_sidebar_toggle_applies_to_every_layout(self):
        self.core.handlers["workspaces.open"]({"path": self.a})
        la = self.ws["layout_name"](self.a)
        has = self.mods["sidebar"]["has_sidebar"]
        self.assertTrue(has(self.core.value(f"layout/{la}")))
        self.core.handlers["sidebar.toggle"]({})  # hidden everywhere; main's 3-way split keeps its other two
        self.assertFalse(has(self.core.value(f"layout/{la}"))); self.assertFalse(has(self.core.value("layout/main")))
        self.assertEqual(self.core.value("layout/main")["sizes"], [3, 2])
        self.core.handlers["sidebar.toggle"]({})  # shown everywhere again
        self.assertTrue(has(self.core.value(f"layout/{la}"))); self.assertTrue(has(self.core.value("layout/main")))

    def test_tabs_keep_working_on_main_without_workspaces(self):
        core = Core()
        mods = load(core, "tabs")
        core.handlers["tabs.open"]({})
        core.handlers["tabs.open"]({"cwd": "/given"})
        self.assertEqual(active(core), "main")
        self.assertEqual([p for m, p in core.calls if m == "resource.spawn"], [{"observation": True}, {"cwd": "/given", "observation": True}])
        self.assertEqual(len(tab_titles(core, "main")), 2)
        self.assertIn("tabs.open", mods["tabs"]["ext"].handlers)


class LaggingCore(Core):
    """A core whose extension cache sees writes only when reloaded (fresh), as between a write and its entries
    event; compare-and-set is checked against the store. Uses the real `retrying` (reload on conflict)."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.store = {}

    retrying = vqro_ext.Extension.retrying

    def apply(self, ops, note, *, durability=None):
        cache, self.entries = self.entries, self.store
        try:
            result = Core.apply(self, ops, note, durability=durability)
            self.store = self.entries
        finally:
            self.entries = cache
        return result

    def fresh(self):
        self.entries = copy.deepcopy(self.store)


class StaleCache(unittest.TestCase):
    def test_two_adds_in_a_row_both_land_though_the_cache_lags(self):
        """Gate flake 20261120-093925 (e2e_workspace_tabs.py:134): the second add read a cache without the first
        and wrote with expect 0; the core refused it (conflict) and add gave up. It must reload and retry."""
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a"), os.path.join(d, "b")
            os.mkdir(a); os.mkdir(b)
            core = LaggingCore()
            load(core, "workspaces")
            core.handlers["workspaces.add"]({"text": a})
            self.assertNotIn("doc/workspaces/list", core.entries, "the cache has not seen the first add yet")
            core.handlers["workspaces.add"]({"text": b})
            self.assertEqual([i["path"] for i in core.store["doc/workspaces/list"]["value"]["items"]], [a, b])
            with self.assertRaises(VqroError) as e:
                core.handlers["workspaces.add"]({"text": a})
            self.assertEqual((e.exception.kind, str(e.exception)), ("conflict", "already added"))


if __name__ == "__main__":
    unittest.main()
