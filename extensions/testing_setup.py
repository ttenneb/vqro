"""Deterministic, cooperative setup-evidence policy; no model calls or workspace writes."""
from contextlib import contextmanager
import datetime
import hashlib
import json
import os
from pathlib import Path
import threading
import uuid

from vqro_extension_names import backing_extension_snapshot
from vqro_testing import (canonical, digest, fingerprint, process_identity, relevant_entries,
                          is_settings_key, check_setup_selection, text, utc_now, write_receipt, RPC_RULE_NOTICE, extension_label)

POLICY_KEY = "doc/settings/testing.require_unit"


def installed_coverage_gaps(rows, snapshot):
    """All enabled declarations, not the changed subset; None means not established.

    Derive from receipt checks (including legacy wording), never from an absent
    field or missing test row. This disclosure does not change finish policy.
    """
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('entries'), dict):
        return None
    facts = snapshot.get('extensions', {})
    if not isinstance(facts, dict):
        return None
    snapshot = backing_extension_snapshot(snapshot)
    facts = snapshot.get('extensions', {})
    enabled = {}
    for key, entry in snapshot['entries'].items():
        if not key.startswith('extension/'):
            continue
        value = entry.get('value') if isinstance(entry, dict) else None
        name = key.removeprefix('extension/')
        fact = facts.get(name, {})
        if not isinstance(value, dict) or not isinstance(fact, dict):
            return None
        if value.get('enabled') is not False and fact.get('enabled') is not False:
            enabled[name] = value
    tests = {}
    for check in rows:
        if not check['id'].startswith('tests/'):
            continue
        name = check['id'].removeprefix('tests/')
        if name in enabled:
            if name in tests:
                return None  # Contradictory/duplicate checks cannot establish a total.
            tests[name] = check
    if set(tests) != set(enabled):
        return None
    gaps = []
    for name, check in sorted(tests.items()):
        if check['status'] != 'skip':
            continue
        why = str(check.get('evidence') or '')
        if why.startswith('no tests installed'):
            gaps.append(extension_label(name, enabled[name]) + ' has no tests installed')
        elif ' has no tests installed' in why:
            gaps.append(why.removesuffix('; no coverage'))
        else:
            return None  # A legacy skipped test is not necessarily a no-tests check.
    return gaps


def rpc_launches(snapshot):
    """Per-process bridge reports; absent, old and unavailable bridges never establish loading."""
    launches = []
    for resource in snapshot.get("rpc_resources", []):
        if not isinstance(resource, dict):
            continue
        data = resource.get("data")
        agent = data.get("agent") if isinstance(data, dict) else None
        fact = agent.get("testing_plugin") if isinstance(agent, dict) else None
        if resource.get("kind") != "agent" or resource.get("state") == "finished":
            continue
        if resource.get("name") != "Pi" and not isinstance(fact, dict):
            continue
        fact = fact if isinstance(fact, dict) else {}
        loaded = (resource.get("available") is True and resource.get("state") == "live"
                  and fact.get("state") == "loaded" and fact.get("source") == "rpc:get_commands"
                  and all(isinstance(fact.get(key), str) and fact[key] for key in ("principal", "path", "skill")))
        launches.append({"agent": resource.get("id"), "principal": fact.get("principal"),
                         "state": "loaded" if loaded else "unverified", "path": fact.get("path")})
    return launches


def rpc_rule_notice(snapshot, principal=None):
    """A confirmed launch clears only its own caveat, never the global workspace notice."""
    launches = rpc_launches(snapshot)
    if principal is not None:
        selected = [row for row in launches if row["principal"] == principal]
        return None if selected and all(row["state"] == "loaded" for row in selected) else RPC_RULE_NOTICE
    if launches:
        return RPC_RULE_NOTICE
    for key, entry in snapshot.get("entries", {}).items():
        if not key.startswith("extension/"):
            continue
        value = entry.get("value", {})
        if value.get("enabled", True) is False:
            continue
        name = key.removeprefix("extension/")
        fact = snapshot.get("extensions", {}).get(name, {})
        manifest = fact.get("manifest") or value.get("manifest")
        provides = manifest.get("provides", []) if isinstance(manifest, dict) else []
        programs = {str(arg).replace("\\", "/").rsplit("/", 1)[-1].lower() for arg in value.get("argv", [])}
        if name == "pi" or "command/pi.new" in provides or programs & {"pi.py", "vqro-bridge-pi", "vqro-bridge-pi.exe"}:
            return RPC_RULE_NOTICE
    return None
STATE_VERSION = 1
RECEIPT_LIMIT = 1024 * 1024
_LOCAL_LOCK = threading.RLock()


def read_snapshot(client, state_dir):
    if client is not None:
        return client.call("workspace.snapshot")
    with (Path(state_dir) / "workspace.json").open() as stream:
        return json.load(stream)


def scan(client, hello, state_dir, extensions_dir, endpoint=None, *, snapshot=None):
    if snapshot is None:
        snapshot = read_snapshot(client, state_dir)
    snapshot = backing_extension_snapshot(snapshot)
    check_setup_selection(extensions_dir, snapshot)
    entries = relevant_entries(snapshot)
    declarations = {key: entry["value"] for key, entry in entries.items() if key.startswith("extension/")}
    settings = {key: entry["value"] for key, entry in entries.items() if is_settings_key(key)}
    info = dict(hello or {})
    info["epoch"] = snapshot.get("epoch", info.get("epoch"))
    value = fingerprint(extensions_dir, declarations, info, settings=settings, state_dir=state_dir, endpoint=endpoint)
    return snapshot, value


def _date(value):
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))


class SetupStore:
    def __init__(self, state_dir):
        self.state_dir = Path(state_dir)
        self.directory = self.state_dir / "test-unit"
        self.path = self.directory / "setup-state.json"

    @contextmanager
    def locked(self):
        # A separate lock inode survives atomic replacement of the state/receipt files.
        try:
            import fcntl
        except ImportError as failure:
            raise RuntimeError("completion recording unsupported: fcntl is unavailable; ordinary health checks remain available") from failure
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with _LOCAL_LOCK, (self.directory / "setup-state.lock").open("a+b") as lock:
            os.fchmod(lock.fileno(), 0o600)
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def read(self):
        try:
            with self.path.open("rb") as stream:
                data = stream.read(RECEIPT_LIMIT + 1)
            if len(data) > RECEIPT_LIMIT:
                raise ValueError("setup state exceeds size bound")
            state = json.loads(data)
            if type(state.get("version")) is not int or state["version"] != STATE_VERSION or type(state.get("generation")) is not int or state["generation"] < 0:
                raise ValueError("unsupported setup state")
            return state
        except FileNotFoundError:
            return {"version": STATE_VERSION, "observer": uuid.uuid4().hex, "generation": 0,
                    "pending": {}, "changed_extensions": [], "changed_at": utc_now()}

    @staticmethod
    def _invalidate_state(state, reason, keys=()):
        state.update(generation=state["generation"] + 1, dirty=True, changed_at=utc_now(), reason=text(reason),
                     changed_keys=sorted(set(keys)), changed_fields=[])
        state["changed_extensions"] = sorted(set(state.get("changed_extensions", [])) |
                                             {key.removeprefix("extension/") for key in keys if key.startswith("extension/")})
        state["exception"] = state["skip"] = None

    def invalidate(self, reason, keys=()):
        with self.locked():
            state = self.read()
            self._invalidate_state(state, reason, keys)
            write_receipt(state, self.path)

    def restart(self, epoch):
        # Other status/recording clients can observe a new core before this managed
        # observer starts. Their latest instance is not this observer's lifetime.
        with self.locked():
            state = self.read()
            previous = state.get("observer_epoch", state.get("instance", {}).get("epoch"))
            if epoch is None or previous is None or epoch == previous:
                self._invalidate_state(state, "testing observer restarted within the core epoch")
            state["observer_epoch"] = epoch
            write_receipt(state, self.path)

    def preview(self, value, snapshot):
        """Read-only assessment: no recorder lock or state writes, even while ON."""
        check_setup_selection(value['instance']['extensions_dir'], snapshot)
        entries = relevant_entries(snapshot)
        versions = {key: entry.get("version") for key, entry in entries.items()}
        signature = digest([canonical({key: value.get(key) for key in ("setup_id", "declarations", "settings", "extensions", "executables", "instance", "unknown")})])
        state = self.read()
        previous_instance = state.get("instance", {})
        # Additive v1 migration: retain the legacy prior epoch BEFORE any CLI
        # recorder advances instance (or use the first observed epoch for a new
        # store). Only restart() advances this marker later; older v1 readers
        # preserve unknown state keys and need no format/version migration.
        state.setdefault("observer_epoch", previous_instance.get("epoch", value["instance"].get("epoch")))
        restarted = (previous_instance.get("epoch") is not None
                     and value["instance"].get("epoch") is not None
                     and previous_instance["epoch"] != value["instance"]["epoch"])
        unchanged_restart = (restarted and value.get("setup_id") is not None
                             and value["setup_id"] == state.get("setup_id")
                             and all(previous_instance.get(key) == value["instance"].get(key)
                                     for key in ("socket", "state_dir", "extensions_dir"))
                             and not state.get("dirty"))
        changed = not unchanged_restart and (signature != state.get("signature") or versions != state.get("versions"))
        if restarted:
            state["startup_generation"] = state["generation"] if unchanged_restart else None
            state["epoch_transition"] = {"from": previous_instance["epoch"], "to": value["instance"]["epoch"],
                                         "reason": "unchanged setup; prior receipts remain applicable" if unchanged_restart
                                         else "setup changed or observation was incomplete; fresh evidence required"}
        if changed:
            old = state.get("fingerprint", {})
            changed_keys = {key for key in set(versions) | set(state.get("versions", {}))
                            if versions.get(key) != state.get("versions", {}).get(key)}
            state["changed_keys"] = sorted(changed_keys | (set(state.get("changed_keys", [])) if state.get("dirty") else set()))
            state["changed_fields"] = [key for key in ("setup_id", "declarations", "settings", "extensions", "executables", "instance", "unknown")
                                       if old.get(key) != value.get(key)]
        if changed and not state.get("dirty"):
            state.update(generation=state["generation"] + 1, changed_at=utc_now(),
                         reason="setup fingerprint or entry versions changed" if state.get("signature") else "initial setup observation")
            state["exception"] = state["skip"] = None
            old = state.get("fingerprint", {})
            names = {key.removeprefix("extension/") for key, entry in entries.items()
                     if key.startswith("extension/") and entry["value"].get("enabled", True)}
            individual = {name for name in names if old.get("extensions", {}).get(name) != value.get("extensions", {}).get(name)}
            state["changed_extensions"] = sorted(individual or names)
        elif state.get("dirty") and not state.get("changed_extensions"):
            state["changed_extensions"] = sorted(key.removeprefix("extension/") for key, entry in entries.items()
                                                 if key.startswith("extension/") and entry["value"].get("enabled", True))
        state.update(signature=signature, setup_id=value.get("setup_id"), fingerprint=value, versions=versions,
                     instance=value["instance"], dirty=False)
        return state

    def observe(self, value, snapshot):
        check_setup_selection(value['instance']['extensions_dir'], snapshot)
        with self.locked():
            state = self.preview(value, snapshot)
            write_receipt(state, self.path)
            return state

    def context(self, state):
        return {"setup_id": state.get("setup_id"), "generation": state["generation"], "instance": state.get("instance"),
                "setup_observer": state["observer"], "changed_at": state["changed_at"]}

    def _unit_context(self, state):
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        context = self.context(state)
        context["receipt"] = str(self.directory / f"receipt-{stamp}-{uuid.uuid4().hex[:8]}.json")
        return context

    @staticmethod
    def validate_expected(expected):
        fields = ("setup_id", "generation", "instance")
        if (not isinstance(expected, dict) or set(expected) != set(fields)
                or not isinstance(expected["setup_id"], str) or len(expected["setup_id"]) != 64
                or any(char not in "0123456789abcdef" for char in expected["setup_id"])
                or type(expected["generation"]) is not int or expected["generation"] < 0
                or not isinstance(expected["instance"], dict)):
            raise ValueError("automatic Unit requires an exact expected setup/generation/instance")

    def admit_unit(self, value, snapshot, expected):
        """Automatic-only atomic adopt/reserve. Manual begin deliberately remains an explicit new run."""
        self.validate_expected(expected)
        fields = ("setup_id", "generation", "instance")
        def result(outcome, state, context=None):
            return {"kind": "vqro.test-admission", "version": 1, "suite": "unit", "outcome": outcome,
                    "context": context or self.context(state)}
        with self.locked():
            current = self.read()
            if current["generation"] > expected["generation"]:
                return result("superseded", current)  # Never roll a newer observer back to an older sampled cut.
            state = self.preview(value, snapshot)
            if any(state.get(key) != expected[key] for key in fields):
                write_receipt(state, self.path)  # Retain the meaningful changed/unknown observation.
                return result("superseded", state)
            pending = state.get("pending", {}).get("unit") or {}
            pending_instance, instance = pending.get("instance") or {}, state.get("instance") or {}
            interrupted = (pending_instance.get("epoch") is not None and instance.get("epoch") is not None
                           and pending_instance["epoch"] != instance["epoch"] and state.get("startup_generation") == state["generation"]
                           and all(pending_instance.get(key) == instance.get(key) for key in ("socket", "state_dir", "extensions_dir")))
            pending_matches = (all(pending.get(key) == state.get(key) for key in ("setup_id", "generation"))
                               and (pending_instance == instance or interrupted)
                               and pending.get("setup_observer") == state["observer"] and pending.get("receipt"))
            assessed = self.receipt("unit", state, snapshot)
            if pending_matches or assessed.get("current") is True:
                context = self.context(state)
                context["receipt"] = pending["receipt"] if pending_matches else assessed["receipt"]
                write_receipt(state, self.path)
                return result("adopted", state, context)
            context = self._unit_context(state)
            state.setdefault("pending", {})["unit"] = {**context, "started_at": utc_now(), "pid": os.getpid(),
                                                       "process_identity": process_identity(os.getpid())}
            write_receipt(state, self.path)
            return result("started", state, context)

    def begin(self, state):
        context = self._unit_context(state)
        with self.locked():
            current = self.read()
            if all(current.get(key) == context.get(key) for key in ("setup_id", "generation")) and current["observer"] == context["setup_observer"]:
                current.setdefault("pending", {})["unit"] = {**context, "started_at": utc_now(), "pid": os.getpid(), "process_identity": process_identity(os.getpid())}
                write_receipt(current, self.path)
        return context

    def pending(self, suite, destination, pid, context):
        with self.locked():
            state = self.read()
            if any(state.get(key) != context.get(key) for key in ("setup_id", "generation")) or state["observer"] != context.get("setup_observer"):
                return False
            state.setdefault("pending", {})[suite] = {**context, "receipt": str(destination), "started_at": utc_now(), "pid": pid,
                                                     "process_identity": process_identity(pid)}
            write_receipt(state, self.path)
            return True

    def receipt(self, suite, state, snapshot=None):
        directory = self.directory if suite == "unit" else self.state_dir / ("test-perf" if suite == "perf" else "test-integration")
        paths = sorted(directory.glob("receipt-*.json"), key=lambda path: path.name, reverse=True)[:40]
        pending = state.get("pending", {}).get(suite)
        pending_setup = (pending and state.get("setup_id") is not None
                         and pending.get("setup_id") == state["setup_id"] and pending.get("generation") == state["generation"])
        pending_instance = (pending.get("instance") or {}) if pending else {}
        current_instance = state.get("instance") or {}
        interrupted = (pending_setup and pending_instance.get("epoch") is not None
                       and current_instance.get("epoch") is not None
                       and pending_instance["epoch"] != current_instance["epoch"]
                       and state.get("startup_generation") == state["generation"]
                       and all(pending_instance.get(key) == current_instance.get(key)
                               for key in ("socket", "state_dir", "extensions_dir")))
        current_pending = pending_setup and (pending_instance == current_instance or interrupted)
        if current_pending:
            pending_path = Path(pending["receipt"])
            if not pending_path.exists():
                if interrupted:
                    return {"state": "unverified", "receipt": str(pending_path), "verdict": None,
                            "why": "recorded run interrupted by core restart; complete a fresh run"}
                identity = process_identity(pending["pid"])
                recorded_identity = pending.get("process_identity")
                running = identity and recorded_identity and identity[0] == recorded_identity[0] and identity[1] != "Z"
                started_at = pending.get("started_at")
                try:
                    elapsed = max(0, int((_date(utc_now()) - _date(started_at)).total_seconds() * 1000))
                except (ValueError, TypeError, AttributeError):
                    elapsed = None  # Legacy pending records have no measured start; never substitute changed_at.
                return {"state": "pending" if running else "error" if suite == "unit" else "unverified", "receipt": str(pending_path), "verdict": None,
                        "run_id": str(pending_path), "started_at": started_at, "elapsed_ms": elapsed,
                        "why": "run has not completed; completion time unknown" if running else "run ended without a complete receipt; never automatically replayed"}
            paths = [pending_path] + [path for path in paths if path != pending_path]
        stale = None
        for path in paths:
            try:
                if path.parent.resolve() != directory.resolve() or path.is_symlink():
                    raise ValueError("receipt is not a regular file in the suite's evidence directory")
                with path.open("rb") as stream:
                    data = stream.read(RECEIPT_LIMIT + 1)
                if len(data) > RECEIPT_LIMIT:
                    raise ValueError("receipt exceeds size bound")
                result = json.loads(data)
                if not isinstance(result, dict):
                    raise ValueError("receipt must be an object")
                if result.get("kind") != "vqro.test-receipt" or type(result.get("version")) is not int or result["version"] != 1 or result.get("suite") != suite:
                    stale = stale or {"state": "unverified", "receipt": str(path), "verdict": None, "why": "unsupported receipt kind/version/suite"}
                    if current_pending and path == Path(pending["receipt"]):
                        return stale
                    continue
                if suite == "unit" and result.get("recorded") is not True:
                    if current_pending and path == Path(pending["receipt"]):
                        return {"state": "unverified", "receipt": str(path), "verdict": None, "why": "pending Unit run did not record its receipt"}
                    continue  # --out is deliberately not an acknowledgement channel.
                if not isinstance(result.get("rows"), list) or not result["rows"] or not isinstance(result.get("counts"), dict):
                    raise ValueError("incomplete receipt rows/counts")
                statuses = ("pass", "warn", "fail", "skip", "unverified", "weak")
                if any(not isinstance(item, dict) or item.get("status") not in statuses or not isinstance(item.get("id"), str) for item in result["rows"]):
                    raise ValueError("malformed receipt check row")
                if any(type(result["counts"].get(status, 0)) is not int or result["counts"].get(status, 0) != sum(item["status"] == status for item in result["rows"]) for status in statuses):
                    raise ValueError("receipt counts do not match its checks")
                if result.get("verdict") == "pass" and any(r.get("status") == "fail" for r in result["rows"]):
                    raise ValueError("pass receipt contains a failed check")
                if suite == "unit" and result.get("verdict") == "pass" and not any(r["id"].startswith("status/") and r["status"] == "pass" for r in result["rows"]):
                    raise ValueError("Unit pass has no observed running extension")
                closure = result.get("closure") or {}
                recorded_instance = result.get("instance") or {}
                current_instance = state.get("instance") or {}
                same_instance = recorded_instance == current_instance
                carried_instance = (recorded_instance.get("epoch") is not None
                                    and current_instance.get("epoch") is not None
                                    and recorded_instance["epoch"] != current_instance["epoch"]
                                    and state.get("startup_generation") == state["generation"]
                                    and all(recorded_instance.get(key) == current_instance.get(key)
                                            for key in ("socket", "state_dir", "extensions_dir")))
                matched = (state.get("setup_id") is not None and result.get("setup_id") == state["setup_id"]
                           and type(result.get("generation")) is int and result["generation"] == state["generation"] and (same_instance or carried_instance)
                           and result.get("setup_observer") == state["observer"] and closure.get("matched") is True
                           and closure.get("before") == closure.get("after") == state["setup_id"]
                           and type(closure.get("before_generation")) is int and type(closure.get("after_generation")) is int
                           and closure["before_generation"] == closure["after_generation"] == state["generation"])
                try:
                    matched = matched and _date(result["started_at"]) >= _date(state["changed_at"])
                except (KeyError, TypeError, ValueError):
                    matched = False
                if not matched:
                    stale = stale or {"state": "stale", "receipt": str(path), "verdict": result.get("verdict"), "why": "receipt is not for this setup and observed generation",
                                      "tested_at": result.get("started_at"), "tested_setup_id": result.get("setup_id"),
                                      "tested_generation": result.get("generation"), "current": False}
                    if current_pending and path == Path(pending["receipt"]):
                        return stale
                    continue
                verdict = result.get("verdict")
                if verdict not in ("pass", "fail", "error", "unverified"):
                    raise ValueError("invalid receipt verdict")
                assessed = {"state": verdict, "receipt": str(path), "verdict": verdict,
                            "receipt_sha256": hashlib.sha256(data).hexdigest(), "why": None, "current": True,
                            "tested_at": result.get("started_at"), "tested_setup_id": result.get("setup_id"),
                            "tested_generation": result.get("generation"), "carried_across_restart": carried_instance}
                if suite == "unit" and result.get("tests_enabled") is not True:
                    assessed.update(state="unverified", why="installed tests were disabled or not attested; not completion evidence")
                    return assessed
                if suite == "unit":
                    assessed['coverage_gaps_total'] = installed_coverage_gaps(result['rows'], snapshot)
                if suite == "unit" and verdict == "pass":
                    tests = {r.get("subject"): r for r in result.get("rows", []) if str(r.get("id", "")).startswith("tests/")}
                    gaps, unfinished = [], []
                    for name in state.get("changed_extensions", []):
                        test = tests.get(name, {})
                        if test.get("status") == "unverified":
                            unfinished.append(name)
                        elif test.get("status") != "pass":
                            why = str(test.get("evidence") or "no tests installed")
                            declaration = (snapshot or {}).get("entries", {}).get("extension/" + name, {}).get("value", {})
                            label = extension_label(name, declaration)
                            if why.startswith("no tests installed"):
                                gaps.append(label + " has no tests installed")  # Legacy recorded receipt.
                            elif " has no tests installed" in why:
                                gaps.append(why.removesuffix("; no coverage"))
                            else:
                                gaps.append(f"{label}: {why}")
                    assessed["coverage_gaps"] = gaps
                    if unfinished:
                        assessed.update(state="unverified", why="installed tests did not complete: " + ", ".join(unfinished))
                return assessed
            except (OSError, ValueError, TypeError, AttributeError, RecursionError) as error:
                stale = stale or {"state": "unverified", "receipt": str(path), "verdict": None, "why": text(f"incomplete/unreadable receipt: {error}")}
                if current_pending and path == Path(pending["receipt"]):
                    return stale
        return stale or {"state": "missing", "receipt": None, "verdict": None, "why": "no current recorded receipt"}

    def status(self, value, snapshot, *, rpc_principal=None, persist_observation=True):
        required = snapshot.get("entries", {}).get(POLICY_KEY, {}).get("value", False) is True
        state = self.observe(value, snapshot) if required and persist_observation else self.preview(value, snapshot)
        unit, integration, performance = (self.receipt(suite, state, snapshot) for suite in ("unit", "integration", "perf"))
        reasons = list(value.get("unknown", [])) + list(value.get("not_covered", []))
        scope_notice = rpc_rule_notice(snapshot, rpc_principal)
        if scope_notice:
            reasons.insert(0, scope_notice)
        policy = snapshot.get("entries", {}).get(POLICY_KEY, {}).get("value", False)
        required = policy is True
        invalid_policy = not isinstance(policy, bool)
        if invalid_policy:
            reasons.append("require_unit setting is not boolean; enforcement cannot be established")
        exception = state.get("exception")
        if not (isinstance(exception, dict) and exception.get("scope") == "unit"
                and isinstance(exception.get("reason"), str) and bool(exception["reason"].strip())
                and state.get("setup_id") is not None and unit.get("current") is True
                and exception.get("setup_id") == state.get("setup_id") and type(exception.get("generation")) is int and exception["generation"] == state["generation"]
                and exception.get("receipt_sha256") == unit.get("receipt_sha256")
                and exception.get("accepted_by") == snapshot.get("entries", {}).get("doc/principals/owner", {}).get("value")):
            exception = None
        unit["exception"] = exception
        skip = state.get("skip")
        integration["skip_reason"] = None
        if (state.get("setup_id") is not None and isinstance(skip, dict) and isinstance(skip.get("reason"), str) and skip["reason"].strip()
                and skip.get("setup_id") == state.get("setup_id") and type(skip.get("generation")) is int and skip["generation"] == state["generation"]
                and not integration.get("current") and integration["state"] != "pending"):
            previous = self.receipt("integration", {**state, "pending": {}})
            if previous.get("current") and previous["state"] in ("fail", "error"):
                integration = {**previous, "skip_reason": None, "why": "completed failure retained; a later incomplete attempt cannot hide it"}
            else:
                integration.update(state="skipped", skip_reason=skip["reason"])
        if integration["state"] == "error":
            integration["state"] = "fail"
        performance.update(recommended=bool(state.get("changed_extensions")),
                           why="setup changed; rendering/input/stream/startup impact is uncertain" if state.get("changed_extensions") else "no observed hot-path change; performance evidence is optional")
        if value.get("setup_id") is None:
            unit.update(state="unverified", why="setup identity is unknown")
        guard = snapshot.get("extensions", {}).get("test-unit")
        unavailable = guard is None or guard.get("enabled") is False or guard.get("display_status") != "running"
        if unavailable:
            reasons.append("testing extension is off, so changes are not tracked: turn it on, or ask the owner for an exception")
        for name, assessment in (("Unit", unit), ("Integration", integration), ("Performance", performance)):
            if assessment["state"] not in ("pass", "skipped"):
                reasons.append(f"{name}: {assessment['state']}" + (f"; {assessment['why']}" if assessment.get("why") else ""))
        finish = not required
        # Integration evidence is receipt-or-explain; an unavailable receipt is not an explanation.
        attached = integration.get("current") is True and integration.get("state") in ("pass", "fail", "unverified")
        if required:
            finish = ((unit["state"] == "pass" or exception is not None) and (attached or integration["state"] == "skipped")
                      and (not unavailable or exception is not None))
        finish = finish and value.get("setup_id") is not None and not invalid_policy
        return {"setup_id": value.get("setup_id"), "generation": state["generation"], "require_unit": required,
                "policy_state": "unknown" if invalid_policy else "on" if required else "off", "instance": value.get("instance"),
                "unit": unit, "integration": integration, "performance": performance,
                "rpc_testing": {"principal": rpc_principal, "launches": rpc_launches(snapshot), "lookup_error": snapshot.get("rpc_lookup_error"),
                                "verified": rpc_principal is not None and scope_notice is None},
                "finish_ok": bool(finish), "not_verified_reasons": list(dict.fromkeys(reasons)), "coverage_gaps": unit.get("coverage_gaps", []),
                "coverage_gaps_total": unit.get("coverage_gaps_total"),
                "invalidation": {"reason": state.get("reason", "legacy observation; reason unavailable"),
                                 "changed_at": state.get("changed_at"), "changed_keys": state.get("changed_keys", []),
                                 "changed_fields": state.get("changed_fields", [])},
                "epoch_transition": state.get("epoch_transition")}

    def skip(self, value, snapshot, suite, reason):
        if suite != "integration" or not isinstance(reason, str) or not reason.strip() or len(reason) > 300:
            raise ValueError("integration skip needs a nonempty reason of at most 300 characters")
        status = self.status(value, snapshot)
        if status["integration"].get("current") or status["integration"]["state"] == "pending":
            raise ValueError("cannot hide a completed or pending integration run with a skip reason")
        with self.locked():
            state = self.read()
            if state.get("setup_id") != status["setup_id"] or state["generation"] != status["generation"]:
                raise ValueError("setup changed before the skip was recorded; inspect status again")
            previous = self.receipt("integration", {**state, "pending": {}})
            if previous.get("current") and previous["state"] in ("fail", "error"):
                raise ValueError("cannot hide a completed integration failure behind an unfinished later attempt")
            state["skip"] = {"setup_id": state.get("setup_id"), "generation": state["generation"], "reason": reason.strip()}
            write_receipt(state, self.path)
        return self.status(value, snapshot)

    def accept(self, value, snapshot, reason, caller, owner):
        if not owner or not caller or caller.get("actor") != owner or caller.get("principal") != owner:
            raise PermissionError("test.setup.accept requires the workspace owner principal: actor == principal == owner")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 300:
            raise ValueError("an exception needs a nonempty reason of at most 300 characters")
        status = self.status(value, snapshot)
        unit = status["unit"]
        if value.get("setup_id") is None or not unit.get("receipt_sha256") or unit["state"] in ("stale", "missing", "pending"):
            raise ValueError("run Unit for this setup/generation before accepting an exception")
        with self.locked():
            state = self.read()
            if state.get("setup_id") != status["setup_id"] or state["generation"] != status["generation"]:
                raise ValueError("setup changed before acceptance; inspect status again")
            state["exception"] = {"reason": reason.strip(), "setup_id": state["setup_id"], "generation": state["generation"],
                                  "accepted_by": owner, "receipt_sha256": unit["receipt_sha256"], "scope": "unit"}
            write_receipt(state, self.path)
        return self.status(value, snapshot)


def bind_start(result, value, snapshot, state_dir, suite, destination=None):
    scope_notice = rpc_rule_notice(snapshot)
    if scope_notice:
        result.setdefault("not_covered", []).append(scope_notice)
    result.setdefault("not_covered", []).extend(value.get("not_covered", []))
    store = SetupStore(state_dir)
    context = store.context(store.observe(value, snapshot))
    result["started_at"] = utc_now()
    if destination is not None:
        directory = Path(state_dir) / ("test-perf" if suite == "perf" else "test-integration")
        path = Path(destination).absolute()
        if path.parent.resolve() == directory.resolve() and path.name.startswith("receipt-"):
            store.pending(suite, path, os.getpid(), context)
    return context


def bind_end(result, before, client, hello, state_dir, extensions_dir, endpoint=None):
    if before is None:
        return
    try:
        snapshot, value = scan(client, hello, state_dir, extensions_dir, endpoint)
        scope_notice = rpc_rule_notice(snapshot)
        if scope_notice and scope_notice not in result.setdefault("not_covered", []):
            result["not_covered"].append(scope_notice)
        after = SetupStore(state_dir).context(SetupStore(state_dir).observe(value, snapshot))
        if not stamp_receipt(result, before, after):
            result["not_covered"].append("setup changed during run or identity is unknown; this receipt cannot acknowledge completion")
    except Exception as failure:
        result.update({key: before.get(key) for key in ("setup_id", "generation", "instance", "setup_observer")})
        result["closure"] = {"matched": False}
        result["not_covered"].append(text(f"setup closure unavailable: {failure}"))


def stamp_receipt(result, before, after):
    matched = (before.get("setup_id") is not None and all(before.get(key) == after.get(key) for key in
                                                        ("setup_id", "generation", "instance", "setup_observer")))
    result.update({key: before.get(key) for key in ("setup_id", "generation", "instance", "setup_observer")})
    result["closure"] = {"before": before.get("setup_id"), "after": after.get("setup_id"),
                         "before_generation": before.get("generation"), "after_generation": after.get("generation"), "matched": matched}
    return matched
