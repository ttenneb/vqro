#!/usr/bin/env python3
"""Opt-in synthetic workload for examples/core_rss_probe.rs (stdlib, private root only).

Usage: python3 tests/core_rss_workload.py PROBE NEW_ROOT [--rounds 2000] [--arena-max 2]
The probe is built separately; no live endpoint, profiles, transcripts or inherited Herdr env.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import time


class Client:
    def __init__(self, reader, writer):
        self.reader, self.writer, self.next_id = reader, writer, 0

    @classmethod
    async def connect(cls, endpoint, limit=80 * 1024 * 1024):
        reader, writer = await asyncio.open_unix_connection(str(endpoint), limit=limit)
        client = cls(reader, writer)
        await client.call("hello", {"client": "synthetic-rss"})
        return client

    async def call(self, method, params):
        self.next_id += 1
        record = {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params}
        self.writer.write(json.dumps(record, separators=(",", ":")).encode() + b"\n")
        await self.writer.drain()
        while True:
            line = await asyncio.wait_for(self.reader.readline(), 120)
            if not line:
                raise RuntimeError("connection closed")
            reply = json.loads(line)
            if reply.get("id") == self.next_id:
                if "error" in reply:
                    raise RuntimeError(reply["error"])
                return reply["result"]

    async def close(self):
        self.writer.close()
        await self.writer.wait_closed()


async def run(args):
    root = args.root.resolve()
    root.mkdir(mode=0o700)  # Refuse existing roots, even if they look disposable.
    for name in ("home", "state", "extensions", "runtime"):
        (root / name).mkdir(mode=0o700)
    endpoint = root / "core.sock"
    if len(str(endpoint).encode()) >= 103:
        raise ValueError("private endpoint too long")
    env = {"HOME": str(root / "home"), "PATH": os.environ["PATH"],
           "XDG_RUNTIME_DIR": str(root / "runtime"), "HC_SOCKET": str(root / "h.sock"),
           "HC_SESSION": "rss-fixture", "VQRO_HERDR": '["/bin/false"]',
           "VQRO_STATE_DIR": str(root / "state"), "VQRO_SOCKET": str(endpoint),
           "VQRO_EXTENSIONS_DIR": str(root / "extensions")}
    if args.arena_max:
        env["MALLOC_ARENA_MAX"] = str(args.arena_max)
    events = []
    start = time.monotonic()

    def mark(phase, **facts):
        row = {"seconds": time.monotonic() - start, "phase": phase, **facts}
        events.append(row)
        (root / "phases.json").write_text(json.dumps(events, indent=2) + "\n")
        print(json.dumps(row), flush=True)

    with (root / "samples.jsonl").open("w") as samples, (root / "stderr").open("w") as errors:
        proc = subprocess.Popen([str(args.probe.resolve())], env=env, stdout=samples, stderr=errors)
        clients, drains = [], []
        cpu_task = None
        try:
            for _ in range(200):
                if endpoint.exists():
                    break
                if proc.poll() is not None:
                    raise RuntimeError("probe exited during startup")
                await asyncio.sleep(0.05)
            control = await Client.connect(endpoint)
            clients.append(control)
            mark("baseline", pid=proc.pid, arena_max=args.arena_max, rounds=args.rounds,
                 subscribers=args.subscribers, panel_subscribers=args.panel_subscribers)
            # Observe only this fixture's child process, identically for before/after binaries.
            async def sample_cpu():
                ticks=os.sysconf("SC_CLK_TCK")
                with (root / "cpu.jsonl").open("w") as output:
                    while True:
                        try:
                            fields=Path(f"/proc/{proc.pid}/stat").read_text().rsplit(")",1)[1].split()
                        except FileNotFoundError:
                            return
                        output.write(json.dumps({"seconds":time.monotonic()-start,
                            "core_cpu_seconds":(int(fields[11])+int(fields[12]))/ticks})+"\n")
                        output.flush()
                        await asyncio.sleep(2)
            cpu_task=asyncio.create_task(sample_cpu())
            await asyncio.sleep(6)
            # UI-like panel readers plus entries-only extensions; optional stalled readers.
            async def drain(client):
                count = 0
                while await client.reader.readline():
                    count += 1
                return count

            slow = None
            for index in range(args.subscribers):
                stalled=index >= args.subscribers-args.slow_subscribers
                sub = await Client.connect(endpoint, limit=64 * 1024 if stalled else 80 * 1024 * 1024)
                clients.append(sub)
                await sub.call("events.subscribe", {} if index<args.panel_subscribers else {"types":["entries"]})
                if stalled:
                    slow = sub
                else:
                    drains.append(asyncio.create_task(drain(sub)))
            publishers = [await Client.connect(endpoint) for _ in range(args.panes)]
            clients.extend(publishers)
            # Many distinct structured items, not one giant string: exercise Value/map allocations.
            items = [{"type": "text", "text": f"synthetic paragraph {i:04}: " + "x" * args.text_width,
                      "style": "dim"} for i in range(args.items)]
            content = {"items": items, "title": "Synthetic panel", "revision": 0}
            encoded = len(json.dumps(content, separators=(",", ":")).encode())
            if not 940 * 1024 <= encoded <= 980 * 1024:
                raise ValueError(f"panel should be near 960 KiB, got {encoded}")
            mark("publish", panel_encoded=encoded, panes=args.panes)
            for round_number in range(args.rounds):
                content["revision"] = round_number
                # Content is the same size; only a few bytes change each publish.
                async def publish_one(index, publisher):
                    await publisher.call("view.publish", {"view": f"agent-fixture-{index}", "content": content})
                if args.concurrent:
                    await asyncio.gather(*(publish_one(i, p) for i, p in enumerate(publishers)))
                else:
                    for index, publisher in enumerate(publishers):
                        await publish_one(index, publisher)
                if round_number % args.txn_every == 0:
                    await control.call("workspace.apply", {"ops": [{"op": "set", "key": "doc/fixture",
                        "value": {"revision": round_number, "padding": "t" * (64 * 1024)}}]})
                if round_number % args.snapshot_every == 0:
                    snapshot = await control.call("workspace.snapshot", {})
                    assert len(snapshot["live"]) == args.panes
                    del snapshot
                if round_number % 100 == 0:
                    mark("progress", rounds=round_number + 1, publications=(round_number + 1) * args.panes)
                if args.interval:
                    await asyncio.sleep(args.interval)
            mark("idle_live", publications=args.rounds * args.panes)
            await asyncio.sleep(10)
            history = await control.call("workspace.history", {"limit": 500})
            mark("history", transactions=len(history["txns"]), encoded=len(json.dumps(history, separators=(",", ":"))))
            del history
            for publisher in publishers:
                await publisher.close()
                clients.remove(publisher)
            mark("publishers_closed")
            await asyncio.sleep(8)
            # Consume the stalled reader after the run: EOF demonstrates explicit overflow disconnect.
            if slow is not None:
                slow_bytes = len(await asyncio.wait_for(slow.reader.read(), 5))
                mark("slow_reader_eof", buffered_bytes=slow_bytes)
            for sub in clients[1:]:
                await sub.close()
            clients = [control]
            await asyncio.gather(*drains)
            # Evict replay contents through the existing record-count horizon, not a private hook.
            mark("evict_replay")
            for index in range(10_010):
                await control.call("ui.notify", {"text": f"synthetic replay eviction {index}"})
            mark("idle_cleared")
            await asyncio.sleep(8)
            (root / "state" / "probe-trim").touch()
            mark("trim_requested")
            await asyncio.sleep(8)
            await control.call("core.shutdown", {})
            mark("complete")
        finally:
            for client in clients:
                try:
                    await client.close()
                except (OSError, RuntimeError):
                    pass
            for task in drains:
                task.cancel()
            if cpu_task is not None:
                cpu_task.cancel()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("probe", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("--rounds", type=int, default=2000)
    parser.add_argument("--panes", type=int, default=8)
    parser.add_argument("--arena-max", type=int)
    parser.add_argument("--subscribers", type=int, default=3)
    parser.add_argument("--panel-subscribers", type=int, default=3)
    parser.add_argument("--slow-subscribers", type=int, choices=(0,1), default=1)
    parser.add_argument("--items", type=int, default=1500)
    parser.add_argument("--text-width", type=int, default=580)
    parser.add_argument("--txn-every", type=int, default=8)
    parser.add_argument("--snapshot-every", type=int, default=20)
    parser.add_argument("--interval", type=float, default=0)
    parser.add_argument("--concurrent", action="store_true", help="publish all panes together each round")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
