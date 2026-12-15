"""Initial snapshots must converge fixed widths even when no later event arrives."""
import unittest

import test_sidebar_width as fixture
from test_workspace_tabs import load


class ColdWidth(unittest.TestCase):
    core = fixture.SidebarWidth.core

    def test_activation_and_reactivation_reconcile_unknown_fixed_intent_to_setting(self):
        core = self.core({"cells": 30}, 30)
        for raw_width in (39, 44):
            core.value("layout/a")["sizes"][0] = {"cells": raw_width}
            load(core, "sidebar")  # no entries/missed event injected
            self.assertEqual(core.value(fixture.PREFS), {"width": 30, "pages": True})
            for name in ("a", "b"):
                self.assertEqual(core.value("layout/"+name)["sizes"][0], {"cells": 30})

    def test_initial_reconciliation_preserves_ratio_undo_alongside_divergent_fixed_layout(self):
        core = self.core({"cells": 30}, 30)
        core.value("layout/a")["sizes"][0] = 1
        core.value("layout/b")["sizes"][0] = {"cells": 39}
        core.apply([{"op": "set", "key": "doc/sidebar/fixed-width-migration", "value": {"version": 1}}], "prior migration")
        module = load(core, "sidebar")["sidebar"]
        self.assertEqual(core.value("layout/a")["sizes"][0], 1)
        self.assertEqual(core.value("layout/b")["sizes"][0], {"cells": 30})
        self.assertTrue(any("using per-workspace sizes" in row.get("text", "") for row in module["settings_page"]()["items"]))


if __name__ == "__main__":
    unittest.main()
