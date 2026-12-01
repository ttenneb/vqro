"""Protected task storage/operation authority; lifecycle policy is a separate layer.

No effects, agents or filesystem fallback. Mutations use one queue, one fresh
shared Policy snapshot and one atomic operational commit including their receipt.
"""
import copy
import hashlib
import json
import threading
import time
import uuid

from coordination_policy import Policy, PolicyError, _string
from coordination_store import StoreError

DOMAIN_BYTES = 16 * 1024 * 1024
DOMAIN_RECORDS = 8192
WINDOW = 1024
OP_KEYS = frozenset("op/" + str(n) for n in range(WINDOW))
DEFAULTS = {"retained_tasks": 1024, "archive_markers": 256}
HARD = {"retained_tasks": 1100, "archive_markers": 512}
SETTINGS = "doc/settings/tasking.limits"
TASK_BYTES = 12288
MARKER_BYTES = 1024
RECEIPT_BYTES = 512
METADATA_BYTES = 262144
EXPORT_BYTES = 131072


def canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def task_key(identifier):
    return "task/" + digest(_string(identifier, "task id", 64))


def base36(value):
    alphabet, result = "0123456789abcdefghijklmnopqrstuvwxyz", ""
    while value:
        value, digit = divmod(value, 36)
        result = alphabet[digit] + result
    return result or "0"


def admission_cut(decision):
    """Lossless versioned encoding, not a digest or a completion-time stamp."""
    configuration = decision["configuration"]
    if not isinstance(configuration, dict):
        fail("configuration_unavailable")
    epoch, sequence = configuration.get("epoch"), configuration.get("seq")
    incarnation, at_ms = decision["incarnation"], decision["at_ms"]
    if (not isinstance(epoch, str) or not epoch or len(canonical(epoch)) > 34 or
            type(sequence) is not int or not 0 <= sequence < 2**64 or
            not isinstance(incarnation, str) or len(incarnation) != 32 or
            any(c not in "0123456789abcdef" for c in incarnation) or
            type(at_ms) is not int or not 0 <= at_ms < 2**53):
        fail("configuration_unavailable")
    return [0, epoch, base36(sequence), incarnation, base36(at_ms)]


def cut_view(cut):
    try:
        if not isinstance(cut, list) or len(cut) != 5 or type(cut[0]) is not int or cut[0] != 0:
            fail("authority_invalid")
        if any(not isinstance(cut[n], str) or not cut[n] for n in (1, 2, 3, 4)):
            fail("authority_invalid")
        decision = {"configuration": {"epoch": cut[1], "seq": int(cut[2], 36)},
                    "incarnation": cut[3], "at_ms": int(cut[4], 36)}
        if admission_cut(decision) != cut:
            fail("authority_invalid")
        return decision
    except (TypeError, ValueError):
        fail("authority_invalid")


def phase_cut(action, decision):
    return [action, decision["principal_sha256"], decision["operation_sha256"], copy.deepcopy(decision["cut"])]


def validate_phase_cuts(cuts):
    if not isinstance(cuts, list) or not 1 <= len(cuts) <= 8:
        fail("authority_invalid")
    for item in cuts:
        if (not isinstance(item, list) or len(item) != 4 or
                item[0] not in ("freeze", "export", "confirm", "free", "abort") or
                any(not isinstance(value, str) or len(value) != 64 or
                    any(c not in "0123456789abcdef" for c in value) for value in item[1:3])):
            fail("authority_invalid")
        cut_view(item[3])


def marker(value):
    return isinstance(value, list) and len(value) == 12 and type(value[0]) is int and value[0] == 0


def successor_id(task):
    """Full successor id is funded in the fixed closure, not duplicated at seal."""
    closure = task.get("closure")
    return task.get("superseded_by") or (closure[5] if isinstance(closure, list) and len(closure) == 6 else None)


def record_bytes(key, value):
    # Include worst future u64 version and complete key/pair punctuation.
    return len(canonical("operational/tasking/" + key)) + len(canonical(
        {"version": 2**64 - 1, "value": value})) + 2


def fail(kind):
    raise PolicyError(kind, "tasking mutation refused: " + kind)


class Transaction:
    """Internal, not a public raw task-write command."""
    def __init__(self, rows):
        self.rows, self.changes = rows, {}

    def get(self, key):
        row = self.changes.get(key, self.rows.get(key))
        return copy.deepcopy(row["value"]) if row else None

    def version(self, key):
        return self.rows.get(key, {}).get("version", 0)

    def put(self, key, value, *, expect=None):
        if expect is not None and self.version(key) != expect:
            fail("conflict")
        self.changes[key] = {"value": copy.deepcopy(value)}

    def delete(self, key, *, expect):
        if self.version(key) != expect:
            fail("conflict")
        self.changes[key] = None

    def prospective(self):
        rows = dict(self.rows)
        for key, row in self.changes.items():
            if row is None:
                rows.pop(key, None)
            else:
                rows[key] = row
        return rows

    def ops(self):
        return [{"op": "set", "key": key, "value": row["value"], "expect": self.version(key)} if row else
                {"op": "delete", "key": key, "expect": self.version(key)}
                for key, row in self.changes.items()]


class TaskAuthority:
    def __init__(self, store, *, snapshot, clock=None):
        self.store, self.snapshot = store, snapshot
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.lock = threading.RLock()
        self.available = True
        if store.byte_limit < DOMAIN_BYTES or store.record_limit < DOMAIN_RECORDS:
            fail("capacity_unavailable")
        rows = store.view()
        self._validate(rows)
        meta = rows.get("meta", {}).get("value")
        if meta is None and rows:
            fail("authority_invalid")
        # A confirmed restart epoch fences every lost receipt/refusal and old
        # claim incarnation. Do not expose admission before this commit succeeds.
        meta = dict(meta or {"v": 0, "graph": 0, "revision": 0})
        meta.update(epoch="tw:" + uuid.uuid4().hex, count=0, incarnation=uuid.uuid4().hex)
        meta["revision"] += 1
        self._apply([{"op": "set", "key": "meta", "value": meta,
                      "expect": rows.get("meta", {}).get("version", 0)}], control=True, note="tasking restart epoch; no effects")

    def _apply(self, ops, *, control=False, note="tasking"):
        try:
            return self.store.apply(ops, control=control, note=note)
        except StoreError:
            # Clean failure and adopted uncertainty are not permission to retry.
            # Reads remain possible; restart must confirm a fresh epoch first.
            self.available = False
            raise

    def _validate(self, rows):
        if len(rows) > DOMAIN_RECORDS:
            fail("authority_invalid")
        for key, row in rows.items():
            value = row.get("value") if isinstance(row, dict) else None
            if key == "meta":
                if (not isinstance(value, dict) or type(value.get("v")) is not int or value["v"] != 0 or
                        not isinstance(value.get("epoch"), str) or not value["epoch"].startswith("tw:") or
                        type(value.get("revision")) is not int or value["revision"] < 0 or
                        not isinstance(value.get("incarnation"), str) or
                        type(value.get("graph")) is not int or value["graph"] < 0 or
                        type(value.get("count")) is not int or not 0 <= value["count"] < WINDOW):
                    fail("authority_invalid")
            elif key.startswith("op/"):
                if (key not in OP_KEYS or
                        not isinstance(value, list) or len(value) != 6 or type(value[0]) is not int or value[0] != 0 or
                        any(not isinstance(item, str) or len(item) != 64 or
                            any(c not in "0123456789abcdef" for c in item) for item in value[1:4]) or
                        not isinstance(value[4], dict) or set(value[4]) not in ({"result"}, {"error"}) or
                        ("error" in value[4] and not isinstance(value[4]["error"], str)) or
                        record_bytes(key, value) > RECEIPT_BYTES):
                    fail("authority_invalid")
                cut_view(value[5])
            elif key.startswith("task/"):
                if marker(value):
                    if (type(value[11]) is not int or not 0 <= value[11] < 8 or
                            value[5] not in ("accepted", "cancelled") or type(value[6]) is not bool or
                            (value[5] == "accepted" and (value[3] is None or value[4] is None))):
                        fail("authority_invalid")
                    for n in (2, 3, 4, 7, 8, 9, 10):
                        item = value[n]
                        if item is None and n in (3, 4, 7):
                            continue
                        if not isinstance(item, str) or len(item) != 64 or any(c not in "0123456789abcdef" for c in item):
                            fail("authority_invalid")
                    identifier, ceiling = value[1], MARKER_BYTES
                elif isinstance(value, dict) and value.get("kind") == "task":
                    identifier, ceiling = value.get("id"), TASK_BYTES
                    _string(value.get("project"), "task project")
                else:
                    fail("authority_invalid")
                if key != task_key(identifier):
                    fail("authority_invalid")
                if record_bytes(key, value) > ceiling:
                    fail("too_large")
            elif key.startswith("export/"):
                if (not isinstance(value, dict) or value.get("v") != 0 or
                        value.get("state") not in ("frozen", "exporting", "exported") or
                        not isinstance(value.get("frozen"), dict) or not 1 <= len(value["frozen"]) <= 16):
                    fail("authority_invalid")
                _string(value.get("project"), "export project")
                validate_phase_cuts(value.get("cuts"))
            elif key.startswith("archive/"):
                if (not isinstance(value, dict) or record_bytes(key, value) > 4096 or
                        key != "archive/" + str(value.get("archive")) or
                        any(not isinstance(value.get(field), str) or len(value[field]) != 64 or
                            any(c not in "0123456789abcdef" for c in value[field]) for field in ("archive", "manifest_hash"))):
                    fail("authority_invalid")
                validate_phase_cuts(value.get("cuts"))
            else:
                fail("authority_invalid")
        # Validate the complete prospective/reopened state, not just the tuple's
        # local index range. Never publish a guessed or dangling free witness.
        for key, row in rows.items():
            value = row["value"]
            if not key.startswith("task/") or not marker(value):
                continue
            catalogue = rows.get("archive/" + value[8], {}).get("value")
            if (not isinstance(catalogue, dict) or catalogue["archive"] != value[8] or
                    catalogue["manifest_hash"] != value[9] or value[11] >= len(catalogue["cuts"]) or
                    value[11] != len(catalogue["cuts"]) - 1 or catalogue["cuts"][value[11]][0] != "free"):
                fail("authority_invalid")

    @staticmethod
    def occupancy(rows):
        values = [row["value"] for key, row in rows.items() if key.startswith("task/")]
        return {"retained_tasks": sum(not marker(row) for row in values),
                "archive_markers": sum(marker(row) for row in values)}

    @staticmethod
    def limits(entries):
        row = entries.get(SETTINGS)
        configured = DEFAULTS if row is None else row.get("value")
        valid = (isinstance(configured, dict) and set(configured) == set(DEFAULTS) and
                 all(type(configured[name]) is int and 1 <= configured[name] <= HARD[name] for name in DEFAULTS))
        return {"configured": copy.deepcopy(configured), "effective": copy.deepcopy(configured) if valid else None,
                "hard": dict(HARD), "error": None if valid else "invalid_settings"}

    def _preflight(self, rows, before, entries, *, funded=False):
        self._validate(rows)
        counts, old = self.occupancy(rows), self.occupancy(before)
        limits = self.limits(entries)
        for name, count in counts.items():
            if count > HARD[name]:
                fail("quota")
            if count > old[name] and not funded:
                if limits["error"]:
                    fail("invalid_settings")
                if count > limits["effective"][name]:
                    fail("quota")
        metadata = sum(record_bytes(key, row["value"]) for key, row in rows.items()
                       if not key.startswith(("task/", "op/", "export/")))
        exports = sum(record_bytes(key, row["value"]) for key, row in rows.items() if key.startswith("export/"))
        if (metadata > METADATA_BYTES or exports > EXPORT_BYTES or
                sum(not key.startswith(("task/", "op/", "export/")) for key in rows) > 256):
            fail("quota")
        if sum(key.startswith("archive/") for key in rows) > 32:
            fail("quota")
        if sum(key.startswith("export/") for key in rows) > 2:
            fail("quota")
        if sum(key.startswith("op/") for key in rows) > WINDOW:
            fail("quota")
        # Fixed class envelopes include future completion/receipts/export, not
        # merely the smaller current payload. Generic recovery remains separate.
        funded_bytes = (counts["retained_tasks"] * TASK_BYTES + counts["archive_markers"] * MARKER_BYTES +
                        WINDOW * RECEIPT_BYTES + METADATA_BYTES + EXPORT_BYTES + 65536 + 2)
        if funded_bytes > self.store.byte_limit - (self.store.byte_limit + 9) // 10:
            fail("quota")

    def status(self):
        with self.lock:
            entries, _, stamp = self.snapshot()
            rows = self.store.view()
            return {"available": self.available, "epoch": rows["meta"]["value"]["epoch"],
                    "incarnation": rows["meta"]["value"]["incarnation"],
                    "revision": rows["meta"]["value"]["revision"], "graph": rows["meta"]["value"]["graph"],
                    "occupancy": self.occupancy(rows), "limits": self.limits(entries),
                    "physical": {"bytes": self.store.byte_limit, "records": self.store.record_limit},
                    "configuration": stamp, "lifecycle": "not_implemented"}

    def get(self, identifier):
        with self.lock:
            return self.store.get(task_key(identifier))

    def list(self, *, after="", revision=None, limit=64, project=None):
        with self.lock:
            if (type(limit) is not int or not 1 <= limit <= 64 or
                    not isinstance(after, str) or len(after.encode()) > 512 or
                    (revision is not None and type(revision) is not int)):
                fail("invalid")
            if project is not None:
                _string(project, "task project")
            rows = self.store.view()
            current = rows["meta"]["value"]["revision"]
            if revision is not None and revision != current:
                fail("conflict")
            result, size, more = [], 0, False
            for key, row in sorted(rows.items()):
                if not key.startswith("task/") or key <= after:
                    continue
                value = row["value"]
                if project is not None:
                    recorded = value[10] == digest(project) if marker(value) else value.get("project") == project
                    if not recorded:
                        continue
                item = {"key": key, "entry": row}
                charge = len(canonical(item))
                if len(result) == limit or size + charge > 250 * 1024:
                    more = True
                    break
                result.append(copy.deepcopy(item))
                size += charge
            return {"revision": current, "items": result,
                    "next": result[-1]["key"] if result and more else None}

    def operation(self, principal, operation):
        with self.lock:
            who, op = digest(principal), digest(operation)
            rows = self.store.view()
            for key, row in rows.items():
                receipt = row["value"]
                if key.startswith("op/") and receipt[1:3] == [who, op]:
                    return copy.deepcopy(receipt)
            epoch = rows["meta"]["value"]["epoch"]
            return {"state": "unknown" if isinstance(operation, str) and operation.startswith(epoch + ":") else "expired"}

    def require_project(self, identifier, project):
        """A marker never grants scope from an absent/corrupt archive."""
        row = self.get(identifier)
        if not row:
            fail("not_found")
        value = row["value"]
        if (marker(value) and value[10] != digest(project)) or (not marker(value) and value["project"] != project):
            fail("project_mismatch")
        return row

    def finish(self, principal, operation, result, plan):
        """Finish one admitted external operation, never allocate/replay a new id.

        The caller holds this authority's queue lock across its external I/O.
        Its already-recorded queue-head authorization remains the authority cut.
        """
        rows = self.store.view()
        transaction = Transaction(rows)
        key = next((key for key, row in rows.items() if key.startswith("op/") and
                    row["value"][1:3] == [digest(principal), digest(operation)]), None)
        if key is None:
            fail("expired_operation")
        receipt = transaction.get(key)
        receipt[4] = {"result": result}
        if record_bytes(key, receipt) > RECEIPT_BYTES:
            fail("too_large")
        transaction.put(key, receipt)
        plan(transaction)
        meta = transaction.get("meta")
        meta["revision"] += 1
        transaction.put("meta", meta)
        entries, _, _ = self.snapshot()
        self._preflight(transaction.prospective(), rows, entries, funded=True)
        self._apply(transaction.ops(), control=True, note="tasking admitted export outcome; no replay")
        return result

    def _receipt(self, transaction, principal, operation, fingerprint, result, cut):
        meta = transaction.get("meta")
        key = "op/" + str(meta["count"])
        value = [0, digest(principal), digest(operation), fingerprint, result, copy.deepcopy(cut)]
        if record_bytes(key, value) > RECEIPT_BYTES:
            fail("too_large")
        transaction.put(key, value)
        meta["count"] += 1
        meta["revision"] += 1
        if meta["count"] == WINDOW:
            meta.update(epoch="tw:" + uuid.uuid4().hex, count=0)
        transaction.put("meta", meta)

    def mutate(self, command, args, context, *, right, project, plan, control=False, funded=False):
        """Internal semantic seam; caller supplies a bounded plan, never raw public ops."""
        with self.lock:
            if not self.available:
                fail("unavailable")
            principal = context.get("principal")
            if not isinstance(principal, str) or principal in ("", "undeclared"):
                fail("no_grant")
            if not isinstance(args, dict) or len(canonical(args)) > 250 * 1024:
                fail("too_large")
            operation = _string(args.get("op"), "operation id", 256)
            fingerprint = digest([command, args])
            saved = self.operation(principal, operation)
            if isinstance(saved, list):
                if saved[3] != fingerprint:
                    fail("conflict")
                if "error" in saved[4]:
                    fail(saved[4]["error"])
                return saved[4]["result"]
            rows = self.store.view()
            if not operation.startswith(rows["meta"]["value"]["epoch"] + ":"):
                fail("expired_operation")
            entries, resources, stamp = self.snapshot()
            decision = {"principal": principal, "configuration": stamp,
                        "at_ms": self.clock(), "incarnation": rows["meta"]["value"]["incarnation"]}
            try:
                cut = admission_cut(decision)
            except PolicyError:
                self.available = False  # No unstamped refusal may later acquire authority under the same id.
                raise
            decision.update(cut=copy.deepcopy(cut), principal_sha256=digest(principal), operation_sha256=digest(operation))
            transaction = Transaction(rows)
            try:
                policy = Policy(entries, resources, now_ms=decision["at_ms"])
                policy.require_task(principal, right, project)
                result = plan(transaction, policy, decision)
                if not funded:
                    frozen = {frozen_key for key, row in rows.items() if key.startswith("export/")
                              for frozen_key in row["value"].get("frozen", {})}
                    if frozen.intersection(transaction.changes):
                        fail("frozen")
                self._receipt(transaction, principal, operation, fingerprint, {"result": result}, cut)
                self._preflight(transaction.prospective(), rows, entries, funded=funded)
            except PolicyError as error:
                transaction = Transaction(rows)
                self._receipt(transaction, principal, operation, fingerprint, {"error": error.kind}, cut)
                self._preflight(transaction.prospective(), rows, entries)
                self._apply(transaction.ops(), control=True, note="tasking refusal " + error.kind)
                fail(error.kind)
            self._apply(transaction.ops(), control=control)
            return result
