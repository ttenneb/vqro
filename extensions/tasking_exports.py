"""Explicit frozen task export, durable confirmation and atomic marker replacement.

No automatic retry/eviction. Unknown external writes retain frozen source records;
only an explicit confirm of exact existing bytes can make them eligible for free.
"""
import copy
from pathlib import Path
import uuid

from coordination_archive import bundle, export, confirm, verify
from coordination_policy import _string
from tasking_authority import digest, fail, marker, phase_cut, record_bytes, task_key


def make_marker(task, archive, manifest_hash, *, free_cut=0):
    acceptance = task.get("acceptance")
    if task.get("state") == "accepted":
        if not isinstance(acceptance, list) or len(acceptance) != 8:
            fail("authority_invalid")
        report_hash, acceptance_hash = acceptance[3], digest(acceptance)
    else:
        report_hash = acceptance_hash = None
    return [0, task["id"], digest([task.get("created_by"), task.get("submission")]),
            report_hash, acceptance_hash, task["state"], bool(task.get("superseded_by")),
            digest(task["superseded_by"]) if task.get("superseded_by") else None,
            archive, manifest_hash, digest(task["project"]), free_cut]


class TaskExports:
    def __init__(self, authority):
        self.authority = authority

    def _plan(self, tx, args, project):
        identifier = _string(args.get("plan"), "export plan", 64)
        key = "export/" + identifier
        plan = tx.get(key)
        if not plan:
            fail("not_found")
        if plan["project"] != project:
            fail("project_mismatch")
        if type(args.get("expect")) is not int or tx.version(key) != args["expect"]:
            fail("conflict")
        return key, plan

    @staticmethod
    def _records(tx, plan):
        records = []
        for key, version in sorted(plan["frozen"].items()):
            task = tx.get(key)
            if task is None or marker(task) or tx.version(key) != version:
                fail("conflict")
            records.append({"task": task["id"], "version": version, "record": task, "host": plan["host"]})
        return records

    @staticmethod
    def _catalogue(plan, manifest_hash, *, cuts=None):
        return {"archive": plan["id"], "manifest_hash": manifest_hash, "host": plan["host"],
                "locator": str(Path(plan["destination"]) / (plan["id"] + ".json")),
                "cuts": copy.deepcopy(plan["cuts"] if cuts is None else cuts)}

    @staticmethod
    def _append_cut(plan, action, decision):
        # Keep one terminal free/abort slot funded even when confirm I/O repeats
        # with NEW explicit operations. A retained repeat never reaches here.
        ceiling = 8 if action in ("free", "abort") else 7
        if len(plan["cuts"]) >= ceiling:
            fail("cut_history_full")
        plan["cuts"].append(phase_cut(action, decision))

    def _freeze(self, tx, policy, decision, args, project):
        tasks = args.get("tasks")
        if not isinstance(tasks, list) or not 1 <= len(tasks) <= 16:
            fail("invalid")
        destination = _string(args.get("destination"), "export destination", 4096)
        if not Path(destination).is_absolute() or not Path(destination).is_dir():
            fail("invalid")
        host = _string(args.get("host"), "explicit authority host label", 256)
        # Host is an explicit locator context asserted by the operator, not
        # inferred from a pane, path, native owner or client machine.
        frozen = {}
        for item in tasks:
            if not isinstance(item, dict) or type(item.get("expect")) is not int:
                fail("invalid")
            key = task_key(item.get("id"))
            if key in frozen:
                fail("invalid")
            task = tx.get(key)
            if (not task or marker(task) or task.get("project") != project or
                    task.get("state") not in ("accepted", "cancelled")):
                fail("conflict")
            if tx.version(key) != item["expect"]:
                fail("conflict")
            frozen[key] = item["expect"]
        plans = [row["value"] for key, row in tx.rows.items() if key.startswith("export/")]
        if len(plans) >= 2 or sum(key.startswith("archive/") for key in tx.rows) + len(plans) >= 32:
            fail("quota")
        reserved = {key for plan in plans for key in plan["frozen"]}
        if reserved.intersection(frozen):
            fail("frozen")
        limits = self.authority.limits(policy.entries)
        if limits["error"]:
            fail("invalid_settings")
        markers = self.authority.occupancy(tx.rows)["archive_markers"]
        if markers + len(reserved) + len(frozen) > limits["effective"]["archive_markers"]:
            fail("quota")
        identifier = digest(uuid.uuid4().hex)
        plan = {"v": 0, "id": identifier, "state": "frozen", "project": project,
                "destination": destination, "host": host, "frozen": frozen, "decision": decision,
                "cuts": [phase_cut("freeze", decision)]}
        # Reserve the COMPLETE maximum history, not just this small first cut.
        maximum = [["confirm", "f" * 64, "f" * 64,
                    [0, "e" * 32, "3w5e11264sgsf", "f" * 32, "2gosa7pa2gv"]] for _ in range(8)]
        if record_bytes("archive/" + identifier, self._catalogue(plan, "f" * 64, cuts=maximum)) > 4096:
            fail("too_large")
        future_plan = dict(plan, cuts=maximum)
        if record_bytes("export/" + identifier, future_plan) > 65536:
            fail("too_large")
        # Preflight exact terminal marker encodings before writing any archive.
        for key in frozen:
            if record_bytes(key, make_marker(tx.get(key), identifier, "f" * 64, free_cut=7)) > 1024:
                fail("too_large")
        tx.put("export/" + identifier, plan, expect=0)
        return {"plan": identifier, "state": "frozen"}

    def _ordinary(self, tx, policy, decision, args, project):
        action = args.get("action")
        if action == "freeze":
            return self._freeze(tx, policy, decision, args, project)
        key, plan = self._plan(tx, args, project)
        self._append_cut(plan, action, decision)
        if action == "abort":
            tx.delete(key, expect=tx.version(key))
            return {"plan": plan["id"], "state": "aborted"}
        if action == "free":
            if plan["state"] != "exported":
                fail("conflict")
            records = self._records(tx, plan)
            document = bundle(plan["id"], records, identity="task")
            try:
                observed = verify(plan["locator"], document)
            except (OSError, ValueError):
                fail("archive_unavailable")
            if observed != plan["manifest_hash"]:
                fail("archive_unavailable")
            for task_key_, version in plan["frozen"].items():
                task = tx.get(task_key_)
                tx.put(task_key_, make_marker(task, plan["id"], observed, free_cut=len(plan["cuts"]) - 1), expect=version)
            tx.put("archive/" + plan["id"], self._catalogue(plan, observed), expect=0)
            tx.delete(key, expect=tx.version(key))
            return {"plan": plan["id"], "state": "freed", "records": len(records)}
        fail("invalid")

    def _external(self, args, context, project):
        engine = self.authority
        with engine.lock:
            # This test distinguishes a caller repeat from one new admitted I/O.
            # mutate still validates the exact fingerprint before returning it.
            principal = context.get("principal")
            operation = _string(args.get("op"), "operation id", 256)
            previous = engine.operation(principal, operation)
            capture = {}
            def begin(tx, policy, decision):
                key, plan = self._plan(tx, args, project)
                action = args["action"]
                if (action == "export" and plan["state"] != "frozen") or (action == "confirm" and plan["state"] not in ("exporting", "exported")):
                    fail("conflict")
                records = self._records(tx, plan)
                # Fund the largest external completion BEFORE any filesystem I/O,
                # not merely the smaller current exporting intent.
                worst = [0, decision["principal_sha256"], decision["operation_sha256"], "f" * 64,
                         {"result": {"plan": plan["id"], "state": "unknown", "error": "export_io"}}, decision["cut"]]
                if record_bytes("op/1023", worst) > 512:
                    fail("too_large")
                self._append_cut(plan, action, decision)
                plan["state"] = "exporting"
                tx.put(key, plan)
                capture.update(key=key, plan=plan, records=records)
                return {"plan": plan["id"], "state": "exporting"}
            result = engine.mutate("tasking.export", args, context, right="task.recover", project=project,
                                   plan=begin, control=True)
            if isinstance(previous, list):
                return result
            plan, records = capture["plan"], capture["records"]
            document = bundle(plan["id"], records, identity="task")
            try:
                if args["action"] == "export":
                    exported = export(plan["destination"], plan["id"], records, identity="task")
                else:
                    locator = str(Path(plan["destination"]) / (plan["id"] + ".json"))
                    exported = {"locator": locator, "manifest_hash": confirm(locator, document)}
                plan.update(exported, state="exported")
                result = {"plan": plan["id"], "state": "exported"}
            except (OSError, ValueError):
                # Do not retry, overwrite or free. The original operation gets
                # a retained compact unknown result and an explicit confirm path.
                result = {"plan": plan["id"], "state": "unknown", "error": "export_io"}
            def finish(tx):
                tx.put(capture["key"], plan)
            return engine.finish(principal, operation, result, finish)

    def run(self, args, context):
        if not isinstance(args, dict):
            fail("invalid")
        action = args.get("action")
        if action == "inspect":
            with self.authority.lock:
                return self.authority.store.get("export/" + _string(args.get("plan"), "export plan", 64))
        project = _string(args.get("project"), "task project")
        if action in ("export", "confirm"):
            return self._external(args, context, project)
        # Previously frozen export funding survives invalid/lowered settings.
        return self.authority.mutate("tasking.export", args, context, right="task.recover", project=project,
                                     plan=lambda tx, policy, decision: self._ordinary(tx, policy, decision, args, project),
                                     control=True, funded=action == "free")
