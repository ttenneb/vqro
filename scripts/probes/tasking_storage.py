#!/usr/bin/env python3
"""Private actual-core/SDK storage smoke with persisted multi-phase cut witnesses.

Explicit binaries/source/output only; no defaults or live provider. Task lifecycle
and all freeze/export/confirm/free/abort/refusal preconditions use registered public
commands. Distinct private RPC principals exercise explicit worker/reviewer roles;
no agent runtime execution or native completion is requested.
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
WORKER = "p:tasking-private-worker"
REVIEWER = "p:tasking-private-reviewer"


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Client(Peer):
    def __init__(self, path, principal=PRINCIPAL):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.settimeout(30)
        self.s.connect(str(path))
        self.f = self.s.makefile("rb")
        self.n, self.events = 0, collections.deque(maxlen=512)
        self.epoch = self.call("hello", {"client": "tasking-private-probe",
                                      "identity": {"kind": "principal", "principal": principal}})["epoch"]

    def run(self, name, args=None):
        return self.call("command.invoke", {"name": "tasking." + name, "args": args or {}})


class PrivateCore:
    def __init__(self, core, out, endpoint, *, allow_failed=False, client_factory=None):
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
                    self.peer = (client_factory or Client)(endpoint)
                except (OSError, ConnectionError):
                    assert time.monotonic() < deadline
                    time.sleep(.02)
            while True:
                try:
                    status = self.run("status")
                    if status["available"] and status.get("board", {}).get("ready", True):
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

    def create(self, identifier, *, owner=PRINCIPAL, reviewer=PRINCIPAL):
        status = self.run("status")
        return self.run("create", {"op": status["epoch"] + ":create-" + identifier, "id": identifier,
                   "project": "fixture", "expect": 0, "graph": status["graph"], "title": identifier,
                   "submission": status["epoch"] + ":submission-" + identifier, "owner": owner, "reviewer": reviewer})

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
    sys.path.insert(0, str(extensions))
    from vqro_packages import copy_packages
    copy_packages(extensions, out / "ext")
    workspace = {"rev": 1, "next_txn": 2, "history": [], "entries": {
        "doc/principals/owner": {"version": 1, "value": PRINCIPAL},
        "doc/agents/grants/worker": {"version": 1, "value": {"who": WORKER, "can": ["task.work", "task.accept"], "on": "project:fixture"}},
        "doc/agents/grants/reviewer": {"version": 1, "value": {"who": REVIEWER, "can": ["task.accept"], "on": "project:fixture"}},
        "extension/tasking": {"version": 1, "value": {"enabled": True,
            "argv": [sys.executable, str(out / "ext" / "tasking.py")]}}}}
    (out / "state" / "workspace.json").write_text(json.dumps(workspace))
    (out / "state" / "operational").mkdir()
    entries = {"operational/tasking/meta": {"version": 1, "value": {
        "v": 0, "epoch": "tw:" + "0" * 32, "count": 0, "graph": 0, "revision": 1, "incarnation": "0" * 32}}}
    document = {"format": 1, "domain": "tasking", "owner": "tasking", "max_bytes": 16777216,
                "revision": 1, "entries": entries, "last": None}
    (out / "state" / "operational" / "tasking.json").write_text(json.dumps(document, separators=(",", ":")))
    with tempfile.TemporaryDirectory(prefix="tasking-", dir="/tmp") as sockets:
        endpoint = Path(sockets) / "p"
        first = PrivateCore(core, out, endpoint)
        cuts, operations = {}, {}
        worker = reviewer = None
        try:
            assert first.status["physical"] == {"bytes": 16777216, "records": 8192}
            assert first.status["occupancy"] == {"retained_tasks": 0, "archive_markers": 0}
            assert first.status["lifecycle"] == "v0"
            epoch = first.status["epoch"]
            def cli(command, args, principal=PRINCIPAL, expected=0):
                env = {"HOME": str(out / "home"), "PATH": "/usr/bin:/bin", "VQRO_SOCKET": str(endpoint),
                       "VQRO_STATE_DIR": str(out / "state"), "VQRO_PRINCIPAL": principal}
                # Intentional explicit endpoint/state pair, not an inherited terminal marker.
                result = subprocess.run([sys.executable, str(out / "ext/tasking_cli.py"), "--vqro", str(core), command,
                                         json.dumps(args)], env=env, capture_output=True, text=True, timeout=80)
                assert result.returncode == expected, result.stdout + result.stderr
                return json.loads(result.stdout)
            assert cli("status", {})["result"]["lifecycle"] == "v0"
            denied_op = epoch + ":cli-forged-owner"
            denied = cli("create", {"op": denied_op, "id": "not-created", "project": "fixture", "graph": 0,
                         "submission": epoch + ":forged", "title": "No authority", "reviewer": WORKER, "principal": PRINCIPAL}, WORKER, 3)
            assert not denied["ok"] and denied["operation"] == denied_op
            assert cli("op", {"op": denied_op}, WORKER)["result"]["outcome"] == {"error": "no_grant"}
            for identifier in ("terminal-one", "terminal-two"):
                first.create(identifier)
                first.run("close", {"op": epoch + ":cancel-" + identifier, "id": identifier, "project": "fixture",
                           "expect": first.run("get", {"id": identifier})["entry"]["version"], "action": "cancel",
                           "reason": "Explicit private terminal precondition"})
            worker, reviewer = Client(endpoint, WORKER), Client(endpoint, REVIEWER)
            first.create("work", owner=WORKER, reviewer=WORKER)
            claimed = worker.run("claim", {"op": epoch + ":worker-claim", "id": "work", "project": "fixture",
                                          "expect": first.run("get", {"id": "work"})["entry"]["version"]})
            row = first.run("get", {"id": "work"})["entry"]
            submitted_cli = cli("submit", {"op": epoch + ":worker-submit", "id": "work", "project": "fixture", "expect": row["version"],
                       "generation": claimed["generation"], "incarnation": claimed["incarnation"], "definition_rev": 1,
                       "report": {"id": "candidate", "outcome": "candidate", "summary": "Private asserted result, no native validation",
                                  "manifest": {"sha256": "f" * 64, "host": "private", "locator": "assertion:private-result"}}}, WORKER)
            assert submitted_cli["ok"] and submitted_cli["result"]["state"] == "submitted"
            row = first.run("get", {"id": "work"})["entry"]
            assert row["value"]["state"] == "submitted" and row["value"]["acceptance"] is None
            decision = {"op": epoch + ":self-accept", "id": "work", "project": "fixture", "expect": row["version"],
                        "definition_rev": 1, "candidate": row["value"]["candidate"], "action": "accept", "reason": "Exact private review"}
            try:
                worker.run("decide", decision)
                raise AssertionError("worker self-acceptance unexpectedly allowed")
            except Refusal as error:
                assert error.kind == "self_accept", error
            first.run("edit", {"op": epoch + ":reviewer-transfer", "id": "work", "project": "fixture", "expect": row["version"],
                      "graph": first.run("status")["graph"], "changes": {"reviewer": REVIEWER}, "reason": "Independent explicit reviewer"})
            row = first.run("get", {"id": "work"})["entry"]
            accept_op = epoch + ":reviewer-accept"
            reviewer.run("decide", dict(decision, op=accept_op, expect=row["version"]))
            accepted = first.run("get", {"id": "work"})["entry"]
            assert accepted["value"]["state"] == "accepted"
            assert accepted["value"]["acceptance"][1] == REVIEWER
            assert accepted["value"]["reports"][0]["author"] == WORKER
            assert reviewer.run("op", {"op": accept_op})["cut"]["principal_sha256"] == digest(REVIEWER)
            first.create("restart-work", owner=WORKER, reviewer=REVIEWER)
            stale_claim = worker.run("claim", {"op": epoch + ":restart-claim", "id": "restart-work", "project": "fixture",
                                     "expect": first.run("get", {"id": "restart-work"})["entry"]["version"]})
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
            before_board = first.peer.call("operational.snapshot", {"domain": "tasking"})["entries"]
            before_history = first.peer.call("workspace.history", {"limit": 500})
            popup = first.run("open", {})
            assert popup["client"]["popup"]["view"] == "tasking"
            live_board = first.peer.call("workspace.snapshot")["live"]["tasking"]
            assert live_board["list_detail"] == {"requires": ["list_detail"]}
            assert "ONE bounded page" in json.dumps(live_board)
            assert len(json.dumps(live_board).encode()) < 250 * 1024
            popup = first.run("inspect", {"id": "work", "expect": accepted["version"]})
            assert popup["client"]["popup"]["view"] == "tasking-detail"
            assert "Exact acceptance" in json.dumps(first.peer.call("workspace.snapshot")["live"]["tasking-detail"])
            assert first.peer.call("operational.snapshot", {"domain": "tasking"})["entries"] == before_board
            assert first.peer.call("workspace.history", {"limit": 500}) == before_history
            archive_path = Path(catalogue["value"]["locator"])
            archive_hash, archive_mtime = sha(archive_path), archive_path.stat().st_mtime_ns
        finally:
            if worker is not None:
                worker.close()
            if reviewer is not None:
                reviewer.close()
            first.close()
        second = PrivateCore(core, out, endpoint)
        try:
            assert second.status["incarnation"] != cuts["free"]["incarnation"]
            for name, operation in operations.items():
                assert second.run("op", {"op": operation})["cut"] == cuts[name]
            assert second.run("get", {"id": "terminal-one"})["entry"] == marker
            assert second.raw("archive/" + plan) == catalogue
            assert sha(archive_path) == archive_hash and archive_path.stat().st_mtime_ns == archive_mtime
            assert second.run("get", {"id": "work"})["entry"] == accepted
            active = second.run("get", {"id": "restart-work"})
            assert active["derived"]["claim_attention"] == "reconciliation_required"
            restarted_worker = Client(endpoint, WORKER)
            try:
                current_epoch = second.run("status")["epoch"]
                reconciled = restarted_worker.run("reconcile", {"op": current_epoch + ":reconcile", "id": "restart-work",
                      "project": "fixture", "expect": active["entry"]["version"], "action": "confirm",
                      "generation": stale_claim["generation"], "incarnation": stale_claim["incarnation"]})
                assert reconciled["generation"] > stale_claim["generation"]
                assert reconciled["incarnation"] != stale_claim["incarnation"]
            finally:
                restarted_worker.close()
            evidence = {"result": "pass", "core_sha256": sha(core), "attribution": attribution,
                        "physical": first.status["physical"], "phase_cuts": cuts,
                        "marker_free_cut_index": marker["value"][11], "cut_witnesses_survive_restart": True,
                        "public_create_claim_submit_review_restart": True, "worker_self_accept_refused": True,
                        "native_cli_tool_preserves_caller_and_original_op": True,
                        "board_public_live_content_read_only": True,
                        "accepted_by": REVIEWER, "report_author": WORKER, "restart_requires_explicit_reconcile": True,
                        "task_mutations_excluded_from_history": True, "restart_replayed_export": False,
                        "source_sha256": {name: sha(out / "ext" / name) for name in (
                            "tasking.py", "tasking_authority.py", "tasking_exports.py", "tasking_model.py", "vqro_ext.py",
                            "tasking_board.py", "tasking_cli.py", "tasking_tools/__init__.py", "tasking_tools/index.mjs", "tasking_tools/commands.json",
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
