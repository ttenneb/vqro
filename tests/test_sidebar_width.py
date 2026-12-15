"""One sidebar width: policy transactions, migration and coherent CAS snapshots."""
import copy
import unittest
from unittest import mock

from test_workspace_tabs import Core, load, vqro_ext

PREFS = "doc/settings/sidebar"


def tree(size):
    return {"split": "h", "sizes": [size, 3], "children": [
        {"view": "sidebar"}, {"tabs": [{"title": "shell", "node": {"view": "term"}}], "active": 0}]}


class WidthCore(Core):
    def __init__(self):
        super().__init__()
        self.transactions = []
        self.conflict_once = False

    def apply(self, ops, note, **kwargs):
        if self.conflict_once:
            self.conflict_once = False
            self.entries["layout/b"]["version"] += 1
            raise vqro_ext.VqroError("changed", "conflict")
        before = copy.deepcopy(self.entries)
        result = super().apply(ops, note, **kwargs)
        self.transactions.append((note, copy.deepcopy(ops), before))
        return result

    def retrying(self, fn, attempts=3):
        for i in range(attempts):
            try:
                return fn()
            except vqro_ext.VqroError as e:
                if e.kind != "conflict" or i == attempts - 1:
                    raise

    def undo(self):
        _, _, before = self.transactions.pop()
        self.entries = before


class SidebarWidth(unittest.TestCase):
    def core(self, size=1, width=None):
        core = WidthCore()
        ops = [{"op": "set", "key": "view/"+v, "value": {"kind": "panel"}} for v in ("sidebar", "term")]
        ops += [{"op": "set", "key": "layout/"+n, "value": tree(size)} for n in ("a", "b")]
        ops += [{"op": "set", "key": "workspace/active", "value": {"layout": "a"}}]
        if width is not None:
            ops += [{"op": "set", "key": PREFS, "value": {"width": width, "pages": True}}]
        core.apply(ops, "fixture")
        return core

    def test_migration_is_one_undoable_transaction_and_undo_restores_exact_ratios(self):
        core = self.core()
        before = {k: copy.deepcopy(v["value"]) for k, v in core.entries.items() if k.startswith("layout/")}
        module = load(core, "sidebar")["sidebar"]
        tx = next(t for t in core.transactions if t[0] == "sidebar: fixed width")
        self.assertEqual({op["key"] for op in tx[1]}, {"layout/a", "layout/b", PREFS})
        self.assertTrue(all("expect" in op for op in tx[1]))
        self.assertEqual(core.value("layout/a")["sizes"], [{"cells": 30}, 3])
        self.assertEqual(core.value(PREFS)["width"], 30)
        core.undo()
        self.assertEqual({k: v["value"] for k, v in core.entries.items() if k.startswith("layout/")}, before)
        module["on_event"]("entries", {"changes": [{"key": "layout/a"}]})
        self.assertEqual(core.value("layout/a")["sizes"], [1, 3], "Undo must not immediately remigrate")

    def test_typed_width_changes_setting_and_all_layouts_in_one_transaction_and_restarts(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        core.transactions.clear()
        module["width_cmd"]({"text": "42"})
        self.assertEqual(len(core.transactions), 1)
        self.assertEqual(core.value(PREFS), {"width": 42, "pages": True})
        for n in ("a", "b"):
            self.assertEqual(core.value("layout/"+n)["sizes"], [{"cells": 42}, 3])
        load(core, "sidebar")
        self.assertEqual(core.value(PREFS)["width"], 42)
        self.assertEqual(len([t for t in core.transactions if t[0] == "sidebar: fixed width"]), 0)
        self.assertTrue(any(r.get("command") == "sidebar.width" and r.get("prefill") == "42" for r in module["settings_page"]()["items"]))

    def test_resize_command_is_one_transaction_and_one_undo_for_source_setting_and_other_layouts(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        module["width_cmd"]({"text": "30"})  # install the generic resize hook, as migration does
        before = copy.deepcopy(core.entries)
        core.transactions.clear()
        module["resize_cmd"]({"sizes": [{"cells": 46}, 70], "context": {"layout": "a", "path": [], "layout_version": core.version("layout/a")}})
        self.assertEqual(len(core.transactions), 1)
        self.assertEqual({op["key"] for op in core.transactions[0][1]}, {PREFS, "layout/a", "layout/b"})
        self.assertEqual(core.value("layout/a")["sizes"], [{"cells": 46}, 70])
        self.assertEqual(core.value("layout/b")["sizes"], [{"cells": 46}, 3])
        core.undo()
        self.assertEqual(core.entries, before)
        module["on_event"]("entries", {"changes": [{"key": k} for k in (PREFS, "layout/a", "layout/b")]})
        self.assertEqual(core.entries, before, "Undo is not counteracted by the observer")

    def test_legacy_raw_resize_propagates_but_switching_does_not_write_width(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        module["width_cmd"]({"text": "30"})
        core.value("layout/a")["sizes"][0] = {"cells": 39}
        core.transactions.clear()
        module["on_event"]("entries", {"author": "client:123", "note": "resize", "changes": [{"key": "layout/a"}]})
        self.assertEqual(len(core.transactions), 1)
        self.assertEqual(core.value(PREFS)["width"], 39)
        self.assertEqual(core.value("layout/b")["sizes"][0], {"cells": 39})
        core.transactions.clear()
        module["on_event"]("entries", {"changes": [{"key": "workspace/active"}]})
        self.assertEqual(core.transactions, [])

    def test_value_and_version_are_read_under_the_same_lock(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        original_value, original_version = core.value, core.version
        def value(key, default=None):
            self.assertTrue(core.cache_lock._is_owned(), key)
            return original_value(key, default)
        def version(key):
            self.assertTrue(core.cache_lock._is_owned(), key)
            return original_version(key)
        with mock.patch.object(core, "value", value), mock.patch.object(core, "version", version):
            module["width_ops"](41)
            module["select_ops"]("b", [1], 0)

    def test_width_setting_rejects_noninteger_and_out_of_bounds(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        for value in ("", "0", "-1", "65536", "2.5", "true"):
            with self.subTest(value=value), self.assertRaises(vqro_ext.VqroError):
                module["width_cmd"]({"text": value})

    def test_propagation_retries_conflict_and_preserves_other_fields(self):
        core = self.core({"cells": 30}, 30)
        module = load(core, "sidebar")["sidebar"]
        core.conflict_once = True
        module["width_cmd"]({"text": "37"})
        self.assertEqual(core.value("layout/b")["sizes"], [{"cells": 37}, 3])
        self.assertEqual(core.value(PREFS)["pages"], True)

    def test_new_workspace_and_switch_keep_the_stored_width(self):
        core = self.core({"cells": 30}, 44)
        modules = load(core, "sidebar", "workspaces")
        # Existing source width can be stale: the single setting owns all new sidebar frames.
        ops = modules["workspaces"]["create"]("new", None, "New", {"id": "r1", "argv": ["sh"]})
        core.apply(ops, "new workspace")
        self.assertEqual(core.value("layout/new")["sizes"][0], {"cells": 44})
        modules["sidebar"]["layout_cmd"]({"layout": "a"})
        modules["sidebar"]["layout_cmd"]({"layout": "new"})
        self.assertEqual(core.value("layout/new")["sizes"][0], {"cells": 44})


if __name__ == "__main__":
    unittest.main()
