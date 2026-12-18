"""Synthetic Pi snapshot -> production Activity and visible preview notes; no native sessions."""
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
assert any("Thinking too long to show in full (95 KB); first 48 KB shown. The full text is in Pi." == row.get("text") for row in rows), "plain thinking preview note absent"
assert "Thinking prefix. " in json.dumps(rows), "thinking prefix absent from transcript/fold"
assert "Tool arguments (preview)" not in json.dumps(rows), rows
print("Pi 95 KB thinking -> ItemView -> one Activity tool, transcript thinking prefix and visible plain cut note PASS")
