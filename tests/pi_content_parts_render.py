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

note = "This thinking is no longer retained here: 49152 of 97280 bytes kept"
assert not any(note == row.get("text") or "Thinking too long" in row.get("text", "") for row in rows), "inline thinking cut note"
steps = [row for row in descendants(rows) if row.get("id", "").startswith("th:")]
assert any(note == child.get("text") for step in steps for child in descendants(step.get("children", []))), "Thinking-local loss evidence absent"
assert sum(note == row.get("text") for row in descendants(rows)) == 1, "duplicated thinking loss evidence"
assert "Thinking prefix. " in json.dumps(rows), "thinking prefix absent from transcript/fold"
assert "Tool arguments (preview)" not in json.dumps(rows), rows
print("Pi 95 KB thinking -> ItemView -> one Activity tool, thinking prefix and row-local exact-byte loss PASS")
