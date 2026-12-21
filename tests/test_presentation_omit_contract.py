"""Rows with an "omit" presentation variant must be non-interactive, or the core refuses the whole panel."""
import pathlib
import sys
import unittest

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / "extensions"), str(pathlib.Path(__file__).resolve().parent)]
import agent_transcript as transcript
import test_agent_pane as source
from test_thinking_chunks import entities

# Mirror of src/panel_contract.rs `interactive` (keys and nested containers).
KEYS = ("command", "input", "options", "pick", "actions", "menu", "column_actions", "on_toggle", "title_actions")
NESTED = ("children", "chips", "items", "toolbar", "pages")


def interactive(row):
    if not isinstance(row, dict):
        return False
    if row.get("essential") is True or row.get("style") in ("warn", "error") or row.get("type") == "composer":
        return True
    if any(key in row for key in KEYS) or row.get("type") in ("toggle", "select"):
        return True
    if any(isinstance(row.get(key), list) and any(interactive(child) for child in row[key]) for key in NESTED):
        return True
    if "detail_panel" in row and interactive(row["detail_panel"]):
        return True
    fallback = row.get("fallback")
    return isinstance(fallback, list) and any(interactive(r) for r in fallback) or isinstance(fallback, dict) and interactive(fallback)


def omitted(row):
    presentation = row.get("presentation")
    return row.get("compact") == "omit" or isinstance(presentation, dict) and presentation.get("otherwise") == "omit"


def walk(rows):
    for row in rows:
        yield row
        for key in NESTED:
            if isinstance(row.get(key), list):
                yield from walk([child for child in row[key] if isinstance(child, dict)])


class PresentationOmitContract(unittest.TestCase):
    def setUp(self):
        self.fixture = source.AgentPane()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.names = transcript.Names(self.fixture.core.resources, "r2")

    def check(self, data, **kwargs):
        rows = transcript.rows(data, self.names, presentation=True, view={"tools": "show", "thinking": "show"}, **kwargs)
        bad = [row.get("id") for row in walk(rows) if omitted(row) and interactive(row)]
        self.assertEqual(bad, [], "an omit variant on an interactive row makes the core refuse the whole panel")
        return rows

    def test_whole_thought_show_preserves_lazy_details_without_an_omit_variant(self):
        rows = self.check(entities("line\n" * ((95 * 1024) // 5)))
        thought = next(row for row in walk(rows) if row.get("id") == "th:m")
        self.assertNotIn('presentation', thought, 'axis semantics are producer-resolved, not interactive omit')
        self.assertEqual(thought['on_toggle']['command'], 'agents.thinking_detail')
        self.assertTrue(thought['menu'], 'the old hotfix inspection fallback stays reachable directly now')

    def test_full_panel_with_multiline_warn_or_error_notice_keeps_every_variant_legal(self):
        # rev-omit finding: a blank line inside a warn/error notice got compact "omit", then agents.py
        # marked it essential, and the core refused the whole panel. The warning must stay, never downgraded.
        self.fixture.make_v0()
        for severity in ("warn", "error"):
            self.fixture.feed(source.snapshot({("notice", "n"): {"position": 1, "text": "first\n\nlast", "severity": severity}}))
            panel = self.fixture.agents.panel(self.fixture.core.resources["r2"])
            bad = [row for row in walk(panel["items"]) if omitted(row) and interactive(row)]
            self.assertEqual(bad, [], severity)
            self.assertTrue(any(row.get("style") == severity and "first" in row.get("text", "") for row in walk(panel["items"])))

    def test_publication_guard_drops_only_illegal_optional_variants(self):
        rows = [{"id": "a", "text": "", "style": "warn", "compact": "omit"},
                {"id": "b", "text": "x", "on_toggle": {"command": "c"}, "presentation": {"when": {"thinking": ["show"]}, "otherwise": "omit"}},
                {"id": "c", "text": "", "compact": "omit"},
                {"id": "d", "text": "e", "style": "error", "presentation": {"when": {"tools": ["show"]}, "otherwise": {"text": "s", "fold": 1}}},
                {"id": "e", "text": "t", "actions": [{"text": "go"}], "presentation": {"when": {"tools": ["show"]}, "otherwise": {"text": "s", "fold": 1}}}]
        transcript.enforce_presentation_contract(rows)
        self.assertNotIn("compact", rows[0])                                # safety row kept, shown
        self.assertEqual(rows[1]["presentation"], {"when": {"thinking": ["show"]}})
        self.assertEqual(rows[2]["compact"], "omit")                       # plain blank spacer stays omittable
        self.assertEqual(rows[3]["presentation"], {"when": {"tools": ["show"]}})
        self.assertIn("otherwise", rows[4]["presentation"])                # text variant on an action row is legal
        self.assertEqual([r for r in walk(rows) if omitted(r) and interactive(r)], [])

    def test_guard_reaches_every_panel_the_core_validates(self):
        # panel_contract.rs `validate` walks detail_panel items, toolbar, pages and an object fallback.
        bad = lambda: {"text": "", "style": "warn", "compact": "omit"}
        detail = {"items": [bad()], "toolbar": [bad()], "pages": [{"items": [bad()]}], "fallback": {"items": [bad()]}}
        rows = transcript.enforce_presentation_contract([{"id": "r", "text": "t", "detail_panel": detail}])
        leftovers = [row for panel in (detail, detail["pages"][0], detail["fallback"])
                     for key in ("items", "toolbar") for row in panel.get(key, []) if "compact" in row]
        self.assertEqual(leftovers, [])
        self.assertEqual(rows[0]["detail_panel"]["items"][0]["style"], "warn")

    def test_blank_safety_line_is_not_marked_omittable_at_its_source(self):
        data = {("notice", "n"): (1, {"position": 1, "text": "first\n\nlast", "severity": "warn"})}
        rows = transcript.rows(data, self.names, presentation=True, view={"tools": "show", "thinking": "show"})
        self.assertEqual([row for row in walk(rows) if row.get("compact") == "omit" and row.get("style") in ("warn", "error")], [])

    def test_opened_whole_thought_pager_chips_never_have_an_illegal_omit_variant(self):
        data = entities("line\n" * ((95 * 1024) // 5))
        data["message", "m"][1]["__thinking_open__"] = True  # same flag the pager sets for an opened thought
        self.check(data)


if __name__ == "__main__":
    unittest.main()
