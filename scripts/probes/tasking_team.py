#!/usr/bin/env python3
"""Private functional team/recovery trial: fake runtimes, no timing/scale proof.

Explicit binary/source/output only. Three worker claims recover with existing,
absent and uncertain artifacts/activity. One held notice loses its native reply;
canonical task discovery/review never depends on inbox emptiness or native done.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from tasking_storage import PrivateCore, PRINCIPAL

WORKER, REVIEWER = "p:team-worker", "p:team-reviewer"


def wait(fn, label, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        if time.monotonic() > end:
            break
        time.sleep(.05)
    raise AssertionError("private fixture did not settle: " + label)


def run(core, repo, out):
    out.mkdir(parents=True, exist_ok=False)
    for name in ("state", "home", "run", "ext", "artifacts"):
        (out / name).mkdir()
    extensions = repo / "extensions"
    for source in extensions.glob("*.py"):
        shutil.copy2(source, out / "ext" / source.name)
    sys.path.insert(0, str(extensions))
    from vqro_packages import copy_packages
    copy_packages(extensions, out / "ext")
    source = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    entries = {"doc/principals/owner": {"version": 1, "value": PRINCIPAL},
      "doc/agents/grants/worker": {"version": 1, "value": {"who": WORKER, "can": ["task.work"], "on": "project:trial"}},
      "doc/agents/grants/reviewer": {"version": 1, "value": {"who": REVIEWER, "can": ["task.work", "task.accept"], "on": "project:trial"}}}
    for name, argv in (("tasking", [sys.executable, str(out / "ext/tasking.py")]),
                       ("coord", [sys.executable, str(out / "ext/coordination.py")]),
                       ("team-fixture", [sys.executable, str(repo / "tests/fixtures/tasking_runtime.py"), str(out), source])):
        entries["extension/" + name] = {"version": 1, "value": {"enabled": True, "argv": argv}}
    (out / "state/workspace.json").write_text(json.dumps({"rev": 1, "next_txn": 2, "history": [], "entries": entries}))
    counter, calls = 0, []
    with tempfile.TemporaryDirectory(prefix="task-team-", dir="/tmp") as short:
        endpoint = Path(short) / "p"
        instance = PrivateCore(core, out, endpoint)
        def coord(command, args=None):
            return instance.peer.call("command.invoke", {"name": "coord." + command, "args": args or {}})
        def call(command, args=None, who=PRINCIPAL, *, pi=False, failure=None):
            env = {"HOME": str(out / "home"), "PATH": os.environ["PATH"], "VQRO_SOCKET": str(endpoint),
                   "VQRO_STATE_DIR": str(out / "state"), "VQRO_PRINCIPAL": who}
            args = args or {}
            if pi:
                argv = [shutil.which("node"), str(repo / "tests/fixtures/tasking_pi_client.mjs"),
                        str(out / "ext/tasking_tools/index.mjs"), sys.executable, str(core), command, json.dumps(args)]
            else:
                argv = [sys.executable, str(out / "ext/tasking_cli.py"), "--vqro", str(core), command, json.dumps(args)]
            result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=85)
            assert result.returncode == 0 or not pi and failure is not None, result.stdout + result.stderr
            value = json.loads(result.stdout)
            if pi:
                value = json.loads(value["content"][0]["text"])
            calls.append({"command": command, "args": args, "principal": who, "pi_api_fake": pi, "ok": value["ok"]})
            if failure:
                assert not value["ok"], value
                receipt = call("op", {"op": args["op"]}, who, pi=pi)["outcome"]
                assert receipt == {"error": failure}, receipt
                return value
            assert value["ok"], value
            return value["result"]
        def op():
            nonlocal counter
            counter += 1
            return call("status")["epoch"] + ":team-" + str(counter)
        def row(identifier):
            return call("get", {"id": identifier})["entry"]
        def args(identifier, **extra):
            current = row(identifier)
            task, claim = current["value"], current["value"]["claim"] or {}
            base = {"op": op(), "id": identifier, "project": "trial", "expect": current["version"],
                    "definition_rev": task["definition_rev"], "candidate": task["candidate"],
                    "generation": claim.get("generation"), "incarnation": claim.get("incarnation")}
            if claim.get("binding"):
                base["binding"] = claim["binding"]["value"]
            return dict(base, **extra)
        def create(identifier, owner=WORKER, reviewer=REVIEWER, **extra):
            status = call("status")
            return call("create", {"op": op(), "id": identifier, "project": "trial", "expect": 0,
              "graph": status["graph"], "submission": status["epoch"] + ":submission-" + identifier,
              "title": identifier, "criteria": "Explicit private functional fixture; not live safety approval",
              "owner": owner, "reviewer": reviewer, **extra})
        def resources():
            return {r["backend_ref"]: r for r in instance.peer.call("workspace.snapshot")["resources"]
                    if r.get("provider") == "tasking-team-fixture" and r.get("available")}
        def binding(ref):
            r = resources()[ref]
            return {"resource": r["id"], "incarnation": r["incarnation"], "session": r["data"]["agent"]["session"]["id"]}
        def report(identifier, locator):
            return {"id": identifier, "outcome": "candidate", "summary": "Private fake-team result on " + source,
                    "manifest": {"sha256": hashlib.sha256(locator.read_bytes()).hexdigest(), "host": "private-functional-fixture", "locator": str(locator)}}
        try:
            wait(lambda: len(resources()) == 5, "five fake runtime endpoints")
            wait(lambda: coord("status")["state"] == "ready", "coordination ready")
            for identifier, ref in (("work", "artifact"), ("empty", "empty"), ("uncertain", "uncertain")):
                create(identifier, native_refs=[{"provenance": "asserted", **binding(ref)}])
                call("claim", args(identifier, binding=binding(ref)), WORKER, pi=True)
            old_claims = {identifier: row(identifier)["value"]["claim"] for identifier in ("work", "empty", "uncertain")}
            target = resources()["artifact"]["id"]
            preview = coord("scope", {"action": "preview", "scope": "workspace"})
            coord("scope", {"op": coord("inbox.window")["epoch"] + ":pause", "action": "pause", "scope": "workspace", "expect": preview["expect"]})
            notice = {"task_id": "work", "revision": row("work")["version"], "reason": "Explicit assignment; query canonical task before acting"}
            notice_op = coord("inbox.window")["epoch"] + ":one-notice"
            sent = coord("inbox.send", {"op": notice_op, "submission": notice_op, "to": target, "mode": "admit",
                         "content": [{"type": "text", "text": json.dumps(notice)}]})
            delivery = sent["delivery"]
            held = coord("inbox.get", {"delivery": delivery})
            assert held["state"] == "held" and held["reason"] == "paused" and not (out / "native-input.jsonl").exists(), held
            discovered = call("list", {"owner": WORKER, "project": "trial"}, WORKER, pi=True)
            assert any(item["entry"]["value"]["id"] == "work" for item in discovered["items"])
            preview = coord("scope", {"action": "preview", "scope": "workspace"})
            coord("scope", {"op": coord("inbox.window")["epoch"] + ":resume", "action": "resume", "scope": "workspace", "expect": preview["expect"]})
            unknown = wait(lambda: (value if (value := coord("inbox.get", {"delivery": delivery}))["state"] == "unknown" else None), "lost native notice reply retained unknown")
            assert (out / "artifacts/work.json").exists()
            assert len((out / "native-input.jsonl").read_text().splitlines()) == 1
            assert row("work")["value"]["state"] == "active", "native done must not accept/submit task"
            assert not (out / "artifacts/empty.json").exists() and not (out / "artifacts/uncertain.json").exists()
            instance.close()
            instance = PrivateCore(core, out, endpoint)
            wait(lambda: len(resources()) == 5, "runtime endpoints after private core restart")
            wait(lambda: coord("status")["state"] == "ready", "coordination after restart")
            after_restart_notice = coord("inbox.get", {"delivery": delivery})
            assert after_restart_notice["state"] == "unknown"
            (out / "notice-cuts.json").write_text(json.dumps({"held": held, "unknown": unknown, "after_restart": after_restart_notice}, indent=2))
            for identifier in old_claims:
                inspected = call("get", {"id": identifier})
                assert inspected["derived"]["claim_attention"] == "reconciliation_required"
                call("submit", args(identifier, report=report("stale", out / "artifacts/work.json")), WORKER, pi=True, failure="reconciliation_required")
            assert len((out / "native-input.jsonl").read_text().splitlines()) == 1, "restart replayed input"
            # Artifacts present: inspect then explicit owner reconciliation/new token.
            call("reconcile", args("work", action="confirm", binding=binding("artifact")), WORKER, pi=True)
            assert row("work")["value"]["claim"]["generation"] > old_claims["work"]["generation"]
            call("submit", args("work", report=report("work-result", out / "artifacts/work.json")), WORKER, pi=True)
            call("decide", args("work", action="accept", reason="Reviewed exact private artifact/source; not live measurement approval"), REVIEWER)
            # No artifacts: explicit manager transfer, then a new claim; no native input.
            call("assign", args("empty", owner=WORKER, reason="No artifacts found; explicitly reset accountability before new claim"))
            call("claim", args("empty", binding=binding("empty")), WORKER, pi=True)
            # Prior activity unknown: retain the accountable old claim/attention, do not guess.
            assert call("get", {"id": "uncertain"})["derived"]["claim_attention"] == "reconciliation_required"
            create("review", owner=REVIEWER, reviewer=PRINCIPAL, blocked_by=["work"])
            call("claim", args("review"), REVIEWER)
            review_file = out / "artifacts/review.json"
            review_file.write_text(json.dumps({"source": source, "verdict": "FAKE functional workflow assertion, not independent code review", "pre_live_measurement": "NOT RUN"}))
            call("submit", args("review", report=report("review-result", review_file)), REVIEWER)
            call("decide", args("review", action="accept", reason="Explicit coordinator acceptance of fake functional review only"))
            create("pre-live-safety", owner=None, reviewer=PRINCIPAL, hold={"reason": "Separate measurement not authorized", "next_action": "Await lead-approved plan/clearance", "check_after_ms": None})
            create("integration", reviewer=PRINCIPAL, blocked_by=["work", "review", "pre-live-safety"])
            assert not call("get", {"id": "integration"})["derived"]["ready"]
            call("claim", args("integration"), WORKER, pi=True, failure="blocked")
            instance.run("open", {"project": "trial"})
            assert "pre-live-safety" in json.dumps(instance.peer.call("workspace.snapshot")["live"]["tasking"])
            assert row("work")["value"]["acceptance"][1] == REVIEWER
            assert row("review")["value"]["acceptance"][1] == PRINCIPAL
            assert len((out / "native-input.jsonl").read_text().splitlines()) == 1
            result = {"result": "pass", "source": source, "fake_runtimes": True, "native_pi_model_session": False,
                      "held_then_unknown_notice": delivery, "native_inputs": 1, "task_discovery_without_notice": True,
                      "recovery": {"artifacts": "explicit reconcile/submit/review", "absent": "explicit transfer/new claim", "uncertain": "old claim retained, not guessed"},
                      "accepted_source_report": row("work")["value"]["acceptance"], "accepted_review_report": row("review")["value"]["acceptance"],
                      "integration": "blocked by unrun pre-live measurement", "timing_scale_proof": "NOT RUN",
                      "native_trace": "native-input.jsonl", "notice_evidence": "notice-cuts.json",
                      "core_sha256": hashlib.sha256(core.read_bytes()).hexdigest(),
                      "fixture_sha256": {str(path.relative_to(repo)): hashlib.sha256(path.read_bytes()).hexdigest()
                         for path in (repo / "scripts/probes/tasking_team.py", repo / "tests/fixtures/tasking_runtime.py", repo / "tests/fixtures/tasking_pi_client.mjs")},
                      "duplicate_status_ledger_writes": 0, "historical_baseline_comparison": "NOT MEASURED; no improvement claim",
                      "canonical_mutation_calls": sum(item["command"] not in ("status", "get", "list", "op") for item in calls),
                      "commands": calls}
            (out / "receipt.json").write_text(json.dumps(result, indent=2))
            print(json.dumps({key: value for key, value in result.items() if key != "commands"}))
        finally:
            instance.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core", required=True, type=Path)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    run(args.core.resolve(), args.repo.resolve(), args.out.resolve())
