"""Feed actual core wire bytes to the existing Python SDK registered-sink fixture."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_vqro_items import Sink, StreamRouting

viewer, sink = StreamRouting().vqro(), Sink()
viewer.register_stream(42, sink)
for wire in sys.stdin.buffer:
    viewer._line(json.loads(wire), len(wire))

observed = [kind for kind, _ in sink.got]
assert observed == ["error", sys.argv[1]], observed
assert sink.got[0][1]["message"] == "admitted rejection"
assert 42 not in viewer.streams
print(json.dumps({"events": observed}))
