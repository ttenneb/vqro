#!/usr/bin/env python3
"""Real private core: Stack conversion/moves have one owner-attributed transaction and exact Undo.

Usage: e2e_stack_groups.py <cargo target dir>. Startup and extension readiness use facts/events,
not sleeps. Only the tabs extension and in-memory fake backend run; no live sessions are contacted.
"""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from e2e_workspace_tabs import Client
from extension_layout import install_extensions
from python_interpreter import python

REPO = Path(__file__).resolve().parents[1]


class EventClient(Client):
    def __init__(self, endpoint):
        self.events = threading.Condition()
        self.revision = 0
        super().__init__(endpoint)
        self.call("events.subscribe", {"types": ["entries", "command"]})

    def read(self):
        for wire in self.reader:
            row = json.loads(wire)
            if "method" not in row:
                with self.cv:
                    self.replies[row["id"]] = row
                    self.cv.notify_all()
            else:
                with self.events:
                    self.revision += 1
                    self.events.notify_all()

    def fact(self, predicate):
        while True:
            with self.events:
                revision = self.revision
            result = predicate()
            if result:
                return result
            with self.events:
                assert self.events.wait_for(lambda: self.revision != revision, 60), "fact/event barrier"


def main():
    binary = Path(sys.argv[1]).resolve() / "debug/vqro"
    with tempfile.TemporaryDirectory(prefix="vsg-", dir=os.environ.get("VQRO_TEST_TMPDIR")) as temporary:
        root = Path(temporary)
        for name in ("home", "state", "run", "ext"):
            (root / name).mkdir()
        install_extensions(REPO / "extensions", root / "ext", include=("*.py",))
        (root / "ext/defaults.json").write_text(json.dumps({"version": 1, "extensions": [
            {"name": "tabs", "argv": [python(), str(root / "ext/tabs.py")]}]}))
        env = {"HOME": str(root / "home"), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
               "VQRO_STATE_DIR": str(root / "state"), "VQRO_SOCKET": str(root / "p"),
               "VQRO_EXTENSIONS_DIR": str(root / "ext"), "XDG_RUNTIME_DIR": str(root / "run"),
               "HC_SOCKET": str(root / "h"), "HC_SESSION": "stack-groups-private", "VQRO_HERDR": '["/bin/false"]'}
        assert len(os.fsencode(env["VQRO_SOCKET"])) < 103
        core = subprocess.Popen([str(binary), "serve", "--fake"], env=env, cwd=root,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        ready = threading.Event()
        logs = []

        def read_log():
            for line in core.stdout:
                logs.append(line)
                if " listening on " in line:
                    ready.set()

        reader = threading.Thread(target=read_log, daemon=True)
        reader.start()
        client = None
        try:
            assert ready.wait(60), "core listening barrier: " + "".join(logs)
            client = EventClient(env["VQRO_SOCKET"])
            client.fact(lambda: {"tabs.convert_to_stack", "tabs.convert_to_tabs", "tabs.move_stack_child"} <= {
                c["name"] for c in client.call("command.list")["commands"] if c.get("available")})
            client.fact(lambda: client.call("workspace.get", {"key": "view/tabs-empty"}))

            def entry(name):
                return client.call("workspace.get", {"key": "layout/" + name})

            def value(name):
                return entry(name)["value"]

            def context(name, **fields):
                return dict(layout=name, layout_version=entry(name)["version"], **fields)

            def undo_exact(before, keys):
                last = client.call("workspace.history", {"limit": 1})["txns"][0]
                assert {c["key"] for c in last["changes"]} == set(keys), last
                assert last["principal"] == "owner" and last["initiator"] == "owner", last
                assert last["actor"] == "extension:tabs", last
                client.run("vqro.revert")
                assert {name: value(name) for name in before} == before

            source = {"tabs": [{"title": "A", "unknown": {"keep": 1}, "node": {"view": "a"}},
                               {"title": "B", "node": {"tabs": [{"title": "B", "node": {"view": "b"}}]}}],
                      "active": 1, "unknown": [1, 2]}
            dest = {"presentation": "stack", "id": "destination", "title": "Destination", "tabs": [
                {"id": "dest-entry", "title": "Destination", "node": {"view": "a"}, "expanded": False}]}
            client.call("workspace.apply", {"ops": [
                *[{"op": "set", "key": "view/" + name, "value": {"kind": "panel", "items": []}} for name in ("a", "b")],
                {"op": "set", "key": "layout/source", "value": source},
                {"op": "set", "key": "layout/dest", "value": dest}]})
            resources = client.call("resource.list")["resources"]

            ctx = context("source", tab_path=[])
            history = client.call("workspace.history", {"limit": 1})
            popup = client.run("tabs.migrate_to_stack")["client"]["popup"]["view"]
            assert client.call("workspace.history", {"limit": 1}) == history
            rows = client.call("workspace.snapshot")["live"][popup]["items"]
            row = next(r for r in rows if r.get("args", {}).get("_conversion_target") == ctx)
            client.run(row["command"], **dict(row["args"], context=context("dest", stack_path=[], stack_id="destination")))
            converted = value("source")
            assert converted["presentation"] == "stack" and converted["active"] == 1
            assert [e["node"] for e in converted["tabs"]] == [e["node"] for e in source["tabs"]]
            profile = converted["profiles"]["agent-view"]
            assert profile == "doc/collections/profiles/" + converted["id"]
            assert client.call("workspace.get", {"key": profile})["value"] == {
                "values": {"tools": "summary", "thinking": "hide", "history": "show"}}
            undo_exact({"source": source}, ["layout/source", profile])
            assert client.call("workspace.get", {"key": profile}) is None
            stale = client.call("command.invoke", {"name": "tabs.convert_to_stack", "args": {"context": ctx}}, ok=False)
            assert stale["error"]["data"]["kind"] == "conflict", stale
            assert value("source") == source

            client.run("tabs.convert_to_stack", context=context("source", tab_path=[]))
            converted = value("source")
            client.run("tabs.convert_to_tabs", context=context("source", stack_path=[], stack_id=converted["id"]))
            expected = copy.deepcopy(converted)
            del expected["presentation"]
            assert value("source") == expected
            undo_exact({"source": converted}, ["layout/source"])

            client.run("tabs.move_stack_child", context=context("source", stack_path=[], stack_id=converted["id"],
                       stack_entry_id=converted["tabs"][0]["id"]), destination="dest", destination_path=[],
                       destination_stack_id="destination", destination_version=entry("dest")["version"])
            assert value("dest")["tabs"][-1] == converted["tabs"][0]
            undo_exact({"source": converted, "dest": dest}, ["layout/source", "layout/dest"])
            moved = client.run("tabs.move_stack_child", context=context("source", stack_path=[], stack_id=converted["id"],
                       stack_entry_id=converted["tabs"][0]["id"], view="a", occurrence={"view": "a", "entries": [
                           {"stack_id": converted["id"], "stack_entry_id": converted["tabs"][0]["id"]}]}),
                       destination="source", destination_path=[1], destination_version=entry("source")["version"])
            assert moved["client"]["focus"] == {"view": "a", "occurrence": {"view": "a", "entries": [
                {"stack_id": converted["id"], "stack_entry_id": converted["tabs"][1]["id"]}]}}
            assert moved["client"]["reveal"] == {"occurrence": moved["client"]["focus"]["occurrence"]}
            shifted = value("source")
            assert shifted["tabs"][0]["node"]["tabs"][-1] == converted["tabs"][0]
            undo_exact({"source": converted}, ["layout/source"])
            assert client.call("resource.list")["resources"] == resources
            print("PASS: real-core conversion both directions + cross/same-layout Stack moves; exact single Undo, owner history, stale refusal, no resource effects")
        finally:
            if client:
                client.close()
            core.terminate()
            try:
                core.wait(timeout=30)
            except subprocess.TimeoutExpired:
                core.kill()
                core.wait(timeout=10)
                raise
            reader.join(5)
            core.stdout.close()
            if sys.exc_info()[0]:
                print("".join(logs), file=sys.stderr)


if __name__ == "__main__":
    main()
