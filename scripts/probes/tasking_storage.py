#!/usr/bin/env python3
"""Private actual-core/tasking-SDK smoke, no lifecycle or native effects.

Explicit binaries/source/output only; custom extension root has no defaults.
The sole task mutation is a deliberately invalid, attributed refusal receipt.
"""
import argparse
import collections
import hashlib
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from operational_oracle import Peer, Refusal

PRINCIPAL = "p:tasking-private-probe"


class Client(Peer):
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.settimeout(30)
        self.s.connect(str(path))
        self.f = self.s.makefile("rb")
        self.n, self.events = 0, collections.deque(maxlen=512)
        self.epoch = self.call("hello", {"client": "tasking-private-probe",
                                      "identity": {"kind": "principal", "principal": PRINCIPAL}})["epoch"]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def check(core, extensions, out):
    out.mkdir(parents=True, exist_ok=False)
    for name in ("state", "home", "run", "ext"):
        (out / name).mkdir()
    # Freeze the exact Python bytes used by this run, without offering defaults.
    for source in extensions.glob("*.py"):
        shutil.copy2(source, out / "ext" / source.name)
    workspace = {"rev": 1, "next_txn": 2, "history": [], "entries": {
        "doc/principals/owner": {"version": 1, "value": PRINCIPAL},
        "extension/tasking": {"version": 1, "value": {"enabled": True,
            "argv": [sys.executable, str(out / "ext" / "tasking.py")]}}}}
    (out / "state" / "workspace.json").write_text(json.dumps(workspace))
    with tempfile.TemporaryDirectory(prefix="tasking-", dir="/tmp") as sockets:
        endpoint = Path(sockets) / "p"
        env = {"HOME": str(out / "home"), "PATH": "/usr/bin:/bin", "VQRO_SOCKET": str(endpoint),
               "VQRO_STATE_DIR": str(out / "state"), "VQRO_EXTENSIONS_DIR": str(out / "ext"),
               "XDG_RUNTIME_DIR": str(out / "run"), "HC_SOCKET": str(out / "h"),
               "HC_SESSION": "tasking-private", "VQRO_HERDR": '["/bin/false"]'}
        peer = None
        with (out / "core.log").open("wb") as log:
            process = subprocess.Popen([str(core), "serve", "--fake"], env=env,
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 20
                while peer is None:
                    if process.poll() is not None:
                        raise AssertionError("private core exited; inspect core.log")
                    try:
                        peer = Client(endpoint)
                    except (OSError, ConnectionError):
                        if time.monotonic() > deadline:
                            raise
                        time.sleep(.02)
                def run(name, args=None):
                    return peer.call("command.invoke", {"name": "tasking." + name, "args": args or {}})
                while True:
                    try:
                        status = run("status")
                        if status["available"]:
                            break
                        assert status["stage"] != "failed", status
                    except Refusal as error:
                        assert error.kind == "not_found", error
                    assert time.monotonic() < deadline, "private tasking startup timed out"
                    time.sleep(.02)
                assert status["physical"] == {"bytes": 16777216, "records": 8192}
                assert status["occupancy"] == {"retained_tasks": 0, "archive_markers": 0}
                assert run("get", {"id": "absent"}) == {"entry": None}
                assert run("list")["items"] == []
                history = peer.call("workspace.history", {"limit": 500})
                operation = status["epoch"] + ":invalid-private-fixture"
                try:
                    run("export", {"op": operation, "action": "freeze", "project": "fixture", "tasks": []})
                except Refusal as error:
                    assert error.kind == "invalid", error
                else:
                    raise AssertionError("invalid export admitted")
                receipt = run("op", {"op": operation})
                assert receipt["outcome"] == {"error": "invalid"}, receipt
                assert peer.call("workspace.history", {"limit": 500}) == history
                snapshot = peer.call("operational.snapshot", {"domain": "tasking"})
                attribution = snapshot["last"]["attribution"]
                assert attribution["actor"] == "extension:tasking", attribution
                assert attribution["principal"] == PRINCIPAL, attribution
                assert attribution["initiator"] == PRINCIPAL, attribution
                assert attribution["author"].startswith("client:"), attribution
                evidence = {"result": "pass", "core_sha256": sha(core), "attribution": attribution,
                            "physical": status["physical"], "occupancy": status["occupancy"],
                            "source_sha256": {name: sha(out / "ext" / name) for name in (
                                "tasking.py", "tasking_authority.py", "tasking_exports.py", "vqro_ext.py",
                                "coordination_store.py", "coordination_archive.py", "coordination_policy.py")},
                            "workspace_history_unchanged": True, "native_effects": "none_requested"}
                peer.call("core.shutdown", {})
            finally:
                if peer is not None:
                    peer.close()
                if process.poll() is None:
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                process.wait(timeout=10)
    (out / "receipt.json").write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps(evidence))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core", required=True, type=Path)
    parser.add_argument("--extensions", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    check(args.core.resolve(), args.extensions.resolve(), args.out.resolve())
