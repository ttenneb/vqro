"""Workspace-readable task panel over public content; never canonical task state."""
import copy
import json
import threading

from tasking_authority import digest, marker
from vqro_ext import VqroError, command_payload


FILTERS = {"project", "owner", "state", "ready"}
QUERY = FILTERS | {"after", "revision"}


def literal(value):
    """Display untrusted identifiers/text literally, not as controls or glyph guesses."""
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def text(value, style=None):
    return {"type": "text", "text": value, "wrap": True, **({"style": style} if style else {})}


def json_rows(label, value):
    encoded = literal(value)
    parts = [encoded[index:index + 4000] for index in range(0, len(encoded), 4000)] or [""]
    return [text(label + " segment " + str(index + 1) + "/" + str(len(parts)) + ": " + part)
            for index, part in enumerate(parts)]


class TaskBoard:
    def __init__(self, service):
        self.service, self.ext = service, service.ext
        self.lock = threading.RLock()
        self.query = {}
        self.ready, self.error = False, None
        self.ext.command("tasking.open", "Open shared task board")(self.open)
        self.ext.command("tasking.inspect", "Inspect exact task snapshot")(self.inspect)
        self.ext.on_event(self.event)

    def start(self):
        threading.Thread(target=self.install, daemon=True, name="tasking-board").start()

    def install(self):
        try:
            # Only after public command registration. UI failure never stops CRUD.
            self.ext.contribute({"view/tasking": {"kind": "panel", "title": "Shared tasks",
                                  "items": [text("Task board starting; status/raw get remain recovery surfaces.")]},
                                 "view/tasking-detail": {"kind": "panel", "title": "Exact task snapshot", "items": []},
                                 "menu/tasking": {"where": "status", "label": "tasks", "command": "tasking.open", "order": 56}})
            self.ready = True
            self.refresh()
        except Exception as error:
            self.ready = False
            self.error = str(error)[:1024]
            self.ext.log("task board unavailable; task authority unaffected:", self.error)

    def event(self, kind, data):
        if kind in ("operational", "missed") and self.ready:
            self.refresh()

    def open(self, args):
        args = command_payload(args)
        if not set(args) <= QUERY:
            raise VqroError("Board accepts project/owner/state/ready and exact continuation only", "invalid")
        with self.lock:
            self.query = copy.deepcopy(args)
            self.refresh()
        return {"client": {"popup": {"view": "tasking", "width": 110}}}

    def inspect(self, args):
        args = command_payload(args)
        if set(args) != {"id", "expect"} or type(args["expect"]) is not int:
            raise VqroError("Inspect takes exact id/version", "invalid")
        with self.lock:
            status = self.service.dispatch("status", {})
            inspected = self.service.dispatch("get", {"id": args["id"]})
            entry = inspected["entry"]
            if not status["available"] or entry is None or entry["version"] != args["expect"]:
                content = {"title": "Task snapshot unavailable/changed", "requires": ["items"],
                           "items": [text("Refresh the board and inspect fresh canonical state; no stale actions offered.", "warn")]}
            else:
                row = self.row({"key": "task/" + digest(args["id"]), **inspected}, status["epoch"])
                content = row["detail_panel"]
                content = dict(content, requires=["items"])
                if len(literal(content).encode()) > 180 * 1024:
                    content = {"title": "Exact task JSON", "requires": ["items"],
                               "items": [text("Enhanced detail exceeds board envelope; no actions offered.")] + json_rows("Canonical JSON", entry["value"])}
            self.ext.publish("tasking-detail", content)
        return {"client": {"popup": {"view": "tasking-detail", "width": 110}}}

    @staticmethod
    def action(epoch, command, args, label):
        payload = copy.deepcopy(args)
        # Stable for THIS rendered intent/version. Reconnect/repeat never mints a
        # replacement id; canonical caller-scoped receipts/CAS remain authority.
        payload["op"] = epoch + ":board:" + digest([command, args])
        return {"text": label, "command": "tasking." + command, "args": payload}

    def row(self, item, epoch):
        entry, derived = item["entry"], item["derived"]
        task = entry["value"]
        if marker(task):
            detail = [text("Archived marker; unavailable archive evidence is never assumed success."),
                      text("Marker JSON: " + literal(task)), text("Derived facts: " + literal(derived))]
            return {"id": item["key"], "focusable": True, "command": "tasking.inspect", "args": {"id": task[1], "expect": entry["version"]},
                    "text": literal(task[1]) + " — archived " + task[5],
                    "description": "superseded" if task[6] else "retained terminal fact",
                    "detail_panel": {"title": "Archived task", "requires": ["items", "wrap"], "items": detail}}
        owner = "unassigned" if task["owner"] is None else literal(task["owner"])
        detail = [text("Task " + literal(task["id"]) + " / version " + str(entry["version"])),
                  text("State " + task["state"] + "; accountable owner " + owner + "; reviewer " + literal(task["reviewer"])),
                  text("Readiness is structural, never permission or native completion."),
                  text("Parent: " + literal(task["parent"]) + "; prerequisites: " + literal(task["blocked_by"])),
                  text("Scope rev " + str(task["definition_rev"]) + " / " + task["definition_digest"]),
                  text("Criteria: " + literal(task["criteria"])),
                  text("Read model: " + literal(derived), "warn" if derived.get("reason") or derived.get("claim_attention") or derived.get("dependency_changed") else "dim"),
                  text("Declared native references (not completion): " + literal(task["native_refs"])),
                  text("Exact reports/artifact manifests: " + literal(task["reports"])),
                  text("Exact acceptance: " + literal(task["acceptance"])),
                  text("Historical results/closures: " + literal(task["history"]))]
        detail += json_rows("Canonical JSON", task)
        args = {"id": task["id"], "project": task["project"], "expect": entry["version"], "definition_rev": task["definition_rev"]}
        actions = []
        if task["state"] == "open" and derived.get("ready"):
            actions.append(self.action(epoch, "claim", args, "Claim (work right; assigned/self work only)"))
        claim = task["claim"]
        if claim is not None:
            token = dict(args, generation=claim["generation"], incarnation=claim["incarnation"])
            if claim["binding"] is not None:
                token["binding"] = claim["binding"]["value"]
            if derived.get("claim_attention"):
                actions.append(self.action(epoch, "reconcile", dict(token, action="confirm"), "Explicitly confirm old claim under NEW token"))
            else:
                actions.append(self.action(epoch, "release", token, "Release claim (ownership remains; no process stop)"))
                for report in task["reports"]:
                    if (report["outcome"] == "candidate" and report["generation"] == claim["generation"] and
                            report["definition_rev"] == task["definition_rev"] and report["author"] == task["owner"]):
                        actions.append(self.action(epoch, "submit", dict(token, report_id=report["id"]), "Submit exact report " + literal(report["id"])))
        if task["state"] == "submitted":
            accept = dict(args, candidate=task["candidate"], action="accept", reason="Reviewed exact selected report on task board")
            actions.append(self.action(epoch, "decide", accept, "Accept EXACT candidate (reviewer right; no self-accept/override)"))
        detail += [text("Actions need actual caller rights; no default self-accept. For new reports, assignment, reasoned edits/revalidation or recovery use CLI/Pi with exact tokens.")]
        if actions:
            detail += [text("Original op for " + action["command"] + ": " + action["args"]["op"]) for action in actions]
            detail += [text("Keep the ORIGINAL op for inspection after uncertainty. Repeated rendered action keeps the same id; use CLI/Pi for a deliberately new intent after a recorded refusal.", "dim")]
            detail.insert(0, {"type": "chips", "chips": actions})
        return {"id": item["key"], "focusable": True, "command": "tasking.inspect", "args": {"id": task["id"], "expect": entry["version"]},
                "text": literal(task["title"]) + " — " + task["state"] + " / " + owner,
                "description": "id " + literal(task["id"]) + "; parent " + literal(task["parent"]) + "; " + (derived.get("reason") or derived.get("claim_attention") or "structural readiness only"),
                "tags": [task["project"], task["state"], task["id"]],
                "menu": [{"label": action["text"], "command": action["command"], "args": action["args"]} for action in actions],
                "detail_panel": {"title": literal(task["id"]), "requires": ["items", "wrap", "chips"], "items": detail}}

    def content(self):
        filters = {key: value for key, value in self.query.items() if key in FILTERS}
        items = [text("Shared workspace board; current shared filters: " + literal(filters)),
                 text("This is ONE bounded page, never an empty-inbox/all-clear signal. Native observations never accept work.", "dim")]
        reset = {"text": "All workspace tasks / first page", "command": "tasking.open", "args": {}}
        refresh = {"text": "Refresh these filters / first page", "command": "tasking.open", "args": filters}
        toolbar = [{"type": "chips", "chips": [reset, refresh]}]
        status = self.service.dispatch("status", {})
        if not status["available"]:
            items += [text("Authority unavailable; occupancy UNKNOWN, not zero. " + literal(status), "warn")]
        else:
            try:
                page = self.service.model.list(dict(self.query, limit=8))
                items.append(text("Snapshot revision " + str(page["revision"]) + "; occupancy " + literal(status["occupancy"])))
                last, more = self.query.get("after", ""), page["next"]
                for item in page["items"]:
                    row = self.row(item, status["epoch"])
                    if len(literal(row).encode()) > 160 * 1024:
                        row = {"id": item["key"], "text": row["text"],
                               "description": "Detail exceeds board envelope; inspect canonical task with CLI get. No actions offered without full detail."}
                    if len(literal({"items": items + [row]}).encode()) > 180 * 1024:
                        more = last
                        break
                    items.append(row)
                    last = item["key"]
                if more:
                    items.append({"text": "Next bounded page (not all-clear)", "command": "tasking.open",
                                  "args": dict(filters, after=more, revision=page["revision"])})
                elif not page["items"]:
                    items.append(text("No matching rows in this snapshot/filter. This does not assert notices delivered, runtime completion or integration clearance."))
            except Exception as error:
                items.append(text("Page unavailable/stale; refresh from start, never infer empty authority: " + str(error)[:1024], "warn"))
        return {"title": "Shared tasks", "requires": ["items"], "list_detail": {"requires": ["list_detail"]},
                "toolbar": toolbar, "items": items}

    def refresh(self):
        if not self.ready:
            return
        with self.lock:
            self.ext.publish("tasking", self.content())
