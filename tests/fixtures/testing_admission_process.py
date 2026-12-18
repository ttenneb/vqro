"""Private recorder-process probe; no core/backend, installed suites or product switches.

Each process owns its own _LOCAL_LOCK. The flock probe reports kernel contention before
blocking, so the parent never guesses exclusion from a sleep or scheduling threshold.
"""
import argparse
import json
import os
from pathlib import Path
import sys

parser = argparse.ArgumentParser()
parser.add_argument("state")
parser.add_argument("sample")
parser.add_argument("ledger")
parser.add_argument("--hold-reservation", action="store_true")
args = parser.parse_args()
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "extensions"))
import fcntl
import testing_setup


def emit(stage, **fields):
    print(json.dumps({"stage": stage, **fields}), flush=True)


native_flock = fcntl.flock
if os.environ.get("ADMISSION_DISABLE_FLOCK") == "1":
    native_flock = lambda *_args: None  # Explicit negative control: leave _LOCAL_LOCK intact.


def observe_flock(fd, operation):
    if operation == fcntl.LOCK_EX:
        try:
            native_flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            emit("blocked")
            native_flock(fd, fcntl.LOCK_EX)
        else:
            emit("acquired")
    else:
        native_flock(fd, operation)


fcntl.flock = observe_flock
store = testing_setup.SetupStore(args.state)
if args.hold_reservation:
    original = store._unit_context

    def held(state):
        emit("reservation")
        if not sys.stdin.readline():
            raise RuntimeError("private reservation barrier closed")
        return original(state)

    store._unit_context = held
sample = json.loads(Path(args.sample).read_text())
emit("ready", pid=os.getpid())
if not sys.stdin.readline():
    raise SystemExit("private start barrier closed")
result = store.admit_unit(sample["value"], sample["snapshot"], sample["expected"])
if result["outcome"] == "started":
    # One bounded synthetic suite-dispatch marker, never an installed test execution.
    with open(args.ledger, "a") as ledger:
        ledger.write(json.dumps({"pid": os.getpid(), "generation": result["context"]["generation"]}) + "\n")
emit("result", result=result)
# Keep the winning run's native process identity alive until the parent explicitly closes it.
sys.stdin.readline()
