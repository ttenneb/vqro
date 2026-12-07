"""Consume a synthetic Pi history journal snapshot from pi_state.rs; never a native session."""
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import agent_transcript as t
import agent_work
from vqro_items import ItemView

view = ItemView()
view.feed(sys.stdin.buffer.read())
assert view.snapshots == 1 and not view.broken and not any(view.errors.values()), view.errors
entities = agent_work.transcript_entities(view.entities)
runs = t.tool_runs(entities)
assert len(runs) == 1, runs
run = next(iter(runs.values()))
value = run[0][1]
assert value['input']['path'] == '/private/oversized.txt', value
assert value['native'] == {'toolCallId': 'read-history', 'timestamp': 1763600000000}, value
assert value['historical'] is True and 'seen_ms' not in value, value
popup = t.tools_table(run, 'Activity')
labels = [column['label'] for column in popup['columns']]
row = popup['items'][0]
assert row['columns'][labels.index('What')] == '/private/oversized.txt', row
assert row['columns'][labels.index('Time')] == t.when(1763600000000) + ' finished', row
assert 'finished' in json.dumps(t.rows(entities, t.Names({}, 'agent'))), 'conversation also keeps the completion clock'
print('Pi oversized history -> wire -> ItemView -> target and finished PASS')
