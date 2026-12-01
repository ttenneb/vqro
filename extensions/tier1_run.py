#!/usr/bin/env python3
"""tier1 wrapper: the first program in a tier-1 agent's terminal (see tier1.py).

It learns the terminal's own resource id, which a launcher can only know after the spawn, then execs the runtime
with `VQRO_AGENT` set:
1. find this terminal: the resource named `<runtime>-<VQRO_TIER1_LAUNCH>` (the launcher chose that name);
2. wait for `doc/agents/terminals/<rN>` carrying this launch nonce, and for the plugin's receive grant
   (restore only: the declaration suffices for native observations; inbox authority remains default-denied);
3. exec the runtime argv given after `--`.

Everything is bounded (10 s). On any problem the runtime still starts, without `VQRO_AGENT`, so its plugin stays
inert, and one line says why: the human is never blocked. Stdlib only; no state is kept.
"""
import json
import os
import subprocess
import sys
import time

from vqro_transport import connect_endpoint

DEADLINE_S = 10


class Core:
    def __init__(self, path):
        self.sock = connect_endpoint(path, timeout=3)
        self.file = self.sock.makefile("rw", encoding="utf-8")
        self.next = 0
        principal = os.environ.get("VQRO_PRINCIPAL")
        hello = {"client": "vqro-tier1-run", **({"identity": {"kind": "principal", "principal": principal}} if principal else {})}
        self.call("hello", hello)

    def call(self, method, params):
        self.next += 1
        self.file.write(json.dumps({"jsonrpc": "2.0", "id": self.next, "method": method, "params": params}) + "\n")
        self.file.flush()
        while True:
            line = self.file.readline()
            if not line:
                raise OSError("core closed the connection")
            row = json.loads(line)
            if row.get("id") == self.next:
                if "error" in row:
                    raise OSError(row["error"].get("message", "error"))
                return row.get("result")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def resolve(core, nonce, *, require_grant=True):
    """Resolve this new terminal's nonce; restore can report natively without inbox authority."""
    rid = None
    end = time.monotonic() + DEADLINE_S
    while time.monotonic() < end:
        if rid is None:
            rows = core.call("resource.list", {}).get("resources", [])
            rid = next((r["id"] for r in rows if isinstance(r.get("name"), str) and r["name"].endswith("-" + nonce)), None)
        if rid is not None:
            declared = core.call("workspace.get", {"key": "doc/agents/terminals/" + rid})
            granted = not require_grant or core.call("workspace.get", {"key": "doc/agents/grants/tier1-" + rid})
            if declared and (declared.get("value") or {}).get("launch") == nonce and granted:
                return rid
        time.sleep(0.1)
    return None


def main(argv):
    if "--" not in argv or argv.index("--") == len(argv) - 1:
        print("usage: tier1_run.py -- <runtime argv>", file=sys.stderr)
        return 2
    command = argv[argv.index("--") + 1:]
    env = dict(os.environ)
    env.pop("VQRO_ACCOUNT", None)  # internal nonsecret launch fact is already recorded in the declaration
    env.pop("VQRO_AGENT", None)  # never inherit an old endpoint when a new terminal cannot be resolved
    nonce, path = env.pop("VQRO_TIER1_LAUNCH", None), env.get("VQRO_SOCKET")
    restoring = env.pop('VQRO_TIER1_RESTORE', None) == '1'
    why = None
    if not nonce or not path:
        why = "no launch nonce or core endpoint"
    else:
        try:
            core = Core(path)
            try:
                rid = resolve(core, nonce, require_grant=not restoring)
            finally:
                core.close()
            if rid:
                env["VQRO_AGENT"] = rid
            else:
                why = "this terminal's agent declaration was not recorded within 10 s"
        except (OSError, ValueError) as error:
            why = f"core unavailable ({error})"
    if why:
        print(f"vqro tier1: starting {command[0]} without its inbox plugin: {why}.", file=sys.stderr, flush=True)
    try:
        # Windows execvpe forwards raw strings to CRT, unlike Popen's argv
        # encoding. Keep the explicit executable and POSIX argv unchanged.
        encoded = [subprocess.list2cmdline([argument]) for argument in command] if os.name == 'nt' else command
        os.execvpe(command[0], encoded, env)
    except OSError as error:
        print(f"vqro tier1: cannot start {command[0]}: {error}", file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
