#!/usr/bin/env python3
"""Independent slice-1 contract controls; no live endpoints or installed files used.

Run: python3 tests/e2e_testing_unit.py [--vqro /path/to/debug/vqro]
Build first with CARGO_TARGET_DIR=<private-notes>
cargo build. Stdlib only. Failure evidence is retained in the printed private root;
success removes it. All children get an explicit empty-based environment.
"""
import argparse
from collections import Counter
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
STATUSES = ("pass", "warn", "fail", "skip", "unverified")
HEALTHY = '''from vqro_ext import Extension
ext = Extension(event_types=[])
ext.contribute({})
# Registration is the last startup action of each healthy control.
@ext.command(ext.name + ".ready", "Control ready")
def ready(args):
    return {}
ext.run()
'''
PASS_TEST = '''import unittest
class Control(unittest.TestCase):
    def test_ok(self):
        self.assertTrue(True)
'''
FAIL_TEST = PASS_TEST.replace('self.assertTrue(True)', 'self.fail("intentional negative control")')
ENV_TEST = '''import os, pathlib, unittest
EXPECTED_PROGRAM = None
class Control(unittest.TestCase):
    def test_no_endpoint_or_supervision_environment(self):
        allowed = {"HOME", "PATH", "PYTHONIOENCODING", "VQRO_TEST_EXTENSIONS_DIR"}
        if EXPECTED_PROGRAM is not None:
            allowed.add("VQRO_TEST_PROGRAM")
            self.assertEqual(EXPECTED_PROGRAM, os.environ.get("VQRO_TEST_PROGRAM"))
        self.assertEqual(allowed, set(os.environ) - {"LC_CTYPE"})
        self.assertEqual(str(pathlib.Path(__file__).resolve().parents[2]),
                         os.environ["VQRO_TEST_EXTENSIONS_DIR"])
'''


def environment_test(program):
    return ENV_TEST.replace('EXPECTED_PROGRAM = None', 'EXPECTED_PROGRAM = ' + repr(program), 1)


class Oracle:
    def __init__(self):
        self.checks = []
        self.settle_proof = None

    def check(self, label, condition, actual=None):
        row = {"check": label, "ok": bool(condition)}
        if not condition:
            row["actual"] = actual
        self.checks.append(row)

    def receipt(self, label, receipt, expected, source):
        self.check(label + ": receipt object", isinstance(receipt, dict), receipt)
        if not isinstance(receipt, dict):
            return
        for key, value in (("kind", "vqro.test-receipt"), ("version", 1),
                           ("suite", "unit"), ("verdict", expected), ("source", source)):
            self.check(label + ": " + key, receipt.get(key) == value, receipt.get(key))
        rows = receipt.get("rows", [])
        self.check(label + ": rows", isinstance(rows, list) and bool(rows), rows)
        if not isinstance(rows, list):
            return
        ids = [r.get("id") for r in rows]
        self.check(label + ": unique row ids", len(ids) == len(set(ids)), ids)
        self.check(label + ": row schema", all(
            set(("id", "subject", "status", "evidence", "advice")) <= r.keys()
            and r["status"] in STATUSES and isinstance(r["evidence"], str)
            and len(r["evidence"]) <= 300 for r in rows), rows)
        counts = Counter(r.get("status") for r in rows)
        self.check(label + ": consistent counts", receipt.get("counts") ==
                   {s: counts[s] for s in STATUSES}, receipt.get("counts"))
        fp = receipt.get("fingerprint", {})
        self.check(label + ": fingerprint v2 schema", fp.get("version") == 2 and
                   set(("setup_id", "vqro", "extensions_dir", "declarations", "settings", "extensions",
                        "executables", "instance", "unknown", "scope")) <= fp.keys(), fp)
        unknown = fp.get("unknown")
        self.check(label + ": explicit unknown inputs", isinstance(unknown, list) and
                   all(isinstance(value, str) and value for value in unknown), unknown)
        sha256 = lambda value: bool(re.fullmatch(r"[a-f0-9]{64}", str(value)))
        for key in ("declarations", "settings"):
            self.check(label + ": sha256 " + key, sha256(fp.get(key)), fp.get(key))
        self.check(label + ": assets digest or explicit unknown", sha256(fp.get("extensions_dir")) or
                   (fp.get("extensions_dir") is None and bool(unknown)), fp)
        self.check(label + ": per-extension digest or explicit unknown", isinstance(fp.get("extensions"), dict)
                   and bool(fp["extensions"]) and all(sha256(value) or (value is None and bool(unknown))
                   for value in fp["extensions"].values()), fp)
        self.check(label + ": setup identity never guessed", fp.get("setup_id") is None if unknown else
                   sha256(fp.get("setup_id")), fp)
        self.check(label + ": receipt identity bound to fingerprint", receipt.get("setup_id") == fp.get("setup_id"), receipt)
        if unknown:
            self.check(label + ": unknown input cannot close verification", receipt.get("closure", {}).get("matched") is False
                       and any(row.get("id") == "setup/closure" and row.get("status") == "unverified" for row in rows), rows)
        try:
            stamp = datetime.fromisoformat(receipt["started_at"].replace("Z", "+00:00"))
            valid_stamp = stamp.utcoffset().total_seconds() == 0
        except (KeyError, ValueError, TypeError, AttributeError):
            valid_stamp = False
        self.check(label + ": UTC start", valid_stamp, receipt.get("started_at"))
        self.check(label + ": elapsed_ms", isinstance(receipt.get("elapsed_ms"), (int, float))
                   and receipt["elapsed_ms"] >= 0, receipt.get("elapsed_ms"))
        for key in ("inputs", "not_covered", "skipped"):
            self.check(label + ": " + key + " list", isinstance(receipt.get(key), list), receipt.get(key))
        self.check(label + ": bounded receipt", len(json.dumps(receipt).encode()) < 1024 * 1024)

    def statuses(self, label, receipt, expected):
        rows = {r["id"]: r["status"] for r in receipt.get("rows", [])}
        for ident, status in expected.items():
            self.check(label + ": " + ident + " must be " + status, rows.get(ident) == status, rows.get(ident))
        disabled = [ident.split("/", 1)[1] for ident, status in rows.items()
                    if ident.startswith("status/") and status == "skip"]
        for name in disabled:
            self.check(label + ": disabled checks omitted for " + name,
                       not any(prefix + "/" + name in rows for prefix in ("deps", "log", "tests")))


def wait_for(probe, description, timeout=60):
    """A delay only paces retries: success is always an observed fact."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = probe()
            if last:
                return last
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
            last = str(error)
        time.sleep(0.05)
    raise RuntimeError(f"deadline waiting for {description}: {last}")


class PrivateCore:
    def __init__(self, root, binary, scenario):
        self.root = root / scenario
        self.root.mkdir()
        self.binary = binary
        self.ext = self.root / "ext"
        shutil.copytree(REPO / "extensions", self.ext, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "node_modules"))
        # Disable defaults BEFORE launch, including providers; fake alone is not isolation.
        defaults = json.loads((self.ext / "defaults.json").read_text())
        for spec in defaults["extensions"]:
            spec["enabled"] = False
        (self.ext / "defaults.json").write_text(json.dumps(defaults))
        for name in ("home", "run", "st", "cfg", "xst"):
            (self.root / name).mkdir(mode=0o700)
        self.state = self.root / "st"
        self.sock = self.root / "p.sock"
        assert len(os.fsencode(self.sock)) < 100, self.sock
        self.env = {"HOME": str(self.root / "home"), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                    "XDG_RUNTIME_DIR": str(self.root / "run"), "XDG_CONFIG_HOME": str(self.root / "cfg"),
                    "XDG_STATE_HOME": str(self.root / "xst"), "HC_SOCKET": str(self.root / "h.sock"),
                    "HC_SESSION": "unit-controls", "VQRO_STATE_DIR": str(self.state),
                    "VQRO_SOCKET": str(self.sock), "VQRO_EXTENSIONS_DIR": str(self.ext),
                    "VQRO_HERDR": '["/bin/false"]', "PYTHONDONTWRITEBYTECODE": "1"}
        # The fingerprint deliberately hashes the private installed core, never the live install.
        installed = self.root / "home" / ".local" / "bin" / "vqro"
        installed.parent.mkdir(parents=True)
        shutil.copy2(self.binary, installed)
        self.env["PATH"] = str(installed.parent) + os.pathsep + self.env["PATH"]
        self.proc = None
        self.log = None

    def command(self, args, timeout=180):
        # subprocess env replaces the entire inherited environment (env -i semantics).
        return subprocess.run(args, env=self.env, cwd=self.root, capture_output=True,
                              text=True, timeout=timeout)

    def call(self, method, params=None):
        sent_at = datetime.now().astimezone().isoformat()
        started = time.monotonic()
        try:
            result = self.command([str(self.binary), "call", method, json.dumps(params or {})], timeout=10)
        except subprocess.TimeoutExpired:
            # Never replay an uncertain effect. Diagnostic observation is read-only,
            # separately bounded, and cannot turn the missing receipt into a PASS.
            params = params if isinstance(params, dict) else {}
            raw_ops = params.get("ops", [])
            ops = {op["key"]: op for op in (raw_ops if isinstance(raw_ops, list) else [])
                   if isinstance(op, dict) and isinstance(op.get("key"), str)}
            keys = sorted(set(ops) | ({params["key"]} if isinstance(params.get("key"), str) else set()))
            evidence = {"operation": {"method": method, "keys": keys}, "sent_at": sent_at,
                        "elapsed_s": round(time.monotonic() - started, 3),
                        "core_running": self.proc.poll() is None if self.proc is not None else None,
                        "facts": self.timeout_facts(keys, ops), "core_log_tail": self.core_log_tail(),
                        "observation_notice": "indeterminate; visible postconditions do not acknowledge this operation"}
            # Suppress the original TimeoutExpired argv (which contains entry values).
            raise RuntimeError("indeterminate: no reply within 10 s; " + json.dumps(evidence, sort_keys=True)) from None
        if result.returncode:
            raise RuntimeError(f"{method}: {result.stderr or result.stdout}")
        return json.loads(result.stdout)

    def timeout_facts(self, keys, ops):
        """One post-timeout snapshot, no subprocess/retry, no mutation or logged values."""
        deadline = time.monotonic() + 1
        try:
            with socket.socket(socket.AF_UNIX) as connection:
                def remaining():
                    budget = deadline - time.monotonic()
                    if budget <= 0:
                        raise TimeoutError("read-only diagnostic deadline")
                    connection.settimeout(budget)
                remaining()
                connection.connect(str(self.sock))
                pending = bytearray()
                for ident, name, args in ((1, "hello", {"client": "indeterminate-test-observer"}),
                                          (2, "workspace.snapshot", {})):
                    remaining()
                    connection.sendall((json.dumps({"jsonrpc": "2.0", "id": ident, "method": name, "params": args}) + "\n").encode())
                    while True:
                        remaining()
                        while b"\n" not in pending:
                            remaining()
                            chunk = connection.recv(65536)
                            if not chunk or len(pending) + len(chunk) > 2 * 1024 * 1024:
                                raise ValueError("missing/oversized read-only reply")
                            pending += chunk
                        line, _, pending = pending.partition(b"\n")
                        message = json.loads(line)
                        if not isinstance(message, dict):
                            raise ValueError("malformed read-only reply")
                        if message.get("id") == ident:
                            break
                    if "error" in message:
                        raise RuntimeError("read-only RPC refused")
                snapshot = message["result"]
            entries = snapshot["entries"]
            if not isinstance(entries, dict) or any(not isinstance(value, dict) for value in entries.values()):
                raise ValueError("malformed snapshot entries")
            visible = {}
            for key, op in ops.items():
                if op.get("op") == "set":
                    visible[key] = key in entries and entries[key].get("value") == op.get("value")
                elif op.get("op") == "delete":
                    visible[key] = key not in entries
            return {"seq": snapshot.get("seq"), "epoch": snapshot.get("epoch"),
                    "observed_at": datetime.now().astimezone().isoformat(),
                    "versions": {key: entries.get(key, {}).get("version") for key in keys},
                    "requested_postconditions_visible": visible}
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
            return {"error_kind": type(error).__name__}

    def core_log_tail(self):
        try:
            with (self.root / "core.log").open("rb") as stream:
                stream.seek(0, os.SEEK_END)
                stream.seek(max(0, stream.tell() - 8192))
                return [line[-300:] for line in stream.read().decode(errors="replace").splitlines()[-20:]]
        except OSError as error:
            return ["unavailable: " + type(error).__name__]

    def start(self):
        self.log = (self.root / "core.log").open("w")
        self.proc = subprocess.Popen([str(self.binary), "serve", "--fake"], env=self.env,
                                     cwd=self.root, stdout=self.log, stderr=subprocess.STDOUT)
        wait_for(lambda: self.sock.exists() and self.call("extension.list"), "private core")

    def seed(self, name, script=HEALTHY, test=None, enabled=True, badmanifest=False, needs=False, argv=None):
        filename = name + ".py"
        if script is not None:
            (self.ext / filename).write_text(script)
        manifest = {"name": "not-" + name if badmanifest else name, "title": name,
                    "version": "0.1.0", "license": "Apache-2.0", "author": "Test control",
                    "summary": "Independent oracle fixture", "provides": []}
        if needs:
            manifest["needs"] = [{"cap": "ability/ctl.nobody-provides", "suggest": "ctl-nonexistent", "why": "negative control"}]
        (self.ext / "manifests" / (name + ".json")).write_text(json.dumps(manifest))
        if test:
            folder = self.ext / "tests" / name
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "test_control.py").write_text(test)
        self.call("workspace.apply", {"ops": [{"op": "set", "key": "extension/" + name,
                  "value": {"argv": argv if argv is not None else ["python3", filename],
                            "cwd": str(self.ext), "enabled": enabled}}],
                  "note": "independent private test control"})

    def settled(self, desired):
        """Fence startup facts, not elapsed quiet time or display_status alone.

        The supervisor emits running at spawn AND at the end of its startup-notice
        window (src/ext.rs). Both have identical state. Replay from this private
        core's birth so even an already-running process must have both events for
        its current generation/spec. Fixture registrations fence their own startup
        work; test-unit's test.unit registration does the same for the reporter.
        """
        snapshot = self.call("workspace.snapshot")
        running = {}
        deadline = time.monotonic() + 60
        last = None
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(10)
            connection.connect(str(self.sock))
            with connection.makefile("rwb", buffering=0) as stream:
                def send(ident, method, params):
                    stream.write((json.dumps({"jsonrpc": "2.0", "id": ident, "method": method,
                                              "params": params}) + "\n").encode())
                send(1, "hello", {"client": "independent-settle-barrier"})
                json.loads(stream.readline())
                send(2, "events.subscribe", {"from": 0, "epoch": snapshot["epoch"]})
                subscribed = False
                while time.monotonic() < deadline:
                    connection.settimeout(max(0.001, deadline - time.monotonic()))
                    try:
                        message = json.loads(stream.readline())
                    except socket.timeout as error:
                        raise RuntimeError(f"settle deadline: {desired}; last={last}") from error
                    if message.get("error") or message.get("method") == "missed":
                        raise RuntimeError(f"settle event proof unavailable: {message}")
                    if message.get("id") == 2:
                        subscribed = True
                    if message.get("method") == "event":
                        event = message["params"]
                        if event["epoch"] != snapshot["epoch"]:
                            raise RuntimeError("core restarted during settle barrier")
                        if event.get("type") == "extension":
                            data = event["data"]
                            state = data.get("state", {})
                            if state.get("status") == "running":
                                key = (data["name"], state["generation"], state["spec_version"])
                                running.setdefault(key, set()).add(event["seq"])
                    if not subscribed:
                        continue
                    extensions = self.call("extension.list")["extensions"]
                    commands = {c["name"] for c in self.call("workspace.snapshot").get("commands", [])}
                    last = {name: extensions.get(name) for name in desired}
                    ready = True
                    for name, status in desired.items():
                        state = extensions.get(name, {})
                        ready &= state.get("display_status") == status
                        if status == "running":
                            key = (name, state.get("generation"), state.get("spec_version"))
                            ready &= (state.get("running") is True and state.get("crashes_total") == 0
                                      and len(running.get(key, ())) == 2
                                      and ("test.unit" if name == "test-unit" else name + ".ready") in commands)
                        elif status == "failed":
                            # The finish-gate suite also uses this helper for an
                            # unresolvable executable: startup failure is terminal
                            # without any child exits. Crash fixtures must still
                            # exhaust their budget, never settle between retries.
                            kind = (state.get("failure") or {}).get("kind")
                            budget = kind == "crash_budget" and state.get("crashes_total") == 3
                            startup = kind == "startup" and state.get("crashes_total") == 0
                            ready &= (state.get("running") is False and (budget or startup)
                                      and (budget if name in ("ctl-crash", "ctl-missing") else True))
                        elif status == "off":
                            ready &= state.get("running") is False
                    if ready:
                        return extensions
        raise RuntimeError(f"settle deadline: {desired}; last={last}")

    def enable_reporter(self):
        self.call("workspace.apply", {"ops": [{"op": "set", "key": "extension/test-unit",
                  "value": {"argv": ["python3", str(self.ext / "testing_unit.py")], "cwd": str(self.ext)}}]})
        self.settled({"test-unit": "running"})
        wait_for(lambda: any(c.get("name") == "test.unit" for c in
                            self.call("workspace.snapshot").get("commands", [])), "test.unit registration")

    def cli(self):
        return self.command(["python3", str(self.ext / "testing_unit.py"), "--json", "--socket", str(self.sock),
                             "--state-dir", str(self.state), "--extensions-dir", str(self.ext)])

    def snapshot(self):
        return self.call("workspace.snapshot"), self.call("extension.list")["extensions"]

    def events_between(self, before, after):
        if before["seq"] == after["seq"]:
            return []
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(10)
            connection.connect(str(self.sock))
            with connection.makefile("rwb", buffering=0) as stream:
                def send(ident, method, params):
                    stream.write((json.dumps({"jsonrpc": "2.0", "id": ident, "method": method,
                                              "params": params}) + "\n").encode())
                send(1, "hello", {"client": "independent-readonly-proof"})
                json.loads(stream.readline())
                send(2, "events.subscribe", {"from": before["seq"], "epoch": before["epoch"]})
                events = []
                while True:
                    message = json.loads(stream.readline())
                    if message.get("error") or message.get("method") == "missed":
                        raise RuntimeError(f"read-only event proof unavailable: {message}")
                    if message.get("method") == "event":
                        event = message["params"]
                        if event["seq"] <= after["seq"]:
                            events.append(event)
                        if event["seq"] >= after["seq"]:
                            return events

    def stop(self):
        if self.proc is not None:
            if self.proc.poll() is None:
                try:
                    self.call("core.shutdown")
                except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired):
                    self.proc.terminate()
                try:
                    self.proc.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
            self.log.close()


def readonly(oracle, label, before, after, core):
    old, oldext = before
    new, newext = after
    changed = {k for k in old["entries"].keys() | new["entries"].keys()
               if old["entries"].get(k) != new["entries"].get(k)}
    allowed = all(k == "view/test-unit.report" and
                  new["entries"].get(k, {}).get("value", {}).get("owner") == "test-unit" for k in changed)
    oracle.check(label + ": only own view contribution may change", allowed, sorted(changed))
    events = core.events_between(old, new)
    oracle.check(label + ": sequence changes are own report publications only", all(
        event.get("type") == "view.content" and event.get("data", {}).get("view") in
        ("test-unit.report", "testing.status", "settings.page.testing")
        and event.get("data", {}).get("author") == "ext:test-unit"
        for event in events), events)
    oracle.check(label + ": all sequence changes accounted for", len(events) == new["seq"] - old["seq"],
                 [old["seq"], new["seq"], events])
    generations = {k: v.get("generation") for k, v in oldext.items() if k != "test-unit"}
    oracle.check(label + ": no other extension restarted", generations ==
                 {k: v.get("generation") for k, v in newext.items() if k != "test-unit"}, newext)


def decode(oracle, label, process):
    try:
        return json.loads(process.stdout)
    except ValueError:
        oracle.check(label + ": stdout must contain JSON only", False,
                     {"stdout": process.stdout[-2000:], "stderr": process.stderr[-2000:], "exit": process.returncode})
        return {}


def settle_control(core, oracle):
    """Deterministic RED: the old status-only barrier accepts an early mark."""
    core.start()
    core.call("workspace.apply", {"ops": [{"op": "set", "key": "extension/ctl-absent",
              "value": {"argv": ["vqro-control-not-installed", "absent.py"]}}]})
    startup = core.settled({"ctl-absent": "failed"})["ctl-absent"]
    oracle.check("settle: unresolved executable is terminal without crashes",
                 startup.get("failure", {}).get("kind") == "startup"
                 and startup.get("crashes_total") == 0 and startup.get("running") is False, startup)
    # Keep the delayed healthy control's CLI verdict independent of this failure.
    core.call("workspace.apply", {"ops": [{"op": "set", "key": "extension/ctl-absent",
              "value": {"argv": ["vqro-control-not-installed", "absent.py"], "enabled": False}}]})
    core.settled({"ctl-absent": "off"})
    gate = core.state / "release-control"
    delayed = '''import os, pathlib, time
while not (pathlib.Path(os.environ["VQRO_STATE_DIR"]) / "release-control").exists():
    time.sleep(0.01)
''' + HEALTHY
    core.seed("ctl-delayed", script=delayed)
    # Exactly the former settled() predicate, deliberately before registration.
    wait_for(lambda: core.call("extension.list")["extensions"].get("ctl-delayed", {}).get(
        "display_status") == "running", "old status-only barrier")
    early = core.snapshot()
    oracle.check("settle RED: old barrier accepts unregistered control", not any(
        c.get("name") == "ctl-delayed.ready" for c in early[0].get("commands", [])))
    gate.touch()
    core.settled({"ctl-delayed": "running"})
    settled = core.snapshot()
    red = Oracle()
    readonly(red, "early mark", early, settled, core)
    rejected = [row["check"] for row in red.checks if not row["ok"]]
    oracle.check("settle RED: unchanged read-only oracle rejects early lifecycle event",
                 rejected == ["early mark: sequence changes are own report publications only"], red.checks)
    oracle.check("settle RED: late running event crossed early mark", any(
        e.get("type") == "extension" and e.get("data", {}).get("name") == "ctl-delayed"
        for e in core.events_between(early[0], settled[0])))
    # The same strict oracle succeeds when its mark follows the event barrier.
    process = core.cli()
    oracle.check("settle GREEN: control CLI exits 0", process.returncode == 0, process.stderr)
    after = core.snapshot()
    readonly(oracle, "settle GREEN read-only", settled, after, core)
    oracle.settle_proof = {"early_mark": early[0]["seq"], "settled_mark": settled[0]["seq"],
                           "after_readonly": after[0]["seq"], "red_rejections": rejected,
                           "events_crossing_early_mark": core.events_between(early[0], settled[0])}


def negative(core, oracle):
    # Both the live CLI and reporter start with poisoned ambient selectors.
    # Suites must receive only the runner-derived program (or no program), never these.
    core.env.update(VQRO_TEST_PROGRAM=str(core.root / 'ambient-program-must-not-forward'),
                    PRIVATE_SECRET='ambient-private-canary')
    core.start()
    core.seed("ctl-ok", test=PASS_TEST)
    core.seed("ctl-crash", script="raise SystemExit(1)\n")
    core.seed("ctl-badmanifest", badmanifest=True)
    core.seed("ctl-missing", script=None)
    core.seed("ctl-traceback", script='import sys\nprint("Traceback (most recent call last):", file=sys.stderr, flush=True)\n' + HEALTHY)
    core.seed("ctl-failtest", test=FAIL_TEST)
    declared_python = shutil.which('python3', path=core.env['PATH'])
    if declared_python is None:
        raise RuntimeError('private fixture declaration python3 must resolve')
    expected_program = str(Path(declared_python).resolve())
    core.seed("ctl-envleak", test=environment_test(expected_program))
    # Declare the missing program atomically: never launch/rewrite a temporary
    # Python generation, which would contaminate the terminal-startup barrier.
    core.seed("ctl-envmissing", script=None, test=environment_test(None),
              argv=[str(core.root / 'missing-declared-program')])
    # Correct full environment passes; corrupting the allowed program VALUE or
    # adding any live/unrelated variable must still fail, not merely be whitelisted.
    environment = {"HOME": core.env["HOME"], "PATH": core.env["PATH"], "PYTHONIOENCODING": "utf-8",
                   "VQRO_TEST_EXTENSIONS_DIR": str(core.ext), 'VQRO_TEST_PROGRAM': expected_program}
    control = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', '.'],
                             cwd=core.ext / 'tests/ctl-envleak', env=environment,
                             capture_output=True, text=True, timeout=10)
    oracle.check('environment control accepts exact derived program', control.returncode == 0,
                 control.stdout + control.stderr)
    for variable in ("VQRO_TEST_EXTENSIONS_DIR", "VQRO_TEST_PROGRAM", "VQRO_SOCKET", "HC_SOCKET", "HERDR_SOCKET", "PRIVATE_SECRET"):
        contaminated = dict(environment, **{variable: str(core.sock)})
        control = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "."],
                                 cwd=core.ext / "tests/ctl-envleak", env=contaminated,
                                 capture_output=True, text=True, timeout=10)
        oracle.check("environment control rejects " + variable, control.returncode != 0,
                     control.stdout + control.stderr)
    core.seed("ctl-needs", needs=True)
    core.seed("ctl-off", enabled=False)
    desired = {"ctl-ok": "running", "ctl-crash": "failed", "ctl-missing": "failed",
               "ctl-badmanifest": "running", "ctl-traceback": "running", "ctl-failtest": "running",
               "ctl-envleak": "running", "ctl-envmissing": "failed", "ctl-needs": "running", "ctl-off": "off"}
    core.settled(desired)
    wait_for(lambda: (core.state / "ext-ctl-traceback.log").exists() and
             "Traceback" in (core.state / "ext-ctl-traceback.log").read_text(), "traceback captured in log")
    core.enable_reporter()
    core.settled(dict(desired, **{"test-unit": "running"}))
    expected = {"status/ctl-ok": "pass", "tests/ctl-ok": "pass", "status/ctl-crash": "fail",
                "manifest/ctl-badmanifest": "warn", "argv/ctl-missing": "fail", "log/ctl-traceback": "warn",
                "tests/ctl-failtest": "fail", "tests/ctl-envleak": "pass", "tests/ctl-envmissing": "pass",
                "argv/ctl-envmissing": "fail", "deps/ctl-needs": "fail",
                "status/ctl-off": "skip"}
    before = core.snapshot()
    process = core.cli()
    cli = decode(oracle, "live CLI", process)
    oracle.check("live CLI: exit 1", process.returncode == 1, process.returncode)
    oracle.receipt("live CLI", cli, "fail", "live")
    oracle.statuses("live CLI", cli, expected)
    readonly(oracle, "CLI read-only", before, core.snapshot(), core)
    oracle.check("CLI: no implicit receipt files", not list(core.state.rglob("receipt-*.json")))
    not_covered = json.dumps(cli.get("not_covered", []))
    for name in ("ctl-crash", "ctl-badmanifest", "ctl-missing", "ctl-traceback", "ctl-needs"):
        oracle.check("not_covered includes " + name, name in not_covered, not_covered)
    process = core.command([str(core.binary), "run", "test.unit", "{}"])
    result = decode(oracle, "test.unit", process)
    oracle.check("test.unit: RPC transport success", process.returncode == 0, process.stderr)
    oracle.check("test.unit: fail verdict", result.get("verdict") == "fail", result)
    oracle.check("test.unit: popup", result.get("client", {}).get("popup", {}).get("view") == "test-unit.report", result)
    receipt_path = Path(str(result.get("receipt", "missing")))
    contained = receipt_path.is_absolute() and receipt_path.is_relative_to(core.state / "test-unit")
    oracle.check("test.unit: receipt inside private state/test-unit", contained, str(receipt_path))
    if contained and receipt_path.is_file():
        receipt = json.loads(receipt_path.read_text())
        oracle.receipt("extension receipt", receipt, "fail", "live")
        oracle.statuses("extension receipt", receipt, expected)
        oracle.check("test.unit: counts match receipt", result.get("counts") == receipt.get("counts"), result)
        oracle.check("test.unit: receipt mode 0600", stat.S_IMODE(receipt_path.stat().st_mode) == 0o600)
    else:
        oracle.check("test.unit: receipt written", False, str(receipt_path))
    readonly(oracle, "extension read-only", before, core.snapshot(), core)
    outside = [str(p) for p in core.root.rglob("receipt-*.json") if not p.is_relative_to(core.state / "test-unit")]
    oracle.check("no receipt outside private state", not outside, outside)
    core.stop()
    process = core.cli()
    receipt = decode(oracle, "offline CLI", process)
    oracle.receipt("offline CLI", receipt, "fail", "offline")
    oracle.check("offline CLI: exit 1", process.returncode == 1, process.returncode)
    oracle.statuses("offline CLI", receipt, {"core/reachable": "warn", "argv/ctl-missing": "fail"})


def self_control(core, oracle, disabled):
    core.start()
    core.seed("ctl-ok", test=PASS_TEST, enabled=not disabled)
    core.settled({"ctl-ok": "off" if disabled else "running"})
    before = core.snapshot()
    process = core.cli()
    receipt = decode(oracle, core.root.name, process)
    oracle.receipt(core.root.name, receipt, "unverified" if disabled else "pass", "live")
    oracle.check(core.root.name + ": exit " + str(77 if disabled else 0), process.returncode == (77 if disabled else 0), process.returncode)
    oracle.statuses(core.root.name, receipt, {"status/ctl-ok": "skip" if disabled else "pass"})
    readonly(oracle, core.root.name + " read-only", before, core.snapshot(), core)


def unknown_inputs(core, oracle):
    core.start()
    core.seed("ctl-ok", test=PASS_TEST)
    core.settled({"ctl-ok": "running"})
    assets = core.ext / "assets"
    assets.mkdir(exist_ok=True)
    for kind in ("dangling", "unreadable", "oversized"):
        path = assets / ("unknown-" + kind)
        if kind == "dangling":
            path.symlink_to(assets / "does-not-exist")
        else:
            with path.open("wb") as stream:
                stream.write(b"private oracle input")
                if kind == "oversized":
                    stream.truncate(33 * 1024 * 1024)
            if kind == "unreadable":
                path.chmod(0)
        try:
            process = core.cli()
            receipt = decode(oracle, "unknown " + kind, process)
            oracle.receipt("unknown " + kind, receipt, "unverified", "live")
            oracle.check("unknown " + kind + ": exit 77", process.returncode == 77, process.returncode)
            fp = receipt.get("fingerprint", {})
            oracle.check("unknown " + kind + ": asset identity unavailable", fp.get("setup_id") is None and
                         fp.get("extensions_dir") is None and kind in json.dumps(fp.get("unknown", [])), fp)
        finally:
            if kind == "unreadable":
                path.chmod(0o600)
            path.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vqro", type=Path, default=Path(os.environ.get("CARGO_TARGET_DIR") or REPO / "target") / "debug" / "vqro")
    args = parser.parse_args()
    oracle = Oracle()
    scratch = REPO / ".run"  # ignored scratch space (AGENTS.md)
    scratch.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="tu-", dir=scratch))
    cores = []
    try:
        if not args.vqro.is_file():
            raise RuntimeError(f"build missing: {args.vqro}")
        if not (REPO / "extensions/testing_unit.py").is_file():
            raise RuntimeError("implementation not yet present: extensions/testing_unit.py")
        for scenario, run in (("settle", lambda c: settle_control(c, oracle)),
                              ("neg", lambda c: negative(c, oracle)),
                              ("ok", lambda c: self_control(c, oracle, False)),
                              ("off", lambda c: self_control(c, oracle, True)),
                              ("unknown", lambda c: unknown_inputs(c, oracle))):
            core = PrivateCore(root, args.vqro.resolve(), scenario)
            cores.append(core)
            try:
                run(core)
            except Exception as error:
                oracle.check(scenario + ": harness execution", False, repr(error))
            finally:
                core.stop()
    except Exception as error:
        oracle.check("harness setup", False, repr(error))
    leftovers = [str(c.sock) for c in cores if c.sock.exists()]
    # Linux-only supplementary orphan check: inspect, never signal, matching private
    # environment entries. The core's shutdown owns its supervised children.
    if Path("/proc").is_dir():
        marker = ("VQRO_SOCKET=" + str(root) + "/").encode()
        for process_dir in Path("/proc").iterdir():
            if not process_dir.name.isdigit():
                continue
            try:
                environment = (process_dir / "environ").read_bytes().split(b"\0")
                if any(entry.startswith(marker) for entry in environment):
                    leftovers.append("pid:" + process_dir.name)
            except (OSError, PermissionError):
                pass
    oracle.check("cleanup: all started cores reaped", all(c.proc is None or c.proc.poll() is not None for c in cores))
    oracle.check("cleanup: no private sockets left", not leftovers, leftovers)
    failed = [c for c in oracle.checks if not c["ok"]]
    summary = {"ok": not failed, "checks": len(oracle.checks), "failures": failed,
               "leftovers": leftovers, "evidence_root": str(root) if failed else None,
               "settle_proof": oracle.settle_proof}
    if not failed:
        shutil.rmtree(root)
    print(json.dumps(summary, indent=2))
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
