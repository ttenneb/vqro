"""Whole native thinking stays exact; hidden backing fragments are not conversation rows."""
import copy
import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "extensions"))
import agent_transcript as transcript
import agent_work


def entities(text, *, child=None):
    pieces = [text[i:i + 4096] for i in range(0, len(text), 4096)]
    reference = {"id": "g", "generation": "1", "epoch": "e1", "part": 0,
                 "bytes": len(text.encode()), "kept": len(text.encode()), "chunks": len(pieces), "complete": True}
    message = {"position": 1, "role": "assistant", "final": True,
               "content": [{"type": "thought", "text": text[:64], "text_ref": reference}]}
    if child:
        message["child"] = child
    result = {("message", "m"): (1, message)}
    offset = 0
    for index, piece in enumerate(pieces):
        value = {"group": "g", "generation": "1", "epoch": "e1", "offset": offset, "text": piece,
                 "owner": {"kind": "message", "id": "m", "part": 0}}
        if child:
            value["child"] = child
        result["_content_chunk", f"g:1:{index}"] = (1, value)
        offset += len(piece.encode())
    return result


def leader(data):
    turns, _ = transcript.thinking_turns(data)
    return next(iter(turns.values()))[0][1]


class ThinkingChunks(unittest.TestCase):
    def test_complete_17000_and_95k_and_multibyte_reassemble_exactly(self):
        for text in ("x" * 17000, "x" * (95 * 1024), "界👩🏽‍💻\"\n" * 5000):
            with self.subTest(bytes=len(text.encode())):
                self.assertEqual(transcript.thought_text(leader(entities(text))), text)

    def test_reordered_arrival_is_not_reordered_text(self):
        text = "one\ntwo\n" * 13000
        data = dict(reversed(list(entities(text).items())))
        self.assertEqual(transcript.thought_text(leader(data)), text)

    def test_missing_foreign_stale_epoch_generation_and_wrong_offset_refuse_full_copy(self):
        for change in ("missing", "owner", "part", "epoch", "generation", "offset"):
            with self.subTest(change=change):
                data = entities("source\n" * 14000)
                key = ("_content_chunk", "g:1:1")
                if change == "missing":
                    del data[key]
                elif change in ("owner", "part"):
                    data[key][1]["owner"]["id" if change == "owner" else "part"] = "foreign" if change == "owner" else 1
                else:
                    data[key][1][change] = 1 if change == "offset" else "stale"
                self.assertEqual(transcript.thought_text(leader(data)), "", "never splice or copy an unverified group")

    def test_append_staging_consumes_only_the_last_fragment_prefix(self):
        text = "界" * 4000
        data = entities(text)
        count = data["message", "m"][1]["content"][0]["text_ref"]["chunks"]
        data["_content_chunk", f"g:1:{count - 1}"][1]["text"] += " next"
        self.assertEqual(transcript.thought_text(leader(data)), text)
        data = entities("source" * 2000)
        data["_content_chunk", "g:1:0"][1]["text"] += "not a last-fragment prefix"
        self.assertEqual(transcript.thought_text(leader(data)), "")

    def test_child_scope_keeps_its_own_backing_fragments(self):
        text = "child source\n" * 8000
        data = agent_work.transcript_entities(entities(text, child="c"), scope="c")
        self.assertEqual(transcript.thought_text(leader(data)), text)
        self.assertFalse(agent_work.transcript_entities(entities(text, child="c")))

    def test_collapsed_row_is_lazy_and_does_not_copy_only_a_preview(self):
        data = entities("x" * (95 * 1024))
        row = transcript.thinking_step("m", leader(data), "r")
        self.assertTrue(row.get("has_children"), "opening uses existing lazy_children")
        self.assertIn("on_toggle", row)
        self.assertNotIn("children", row)
        self.assertNotIn("copy", row, "a prefix must not masquerade as full-thought copy")
        self.assertTrue(any(item.get("command") == "agents.thinking_detail" for item in row.get("menu", [])),
                        "non-lazy client fallback must open details, not merely copy a prefix")

    def test_explicit_open_exposes_full_95k_copy_with_bounded_details(self):
        text = "line\n" * ((95 * 1024) // 5)
        data = entities(text)
        before = copy.deepcopy(data)
        value = leader(data)
        value["__thinking_open__"] = True
        row = transcript.thinking_step("m", value, "r")
        self.assertEqual(row.get("copy"), text)
        self.assertLessEqual(len(json.dumps(row.get("children", []), ensure_ascii=False).encode()), 16 * 1024)
        self.assertLess(len(json.dumps(row, ensure_ascii=False).encode()), transcript.BUDGET)
        self.assertEqual(data, before, "rendering never rewrites canonical source records")

    def test_collapse_removes_published_details_and_full_copy(self):
        value = leader(entities("x" * (95 * 1024)))
        value["__thinking_open__"] = True
        opened = transcript.thinking_step("m", value, "r")
        self.assertIn("children", opened)
        value["__thinking_open__"] = False
        closed = transcript.thinking_step("m", value, "r")
        self.assertNotIn("children", closed)
        self.assertNotIn("copy", closed)
        self.assertTrue(closed.get("has_children"))

    def test_private_fragments_are_not_generic_conversation_entities(self):
        self.assertFalse(transcript.generic_kind("_content_chunk"))


if __name__ == "__main__":
    unittest.main()
