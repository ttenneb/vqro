"""Minimal bounded private vqro-core peer for the installed provider Unit suite.

Only hello/register/sync and the explicitly issued test requests; no real core,
backend discovery, workspace policy, retry, auto-start, or terminal execution.
"""
import json
import os
from pathlib import Path
import signal
import socket
import tempfile
import time


def suite_arena():
    """Named files stay under the surviving Unit runner's private HOME custody."""
    home = Path(os.environ.get('HOME', ''))
    if not home.is_absolute() or not home.is_dir():
        raise ValueError('an absolute existing Unit-owned HOME is required; no system-temp fallback')
    return tempfile.TemporaryDirectory(prefix='h', dir=home)


def checked_socket_path(root, name):
    root = Path(root)
    if not root.is_absolute() or Path(name).name != name or name in ('', '.', '..'):
        raise ValueError('private Unit socket must be a leaf under the owned absolute arena')
    path = root/name
    size = len(os.fsencode(path))
    if size >= 103:
        raise ValueError(f'private Unit socket path must be under 103 bytes (got {size}); shorten the Unit-owned root')
    return path


def stop_owned_group(process, *, grace=1, forced=5):
    """Stop our separately created group, not just its leader.

    Caller retains the unreaped Popen leader through group signaling (or otherwise
    retains a known live owned member). No real signal is sent after leader reap;
    later checks only observe group emptiness. Never infer group exit from leader exit.
    """
    pgid = process.pid
    if pgid <= 1 or pgid == os.getpgrp():
        raise AssertionError('refusing to signal the caller or an invalid process group')
    if process.stdin is not None:
        process.stdin.close()

    def signal_group(sig):
        try:
            os.killpg(pgid, sig)
            return True
        except ProcessLookupError:
            return False

    # Keep the leader unreaped through TERM AND any escalation: its PID cannot
    # be reused for another group while we still have real signals to send.
    present = signal_group(signal.SIGTERM)
    deadline = time.monotonic() + grace
    while present:
        present = signal_group(0)
        remaining = deadline - time.monotonic()
        if not present or remaining <= 0:
            break
        time.sleep(min(0.01, remaining))
    if present:
        signal_group(signal.SIGKILL)
    process.wait(timeout=forced)
    # Only observations after reaping: never escalate against a reused identity.
    deadline = time.monotonic() + forced
    while signal_group(0):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError('owned process group did not become empty after SIGKILL')
        time.sleep(min(0.01, remaining))  # Pace observation; ESRCH is the exit oracle.


class CorePeer:
    MAX_RECORD = 1024 * 1024

    def __init__(self, path):
        path = checked_socket_path(Path(path).parent, Path(path).name)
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
