#!/usr/bin/env python3
"""Inert framed hc namesake: native pids deliberately collide with the test host.

No hc, ssh, terminal, filesystem probe or native process effects are performed.
"""
import json
import struct
import sys

inp, out = sys.stdin.buffer, sys.stdout.buffer
pid = int(sys.argv[1])


def exact(size):
    data = b""
    while len(data) < size:
        part = inp.read(size - len(data))
        if not part:
            raise EOFError
        data += part
    return data


def send(channel, payload):
    wire = json.dumps(payload).encode()
    out.write(struct.pack("<IBI", channel, 0, len(wire)) + wire)
    out.flush()


def terminal(address):
    return {"address": address, "created_ms": 7, "state": "live", "pid": pid, "keep": True,
            "foreground": {"pid": pid + 1000, "argv": ["editor"]}}


json.loads(inp.readline())
out.write(b'{"jsonrpc":"2.0","id":0,"result":{"framed":true,"core":{"id":"stable-remote-core"},"version":"fixture"}}\n')
out.flush()
try:
    channel, kind, size = struct.unpack("<IBI", exact(9))
    request = json.loads(exact(size))
    assert channel == 0 and request["method"] == "events.subscribe"
    send(0, {"jsonrpc": "2.0", "id": request["id"], "result": {"channel": 1, "seq": 1, "terminals": [terminal("t1")]}})
    event = {"method": "event", "params": {"seq": 2, "type": "created", "terminal": "t2", "data": terminal("t2")}}
    wire = (json.dumps(event) + "\n").encode()
    out.write(struct.pack("<IBI", 1, 0, len(wire)) + wire)
    out.flush()
    while True:
        channel, kind, size = struct.unpack("<IBI", exact(9))
        exact(size)
except EOFError:
    pass
