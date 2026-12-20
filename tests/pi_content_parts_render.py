"""Synthetic Pi snapshot -> Activity and Thinking-local loss evidence; no native sessions."""
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extensions"))
import agent_transcript as transcript
import agent_work
from vqro_items import ItemView

view = ItemView()
view.feed(sys.stdin.buffer.read())
assert view.snapshots == 1 and not view.broken and not any(view.errors.values()), view.errors
entities = agent_work.transcript_entities(view.entities)
runs = transcript.tool_runs(entities)
assert len(runs) == 1, runs
run = next(iter(runs.values()))
assert len(run) == 1, run
value = run[0][1]
assert value["input"] == {"path": "fixture.txt"}, value
assert value["status"] == "completed", value
popup = transcript.tools_table(run, "Activity")
labels = [column["label"] for column in popup["columns"]]
assert popup["items"][0]["columns"][labels.index("What")] == "fixture.txt", popup
rows = transcript.rows(entities, transcript.Names({"r1": {"name": "Pi"}}, "r1"), "tail",
                       transcript.view_settings({"tools": "summary"}))
def descendants(rows):
    for row in rows:
        yield row
        yield from descendants(row.get("children", []))

assert not any("This thinking is no longer retained here" in row.get("text", "") or "Thinking too long" in row.get("text", "")
               for row in descendants(rows)), "fully retained thinking must not claim a cut"
turns, _ = transcript.thinking_turns(entities)
eid, thought = next(iter(turns.values()))[0]
expected = "Thinking prefix. " + "x" * (95 * 1024 - len("Thinking prefix. "))
assert transcript.thought_text(thought) == expected, "95 KiB source reassembly is not exact"
closed = transcript.thinking_step(eid, thought, "r1")
assert closed.get("has_children") and "children" not in closed and "copy" not in closed, "thinking is not lazy"
opened = transcript.thinking_step(eid, dict(thought, __thinking_open__=True), "r1")
assert opened.get("copy") == expected, "full Thinking copy absent"
assert len(json.dumps(opened.get("children", []), ensure_ascii=False).encode()) <= 16 * 1024, "detail page over bound"
assert "Thinking prefix. " in json.dumps(rows), "thinking prefix absent from transcript/fold"
assert "Tool arguments (preview)" not in json.dumps(rows), rows
print("Pi 95 KiB thinking -> ItemView -> one Activity tool, exact lazy Thinking and full copy PASS")
