"""Bounded shared-task semantics over the queued protected authority.

No native effects, scheduling, leases or inferred completion. Stored reports and
acceptances are assertions about evidence, never proof of an external artifact.
"""
import copy
import hashlib
import json
from pathlib import Path

from coordination_archive import MAX_ARCHIVE_BYTES
from coordination_policy import _string, _integer
from tasking_authority import canonical, digest, fail, marker, phase_cut, record_bytes, task_key

MAX = 2**53 - 1
TERMINAL = ("accepted", "cancelled")
DEFINITION = ("project", "title", "description", "criteria", "parent", "blocked_by", "hold", "native_refs")
PARTITIONS = {"base": 3840, "basis": 2304, "acceptance": 3072, "history": 2048, "closure": 768}


def principal(value, *, optional=False):
    if optional and value is None:
        return None
    return _string(value, "principal", 256)


def text(value, name, maximum, *, empty=True):
    if empty and value == "":
        return value
    return _string(value, name, maximum)


def shallow_json(value):
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        if depth > 8:
            fail("too_large")
        if isinstance(item, dict):
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)


def definition(task):
    return {key: task[key] for key in DEFINITION}


def increment(value):
    if type(value) is not int or not 0 <= value < MAX:
        fail("successor_required")
    return value + 1


class Tasks:
    def __init__(self, authority):
        self.authority = authority

    def _task(self, tx, args, project):
        key = task_key(args.get("id"))
        task = tx.get(key)
        if task is None:
            fail("not_found")
        if marker(task):
            if task[10] != digest(project):
                fail("project_mismatch")
            fail("archived")
        if task["project"] != project:
            fail("project_mismatch")
        if type(args.get("expect")) is not int or tx.version(key) != args["expect"]:
            fail("conflict")
        return key, task

    @staticmethod
    def _graph_revision(tx, args):
        meta = tx.get("meta")
        if type(args.get("graph")) is not int or args["graph"] != meta["graph"]:
            fail("conflict")
        meta["graph"] = increment(meta["graph"])
        tx.put("meta", meta)

    @staticmethod
    def _fields(task):
        text(task["title"], "title", 256, empty=False)
        text(task["description"], "description", 4096)
        text(task["criteria"], "criteria", 2048)
        if task["parent"] is not None:
            _string(task["parent"], "parent", 64)
        edges = task["blocked_by"]
        if not isinstance(edges, list) or len(edges) > 32:
            fail("invalid")
        for identifier in edges:
            _string(identifier, "prerequisite", 64)
        if len(set(edges)) != len(edges) or task["id"] in edges or task["parent"] == task["id"]:
            fail("cycle")
        task["blocked_by"] = sorted(edges)
        hold = task["hold"]
        if hold is not None:
            if not isinstance(hold, dict) or set(hold) - {"reason", "next_action", "check_after_ms"}:
                fail("invalid")
            text(hold.get("reason"), "hold reason", 256, empty=False)
            text(hold.get("next_action"), "hold next action", 256, empty=False)
            if hold.get("check_after_ms") is not None:
                _integer(hold["check_after_ms"], "hold check time", 0, MAX)
        refs = task["native_refs"]
        if not isinstance(refs, list) or len(refs) > 4 or any(not isinstance(item, dict) for item in refs):
            fail("invalid")
        for item in refs:
            shallow_json(item)
            if item.get("provenance") not in ("asserted", "observed"):
                fail("invalid")
            # An observation may explicitly be incomplete; it confers no rights.
            if len(canonical(item)) > 1024:
                fail("too_large")

    @staticmethod
    def _fit(task, policy, *, future=True):
        history = {"reports": task["reports"], "history": task["history"]}
        if len(task["reports"]) > 8 or len(task["changes"]) > 8 or len(canonical(history)) > PARTITIONS["history"]:
            fail("successor_required")
        excluded = {"basis", "acceptance", "reports", "history", "closure"}
        base = {key: copy.deepcopy(value) for key, value in task.items() if key not in excluded}
        if len(canonical(base)) > PARTITIONS["base"]:
            fail("too_large")
        for name in ("basis", "acceptance", "closure"):
            if len(canonical({name: task[name]})) > PARTITIONS[name]:
                fail("too_large")
        if future:
            owner = task["owner"] or task["created_by"]
            base.update(attempt_generation=MAX, updated_ms=MAX, candidate="f" * 64)
            base["decision"] = ["request_changes", "f" * 64, "f" * 64,
                                [0, "e" * 32, "3w5e11264sgsf", "f" * 32, "2gosa7pa2gv"]]
            base["claim"] = {"principal": owner, "generation": MAX, "claimed_ms": MAX,
                             "incarnation": "f" * 32, "basis_sha256": "f" * 64,
                             "binding": {"value": {"x": "x" * 248}, "provenance": "asserted"}}
            if len(canonical(base)) > PARTITIONS["base"]:
                fail("too_large")
            reviewers = {task["reviewer"]}
            if isinstance(policy.owner, str):
                reviewers.add(policy.owner)
            for reviewer in reviewers:
                acceptance = [0, reviewer, "f" * 64, "f" * 64, "f" * 64, "f" * 64, MAX, "x" * 254]
                if len(canonical({"acceptance": acceptance})) > PARTITIONS["acceptance"]:
                    fail("too_large")
            if len(canonical({"basis": [0, ["f" * 64] * len(task["blocked_by"])]})) > PARTITIONS["basis"]:
                fail("too_large")
        if record_bytes(task_key(task["id"]), task) > 12288:
            fail("too_large")

    def _archived(self, tx, value, cache):
        if value[8] not in cache:
            catalogue = tx.get("archive/" + value[8])
            if catalogue is None:
                fail("dependency_unavailable")
            try:
                with Path(catalogue["locator"]).open("rb") as source:
                    data = source.read(MAX_ARCHIVE_BYTES + 1)
                if len(data) > MAX_ARCHIVE_BYTES or hashlib.sha256(data).hexdigest() != value[9]:
                    fail("dependency_unavailable")
                document = json.loads(data)
                if document["manifest"]["archive"] != value[8] or canonical(document) != data:
                    fail("dependency_unavailable")
                cache[value[8]] = {row["task"]: row["record"] for row in document["records"]}
            except (OSError, ValueError, KeyError, TypeError):
                fail("dependency_unavailable")
        task = copy.deepcopy(cache[value[8]].get(value[1]))
        if (task is None or task.get("id") != value[1] or digest(task.get("project")) != value[10] or
                task.get("state") != value[5]):
            fail("dependency_unavailable")
        if value[5] == "accepted" and (digest(task.get("acceptance")) != value[4] or task["acceptance"][3] != value[3]):
            fail("dependency_unavailable")
        return task

    def _resolve(self, tx, identifier, project, cache):
        value = tx.get(task_key(identifier))
        if value is None:
            fail("not_found")
        if marker(value):
            if value[10] != digest(project):
                fail("project_mismatch")
            return self._archived(tx, value, cache)
        if value["project"] != project:
            fail("project_mismatch")
        return value

    def _graph(self, tx, identifier, project):
        cache = {}
        # The prior graph was validated. A new cycle must contain this changed
        # node; traverse its entire reachable proposed graph, including archives.
        for field in ("blocked_by", "parent"):
            done, active = set(), set()
            pending = [(identifier, False)]
            while pending:
                node, leaving = pending.pop()
                if leaving:
                    active.remove(node)
                    done.add(node)
                    continue
                if node in active:
                    fail("cycle")
                if node in done:
                    continue
                task = self._resolve(tx, node, project, cache)
                active.add(node)
                pending.append((node, True))
                edges = task["blocked_by"] if field == "blocked_by" else ([task["parent"]] if task["parent"] else [])
                pending.extend((edge, False) for edge in reversed(edges))

    def _basis(self, tx, task):
        if task["hold"] is not None:
            fail("blocked")
        hashes, cache = [], {}
        for identifier in sorted(task["blocked_by"]):
            value = tx.get(task_key(identifier))
            if value is None:
                fail("blocked")
            if marker(value):
                if value[5] != "accepted" or value[6]:
                    fail("blocked")
                value = self._resolve(tx, identifier, task["project"], cache)
            if value["project"] != task["project"] or value["state"] != "accepted" or value.get("superseded_by"):
                fail("blocked")
            acceptance = value.get("acceptance")
            if not isinstance(acceptance, list) or len(acceptance) != 8 or acceptance[4] != value["definition_digest"]:
                fail("dependency_unavailable")
            hashes.append(digest([identifier, acceptance[3], value["definition_digest"], digest(acceptance)]))
        return [0, hashes]

    @staticmethod
    def _change(task, decision, reason, before, *, kind="definition", after=None):
        reason = text(reason, "decision reason", 256, empty=False)
        if len(task["changes"]) >= 8:
            fail("successor_required")
        task["changes"].append([0, kind, decision["principal"], reason, before,
                                after if after is not None else digest(definition(task)), decision["at_ms"]])

    def _create(self, tx, policy, decision, args, project):
        identifier = _string(args.get("id"), "task id", 64)
        submission = _string(args.get("submission"), "submission", 256)
        if not submission.startswith(tx.get("meta")["epoch"] + ":"):
            fail("expired_submission")
        admission = digest([decision["principal"], submission])
        fingerprint = digest({key: value for key, value in args.items() if key not in ("op", "graph")})
        for key, row in tx.rows.items():
            if not key.startswith("task/"):
                continue
            value = row["value"]
            prior = value[2] if marker(value) else digest([value["created_by"], value["submission"]])
            if prior == admission:
                original = self._archived(tx, value, {}) if marker(value) else value
                if original.get("admission_sha256") != fingerprint:
                    fail("conflict")
                return {"task_sha256": digest(original["id"]), "duplicate": True}
        if tx.get(task_key(identifier)) is not None:
            fail("conflict")
        self._graph_revision(tx, args)
        task = {"v": 0, "kind": "task", "id": identifier, "project": project,
                "created_by": decision["principal"], "submission": submission, "admission_sha256": fingerprint,
                "created_ms": decision["at_ms"], "updated_ms": decision["at_ms"], "definition_rev": 1,
                "title": args.get("title"), "description": args.get("description", ""), "criteria": args.get("criteria", ""),
                "parent": args.get("parent"), "blocked_by": args.get("blocked_by", []), "hold": args.get("hold"),
                "native_refs": args.get("native_refs", []), "owner": principal(args.get("owner"), optional=True),
                "reviewer": principal(args.get("reviewer")), "state": "open", "attempt_generation": 0,
                "claim": None, "reports": [], "history": [], "candidate": None, "acceptance": None,
                "basis": [0, []], "changes": [], "supersedes": None, "superseded_by": None, "closure": None,
                "decision": phase_cut("create", decision)}
        self._fields(task)
        task["definition_digest"] = digest(definition(task))
        self._fit(task, policy)
        tx.put(task_key(identifier), task, expect=0)
        self._graph(tx, identifier, project)
        return {"task_sha256": digest(identifier), "state": "open"}

    def _edit(self, tx, policy, decision, args, project):
        key, task = self._task(tx, args, project)
        if task["state"] in TERMINAL or task["closure"] is not None:
            fail("conflict")
        changes = args.get("changes")
        allowed = set(DEFINITION) - {"project"} | {"reviewer"}
        if not isinstance(changes, dict) or not changes or not set(changes) <= allowed:
            fail("invalid")
        before = digest(definition(task))
        reviewer_only = set(changes) == {"reviewer"}
        if not reviewer_only:
            self._graph_revision(tx, args)
            task.update(copy.deepcopy(changes))
            if "reviewer" in changes:
                task["reviewer"] = principal(changes["reviewer"])
            self._fields(task)
            task.update(definition_rev=increment(task["definition_rev"]),
                        attempt_generation=increment(task["attempt_generation"]), claim=None, candidate=None, state="open")
            task["definition_digest"] = digest(definition(task))
        else:
            before = digest(task["reviewer"])
            task["reviewer"] = principal(changes["reviewer"])
        task["updated_ms"] = decision["at_ms"]
        task["decision"] = phase_cut("edit", decision)
        self._change(task, decision, args.get("reason"), before,
                     kind="reviewer" if reviewer_only else "definition",
                     after=digest(task["reviewer"]) if reviewer_only else None)
        self._fit(task, policy)
        tx.put(key, task, expect=args["expect"])
        if not reviewer_only:
            self._graph(tx, task["id"], project)
        return {"state": task["state"], "definition_rev": task["definition_rev"]}

    def run(self, command, args, context):
        if not isinstance(args, dict):
            fail("invalid")
        project = _string(args.get("project"), "task project")
        if command == "create":
            right, handler = "task.create", self._create
        elif command == "edit":
            right, handler = "task.manage", self._edit
        else:
            fail("invalid")
        return self.authority.mutate("tasking." + command, args, context, right=right, project=project,
                                     plan=lambda tx, policy, decision: handler(tx, policy, decision, args, project))
