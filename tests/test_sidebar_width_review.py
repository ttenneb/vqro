"""Review regressions: independent caches, real listener recovery, frame races and saved Undo."""
import copy
import types
import unittest
from unittest import mock

import test_sidebar_width as fixture
PREFS = fixture.PREFS
from test_workspace_tabs import Core, load, vqro_ext

MARKER = "doc/sidebar/fixed-width-migration"


class WidthReview(unittest.TestCase):
    core = fixture.SidebarWidth.core

    def test_unchanged_source_still_carries_a_commit_time_version_fence(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        module["width_cmd"]({"text": "30"})
        version = core.version("layout/a")
        ops = module["width_ops"](30, ("layout/a", [{"cells": 30}, 3], version))
        self.assertTrue(any(op["key"] == "layout/a" and op["expect"] == version for op in ops))
        root = copy.deepcopy(core.value("layout/a")); root["sizes"][0] = {"cells": 44}
        core.apply([{"op": "set", "key": "layout/a", "value": root}], "intervening resize")
        with self.assertRaises(vqro_ext.VqroError):
            core.apply(ops, "stale proposal")
        self.assertEqual(core.value("layout/a")["sizes"][0], {"cells": 44})

    def test_unchanged_setting_fences_repairs_and_explicit_proposals_at_adoption(self):
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                core = self.core({"cells": 30}, 30)
                module = load(core, "sidebar")["sidebar"]
                module["width_cmd"]({"text": "30"})
                core.value("layout/a")["sizes"][0] = {"cells": 39}
                source = ("layout/a", [{"cells": 30}, 3], core.version("layout/a")) if explicit else None
                repair = module["width_ops"](30, source, expected_prefs=core.version(PREFS))
                resized = module["resize_cmd"]({"sizes": [{"cells": 39}, 3], "context": {
                    "layout": "b", "path": [], "layout_version": core.version("layout/b")}})
                self.assertNotIn("layout/a", {c["key"] for c in resized["changes"]}, "A was already39; its version stays unchanged")
                with self.assertRaises(vqro_ext.VqroError):
                    core.apply(repair, "stale repair")
                version, count = core.version(PREFS), len(core.transactions)
                module["reconcile_width"]()
                self.assertEqual((core.version(PREFS), len(core.transactions)), (version, count), "consistent retries must not write a no-op guard")
                self.assertTrue(all(core.value("layout/"+name)["sizes"][0] == {"cells": 39} for name in ("a", "b")))

    def test_preference_conflict_retries_without_a_following_noop_transaction(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        module["width_cmd"]({"text": "30"})
        core.value("layout/a")["sizes"][0] = {"cells": 39}
        apply, after_user = core.apply, []
        def race(ops, note, **kwargs):
            core.apply = apply
            module["resize_cmd"]({"sizes": [{"cells": 39}, 3], "context": {
                "layout": "b", "path": [], "layout_version": core.version("layout/b")}})
            after_user.append((core.version(PREFS), len(core.transactions)))
            return apply(ops, note, **kwargs)
        core.apply = race
        module["reconcile_width"]()
        self.assertTrue(all(core.value("layout/"+name)["sizes"][0] == {"cells": 39} for name in ("a", "b")))
        self.assertEqual((core.version(PREFS), len(core.transactions)), after_user[0])

    def test_absolute_resize_requires_current_source_version(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        module["width_cmd"]({"text": "30"})
        version = core.version("layout/a")
        root = copy.deepcopy(core.value("layout/a")); root["sizes"][1] = 99
        core.apply([{"op": "set", "key": "layout/a", "value": root}], "concurrent weights")
        before = copy.deepcopy(core.entries)
        with self.assertRaises(vqro_ext.VqroError) as error:
            module["resize_cmd"]({"sizes": [{"cells": 37}, 70], "context": {"layout": "a", "path": [], "layout_version": version}})
        self.assertEqual(error.exception.kind, "conflict")
        self.assertEqual(core.entries, before)
        with self.assertRaises(vqro_ext.VqroError):
            module["resize_cmd"]({"sizes": [{"cells": 37}, 70], "context": {"layout": "a", "path": []}})

    def test_relative_key_recomputes_after_sidebar_rejects_an_independently_stale_cache(self):
        core = self.core({"cells": 30}, 30)
        sidebar = load(core, "sidebar")["sidebar"]
        sidebar["width_cmd"]({"text": "30"})
        lag = Core(); lag.entries = copy.deepcopy(core.entries)
        panes = load(lag, "panes")["panes"]
        core_calls = lag.call
        lag.call = lambda method, params=None: core.call(method, params) if method == "command.list" else core_calls(method, params)
        lag.invoke = lambda name, args=None: core.handlers[name](args or {})
        def fresh():
            lag.entries = copy.deepcopy(core.entries)
        lag.fresh = mock.Mock(side_effect=fresh)
        lag.retrying = types.MethodType(vqro_ext.Extension.retrying, lag)
        sidebar["width_cmd"]({"text": "35"})
        panes["resize"]({"dir": "right", "context": {"layout": "a", "path": [0], "view": "sidebar"}})
        self.assertEqual(core.value(PREFS)["width"], 40, "a relative step cannot silently disappear")
        self.assertEqual(lag.fresh.call_count, 1)

    def test_real_listener_conflict_retries_pending_raw_resize_on_missed(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        module["width_cmd"]({"text": "30"})
        core.value("layout/a")["sizes"][0] = {"cells": 39}
        core.retrying = types.MethodType(vqro_ext.Extension.retrying, core)
        core.defer = mock.Mock()
        core.conflict_once = True
        fn = module["on_event"]
        event = {"author": "client:123", "note": "resize", "changes": [{"key": "layout/a"}]}
        vqro_ext.Extension._listen(core, fn, ("entries", event))
        self.assertIn(fn, core._deferred)
        self.assertEqual(core.defer.call_count, 1)
        vqro_ext.Extension._listen(core, fn, ("missed", {"reason": "retry"}), retry=True)
        self.assertNotIn(fn, core._deferred)
        self.assertEqual(core.value(PREFS)["width"], 39)
        self.assertTrue(all(core.value("layout/"+name)["sizes"][0] == {"cells": 39} for name in ("a", "b")))

    def test_pending_intent_is_fenced_against_a_newer_raw_resize_at_commit(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        module["width_cmd"]({"text": "30"})
        core.value("layout/a")["sizes"][0] = {"cells": 39}
        core.retrying = types.MethodType(vqro_ext.Extension.retrying, core)
        core.defer = mock.Mock()
        apply = core.apply
        def race(ops, note, **kwargs):
            core.apply = apply
            root = copy.deepcopy(core.value("layout/a")); root["sizes"][0] = {"cells": 42}
            apply([{"op": "set", "key": "layout/a", "value": root}], "resize")
            return apply(ops, note, **kwargs)
        core.apply = race
        fn = module["on_event"]
        event = {"author": "client:123", "note": "resize", "changes": [{"key": "layout/a"}]}
        vqro_ext.Extension._listen(core, fn, ("entries", event))
        self.assertEqual(core.value(PREFS)["width"], 30, "stale intent must not partially adopt")
        self.assertEqual(core.value("layout/a")["sizes"][0], {"cells": 42})
        vqro_ext.Extension._listen(core, fn, ("entries", event))
        self.assertEqual(core.value(PREFS)["width"], 42)
        self.assertEqual(core.value("layout/b")["sizes"][0], {"cells": 42})

    def test_invalidated_intent_does_not_recreate_a_preference_after_ratio_undo(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        module["width_cmd"]({"text": "30"})
        core.value("layout/a")["sizes"][0] = {"cells": 39}
        core.retrying = types.MethodType(vqro_ext.Extension.retrying, core)
        core.defer = mock.Mock(); core.conflict_once = True
        fn = module["on_event"]
        vqro_ext.Extension._listen(core, fn, ("entries", {"author": "client:123", "note": "resize", "changes": [{"key": "layout/a"}]}))
        ops = [{"op": "delete", "key": PREFS}]
        for name in ("a", "b"):
            root = copy.deepcopy(core.value("layout/"+name)); root["sizes"][0] = 1; root.pop("resize", None)
            ops.append({"op": "set", "key": "layout/"+name, "value": root})
        core.apply(ops, "migration Undo")
        vqro_ext.Extension._listen(core, fn, ("missed", {"reason": "retry"}), retry=True)
        self.assertIsNone(core.value(PREFS))
        self.assertIsNone(module["pending_width"][0])

    def test_gap_reconciles_fixed_layouts_to_setting_without_remigrating_ratios(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        core.value("layout/a")["sizes"][0] = {"cells": 39}
        module["on_event"]("missed", {"reason": "resync"})
        self.assertEqual(core.value("layout/a")["sizes"][0], {"cells": 30})
        core.value("layout/a")["sizes"][0] = 1
        module["on_event"]("missed", {"reason": "resync"})
        self.assertEqual(core.value("layout/a")["sizes"][0], 1)

    def test_stale_extension_frame_cannot_reset_a_newer_global_setting(self):
        core = self.core({"cells": 30}, 30)
        modules = load(core, "sidebar", "workspaces")
        ops = modules["workspaces"]["create"]("late", None, "Late", {"id": "r1", "argv": ["sh"]})
        modules["sidebar"]["width_cmd"]({"text": "40"})
        core.apply(ops, "workspaces: open Late")
        modules["sidebar"]["on_event"]("entries", {"author": "ext:workspaces", "note": "workspaces: open Late", "changes": [{"key": op["key"]} for op in ops]})
        self.assertEqual(core.value(PREFS)["width"], 40)
        self.assertEqual(core.value("layout/late")["sizes"][0], {"cells": 40})
        self.assertEqual(core.value("layout/a")["sizes"][0], {"cells": 40})

    def test_migration_undo_survives_restart_and_unrelated_preferences_until_explicit_conversion(self):
        for saved_width in (None, 35):
            with self.subTest(saved_width=saved_width):
                core = self.core(1, saved_width)
                module = load(core, "sidebar")["sidebar"]
                core.undo()
                self.assertEqual(core.value("layout/a")["sizes"][0], 1)
                module = load(core, "sidebar")["sidebar"]
                self.assertEqual(core.value("layout/a")["sizes"][0], 1)
                self.assertEqual(core.value(MARKER), {"version": 1})
                prefs = dict(core.value(PREFS) or {}, pages=False)
                core.apply([{"op": "set", "key": PREFS, "value": prefs}], "sidebar: pages")
                module["on_event"]("entries", {"author": "ext:sidebar", "note": "sidebar: pages", "changes": [{"key": PREFS}]})
                self.assertEqual(core.value("layout/a")["sizes"][0], 1)
                rows = module["settings_page"]()["items"]
                self.assertTrue(any("using per-workspace sizes" in row.get("text", "") for row in rows))
                self.assertTrue(any(row.get("command") == "sidebar.convert_width" for row in rows))
                module["convert_width_cmd"]({})
                self.assertEqual(core.value("layout/a")["sizes"][0], {"cells": saved_width or 30})
                core.undo()
                self.assertEqual(core.value("layout/a")["sizes"][0], 1)
                self.assertEqual(core.value(MARKER), {"version": 1})


if __name__ == "__main__":
    unittest.main()
