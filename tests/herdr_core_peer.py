"""Minimal bounded private vqro-core peer for the installed provider Unit suite.

Only hello/register/sync and the explicitly issued test requests; no real core,
backend discovery, workspace policy, retry, auto-start, or terminal execution.
"""
import json
import socket
import time


class CorePeer:
    MAX_RECORD = 1024 * 1024

    def __init__(self, path):
        self.deadline = time.monotonic() + 60
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.settimeout(20)  # Hang guard, not a performance assertion.
        self.listener.bind(str(path))
        self.listener.listen(2)
        self.connection = self.reader = None
        self.backlog = []

    def remaining(self):
        seconds = self.deadline - time.monotonic()
        if seconds <= 0:
            raise AssertionError('private provider contract hang guard expired')
        return min(20, seconds)

    def accept(self):
        self.listener.settimeout(self.remaining())
        self.connection, _ = self.listener.accept()
        self.connection.settimeout(20)
        self.reader = self.connection.makefile('rb')

    def disconnect(self):
        if self.reader is not None:
            self.reader.close()
            self.reader = None
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def close(self):
        self.disconnect()
        self.listener.close()

    def read(self):
        self.connection.settimeout(self.remaining())
        line = self.reader.readline(self.MAX_RECORD + 1)
        if not line.endswith(b'\n') or len(line) > self.MAX_RECORD:
            raise AssertionError('provider disconnected or exceeded bounded JSON record')
        value = json.loads(line)
        if not isinstance(value, dict):
            raise AssertionError('provider record is not an object')
        return value

    def send(self, value):
        self.connection.settimeout(self.remaining())
        wire = json.dumps(value, allow_nan=False).encode()+b'\n'
        if len(wire) > self.MAX_RECORD:
            raise AssertionError('fixture request exceeds record bound')
        self.connection.sendall(wire)

    def reply(self, request, result):
        self.send({'jsonrpc': '2.0', 'id': request['id'], 'result': result})

    def until(self, predicate):
        for i, value in enumerate(self.backlog):
            if predicate(value):
                return self.backlog.pop(i)
        for _ in range(100):
            value = self.read()
            if predicate(value):
                return value
            if len(self.backlog) >= 100:
                raise AssertionError('provider fixture backlog bound exceeded')
            self.backlog.append(value)
        raise AssertionError('provider fixture message bound exceeded')
