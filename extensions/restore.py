#!/usr/bin/env python3
"""Restore shell panes, never programs or agents. All effects use public primitives.

Native keep belongs to the backend. The fallback makes a new default shell, CAS-repoints
one view, then forgets the old finished resource. Claims are durable BEFORE spawn;
unknown outcomes are never retried, including after extension/core restarts.
"""
import copy
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vqro_ext import Extension, VqroError, views_in
from vqro_display import label

SETTINGS = "doc/settings/restore"
PASS_VIEW = "restore.pass"
PAGE = "settings.page.restore"
PREFIX = "operational/restore/"
MAX_PANES = 1024
MAX_ATTEMPTS = 16  # per pane; never evict an unresolved effect to admit another
RESTART_REASONS = {"stopped_by_restart", "holder_lost", "server_stop", "host_shutdown"}
NOTICE_SECONDS = 30
BACKEND_WAIT = 60
RATE = 8  # native effects per second across every layout; one fallback per pane/provider generation


class Records:
    """Bounded extension-owned records in the existing generic operational store."""
    def __init__(self, call):
        self.call = call
        call("operational.register", {"name": "restore", "bytes": 4 * 1024 * 1024})
        self.reload()

    def reload(self):
        self.rows = self.call("operational.snapshot", {"domain": "restore"})["entries"]

    def get(self, view):
        return copy.deepcopy(self.rows.get(PREFIX + view, {}).get("value", {}))

    def put_many(self, changes):
        ops = []
        for view, value in changes.items():
            key = PREFIX + view
            row = self.rows.get(key)
            if value == (row or {}).get("value"):
                continue
            op = {"op": "delete" if value is None else "set", "key": key, "expect": (row or {}).get("version", 0)}
            if value is not None:
                if len(json.dumps(value).encode()) > 16 * 1024:
                    raise VqroError("restore record exceeds 16 KiB", "too_large")
                op["value"] = value
            ops.append(op)
        for at in range(0, len(ops), 64):
            batch = ops[at:at + 64]
            try:
                reply = self.call("operational.apply", {"domain": "restore", "ops": batch, "note": "restore: pane records"})
            except VqroError:
                self.reload()  # reconcile adoption; never run an effect on an uncertain claim
                raise
            versions = {c["key"]: c.get("version") for c in reply["changes"]}
            for op in batch:
                if op["op"] == "delete":
                    self.rows.pop(op["key"], None)
                else:
                    self.rows[op["key"]] = {"version": versions[op["key"]], "value": copy.deepcopy(op["value"])}


def agent_restore_views(ext):
    """Key presence reserves these views for native agent restart policy."""
    prefix = "doc/agent-restore/views/"
    with ext.cache_lock:
        return {key[len(prefix):] for key in ext.entries if key.startswith(prefix)}


def agent_hosts(entries, resources, live):
    hosts = {r.get("host") for r in resources.values() if r.get("kind") == "agent"}
    hosts.update(key[len("doc/agents/terminals/"):] for key in entries if key.startswith("doc/agents/terminals/"))
    # Only an agent extension's explicit status table is a claim; OSC 7501 alone is not.
    hosts.update(((live.get("agents.terminal_status") or {}).get("data") or {}).keys())
    hosts.update(rid for rid, r in resources.items() if r.get("bridge") is True)
    return hosts


def claimed_agent(ext, view, rid):
    with ext.cache_lock:
        value = ext.value("view/" + view) or {}
        return (view in agent_restore_views(ext) or rid in agent_hosts(ext.entries, ext.resources, ext.live)
                or bool(value.get("bridge")))


def current_shell(ext, view, entry):
    """Last cached evidence before a native effect; not a lease on future edits."""
    with ext.cache_lock:
        if ext.degraded or ext.entries.get("view/" + view) != entry:
            return False
        value = (entry or {}).get("value", {})
        shown = any(view in views_in(row.get("value", {})) for key, row in ext.entries.items() if key.startswith("layout/"))
        return (shown and value.get("kind") == "terminal"
                and not claimed_agent(ext, view, value.get("resource")))


def attempt_key(attempt):
    # The view is already the enclosing operational record key.
    return json.dumps([attempt["resource"], attempt.get("incarnation"), attempt["epoch"]], separators=(",", ":"))


def attempts_for(old, epoch):
    attempts = copy.deepcopy(old.get("attempts") or {})
    # Migrate legacy single-target UNKNOWNs before any baseline reset can overwrite them.
    if old.get("uncertain") and old.get("resource"):
        legacy = {"resource": old["resource"], "incarnation": old.get("incarnation"),
                  "epoch": old.get("attempt_epoch") or old.get("epoch") or epoch,
                  "generation": old.get("attempt_generation"), "instance": old.get("attempt_instance"),
                  "uncertain": True}
        key = attempt_key(legacy)
        if key not in attempts and len(attempts) >= MAX_ATTEMPTS:
            raise VqroError("restore attempt history is full; unresolved claim retained", "too_large")
        attempts.setdefault(key, legacy)
    # A new boot may drop completed attempts, never UNKNOWN external effects.
    return {key: attempt for key, attempt in attempts.items() if attempt.get("uncertain") or attempt.get("epoch") == epoch}


def fenced_attempt(attempts, resource, incarnation, epoch, provider):
    for attempt in attempts.values():
        if attempt.get("resource") != resource:
            continue
        # Legacy unknown incarnation stays conservative for this immutable resource id.
        if attempt.get("incarnation") is not None and attempt["incarnation"] != incarnation:
            continue
        if attempt.get("uncertain") or (attempt.get("epoch") == epoch
                and attempt.get("generation") == provider.get("generation")
                and attempt.get("instance") == provider.get("instance")):
            return attempt
    return None


def program(record):
    argv = record.get("argv")
    return label(" ".join(argv) if isinstance(argv, list) and argv else record.get("name") or "unknown program", 256)


class Restore:
    def __init__(self, ext, records, clock=time.monotonic):
        self.ext, self.records, self.clock = ext, records, clock
        self.lock = threading.RLock()
        self.notices, self.waiting = {}, {}
        self.budget_at, self.budget = clock(), RATE
        self.last_pass = None
        self.removals = {}

    def note(self, view, text, persistent=False):
        value = {"text": text, "style": "warn"}
        if (self.notices.get(view) or (None,))[0] == value:
            return
        self.ext.publish(view, {"notice": value})
        self.notices[view] = (value, None if persistent else self.clock() + NOTICE_SECONDS)

    def take_slot(self, cost=1):
        now = self.clock()
        if now - self.budget_at >= 1:
            self.budget_at, self.budget = now, RATE
        if self.budget < cost:
            return False
        self.budget -= cost
        return True

    def removed(self, data):
        # Native reasons only: administrative disappearance does not evidence a user exit.
        reason = (data.get("native_reason") or {}).get("reason")
        if reason in {"exited", "killed", "forgotten", "removed"}:
            with self.lock:
                self.removals[data.get("id")] = reason

    def pass_once(self):
        with self.lock:
            return self._pass()

    def _pass(self):
        if self.ext.degraded:
            return  # known-stale caches never authorize effects or a completion signal
        now = self.clock()
        with self.ext.cache_lock:
            entries = copy.deepcopy(self.ext.entries)
            resources, providers, live = copy.deepcopy((self.ext.resources, self.ext.providers, self.ext.live))
            epoch = self.ext.epoch
        enabled = (entries.get(SETTINGS, {}).get("value") or {}).get("enabled", True) is not False
        self.ext.publish(PAGE, {"title": "Restore", "items": [
            {"type": "toggle", "text": "Restore shells after restart", "checked": enabled,
             "command": "restore.toggle", "description": "New shells in place, never rerun programs. Agent panes are left alone."}]})
        for view, (_, expiry) in list(self.notices.items()):
            if expiry is not None and now >= expiry:
                self.ext.publish(view, {"notice": None})
                del self.notices[view]
        shown = {view for key, entry in entries.items() if key.startswith("layout/")
                 for view in views_in(entry.get("value", {}))}
        agent_views = agent_restore_views(self.ext)
        hosts = agent_hosts(entries, resources, live)
        changes = {}
        for key, row in self.records.rows.items():
            if key.startswith(PREFIX) and key[len(PREFIX):] not in shown:
                unresolved = {claim: attempt for claim, attempt in attempts_for(row.get("value", {}), epoch).items()
                              if attempt.get("uncertain")}
                # Undo/recreating a layout is not permission to replay an UNKNOWN spawn.
                changes[key[len(PREFIX):]] = {"attempts": unresolved} if unresolved else None
        self.records.put_many(changes)  # settle compaction/pruning before admitting any new effect
        changes = {}
        pending = waiting = 0
        record_count = sum(key.startswith(PREFIX) for key in self.records.rows)  # includes UNKNOWN tombstones
        for view in sorted(shown):
            value = entries.get("view/" + view, {}).get("value", {})
            if value.get("kind") != "terminal":
                continue
            rid = value.get("resource")
            old = self.records.get(view)
            attempts = attempts_for(old, epoch)
            resource = resources.get(rid)
            is_agent = view in agent_views or rid in hosts or bool(value.get("bridge")) or (
                old.get("resource") == rid and old.get("kind") == "agent")
            if resource and resource.get("kind") != "terminal":
                continue
            same_resource = old.get("resource") == rid
            incarnation = resource.get("incarnation") if resource else old.get("incarnation")
            history = old if same_resource and incarnation and old.get("incarnation") == incarnation else {}
            # Keep raw old for record-count accounting, but never compare another identity's history.
            rec = copy.deepcopy(old) if same_resource else {}
            if resource and not history:
                for observation in ("execution", "root_process", "restart", "keep", "argv"):
                    rec.pop(observation, None)  # start observations afresh, never erase no-replay fences
            rec.update(resource=rid, kind="agent" if is_agent else "shell", attempts=attempts)
            if rid in self.removals:
                rec["user_ended"] = True
            if resource:
                provider = providers.get(resource.get("provider"), {})
                # Retain the last known folder/command through finished/absent facts.
                rec.update(provider=resource.get("provider"), instance=resource.get("instance"),
                           incarnation=resource.get("incarnation"), generation=provider.get("generation"), epoch=epoch)
                if resource.get("cwd"):
                    rec["cwd"] = resource["cwd"]
                if resource.get("argv") is not None:
                    foreground = (resource.get("data") or {}).get("foreground") or {}
                    rec["argv"] = [str(arg)[:512] for arg in (foreground.get("argv") or resource["argv"])[:16]]
                rec["name"] = resource.get("name")
                rec["state"] = resource.get("state")
                if resource.get("state") == "finished" and (resource.get("exit") or {}).get("reason") not in RESTART_REASONS:
                    rec["user_ended"] = True
            else:
                provider = providers.get(rec.get("provider"), {})
            if record_count >= MAX_PANES and not old:
                self.note(view, "Restore record limit reached; pane left unchanged", True)
                continue
            if not old:
                record_count += 1
            changes[view] = rec
            if is_agent:
                continue  # no keep, repoint, cleanup, or notice on any agent-owned pane
            if not enabled:
                # Undo only keep enabled by this extension, never an unrelated native user's keep.
                if rec.get("managed_keep") and resource and resource.get("state") == "live":
                    pending += not self.set_keep(view, entries["view/" + view], rec, resource, provider, False)
                continue
            if resource and resource.get("available") and resource.get("state") == "live":
                data = resource.get("data") or {}
                restart = data.get("restart") or {}
                execution = data.get("execution")
                changed_execution = history.get("execution") and execution and history["execution"] != execution
                root_process = data.get("root_process")
                changed_process = history.get("root_process") and root_process and history["root_process"] != root_process
                event_restart = restart.get("id") and restart["id"] != history.get("restart")
                if event_restart or (history.get("keep") is True and data.get("keep") is True and (changed_execution or changed_process)):
                    previous = dict(history or rec)
                    if event_restart and restart.get("previous_argv") is not None:
                        previous["argv"] = restart["previous_argv"]
                    wording = "after restart" if event_restart else "while vqro was not connected"
                    self.note(view, f"new shell {wording}; the previous program ({program(previous)}) ended")
                if execution:
                    rec["execution"] = execution
                if root_process:
                    rec["root_process"] = root_process
                if restart.get("id"):
                    rec["restart"] = restart["id"]
                rec["keep"] = data.get("keep")
                if "terminal.keep" in provider.get("capabilities", {}) and data.get("keep") is not True:
                    pending += not self.set_keep(view, entries["view/" + view], rec, resource, provider, True)
                continue
            finished = resource and resource.get("state") == "finished"
            restart_end = finished and (resource.get("exit") or {}).get("reason") in RESTART_REASONS
            gone_after_restart = (not resource and same_resource and not rec.get("user_ended") and old.get("provider")
                                  and (old.get("instance") != provider.get("instance") or old.get("epoch") != epoch
                                       or old.get("generation") != provider.get("generation")))
            if not (restart_end or gone_after_restart):
                continue  # a user-ended program remains finished; disconnect alone proves nothing
            same_attempt = (rec.get("attempt_epoch") == epoch and rec.get("attempt_generation") == provider.get("generation")
                            and rec.get("attempt_instance") == provider.get("instance"))
            fence = fenced_attempt(attempts, rid, rec.get("incarnation"), epoch, provider)
            if same_attempt or rec.get("uncertain") or fence:
                if rec.get("uncertain") or (fence and fence.get("uncertain")):
                    self.note(view, "Restore outcome is unknown; no automatic retry", True)
                continue
            # A removed backend declaration may fall back to the current default after the wait.
            # A merely late/disconnected configured backend never silently switches providers.
            if (not provider.get("connected") and "extension/" + str(rec.get("provider")) not in entries
                    and now - self.waiting.setdefault(view, now) >= BACKEND_WAIT):
                declared = next((key[len("extension/"):] for key, item in entries.items()
                                 if key.startswith("extension/") and item.get("value", {}).get("kind") == "provider"
                                 and item["value"].get("default") is True), None)
                fallback = providers.get(declared) if declared else next((p for p in providers.values() if p.get("role") == "backend" and p.get("connected")), None)
                if fallback and fallback.get("connected") and fallback.get("synced"):
                    provider = fallback
            connected = provider.get("connected") is True and provider.get("synced") is True
            if provider.get("name") == rec.get("provider") and resource and not resource.get("available"):
                connected = False
            if not connected:
                since = self.waiting.setdefault(view, now)
                if now - since >= BACKEND_WAIT:
                    self.note(view, f"waiting for {label(rec.get('provider') or 'backend')}", True)
                    waiting += 1
                else:
                    pending += 1
                continue
            self.waiting.pop(view, None)
            attempt = {"resource": rid, "incarnation": rec.get("incarnation"), "epoch": epoch,
                       "generation": provider.get("generation"), "instance": provider.get("instance"), "uncertain": True}
            key = attempt_key(attempt)
            if key not in attempts and len(attempts) >= MAX_ATTEMPTS:
                self.note(view, "Restore attempt history is full; pane left unchanged", True)
                continue
            if not self.take_slot(2):  # one spawn plus finished-resource cleanup
                pending += 1
                continue
            # Durable per-target claims survive view repoints and extension replacement.
            attempts[key] = attempt
            rec.update(attempt_epoch=epoch, attempt_generation=provider.get("generation"), attempt_instance=provider.get("instance"), uncertain=True)
            self.records.put_many({view: rec})
            self.restore(view, entries["view/" + view], rec, resource, provider)
            changes[view] = self.records.get(view)
        self.removals = {rid: reason for rid, reason in self.removals.items() if rid in {rec.get("resource") for rec in changes.values() if rec}}
        self.records.put_many(changes)  # debounce cwd/command observations to this worker's pass
        state = {"epoch": epoch, "done": pending == 0, "pending": pending, "waiting": waiting, "enabled": enabled}
        if state != self.last_pass:
            self.ext.publish(PASS_VIEW, {"data": state})
            self.last_pass = state

    def set_keep(self, view, entry, rec, resource, provider, on):
        attempt = [self.ext.epoch, provider.get("generation"), on]
        if rec.get("keep_attempt") == attempt:
            return True
        if not self.take_slot():
            return False
        rec["keep_attempt"] = attempt
        rec["managed_keep"] = on
        self.records.put_many({view: rec})
        with self.ext.cache_lock:
            current = self.ext.resources.get(resource["id"], {})
            valid = (current_shell(self.ext, view, entry) and current.get("available")
                     and current.get("state") == "live")
        if not valid:
            return True  # keep the durable attempt fence, but do not act on a changed pane
        try:
            self.ext.vqro.call("resource.invoke", {"resource": resource["id"], "op": "terminal.keep", "args": {"on": on}})
            rec["keep"] = on
        except VqroError as error:
            self.note(view, f"Could not change native keep ({label(error.kind)}); restart fallback remains available")
        return True

    def restore(self, view, entry, rec, old_resource, provider):
        if not current_shell(self.ext, view, entry):
            return  # the durable claim remains fenced; no orphan shell for a known changed pane
        cwd = rec.get("cwd")
        destination = provider.get("name") or rec["provider"]
        params = {"provider": destination}
        folder_note = ""
        if isinstance(cwd, str) and cwd:
            params["cwd"] = cwd  # host path stays opaque, including foreign syntax
        if destination != rec["provider"]:
            folder_note += f"; backend {label(rec['provider'])} is gone, using {label(destination)}"
        if provider.get("capabilities", {}).get("terminal.spawn", {}).get("keep") is True:
            params["keep"] = True
            rec["managed_keep"] = True
        try:
            result = self.ext.vqro.call("resource.spawn", params)
            new = result["resource"]
        except VqroError as error:
            self.note(view, f"Restore not confirmed ({label(error.kind)}); no automatic retry", True)
            return
        except KeyError:
            self.note(view, "Restore not confirmed (invalid reply); no automatic retry", True)
            return
        rec["replacement"] = new["id"]
        self.records.put_many({view: rec})  # an observed shell is never spawned twice if repointing fails
        with self.ext.cache_lock:
            current = copy.deepcopy(self.ext.entries.get("view/" + view))
        if current != entry or not current_shell(self.ext, view, entry):
            self.note(view, f"New shell {new['id']} exists, but the pane changed; it was not repointed", True)
            return
        value = dict(entry["value"], resource=new["id"])
        try:
            self.ext.apply([{"op": "set", "key": "view/" + view, "expect": entry["version"], "value": value}], "restore: new shell in place")
        except VqroError as error:
            # An uncertain apply may have committed. Observe it; never replay it.
            observed = self.ext.vqro.call("workspace.get", {"key": "view/" + view})
            if not observed or observed.get("value", {}).get("resource") != new["id"]:
                self.note(view, f"New shell {new['id']} exists; pane replacement not confirmed ({label(error.kind)})", True)
                return
        observed_cwd = new.get("cwd") or params.get("cwd")
        location = label(observed_cwd, 160) if observed_cwd else "the provider's default folder"
        self.note(view, f"new shell after restart in {location}; the previous program ({program(rec)}) ended" + folder_note)
        # Forget only after observed adoption, and never while another layout/view still shows the old resource.
        self.ext.fresh()
        with self.ext.cache_lock:
            shown = {v for k, e in self.ext.entries.items() if k.startswith("layout/") for v in views_in(e.get("value", {}))}
            referenced = any((self.ext.value("view/" + v) or {}).get("resource") == rec["resource"] for v in shown)
            current_old = self.ext.resources.get(rec["resource"], {})
            identity = ("provider", "instance", "backend_ref", "incarnation")
            same_old = old_resource and all(current_old.get(key) == old_resource.get(key) for key in identity)
            owned = claimed_agent(self.ext, view, rec["resource"]) or any(
                key.startswith("view/") and row.get("value", {}).get("resource") == rec["resource"]
                and row["value"].get("bridge") for key, row in self.ext.entries.items())
            cleanup = (not self.ext.degraded and same_old and current_old.get("kind") == "terminal"
                       and current_old.get("state") == "finished"
                       and (current_old.get("exit") or {}).get("reason") in RESTART_REASONS and not owned)
        if cleanup and not referenced and "resource.forget" in provider.get("capabilities", {}):
            try:
                self.ext.vqro.call("resource.forget", {"resource": rec["resource"]})
            except VqroError as error:
                self.note(view, f"new shell restored; old terminal cleanup not confirmed ({label(error.kind)})")
        key = attempt_key({"resource": rec["resource"], "incarnation": rec.get("incarnation"), "epoch": rec["attempt_epoch"]})
        if key in rec["attempts"]:
            rec["attempts"][key]["uncertain"] = False  # observed adoption, not just an observed spawn
        rec.update(resource=new["id"], provider=destination, instance=new.get("instance"), incarnation=new.get("incarnation"), cwd=observed_cwd, execution=(new.get("data") or {}).get("execution"),
                   root_process=(new.get("data") or {}).get("root_process"), keep=(new.get("data") or {}).get("keep"), uncertain=False)
        self.records.put_many({view: rec})


def main():
    ext = Extension("restore", event_types=["entries", "resource", "resource.removed", "provider", "view.content"],
                    view_content={"names": ["agents.terminal_status"]})
    policy = Restore(ext, Records(ext.vqro.call))
    dirty = threading.Event()

    @ext.command("restore.toggle", "Toggle new shell restoration after restart")
    def toggle(args):
        def attempt():
            current = ext.value(SETTINGS) or {}
            value = dict(current, enabled=not current.get("enabled", True))
            ext.apply([{"op": "set", "key": SETTINGS, "expect": ext.version(SETTINGS), "value": value}], "restore: toggle")
        ext.retrying(attempt)
        dirty.set()
        return {"ok": True}

    @ext.on_event
    def changed(kind, data):
        if kind == "resource.removed":
            policy.removed(data)
        dirty.set()

    def worker():
        while True:
            dirty.wait(timeout=1)
            time.sleep(0.25)  # bound frequent cwd changes; effects never run on the SDK listener
            dirty.clear()
            try:
                policy.pass_once()
            except Exception as error:
                print(f"restore: {error}", file=sys.stderr, flush=True)
    threading.Thread(target=worker, daemon=True, name="restore").start()
    dirty.set()
    ext.run()


if __name__ == "__main__":
    main()
