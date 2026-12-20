"""Thinking loss is row-local; other preview notes remain visible outside folds."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "extensions"))
import agent_transcript


class ContentPreviews(unittest.TestCase):
    def render(self, blocks):
        value = {"position": 1, "role": "assistant", "final": True, "content": blocks}
        names = agent_transcript.Names({"r1": {"name": "Pi"}}, "r1")
        return agent_transcript.rows({("message", "m"): (1, value)}, names, "tail", agent_transcript.view_settings())

    def test_thinking_loss_is_only_inside_long_thinking_row(self):
        prefix = ("A thinking line.\n" * 3000)[:48 * 1024]
        note = "Thinking too long to show in full (95 KB); first 48 KB shown. The full text is in Pi."
        block = {"type": "thought", "text": prefix + "\n\n" + note, "_preview_bytes": 95 * 1024,
                 "_preview_shown": len(prefix.encode())}
        rows = self.render([block])
        self.assertNotIn(note, [row.get("text") for row in rows])
        step = next(row for row in rows if row.get("id") == "th:m")
        expected = f"This thinking is no longer retained here: {len(prefix.encode())} of {95 * 1024} bytes kept"
        self.assertIn(expected, [row.get("text") for row in step["children"]])

    def test_text_preview_note_is_visible_outside_inline_fold(self):
        prefix = "界\n" * 2000
        note = "Text too long to show in full (95 KB); first 6 KB shown. The full text is in Pi."
        block = {"type": "text", "text": prefix + "\n\n" + note, "_preview_bytes": 95 * 1024,
                 "_preview_shown": len(prefix.encode())}
        self.assertIn(note, [row.get("text") for row in self.render([block])])

    def test_tool_argument_cut_note_is_visible_without_duplicating_activity(self):
        note = "Tool arguments too long to show in full (95 KB); first 10 bytes shown. The full text is in Pi."
        block = {"type": "toolCall", "id": "c", "name": "read", "arguments": None,
                 "text": '{"path":"f' + "\n\n" + note, "_preview_bytes": 95 * 1024, "_preview_shown": 10}
        rendered = self.render([block])
        self.assertEqual(agent_transcript.content_rows([block]), [])
        self.assertNotIn('{"path":"f', str(rendered))
        self.assertIn(note, [row.get("text") for row in rendered])

    def test_custom_and_notify_cut_notes_are_outside_the_entity_line_limit(self):
        prefix = "custom or notify line\n" * 2000
        note = "Custom message too long to show in full (95 KB); first 40 KB shown. The full text is in Pi."
        value = {"position": 1, "text": prefix + "\n\n" + note, "_preview_bytes": 95 * 1024,
                 "_preview_shown": len(prefix.encode())}
        rows = agent_transcript.entity_rows("notice", "n", value, "Pi")
        self.assertIn(note, [row.get("text") for row in rows])

    def test_preview_notes_render_exactly_once_in_short_and_long_bodies(self):
        def texts(rows):
            for row in rows:
                yield row.get("text", "")
                yield from texts(row.get("children", []))
        for prefix in ["prefix", "prefix line\n" * 2000]:
            for kind in ("text", "thought"):
                note = f"{kind} too long to show in full; the full text is in Pi."
                block = {"type": kind, "text": prefix + "\n\n" + note,
                         "_preview_bytes": 100000, "_preview_shown": len(prefix.encode())}
                original = dict(block)
                rendered = list(texts(self.render([block])))
                expected = note if kind == "text" else f"This thinking is no longer retained here: {len(prefix.encode())} of 100000 bytes kept"
                self.assertEqual(sum(t.count(expected) for t in rendered), 1, (kind, len(prefix)))
                if kind == "thought":
                    self.assertFalse(any(note in t for t in rendered))
                self.assertEqual(block, original, "rendering must not alter canonical source")
            note = "Custom message too long to show in full; the full text is in Pi."
            notice = {"text": prefix + "\n\n" + note, "_preview_bytes": 100000,
                      "_preview_shown": len(prefix.encode())}
            self.assertEqual(sum(t.count(note) for t in texts(agent_transcript.entity_rows("notice", "n", notice))), 1)

    def test_generated_overflow_and_capacity_notes_are_visible_once_outside_folds(self):
        for note in ["123 more tool calls in this message are not shown here; see Pi.",
                     "This message is too large to keep updating here; see Pi."]:
            block = {"type": "text", "text": note, "_display_note": True}
            rows = self.render([{"type": "text", "text": "body line\n" * 2000}, block])
            self.assertEqual([row.get("text") for row in rows].count(note), 1)
            self.assertEqual(agent_transcript.content_rows([block])[0]["text"], "")

    def test_invalid_byte_offsets_are_not_used(self):
        for shown in [-1, 1, 999, True, "0"]:
            block = {"type": "text", "text": "界", "_preview_bytes": 100, "_preview_shown": shown}
            self.assertEqual(agent_transcript.preview_notices({"content": [block]}), [])
            self.assertEqual(agent_transcript.thinking_preview_notices({"content": [{**block, "type": "thought"}]}), [])
