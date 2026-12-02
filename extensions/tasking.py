"""Opt-in shared task authority/recovery extension; board is a later slice.

Public commands register before autonomous bootstrap. No agent invocation, input,
notifications, native object calls or workspace-authority fallback are present.
"""
import copy
import threading

from vqro_ext import Extension, VqroError
from coordination_policy import PolicyError, _string
from coordination_store import OperationalStore, StoreError
from tasking_authority import TaskAuthority, DOMAIN_BYTES, task_key, cut_view
from tasking_exports import TaskExports
from tasking_model import Tasks

LIFECYCLE = ("create", "edit", "assign", "claim", "release", "reconcile", "report", "submit", "decide", "close")
COMMANDS = ("status", "get", "list", "op", "export") + LIFECYCLE


class TaskingService:
    def __init__(self, ext):
        self.ext = ext
        self.store = OperationalStore(self.rpc, domain="tasking", requested_bytes=DOMAIN_BYTES)
        self.engine = self.exports = self.model = None
        self.board = None
        self.board_error = None
        self.stage = "pending"
        self.error = None
        self._start_lock = threading.Lock()
        self._started = False
        self.done = threading.Event()
        for name in COMMANDS:
            ext.command("tasking." + name, "Shared tasking: " + name)(
                lambda args, command=name: self.dispatch(command, args))

    def notify_board(self):
        if self.board is not None:
            try:
                self.board.refresh()
            except Exception as error:
                self.ext.log("task board refresh failed; canonical operation unaffected:", str(error)[:1024])

    def rpc(self, method, params=None):
        # The existing SDK forwards the live invocation proof on operational
        # writes. Background bootstrap has no caller proof and records its actor.
        return self.ext.vqro.call(method, params)

    def snapshot(self):
        self.ext.fresh()
        with self.ext.cache_lock:
            return (copy.deepcopy(self.ext.entries), copy.deepcopy(self.ext.resources),
                    {key: copy.deepcopy(self.ext.snapshot_header.get(key)) for key in ("epoch", "seq")})

    def start(self):
        with self._start_lock:
            if self._started:
                return
            self._started = True
            threading.Thread(target=self.bootstrap, daemon=True, name="tasking-bootstrap").start()

    def bootstrap(self):
        self.stage = "registering"
        try:
            self.store.register()
            self.stage = "validating"
            Tasks.validate_records(self.store.view())  # Before any new task authority epoch is written.
            self.stage = "recovering"
            engine = TaskAuthority(self.store, snapshot=self.snapshot)
            self.exports = TaskExports(engine)
            self.model = Tasks(engine)
            self.engine = engine  # Publish only after confirmed restart fencing.
            self.stage = "ready"
        except Exception as error:
            self.error = {"kind": getattr(error, "kind", None) or "unavailable", "message": str(error)[:1024]}
            self.stage = "failed"
            self.ext.log("task storage unavailable; source retained:", self.error)
        finally:
            self.done.set()
            self.notify_board()

    def dispatch(self, command, args):
        try:
            if not isinstance(args, dict):
                raise PolicyError("invalid", "task command arguments must be an object")
            caller = self.ext.caller() or {}
            # Never read a body principal, pane label or native task owner.
            known = all(isinstance(caller.get(key), str) for key in ("principal", "actor", "author"))
            context = dict(caller, principal=caller["principal"] if known else "undeclared")
            if command == "status":
                if self.engine is None:
                    return {"available": False, "stage": self.stage, "error": self.error,
                            "occupancy": None, "lifecycle": "unavailable"}
                status = dict(self.engine.status(), stage=self.stage, error=self.error, lifecycle="v0")
                if self.board is not None or self.board_error:
                    status["board"] = {"ready": bool(self.board and self.board.ready),
                                       "error": self.board.error if self.board else self.board_error}
                return status
            if command == "get":
                if self.engine is not None:
                    return self.model.inspect(args.get("id"))
                return {"entry": self.store.get(task_key(args.get("id")))}
            if self.engine is None:
                # No query silently creates or resets authority. Raw protected
                # core reads remain the recovery surface for malformed stores.
                raise PolicyError("unavailable", "tasking bootstrap has not confirmed authority; inspect raw operational state")
            if command == "list":
                return self.model.list(args)
            if command == "op":
                receipt = self.engine.operation(context["principal"], _string(args.get("op"), "operation id", 256))
                if isinstance(receipt, list):
                    return {"state": "recorded", "fingerprint": receipt[3], "outcome": receipt[4],
                            "cut": dict(cut_view(receipt[5]), principal_sha256=receipt[1])}
                return receipt
            if command in LIFECYCLE:
                if getattr(self.ext.vqro._command_context, "invocation", None) is None:
                    raise PolicyError("no_grant", "task writes require a live core invocation proof")
                try:
                    return self.model.run(command, args, context)
                finally:
                    self.notify_board()
            if command == "export":
                if args.get("action") != "inspect" and getattr(self.ext.vqro._command_context, "invocation", None) is None:
                    raise PolicyError("no_grant", "task writes require a live core invocation proof")
                try:
                    result = self.exports.run(args, context)
                finally:
                    if args.get("action") != "inspect":
                        self.notify_board()
                return {"plan": result} if args.get("action") == "inspect" else result
            raise PolicyError("not_found", "unknown task storage command")
        except (PolicyError, StoreError) as error:
            raise VqroError(str(error), error.kind, data=getattr(error, "data", None)) from error


def main():
    ext = Extension("tasking", event_types=["entries", "resource", "resource.removed", "operational", "missed"])
    service = TaskingService(ext)
    try:
        from tasking_board import TaskBoard
        service.board = TaskBoard(service)
    except Exception as error:
        service.board_error = str(error)[:1024]
        ext.log("task board disabled; task authority/recovery still available:", service.board_error)
    def ready():
        service.start()
        if service.board is not None:
            service.board.start()
    ext.run(on_ready=ready)


if __name__ == "__main__":
    main()
