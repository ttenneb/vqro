#!/usr/bin/env python3
"""Private end-to-end check: each workspace has its own tabs, over the public protocol.

A scratch core (`vqro serve --fake`, in-memory fake backend only) runs the bundled tabs, panes, workspaces
and sidebar extensions. Two workspaces get separate tabs; a new tab spawns in the workspace's folder;
switching back restores the tabs without spawning; switching is the invoker's undoable change (D24); with
the workspaces extension disabled, tabs still work on `main` and the sidebar still lists every layout.
No live vqro, hc/herdr-core or tmux is touched (private env, `VQRO_HERDR=/bin/false`).

usage: e2e_workspace_tabs.py <cargo target dir>   (uses <target>/debug/vqro)
"""
from python_interpreter import python
from extension_layout import install_extensions
import copy
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

REPO = Path(__file__).resolve().parents[1]
EXTENSIONS = ("tabs", "panes", "workspaces", "sidebar")


class Client:
    def __init__(self, endpoint):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(endpoint)
        self.reader, self.writer = self.sock.makefile("rb"), self.sock.makefile("wb", buffering=0)
        self.lock, self.cv, self.ident, self.replies = threading.Lock(), threading.Condition(), 0, {}
        self.thread = threading.Thread(target=self.read, daemon=True)
        self.thread.start()
        self.you = self.call("hello", {"client": "e2e-workspace-tabs", "identity": {"kind": "owner"}})["you"]

    def read(self):
        for wire in self.reader:
            row = json.loads(wire)
            if "method" not in row:
                with self.cv:
                    self.replies[row["id"]] = row
                    self.cv.notify_all()

    def call(self, method, params=None, ok=True):
        with self.lock:
            self.ident += 1
            ident = self.ident
            self.writer.write((json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}})+"\n").encode())
        with self.cv:
            assert self.cv.wait_for(lambda: ident in self.replies, 60), method
            row = self.replies.pop(ident)
        if ok:
            assert "error" not in row, (method, params, row)
            return row["result"]
        return row

    def run(self, command, **args):
        return self.call("command.invoke", {"name": command, "args": args})

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.thread.join(2)
        self.reader.close(); self.writer.close(); self.sock.close()


def wait(predicate, what, timeout=30):
    end = time.monotonic()+timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(.05)
    raise AssertionError("timed out: "+what)


def walk(n):
    yield n
    for c in n.get("children", []):
        yield from walk(c)
    for t in n.get("tabs", []):
        yield from walk(t["node"])


def views(n):
    return [x["view"] for x in walk(n) if "view" in x]


def main():
    target = Path(sys.argv[1]).resolve()
    vqro = target/"debug/vqro"
    root = Path(tempfile.mkdtemp(prefix="pws", dir="/tmp"))
    core, client, checks = None, None, []
    try:
        for name in ("home", "state", "run", "ext", "a", "b"):
            (root/name).mkdir()
        install_extensions(REPO / 'extensions', root / 'ext',
                           include=('*.py', 'pi_bridge/**', 'pi_accounts/**', 'tasking_tools/**'))
        (root/"ext/defaults.json").write_text(json.dumps({"version": 1, "extensions": [
            {"name": n, "argv": [python(), str(root/"ext"/(n+".py"))]} for n in EXTENSIONS]}))
        env = {"HOME": str(root/"home"), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
               "VQRO_STATE_DIR": str(root/"state"), "VQRO_SOCKET": str(root/"p.sock"), "VQRO_EXTENSIONS_DIR": str(root/"ext"),
               "XDG_RUNTIME_DIR": str(root/"run"), "XDG_STATE_HOME": str(root/"state"), "XDG_CONFIG_HOME": str(root/"home"),
               "HC_SOCKET": str(root/"h.sock"), "HC_SESSION": "e2e-workspace-tabs", "VQRO_HERDR": '["/bin/false"]'}
        with (root/"serve.log").open("w") as log:
            core = subprocess.Popen([str(vqro), "serve", "--fake", "--safe"], env=env, cwd=root, stdout=log, stderr=subprocess.STDOUT)
        wait(lambda: (root/"p.sock").exists(), "core socket")
        client = Client(env["VQRO_SOCKET"])
        # This fixture supplies its own layouts; disable bootstrap before enabling extensions.
        client.call("workspace.apply", {"ops": [{"op": "set", "key": "doc/settings/workspaces", "value": {"open_shell_when_empty": False}}]})
        client.call("command.invoke", {"name": "vqro.safe_mode", "args": {"on": False}})
        snap = lambda: client.call("workspace.snapshot")
        wait(lambda: {"tabs.open", "workspaces.open", "workspaces.switch", "sidebar.tab"} <= {c["name"] for c in client.call("command.list")["commands"]},
             "extension commands")

        def entry(key):
            e = client.call("workspace.get", {"key": key})
            return e["value"] if e else None

        def active():
            return entry("workspace/active")["layout"]

        def tabs_of(layout):
            return next(n for n in walk(entry(f"layout/{layout}")) if "tabs" in n)["tabs"]

        def resources():
            return {r["id"]: r for r in snap()["resources"]}

        recovery = wait(lambda: client.call("workspace.get", {"key": "view/tabs-empty"}), "tabs recovery view contributed at startup")
        assert recovery["value"]["owner"] == "tabs" and recovery["value"]["kind"] == "panel", recovery
        checks.append("concrete tabs recovery view exists at startup, before any workspace move")
        a, b = str(root/"a"), str(root/"b")
        # Before any workspace: an ordinary tab lands in main.
        client.run("tabs.open")
        assert active() == "main"
        client.run("workspaces.add", text=a)
        client.run("workspaces.add", text=b)
        client.run("workspaces.open", path=a)
        la = active()
        assert la.startswith("ws-") and len(tabs_of(la)) == 1, la
        assert entry(f"doc/layout/{la}") == {"cwd": a, "title": "a"}
        rid = entry("view/"+views(tabs_of(la)[0]["node"])[0])["resource"]
        assert resources()[rid]["cwd"] == a, resources()[rid]
        checks.append("workspace a: own layout, one shell in its folder")
        client.run("tabs.open")
        assert len(tabs_of(la)) == 2
        new = entry("view/"+views(tabs_of(la)[1]["node"])[0])["resource"]
        assert resources()[new]["cwd"] == a
        assert len(tabs_of("main")) == 1
        checks.append("new tab in workspace a spawned in a; main untouched")
        client.run("workspaces.open", path=b)
        lb = active()
        assert lb != la and len(tabs_of(lb)) == 1
        count = len(resources())
        client.run("workspaces.open", path=a)
        assert active() == la and len(tabs_of(la)) == 2 and len(resources()) == count
        checks.append("workspace b separate; switching back to a restores its two tabs without spawning")
        # D24: the switch is the invoker's change; default undo takes it back.
        last = client.call("workspace.history", {"limit": 1})["txns"][0]
        assert last.get("principal") == "owner" and last.get("initiator") == "owner" and last["actor"] == "extension:workspaces", last
        assert last["author"].startswith("client:"), last
        client.run("vqro.revert")
        assert active() == lb, active()
        checks.append("switch attributed to the invoker (D24) and undone by default undo")
        # Sidebar: the workspace row holds its tabs.
        def sidebar_row(prefix):
            def find(rows):
                for r in rows:
                    if r.get("id", "").startswith(prefix):
                        return r
                    hit = find(r.get("children", []))
                    if hit:
                        return hit
            return find((snap().get("live", {}).get("sidebar") or {}).get("items", []))
        ws_a = wait(lambda: (lambda r: r if r and sum(1 for c in r.get("children", []) if c["id"].startswith("tab:")) == 2 else None)(sidebar_row("ws:"+a)), "sidebar tabs under workspace a")
        tab = next(c for c in ws_a["children"] if c["id"] == f"tab:{la}:0")
        client.run(tab["command"], **tab["args"])
        assert active() == la and next(n for n in walk(entry(f"layout/{la}")) if "tabs" in n)["active"] == 0
        checks.append("sidebar lists a's tabs; clicking one switches to it")
        # Cross-workspace movement uses real multi-key CAS/history/revert, not show then close.
        def group_path(node, path=None):
            path = [] if path is None else path
            if "tabs" in node:
                return path
            for i, child in enumerate(node.get("children", [])):
                found = group_path(child, path + [i])
                if found is not None:
                    return found
            return None

        def at(node, path):
            for i in path:
                node = node["children"][i] if "children" in node else node["tabs"][i]["node"]
            return node

        source_key, dest_key = "layout/" + la, "layout/" + lb
        source = entry(source_key)
        path = group_path(source)
        group = at(source, path)
        # A complete split/multi-view tab moves unchanged; duplicate references elsewhere remain.
        group["tabs"][0]["node"] = {"split": "h", "sizes": [1, 2], "children": [
            group["tabs"][0]["node"], copy.deepcopy(group["tabs"][1]["node"])]}
        group["active"] = 1
        client.call("workspace.apply", {"ops": [{"op": "set", "key": source_key, "value": source}]})
        before_source, before_dest = entry(source_key), entry(dest_key)
        resource_ids = set(resources())
        before_active = active()
        for whole_group in (False, True):
            before = snap()["entries"]
            args = {"destination": lb, "destination_version": before[dest_key]["version"], "group": whole_group,
                    "context": {"layout": la, "layout_version": before[source_key]["version"], "tab_path": path, "tab_index": 0}}
            moved = client.run("tabs.move_to_workspace", **args)
            assert active() == before_active and set(resources()) == resource_ids
            last = next(t for t in client.call("workspace.history", {"limit": 20})["txns"] if t["id"] == moved["txn"])
            assert {c["key"] for c in last["changes"]} == {source_key, dest_key}, last
            assert client.call("workspace.get", {"key": "view/tabs-empty"}) == recovery, "move never rewrites recovery declaration"
            assert last["principal"] == "owner" and last["actor"] == "extension:tabs", last
            dest_tabs = next(n for n in walk(entry(dest_key)) if "tabs" in n)
            expected = at(before_source, path) if whole_group else at(before_source, path)["tabs"][0]["node"]
            assert dest_tabs["tabs"][-1]["node"] == expected
            if whole_group:
                assert at(entry(source_key), path)["tabs"][0]["node"] == {"view": "tabs-empty"}
            client.run("vqro.revert")
            assert entry(source_key) == before_source and entry(dest_key) == before_dest
            assert client.call("workspace.get", {"key": "view/tabs-empty"}) == recovery, "one Undo preserves startup recovery view"
            stale = client.call("command.invoke", {"name": "tabs.move_to_workspace", "args": args}, ok=False)
            assert stale["error"]["data"]["kind"] == "conflict", stale
            assert entry(source_key) == before_source and entry(dest_key) == before_dest
        checks.append("atomic multi-view tab and whole group moves: both layouts CAS-guarded, owner-attributed single Undo, stale selection rejected, no execution effects")
        # Easy groups use the same public trees, CAS and actual single-step Undo.
        panels = ["group-one", "group-dest", "group-three"]
        easy = {"tabs": [{"title": "one", "node": {"view": panels[0]}},
                         {"title": "destination", "node": {"tabs": [
                             {"title": "dest", "node": {"view": panels[1]}}], "active": 0}},
                         {"title": "three", "node": {"view": panels[2]}}], "active": 0}
        client.call("workspace.apply", {"ops": [
            *[{"op": "set", "key": "view/" + view, "value": {"kind": "panel", "title": view}}
              for view in panels],
            {"op": "set", "key": "layout/groups", "value": easy}]})
        group_entry = client.call("workspace.get", {"key": "layout/groups"})
        made = client.run("panes.make_group", context={"layout": "groups", "layout_version": group_entry["version"],
                                                      "path": [0], "view": panels[0]})
        assert entry("layout/groups")["tabs"][0]["node"] == {
            "tabs": [{"title": panels[0], "node": {"view": panels[0]}}], "active": 0}
        assert made["client"]["focus"] == {"view": panels[0]} and set(resources()) == resource_ids
        client.run("vqro.revert")
        assert entry("layout/groups") == easy
        group_entry = client.call("workspace.get", {"key": "layout/groups"})
        args = {"destination": "groups", "destination_path": [1], "destination_version": group_entry["version"],
                "context": {"layout": "groups", "layout_version": group_entry["version"],
                            "tab_path": [], "tab_index": 0, "view": panels[0]}}
        moved = client.run("tabs.move_to_group", **args)
        actual = entry("layout/groups")
        assert [t["title"] for t in actual["tabs"]] == ["destination", "three"]
        assert actual["tabs"][0]["node"]["tabs"][-1] == easy["tabs"][0], actual
        assert actual["tabs"][0]["node"]["active"] == 1 and actual["active"] == 0
        last = next(t for t in client.call("workspace.history", {"limit": 20})["txns"] if t["id"] == moved["txn"])
        assert {c["key"] for c in last["changes"]} == {"layout/groups"}, last
        assert last["principal"] == "owner" and last["actor"] == "extension:tabs", last
        client.run("vqro.revert")
        assert entry("layout/groups") == easy and set(resources()) == resource_ids
        stale = client.call("command.invoke", {"name": "tabs.move_to_group", "args": args}, ok=False)
        assert stale["error"]["data"]["kind"] == "conflict" and "select again; nothing moved" in stale["error"]["message"], stale
        assert entry("layout/groups") == easy
        checks.append("easy groups: no-spawn pane wrapping, original-tree shifted-path move, one-key owner-attributed Undo, stale source/target refusal")
        # Workspaces off: tabs still work on main, the sidebar lists every layout.
        client.run("vqro.extension.disable", name="workspaces")
        wait(lambda: not snap()["extensions"]["workspaces"]["running"], "workspaces stopped")
        # main is listed either way; without workspace data the workspaces' layouts join it.
        wait(lambda: sidebar_row(f"layout:{la}") and sidebar_row(f"layout:{lb}"), "sidebar layouts without workspaces")
        main_row = sidebar_row("layout:main")
        client.run(main_row["command"], **main_row["args"])
        assert active() == "main"
        client.run("tabs.open")
        assert len(tabs_of("main")) == 2
        newest = entry("view/"+views(tabs_of("main")[1]["node"])[0])["resource"]
        assert resources()[newest].get("cwd") in (None, ""), resources()[newest]
        checks.append("workspaces disabled: tabs work on main; sidebar lists all layouts")
        assert all(r.get("state") == "live" for r in resources().values()), "nothing was killed"
        print(json.dumps({"result": "pass", "checks": checks}, indent=2))
    finally:
        if client:
            try:
                client.call("core.shutdown")
            except Exception:
                pass
            client.close()
        if core:
            try:
                core.wait(timeout=10)
            except subprocess.TimeoutExpired:
                core.terminate(); core.wait(timeout=5)
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
