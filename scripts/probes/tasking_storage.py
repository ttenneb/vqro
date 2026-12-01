#!/usr/bin/env python3
"""Private actual-core/SDK storage smoke with persisted multi-phase cut witnesses.

Explicit binaries/source/output only; no defaults or live provider. Two synthetic
terminal storage records are preconditions, NOT lifecycle conformance. All tested
freeze/export/confirm/free/abort/refusal operations use registered public commands.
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


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Client(Peer):
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.settimeout(30)
        self.s.connect(str(path))
        self.f = self.s.makefile("rb")
        self.n, self.events = 0, collections.deque(maxlen=512)
        self.epoch = self.call("hello", {"client": "tasking-private-probe",
                                      "identity": {"kind": "principal", "principal": PRINCIPAL}})["epoch"]


class PrivateCore:
    def __init__(self, core, out, endpoint, *, allow_failed=False):
        self.peer = None
        env = {"HOME": str(out / "home"), "PATH": "/usr/bin:/bin", "VQRO_SOCKET": str(endpoint),
               "VQRO_STATE_DIR": str(out / "state"), "VQRO_EXTENSIONS_DIR": str(out / "ext"),
               "XDG_RUNTIME_DIR": str(out / "run"), "HC_SOCKET": str(out / "h"),
               "HC_SESSION": "tasking-private", "VQRO_HERDR": '["/bin/false"]'}
        self.log = (out / ("core-" + str(time.time_ns()) + ".log")).open("wb")
        self.process = subprocess.Popen([str(core), "serve", "--fake"], env=env,
                                        stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 20
            while self.peer is None:
                if self.process.poll() is not None:
                    raise AssertionError("private core exited; inspect core log")
                try:
                    self.peer = Client(endpoint)
                except (OSError, ConnectionError):
                    assert time.monotonic() < deadline
                    time.sleep(.02)
            while True:
                try:
                    status = self.run("status")
                    if status["available"]:
                        self.status = status
                        break
                    if allow_failed and status["stage"] == "failed":
                        self.status = status
                        break
                    assert status["stage"] != "failed", status
                except Refusal as error:
                    assert error.kind == "not_found", error
                assert time.monotonic() < deadline, "private tasking startup timed out"
                time.sleep(.02)
        except BaseException:
            self.close()
            raise

    def run(self, name, args=None):
        return self.peer.call("command.invoke", {"name": "tasking." + name, "args": args or {}})

    def inspect(self, plan):
        return self.run("export", {"action": "inspect", "plan": plan})["plan"]

    def raw(self, key):
        return self.peer.call("operational.get", {"domain": "tasking", "key": "operational/tasking/" + key})["entry"]

    def close(self):
        try:
            if self.peer is not None and self.process.poll() is None:
                self.peer.call("core.shutdown", {})
        finally:
            if self.peer is not None:
                self.peer.close()
            if self.process.poll() is None:
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.process.kill()
            self.process.wait(timeout=10)
            self.log.close()


def check(core, extensions, out):
    out.mkdir(parents=True, exist_ok=False)
    for name in ("state", "home", "run", "ext", "archives"):
        (out / name).mkdir()
    for source in extensions.glob("*.py"):
        shutil.copy2(source, out / "ext" / source.name)
    workspace = {"rev": 1, "next_txn": 2, "history": [], "entries": {
        "doc/principals/owner": {"version": 1, "value": PRINCIPAL},
        "extension/tasking": {"version": 1, "value": {"enabled": True,
            "argv": [sys.executable, str(out / "ext" / "tasking.py")]}}}}
    (out / "state" / "workspace.json").write_text(json.dumps(workspace))
    (out / "state" / "operational").mkdir()
    entries = {"operational/tasking/meta": {"version": 1, "value": {
        "v": 0, "epoch": "tw:" + "0" * 32, "count": 0, "graph": 0, "revision": 1, "incarnation": "0" * 32}}}
    for identifier in ("terminal-one", "terminal-two"):
        entries["operational/tasking/task/" + digest(identifier)] = {"version": 1, "value": {
            "kind": "task", "id": identifier, "project": "fixture", "state": "cancelled",
            "created_by": "p:fixture-worker", "submission": "explicit-terminal-fixture"}}
    document = {"format": 1, "domain": "tasking", "owner": "tasking", "max_bytes": 16777216,
                "revision": 1, "entries": entries, "last": None}
    (out / "state" / "operational" / "tasking.json").write_text(json.dumps(document, separators=(",", ":")))
    with tempfile.TemporaryDirectory(prefix="tasking-", dir="/tmp") as sockets:
        endpoint = Path(sockets) / "p"
        first = PrivateCore(core, out, endpoint)
        cuts, operations = {}, {}
        try:
            assert first.status["physical"] == {"bytes": 16777216, "records": 8192}
            assert first.status["occupancy"] == {"retained_tasks": 2, "archive_markers": 0}
            epoch = first.status["epoch"]
            def phase(name, action, fields, *, error=None):
                # Deliberate distinct ordinary-config changes establish separate
                # admission snapshots. Task phases themselves never enter undo.
                row = first.peer.call("workspace.get", {"key": "doc/probe/tasking-cut"})
                first.peer.call("workspace.apply", {"ops": [{"op": "set", "key": "doc/probe/tasking-cut",
                    "value": name, "expect": row["version"] if row else 0}]})
                before = first.peer.call("workspace.snapshot")
                history = first.peer.call("workspace.history", {"limit": 500})
                operation = epoch + ":" + name
                args = {"op": operation, "action": action, "project": "fixture", **fields}
                try:
                    result = first.run("export", args)
                    assert error is None
                except Refusal as refusal:
                    assert refusal.kind == error, refusal
                    result = None
                receipt = first.run("op", {"op": operation})
                cut = receipt["cut"]
                after = first.peer.call("workspace.snapshot")
                assert cut["configuration"]["epoch"] == before["epoch"] == after["epoch"]
                assert before["seq"] <= cut["configuration"]["seq"] < after["seq"]
                assert cut["principal_sha256"] == digest(PRINCIPAL)
                assert first.peer.call("workspace.history", {"limit": 500}) == history
                cuts[name], operations[name] = cut, operation
                return result, args
            frozen, _ = phase("freeze", "freeze", {"tasks": [{"id": "terminal-one", "expect": first.run("get", {"id": "terminal-one"})["entry"]["version"]}],
                                  "destination": str(out / "archives"), "host": "explicit-private-authority"})
            plan = frozen["plan"]
            phase("export", "export", {"plan": plan, "expect": first.inspect(plan)["version"]})
            _, confirm_args = phase("confirm", "confirm", {"plan": plan, "expect": first.inspect(plan)["version"]})
            unchanged = first.inspect(plan)
            first.run("export", confirm_args)
            assert first.inspect(plan) == unchanged
            phase("free", "free", {"plan": plan, "expect": first.inspect(plan)["version"]})
            marker = first.run("get", {"id": "terminal-one"})["entry"]
            catalogue = first.raw("archive/" + plan)
            witnesses = catalogue["value"]["cuts"]
            assert [item[0] for item in witnesses] == ["freeze", "export", "confirm", "free"]
            for name, witness in zip(("freeze", "export", "confirm", "free"), witnesses):
                assert int(witness[3][2], 36) == cuts[name]["configuration"]["seq"]
                assert witness[3][1] == cuts[name]["configuration"]["epoch"]
            assert marker["value"][11] == 3
            frozen, _ = phase("freeze-abort", "freeze", {"tasks": [{"id": "terminal-two", "expect": first.run("get", {"id": "terminal-two"})["entry"]["version"]}],
                                  "destination": str(out / "archives"), "host": "explicit-private-authority"})
            phase("abort", "abort", {"plan": frozen["plan"], "expect": first.inspect(frozen["plan"])["version"]})
            phase("refusal", "freeze", {"tasks": []}, error="invalid")
            snapshot = first.peer.call("operational.snapshot", {"domain": "tasking"})
            attribution = snapshot["last"]["attribution"]
            assert attribution["actor"] == "extension:tasking" and attribution["principal"] == PRINCIPAL
            assert attribution["initiator"] == PRINCIPAL and attribution["author"].startswith("client:")
            archive_path = Path(catalogue["value"]["locator"])
            archive_hash, archive_mtime = sha(archive_path), archive_path.stat().st_mtime_ns
        finally:
            first.close()
        second = PrivateCore(core, out, endpoint)
        try:
            assert second.status["incarnation"] != cuts["free"]["incarnation"]
            for name, operation in operations.items():
                assert second.run("op", {"op": operation})["cut"] == cuts[name]
            assert second.run("get", {"id": "terminal-one"})["entry"] == marker
            assert second.raw("archive/" + plan) == catalogue
            assert sha(archive_path) == archive_hash and archive_path.stat().st_mtime_ns == archive_mtime
            evidence = {"result": "pass", "core_sha256": sha(core), "attribution": attribution,
                        "physical": first.status["physical"], "phase_cuts": cuts,
                        "marker_free_cut_index": marker["value"][11], "cut_witnesses_survive_restart": True,
                        "task_mutations_excluded_from_history": True, "restart_replayed_export": False,
                        "source_sha256": {name: sha(out / "ext" / name) for name in (
                            "tasking.py", "tasking_authority.py", "tasking_exports.py", "vqro_ext.py",
                            "coordination_store.py", "coordination_archive.py", "coordination_policy.py")},
                        "native_effects": "none_requested"}
        finally:
            second.close()
        # Valid-looking local indices must not be accepted as durable witness
        # links. Corrupt only private, stopped-core fixtures; never a live store.
        authority_path = out / "state" / "operational" / "tasking.json"
        preserved = authority_path.read_bytes()
        (out / "verified-authority-before-negative-controls.json").write_bytes(preserved)
        for index in (0, 7):
            broken = json.loads(preserved)
            key = "operational/tasking/task/" + digest("terminal-one")
            broken["entries"][key]["value"][11] = index
            expected_meta = broken["entries"]["operational/tasking/meta"]
            authority_path.write_text(json.dumps(broken, separators=(",", ":")))
            negative = PrivateCore(core, out, endpoint, allow_failed=True)
            try:
                assert not negative.status["available"] and negative.status["error"]["kind"] == "authority_invalid"
                assert negative.raw("meta") == expected_meta, "corrupt witness acquired a new authority epoch"
                assert negative.raw("task/" + digest("terminal-one"))["value"][11] == index
            finally:
                negative.close()
        evidence["corrupt_marker_refs_fail_closed_before_epoch"] = [0, 7]
    (out / "receipt.json").write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps(evidence))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core", required=True, type=Path)
    parser.add_argument("--extensions", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    check(args.core.resolve(), args.extensions.resolve(), args.out.resolve())
