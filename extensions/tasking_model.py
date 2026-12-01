"""Bounded shared-task semantics over the queued protected authority.

No native effects, scheduling, leases or inferred completion. Stored reports and
acceptances are assertions about evidence, never proof of an external artifact.
"""
import copy
import hashlib
import json
from pathlib import Path

from coordination_archive import MAX_ARCHIVE_BYTES
from coordination_policy import PolicyError, _string, _integer
from tasking_authority import canonical, digest, fail, marker, phase_cut, record_bytes, successor_id, task_key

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
            if value["project"] != task["project"] or value["state"] != "accepted" or successor_id(value):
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

    def _create(self, tx, policy, decision, args, project, *, supersedes=None, supersedes_reason=None):
        identifier = _string(args.get("id"), "task id", 64)
        if type(args.get("expect", 0)) is not int or args.get("expect", 0) != 0:
            fail("conflict")
        submission = _string(args.get("submission"), "submission", 256)
        if not submission.startswith(tx.get("meta")["epoch"] + ":"):
            fail("expired_submission")
        admission = digest([decision["principal"], submission])
        fingerprint = digest({"request": {key: value for key, value in args.items() if key not in ("op", "graph")},
                              "supersedes": supersedes, "supersedes_reason": supersedes_reason})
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
                "basis": [0, []], "changes": [], "supersedes": supersedes, "supersedes_reason": supersedes_reason,
                "superseded_by": None, "closure": None,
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

    @staticmethod
    def _binding(args):
        value = args.get("binding")
        if value is None:
            return None
        if not isinstance(value, dict) or len(canonical(value)) > 256:
            fail("too_large")
        shallow_json(value)
        return {"value": copy.deepcopy(value), "provenance": "asserted"}

    @staticmethod
    def _touch(task, decision, action):
        task["updated_ms"] = decision["at_ms"]
        task["decision"] = phase_cut(action, decision)

    def _require_claim(self, tx, task, args, decision):
        if task["owner"] != decision["principal"]:
            fail("not_owner")
        claim = task["claim"]
        if task["state"] != "active" or not isinstance(claim, dict):
            fail("stale_claim")
        if (type(args.get("generation")) is not int or args["generation"] != task["attempt_generation"] or
                args["generation"] != claim["generation"] or claim["principal"] != decision["principal"]):
            fail("stale_claim")
        if claim["incarnation"] != tx.get("meta")["incarnation"]:
            fail("reconciliation_required")
        if args.get("incarnation") != claim["incarnation"]:
            fail("stale_claim")
        if claim["binding"] is not None and self._binding(args) != claim["binding"]:
            fail("stale_binding")
        return claim

    def _current_basis(self, tx, task):
        try:
            basis = self._basis(tx, task)
        except PolicyError as error:
            if error.kind == "blocked":
                fail("dependency_changed")
            raise
        if basis != task["basis"]:
            fail("dependency_changed")
        return basis

    def _assign(self, tx, policy, decision, args, project):
        key, task = self._task(tx, args, project)
        if task["state"] in TERMINAL or task["closure"] is not None:
            fail("conflict")
        before = digest(task["owner"])
        task.update(owner=principal(args.get("owner"), optional=True), claim=None, candidate=None, state="open",
                    attempt_generation=increment(task["attempt_generation"]))
        self._change(task, decision, args.get("reason"), before, kind="owner", after=digest(task["owner"]))
        self._touch(task, decision, "assign")
        self._fit(task, policy)
        tx.put(key, task, expect=args["expect"])
        return {"state": "open", "generation": task["attempt_generation"]}

    def _claim(self, tx, policy, decision, args, project):
        key, task = self._task(tx, args, project)
        if task["state"] != "open" or task["closure"] is not None:
            fail("conflict")
        if task["owner"] not in (None, decision["principal"]):
            fail("not_owner")
        task["basis"] = self._basis(tx, task)
        task["owner"] = decision["principal"]
        task["attempt_generation"] = increment(task["attempt_generation"])
        task["claim"] = {"principal": decision["principal"], "generation": task["attempt_generation"],
                         "claimed_ms": decision["at_ms"], "incarnation": tx.get("meta")["incarnation"],
                         "basis_sha256": digest(task["basis"]), "binding": self._binding(args)}
        task.update(state="active", candidate=None)
        self._touch(task, decision, "claim")
        self._fit(task, policy)
        tx.put(key, task, expect=args["expect"])
        return {"state": "active", "generation": task["attempt_generation"], "incarnation": task["claim"]["incarnation"]}

    def _release(self, tx, policy, decision, args, project):
        key, task = self._task(tx, args, project)
        self._require_claim(tx, task, args, decision)
        task.update(claim=None, state="open", candidate=None, attempt_generation=min(MAX, task["attempt_generation"] + 1))
        self._touch(task, decision, "release")
        self._fit(task, policy)
        tx.put(key, task, expect=args["expect"])
        return {"state": "open", "generation": task["attempt_generation"]}

    def _reconcile(self, tx, policy, decision, args, project):
        key, task = self._task(tx, args, project)
        claim = task["claim"]
        if args.get("action") != "confirm" or task["state"] != "active" or not isinstance(claim, dict):
            fail("conflict")
        if task["owner"] != decision["principal"] or claim["principal"] != decision["principal"]:
            fail("not_owner")
        if (type(args.get("generation")) is not int or args["generation"] != claim["generation"] or
                args.get("incarnation") != claim["incarnation"]):
            fail("stale_claim")
        if claim["incarnation"] == tx.get("meta")["incarnation"]:
            fail("conflict")
        self._current_basis(tx, task)
        task["attempt_generation"] = increment(task["attempt_generation"])
        claim.update(generation=task["attempt_generation"], incarnation=tx.get("meta")["incarnation"],
                     claimed_ms=decision["at_ms"], basis_sha256=digest(task["basis"]))
        if "binding" in args:
            claim["binding"] = self._binding(args)
        self._touch(task, decision, "reconcile")
        self._fit(task, policy)
        tx.put(key, task, expect=args["expect"])
        return {"state": "active", "generation": task["attempt_generation"], "incarnation": claim["incarnation"]}

    def _append_report(self, tx, task, args, decision, *, submitted=False):
        body = args.get("report")
        if not isinstance(body, dict):
            fail("invalid")
        identifier = _string(body.get("id"), "report id", 64)
        outcome = body.get("outcome", "candidate" if submitted else None)
        if outcome not in ("candidate", "blocked", "failed", "late") or (submitted and outcome != "candidate"):
            fail("invalid")
        late = outcome == "late"
        if not late:
            self._require_claim(tx, task, args, decision)
            if type(args.get("definition_rev")) is not int or args["definition_rev"] != task["definition_rev"]:
                fail("conflict")
            if outcome == "candidate":
                self._current_basis(tx, task)
        generation = _integer(args.get("generation"), "report generation", 0, task["attempt_generation"])
        revision = _integer(args.get("definition_rev"), "report definition", 1, task["definition_rev"])
        manifest = body.get("manifest")
        if not isinstance(manifest, dict):
            fail("invalid")
        sha = manifest.get("sha256")
        if not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            fail("invalid")
        evidence = {"sha256": sha, "host": text(manifest.get("host"), "manifest host", 256, empty=False),
                    "locator": text(manifest.get("locator"), "manifest locator", 4096, empty=False)}
        report = {"v": 0, "id": identifier, "author": decision["principal"], "definition_rev": revision,
                  "generation": generation, "outcome": outcome,
                  "summary": text(body.get("summary"), "report summary", 1024, empty=False),
                  "manifest": evidence, "at_ms": decision["at_ms"]}
        if len(canonical(report)) > 2048 or len(task["reports"]) >= 8:
            fail("successor_required")
        if any(digest(old["id"]) == digest(identifier) for old in task["reports"]):
            fail("conflict")
        task["reports"].append(report)
        return report

    def _report(self, tx, policy, decision, args, project):
        key, task = self._task(tx, args, project)
        report = self._append_report(tx, task, args, decision)
        self._touch(task, decision, "report")
        self._fit(task, policy)
        tx.put(key, task, expect=args["expect"])
        return {"state": "recorded", "report_sha256": digest(report)}

    def _submit(self, tx, policy, decision, args, project):
        key, task = self._task(tx, args, project)
        self._require_claim(tx, task, args, decision)
        self._current_basis(tx, task)
        if type(args.get("definition_rev")) is not int or args["definition_rev"] != task["definition_rev"]:
            fail("conflict")
        if "report_id" in args:
            if "report" in args:
                fail("invalid")
            identifier = _string(args["report_id"], "report id", 64)
            report = next((row for row in task["reports"] if row["id"] == identifier), None)
            if report is None:
                fail("not_found")
        else:
            report = self._append_report(tx, task, args, decision, submitted=True)
        if (report["outcome"] != "candidate" or report["author"] != decision["principal"] or
                report["generation"] != task["attempt_generation"] or report["definition_rev"] != task["definition_rev"]):
            fail("stale_report")
        task.update(state="submitted", candidate=digest(report["id"]), claim=None)
        self._touch(task, decision, "submit")
        self._fit(task, policy)
        tx.put(key, task, expect=args["expect"])
        return {"state": "submitted", "candidate": task["candidate"]}

    def _decide(self, tx, policy, decision, args, project):
        key, task = self._task(tx, args, project)
        if (task["state"] != "submitted" or args.get("candidate") != task["candidate"] or
                type(args.get("definition_rev")) is not int or args["definition_rev"] != task["definition_rev"]):
            fail("conflict")
        override = args.get("override") is True and decision["principal"] == policy.owner
        if decision["principal"] != task["reviewer"] and not override:
            fail("not_reviewer")
        report = next((row for row in task["reports"] if digest(row["id"]) == task["candidate"]), None)
        if report is None or report["outcome"] != "candidate" or report["definition_rev"] != task["definition_rev"]:
            fail("stale_report")
        reason = text(args.get("reason"), "review reason", 256, empty=False)
        if len(canonical(reason)) > 256:
            fail("too_large")
        action = args.get("action")
        if action == "request_changes":
            old = task["candidate"]
            task.update(state="open", candidate=None, claim=None,
                        attempt_generation=min(MAX, task["attempt_generation"] + 1))
            self._change(task, decision, reason, old, kind="request_changes", after=digest(reason))
        elif action == "accept":
            if decision["principal"] in (task["owner"], report["author"]) and not override:
                fail("self_accept")
            self._current_basis(tx, task)
            task["acceptance"] = [0, decision["principal"], digest(report["id"]), digest(report),
                                  task["definition_digest"], digest(task["basis"]), decision["at_ms"], reason]
            task.update(state="accepted", claim=None)
        else:
            fail("invalid")
        self._touch(task, decision, "request_changes" if action == "request_changes" else "accept")
        self._fit(task, policy)
        tx.put(key, task, expect=args["expect"])
        return {"state": task["state"], **({"acceptance_sha256": digest(task["acceptance"])} if action == "accept" else {})}

    @staticmethod
    def _reason_digest(args):
        value = args.get("reason_digest")
        if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            fail("invalid")
        return value

    def _seal(self, task, decision, reason_digest, successor=None):
        if successor_id(task) is not None:
            fail("conflict")
        old = task["attempt_generation"]
        if task["closure"] is None:
            task["closure"] = [0, digest(decision["principal"]), old, min(MAX, old + 1), reason_digest, successor]
            task["attempt_generation"] = min(MAX, old + 1)
        elif task["closure"][5] is None and successor is not None:
            # A later explicit link retains the original sealing decision/reason;
            # the new successor retains its own link reason and current cut.
            task["closure"][5] = successor
        else:
            fail("conflict")
        if task["state"] not in TERMINAL:
            task.update(state="cancelled", claim=None, candidate=None)
        self._touch(task, decision, "supersede" if successor is not None else "seal")

    def _supersede(self, tx, policy, decision, args, project):
        key = task_key(args.get("id"))
        source = tx.get(key)
        if source is None:
            fail("not_found")
        if type(args.get("expect")) is not int or tx.version(key) != args["expect"]:
            fail("conflict")
        source_id = source[1] if marker(source) else source["id"]
        if marker(source):
            if source[10] != digest(project):
                fail("project_mismatch")
            if source[6] or source[7] is not None:
                fail("conflict")
        else:
            if source["project"] != project:
                fail("project_mismatch")
            if successor_id(source) is not None:
                fail("conflict")
        payload = args.get("successor")
        if not isinstance(payload, dict) or payload.get("project", project) != project:
            fail("invalid")
        identifier = _string(payload.get("id"), "successor id", 64)
        if identifier == source_id or tx.get(task_key(identifier)) is not None:
            fail("conflict")
        reason = self._reason_digest(args)
        policy.require_task(decision["principal"], "task.create", project)
        request = dict(payload, op=args["op"], graph=args.get("graph"), project=project)
        self._create(tx, policy, decision, request, project, supersedes=source_id, supersedes_reason=reason)
        successor = tx.get(task_key(identifier))
        self._touch(successor, decision, "supersede")
        self._fit(successor, policy)
        tx.put(task_key(identifier), successor, expect=0)
        if marker(source):
            # Preserve the accepted/cancelled outcome and pinned free witness.
            source[6], source[7] = True, digest(identifier)
        else:
            self._seal(source, decision, reason, identifier)
            self._fit(source, policy, future=False)
        tx.put(key, source, expect=args["expect"])
        return {"state": "superseded"}

    def _close(self, tx, policy, decision, args, project):
        action = args.get("action")
        if action == "supersede":
            return self._supersede(tx, policy, decision, args, project)
        key, task = self._task(tx, args, project)
        if action == "seal":
            if "successor" in args or "successor_id" in args:
                fail("invalid")
            if task["state"] in TERMINAL:
                fail("conflict")
            self._seal(task, decision, self._reason_digest(args))
            self._fit(task, policy, future=False)
        elif action == "cancel":
            if task["state"] in TERMINAL or task["closure"] is not None:
                fail("conflict")
            before = digest(task["state"])
            task.update(state="cancelled", claim=None, candidate=None,
                        attempt_generation=min(MAX, task["attempt_generation"] + 1))
            self._change(task, decision, args.get("reason"), before, kind="cancel", after=digest("cancelled"))
            self._touch(task, decision, "cancel")
            self._fit(task, policy, future=False)
        elif action == "reopen":
            if task["state"] not in TERMINAL:
                fail("conflict")
            prior = {"state": task["state"], "acceptance": task["acceptance"], "basis": task["basis"],
                     "candidate": task["candidate"], "generation": task["attempt_generation"], "closure": task["closure"]}
            # Do not clear supersession to make a prerequisite appear satisfied.
            task["superseded_by"] = successor_id(task)
            task["history"].append(prior)
            task.update(state="open", acceptance=None, candidate=None, claim=None, closure=None,
                        attempt_generation=increment(task["attempt_generation"]))
            self._change(task, decision, args.get("reason"), digest(prior), kind="reopen", after=digest("open"))
            self._touch(task, decision, "reopen")
            self._fit(task, policy)
        elif action == "revalidate":
            if task["state"] not in ("active", "submitted") or task["closure"] is not None:
                fail("conflict")
            self._graph_revision(tx, args)
            before = digest(task["basis"])
            task["basis"] = self._basis(tx, task)
            if task["claim"] is not None:
                task["claim"]["basis_sha256"] = digest(task["basis"])
            self._change(task, decision, args.get("reason"), before, kind="basis", after=digest(task["basis"]))
            self._touch(task, decision, "revalidate")
            self._fit(task, policy)
        else:
            fail("invalid")
        tx.put(key, task, expect=args["expect"])
        return {"state": "sealed" if action == "seal" else task["state"]}

    def run(self, command, args, context):
        if not isinstance(args, dict):
            fail("invalid")
        project = _string(args.get("project"), "task project")
        if command == "create":
            right, handler = "task.create", self._create
        elif command in ("edit", "assign", "close"):
            right, handler = "task.manage", {"edit": self._edit, "assign": self._assign, "close": self._close}[command]
        elif command in ("claim", "release", "reconcile", "report", "submit"):
            right = "task.work"
            handler = {"claim": self._claim, "release": self._release, "reconcile": self._reconcile,
                       "report": self._report, "submit": self._submit}[command]
        elif command == "decide":
            right, handler = "task.accept", self._decide
        else:
            fail("invalid")
        return self.authority.mutate("tasking." + command, args, context, right=right, project=project,
                                     plan=lambda tx, policy, decision: handler(tx, policy, decision, args, project),
                                     control=command in ("release", "reconcile", "submit", "decide", "close"))
