"""Thinking loss belongs inside its row, and only exact byte loss merits a claim."""
import copy
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "extensions"))
import agent_transcript as transcript


def descendants(rows):
    for row in rows:
        yield row
        yield from descendants(row.get("children", []))


class ThinkingNotice(unittest.TestCase):
    def render(self, prefix, original, *, role="assistant", mode="show"):
        old_note = "Thinking too long to show in full (17 KB); first 16 KB shown. The full text is in Pi."
        block = {"type": "text" if role == "thought" else "thought",
                 "text": prefix + "\n\n" + old_note,
                 "_preview_bytes": original, "_preview_shown": len(prefix.encode())}
        value = {"position": 1, "role": role, "final": True, "content": [block]}
        before = copy.deepcopy(value)
        names = transcript.Names({"r1": {"name": "Pi"}}, "r1")
        rows = transcript.rows({("message", "m"): (1, value)}, names, "tail",
                               transcript.view_settings({"thinking": mode}))
        self.assertEqual(value, before, "rendering must not alter the canonical entity")
        return rows, value, old_note

    def test_metadata_only_refit_has_no_inline_or_thinking_loss_notice(self):
        rows, _, old_note = self.render("x" * 17000, 17000)
        texts = [row.get("text", "") for row in descendants(rows)]
        self.assertFalse(any(old_note in text for text in texts))
        self.assertFalse(any("This thinking is no longer retained here" in text for text in texts))

    def test_real_loss_is_exact_and_only_inside_thinking_in_all_views(self):
        kept, original = 48 * 1024, 95 * 1024
        expected = f"This thinking is no longer retained here: {kept} of {original} bytes kept"
        for mode in ("show", "summary", "hide"):
            with self.subTest(mode=mode):
                rows, value, old_note = self.render("x" * kept, original, mode=mode)
                self.assertFalse(any(old_note in row.get("text", "") or expected in row.get("text", "")
                                     for row in rows), "no thinking cut notice in the conversation")
                if mode != "hide":
                    step = next(row for row in descendants(rows) if row.get("id") == "th:m")
                    self.assertEqual([row.get("text") for row in descendants(step.get("children", []))].count(expected), 1)
                groups, _ = transcript.thinking_turns({("message", "m"): (1, value)})
                table = transcript.thinking_table(next(iter(groups.values())), "Thinking")
                self.assertEqual([row.get("text") for row in descendants(table["items"])].count(expected), 1)
                self.assertNotIn(old_note, str(table))

    def test_standard_thought_role_uses_the_same_placement(self):
        rows, _, old_note = self.render("native summary", 100, role="thought")
        expected = "This thinking is no longer retained here: 14 of 100 bytes kept"
        step = next(row for row in descendants(rows) if row.get("id") == "th:m")
        self.assertIn(expected, [row.get("text") for row in descendants(step["children"])])
        self.assertFalse(any(old_note in row.get("text", "") for row in rows))

    def test_fully_lost_thinking_still_has_a_row_with_its_loss(self):
        rows, _, old_note = self.render("", 100)
        expected = "This thinking is no longer retained here: 0 of 100 bytes kept"
        self.assertFalse(any(old_note in row.get("text", "") for row in rows))
        step = next(row for row in descendants(rows) if row.get("id") == "th:m")
        self.assertIn(expected, [row.get("text") for row in descendants(step["children"])])
        self.assertNotIn("copy", step, "no fabricated body to copy when nothing survived")

    def test_exact_utf8_bytes_not_rounded_sizes(self):
        rows, _, _ = self.render("界" * 100, 301)
        expected = "This thinking is no longer retained here: 300 of 301 bytes kept"
        self.assertIn(expected, [row.get("text") for row in descendants(rows)])

    def test_invalid_original_counts_never_claim_loss(self):
        for original in (True, -1, "9000", None):
            with self.subTest(original=original):
                rows, _, old_note = self.render("prefix", original)
                texts = [row.get("text", "") for row in descendants(rows)]
                self.assertFalse(any(old_note in text for text in texts))
                self.assertFalse(any("This thinking is no longer retained here" in text for text in texts))


if __name__ == "__main__":
    unittest.main()
