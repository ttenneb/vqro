"""Replay core-produced registration/effect records through the actual provider SDK.

Only transport/correlation ids are supplied by this offline fixture. Provider.connect,
generation activation, method validation and the effect handler are the real SDK code.
"""
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "extensions"))
import vqro_provider as sdk


async def check(rows):
    reader = asyncio.StreamReader()
    done = asyncio.Event()
    responses = []
    calls = []

    class Writer:
        def __init__(self):
            self.buffer = b""
            self.closed = False
            self.transport = self

        def write(self, data):
            self.buffer += data
            while b"\n" in self.buffer:
                line, self.buffer = self.buffer.split(b"\n", 1)
                message = json.loads(line)
                if message.get("method") == "hello":
                    reader.feed_data((json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {}}) + "\n").encode())
                elif message.get("method") == "provider.register":
                    for row in rows:
                        row = dict(row)
                        if isinstance(row.get("result"), dict) and "generation" in row["result"]:
                            row["id"] = message["id"]  # correlate, never reorder
                        reader.feed_data((json.dumps(row) + "\n").encode())
                elif "method" not in message:
                    responses.append(message)
                    done.set()

        async def drain(self):
            await asyncio.sleep(0)

        def close(self):
            if not self.closed:
                self.closed = True
                reader.feed_eof()

        async def wait_closed(self):
            pass

        def is_closing(self):
            return self.closed

        def get_write_buffer_size(self):
            return 0

        def abort(self):
            self.close()

    writer = Writer()

    async def endpoint(_, **_options):
        return reader, writer

    sdk.open_endpoint = endpoint
    provider = sdk.Provider("wire", "wire-instance", {"terminal.spawn": {"env": True}})

    @provider.effect("terminal.spawn")
    async def spawn(effect, args):
        calls.append(effect.id)
        return {"outcome": "observed", "data": {"facts": {"ref": "f1", "incarnation": "birth", "kind": "terminal", "state": "live"}}}

    try:
        await asyncio.wait_for(provider.connect("offline-fixture"), 2)
        await asyncio.wait_for(done.wait(), 2)
        assert len(calls) == 1, ("SDK did not execute exactly once", calls, responses)
        assert len(responses) == 1 and responses[0].get("result", {}).get("outcome") == "observed", responses
    finally:
        await provider.close()


asyncio.run(check([json.loads(line) for line in sys.stdin if line.strip()]))
