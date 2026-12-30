"""Consume a real Claude State journal snapshot; invoked by claude_history.rs, never native data."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extensions"))
import agent_transcript
import agent_work
from vqro_items import ItemView

view = ItemView()
view.feed(sys.stdin.buffer.read())
assert view.snapshots == 1 and not view.broken and not any(view.errors.values()), view.errors
entities = agent_work.transcript_entities(view.entities)  # production root filter in Agents.conversation_rows
rows = agent_transcript.rows(entities, agent_transcript.Names({}, "agent", "owner"), view.coverage)
rendered = json.dumps(rows)
for text in ("earlier question", "earlier answer", "[tool call: Read]", "live before load", "live after load"):
    assert text in rendered, (text, rows)
assert "Claude transcript history (extra)" not in rendered, rows
user = next(row for row in rows if row.get('id') == 'm:transcript-history:past-user')
assert user['text'] == 'unknown sender?' and user['style'] == 'plain', user
sender = [action for action in user.get('menu', []) if action.get('label') == 'Copy details']
assert len(sender) == 1 and sender[0]['command'] == 'client.copy', sender
assert not any(row.get('text', '').startswith('Sender not recorded') for row in rows), rows
assert json.loads(sender[0]['args']['text']) == {'sender_status': 'Sender not recorded'}, sender
assert not any(row.get('id') == agent_transcript.HISTORY_GAP['id'] for row in rows), rows
history = [value for (kind, _), (_, value) in entities.items() if kind == "message" and value.get("historical")]
assert len(history) == 2
positions = [value.get("position") for value in history]
assert all(type(pos) is int for pos in positions), positions
assert len(set(positions)) == 2
assert entities[("message", "transcript-history:past-user")][1]["position"] < entities[("message", "transcript-history:past-assistant")][1]["position"]
live = [value["position"] for (kind, _), (_, value) in entities.items()
        if kind in ("message", "tool") and not value.get("historical")]
assert max(positions) < min(live), (positions, live)
assert sorted(live) == [1, 2, 3], live  # history never consumes or renumbers live positions
assert rendered.index("earlier question") < rendered.index("earlier answer") < rendered.index("live before load") < rendered.index("live after load"), rows
print("projected history -> State -> wire -> ItemView -> root filter -> rendered rows PASS")
