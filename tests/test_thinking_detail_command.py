"""Exercise the real agents command/publication path with a private FakeCore item stream."""
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "extensions"), str(Path(__file__).resolve().parent)]
import agents
import agent_transcript as transcript
import test_agent_pane as source
from test_thinking_chunks import entities


class ThinkingDetailCommand(unittest.TestCase):
    def setUp(self):
        self.fixture = source.AgentPane()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.core, self.app = self.fixture.core, self.fixture.agents
        self.core.providers["items"]["capabilities"]["items.stream"].update(entities=512, entity_bytes=512 * 1024)
        self.app.conversations["r2"].view = agents.AgentItemView(max_entities=512, max_entity_bytes=512 * 1024)
        self.text = "line\n" * ((95 * 1024) // 5)
        self.data = entities(self.text)
        self.feed(self.data)
        self.core.handlers["agents.thinking"]({"resource": "r2", "run": "m"})

    def feed(self, data):
        self.fixture.feed(source.snapshot({key: record[1] for key, record in data.items()}))

    def row(self):
        panel = self.app.thinking_panel(self.core.resources["r2"], "m")
        return next(row for row in panel["items"] if row.get("id") == "th:m")

    def invoke(self, opened=True, page=0, client="one", popup=False, args=None):
        base = dict(self.row()["on_toggle"]["args"]) if args is None else dict(args)
        return self.core.handlers["agents.thinking_detail"]({**base, "open": opened, "page": page, "popup": popup,
            "context": {"client": client, "view": "agents-thinking-r2"}})

    def test_open_page_collapse_and_full_copy_are_real_publications_without_native_input(self):
        self.assertNotIn("copy", self.row())
        self.invoke()
        self.assertEqual(self.row()["copy"], self.text)
        self.assertTrue(any(row.get("copy") == self.text for row in self.core.live["agents-thinking-r2"]["items"]))
        first = [r["copy"] for r in self.row()["children"] if r.get("copy")]
        self.invoke(page=1)
        second = [r["copy"] for r in self.row()["children"] if r.get("copy")]
        self.assertNotEqual(first, second)
        self.invoke(opened=False)
        self.assertNotIn("copy", self.row())
        self.assertNotIn("children", self.row())
        self.assertFalse(any(method == "resource.invoke" for method, _ in self.core.calls))

    def test_menu_fallback_opens_existing_thinking_popup(self):
        action = next(item for item in self.row()["menu"] if item.get("command") == "agents.thinking_detail")
        reply = self.core.handlers[action["command"]](action["args"])
        self.assertEqual(reply["client"]["popup"]["view"], "agents-thinking-r2")
        self.assertTrue(self.row()["expanded"])
        self.assertEqual(self.row()["copy"], self.text)

    def test_two_windows_keep_details_until_the_last_explicit_collapse(self):
        self.invoke(client="one")
        self.invoke(client="two")
        self.invoke(opened=False, client="one")
        self.assertEqual(self.row()["copy"], self.text)
        self.invoke(opened=False, client="two")
        self.assertNotIn("children", self.row())

    def test_replaced_generation_rejects_old_action_and_missing_data_never_copies(self):
        stale = dict(self.row()["on_toggle"]["args"])
        changed = copy.deepcopy(self.data)
        changed["message", "m"][1]["content"][0]["text_ref"]["generation"] = "2"
        for key in list(changed):
            if key[0] == "_content_chunk":
                record = changed.pop(key)
                record[1]["generation"] = "2"
                changed[key[0], key[1].replace("g:1:", "g:2:")] = record
        self.feed(changed)
        with self.assertRaises(Exception):
            self.invoke(args=stale)
        self.invoke()
        del changed["_content_chunk", "g:2:1"]
        self.feed(changed)
        self.assertNotIn("copy", self.row())
        self.assertIn("not available here", json.dumps(self.row()["children"]))

    def test_backing_fragments_use_data_budget_not_control_inventory_budget(self):
        view = agents.AgentItemView(max_entities=512, max_entity_bytes=128 * 1024)
        view.feed(source.snapshot({key: record[1] for key, record in self.data.items()}))
        self.assertFalse(view.broken)
        self.assertTrue(view.inventory_complete)
        self.assertEqual(view.state_dropped, 0)
        turns, _ = transcript.thinking_turns(view.entities)
        self.assertEqual(transcript.thought_text(turns["m"][0][1]), self.text)


if __name__ == "__main__":
    unittest.main()
