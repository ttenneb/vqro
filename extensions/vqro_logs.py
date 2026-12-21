# Bounded nonblocking metadata-only logs.emit SDK.
import collections
import json
import itertools
import threading
import time
import uuid
from vqro_logs_worker import send_event

ABILITY = "ability/vqro.logs.emit@1"
CAP = 2048
KINDS = frozenset(("client.action", "message.send", "message.admit", "message.deliver", "message.report", "launch.request", "launch.result", "agent.idle", "agent.done", "agent.epoch", "slow.step"))
IDS = frozenset(("workspace", "agent", "resource", "provider", "effect", "operation", "delivery", "run", "trace", "agent_epoch"))
STAGES = frozenset(("unknown", "command", "submit", "focus_workspace", "requested", "admitted", "inserted", "delivered", "reported", "idle", "done", "start", "stop", "restart", "exit", "connect", "disconnect", "queue", "persist", "adopt", "hook", "receipt", "snapshot", "inventory", "lock_wait", "lock_hold", "second_snapshot", "invoke", "notify", "owner", "preflight", "write", "ack", "reply", "other", "spawn", "registration", "setup"))
OUTCOMES = frozenset(("unknown", "requested", "recorded", "dispatched", "accepted", "observed", "indeterminate", "rejected", "failed", "unconfirmed", "durability_unconfirmed", "deferred", "running", "stopped", "restarting", "connected", "disconnected"))
ERRORS = frozenset(("unknown", "invalid", "conflict", "not_found", "unavailable", "forbidden", "backend", "disconnected", "io", "durability_unconfirmed", "timeout", "overloaded", "unsupported", "stale_generation", "too_large", "startup", "crash_budget", "shutdown"))
DURATIONS = frozenset(("queue", "persist", "temp_sync", "rename", "dir_sync", "adopt", "hook", "receipt", "snapshot", "inventory", "invoke", "notify", "owner", "preflight", "write", "ack"))


def _text(value):
    return isinstance(value, str) and 1 <= len(value) <= 256 and len(value.encode("utf-8")) <= 256


def _counter_value(counter):
    # CPython count next/repr are single C operations under the GIL (supported SDK runtime).
    # Snapshot the standard count representation, not pickle support (which some builds omit).
    # Stats formatting is off the admission lock and never consults user-controlled objects.
    return min(2 ** 64 - 1, int(repr(counter).removeprefix("count(").split(",")[0].removesuffix(")")))


def _event(value):
    if not isinstance(value, dict) or len(value) > 32:
        return None
    allowed = {"kind", "level", "stage", "outcome", "error_kind", "provenance", "provider_generation", "duration_ms", "suppressed", "durations", "parent"} | IDS
    if not value.keys() <= allowed:
        return False
    if not isinstance(value.get("kind"), str) or not isinstance(value.get("level", "info"), str):
        return None
    if value.get("kind") not in KINDS or value.get("level", "info") not in {"debug", "info", "warn", "error"}:
        return None
    kind = value["kind"]
    for key, item in value.items():
        if key in {"kind", "level"}:
            continue
        if key in IDS:
            if not _text(item):
                return False
            if key == "delivery" and not kind.startswith("message."):
                return False
            if key == "run" and not (kind.startswith("message.") or kind.startswith("agent.")):
                return False
        elif key in {"stage", "outcome", "error_kind", "provenance"}:
            if not _text(item):
                return False
        elif key in {"provider_generation", "duration_ms", "suppressed"}:
            if type(item) is not int or not 0 <= item < 2 ** 64:
                return False
            if key != "provider_generation" and kind != "slow.step":
                return False
        elif key == "durations" and kind == "slow.step":
            if not isinstance(item, dict) or len(item) > 16 or not item.keys() <= DURATIONS:
                return False
            if any(type(n) is not int or not 0 <= n < 2 ** 32 for n in item.values()):
                return False
            result_durations = dict(item)
        elif key == "parent":
            if not isinstance(item, dict) or not item.keys() <= {"kind", "id", "epoch", "endpoint", "boot", "provenance"}:
                return False
            if not {"kind", "id", "provenance"} <= item.keys() or not all(_text(text) for text in item.values()):
                return False
            if item.get("kind") in {"entity", "request"}:
                if not {"epoch", "endpoint"} <= item.keys():
                    return False
            if item.get("kind") == "effect" and "boot" not in item:
                return False
            result_parent = dict(item)
            if result_parent["kind"] not in {"entity", "request", "effect", "unknown"}:
                result_parent["kind"] = "unknown"
            if result_parent["provenance"] not in {"asserted", "adapter", "native", "unknown"}:
                result_parent["provenance"] = "unknown"
        else:
            return False
    result = dict(value)
    result.setdefault("level", "info")
    if "durations" in result:
        result["durations"] = result_durations
    if "parent" in result:
        result["parent"] = result_parent
    return result


class Emitter:
    def __init__(self, endpoint, hello=None, source="extension", *, _writer=None):
        if source not in {"client", "extension", "bridge"}:
            raise ValueError("invalid diagnostic source")
        self._endpoint = endpoint
        self._hello = dict(hello or {"client": "vqro-diagnostics"})
        self._source = source
        self._instance = uuid.uuid4().hex
        self._sequence = itertools.count(1)
        self._losses = itertools.count(0)
        self._lock = threading.Lock()
        self._queue = collections.deque()
        self._wake = threading.Condition(self._lock)
        self._closed = False
        self._writer = _writer
        self._worker = threading.Thread(target=self._run, name="vqro-log-client", daemon=True)
        try:
            self._worker.start()
        except RuntimeError:
            self._closed = True

    @classmethod
    def _test(cls, writer):
        return cls(None, _writer=writer)

    @property
    def dropped(self):
        return _counter_value(self._losses)

    def _drop(self, count=1):
        for _ in range(count):
            next(self._losses)

    def try_emit(self, value):
        sequence = min(2 ** 64 - 1, next(self._sequence))
        if not self._lock.acquire(blocking=False):
            self._drop()
            return False
        try:
            event = _event(value)
            if not isinstance(event, dict) or self._closed or len(self._queue) >= 4:
                self._drop()
                return False
            for key in ("stage", "outcome", "error_kind"):
                if key in event:
                    allowed_values = STAGES if key == "stage" else OUTCOMES if key == "outcome" else ERRORS
                    if event[key] not in allowed_values:
                        event[key] = "unknown"
            if "provenance" in event and event["provenance"] not in {"asserted", "adapter", "native", "unknown"}:
                event["provenance"] = "unknown"
            event.update(source=self._source, source_instance=self._instance, source_seq=sequence, ts_unix_ms=time.time_ns() // 1_000_000)
            raw = json.dumps(event, ensure_ascii=True, separators=(",", ":")).encode() + b"\n"
            if len(raw) > CAP:
                self._drop()
                return False
            self._queue.append(raw)
            self._wake.notify()  # Already own the condition's lock; never acquire another caller lock.
            return True
        finally:
            self._lock.release()

    def _run(self):
        peer, next_attempt, unsupported = None, 0.0, False
        while True:
            with self._wake:
                while not self._queue and not self._closed:
                    self._wake.wait()
                if self._closed:
                    return
                event = self._queue.popleft()
            if self._writer is not None:
                try:
                    okay = self._writer(event)
                except Exception:
                    okay = False
            else:
                okay, peer, next_attempt, unsupported = send_event(self._endpoint, self._hello, event, peer, next_attempt, unsupported)
            if not okay:
                with self._lock:
                    self._drop(1 + len(self._queue))
                    self._queue.clear()

    def close(self):
        with self._wake:
            self._closed = True
            self._wake.notify()
