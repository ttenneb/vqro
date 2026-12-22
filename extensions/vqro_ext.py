"""Tiny helper for writing vqro extensions in Python (stdlib only).

An extension connects to the core, keeps a cache of workspace entries and resources, registers
commands, and contributes entries (menu items, bindings, views) that carry `owner` so clients hide
them while the extension is off. Everything goes through the public core protocol.

    ext = Extension()

    @ext.command("hello.say", "Say hello")
    def say(args):
        return {"hi": args.get("context", {}).get("view")}

    ext.contribute({"menu/hello.say": {"where": "pane", "label": "Say hello", "command": "hello.say"}})
    ext.run()
"""
import base64
import collections
import contextlib
import copy
from vqro_extension_names import extension_backing, backing_extension_snapshot, projected_extension_key
import json
import os
import queue
import random
import socket
import sys
import threading
import time
import traceback
import unicodedata

from vqro_transport import connect_endpoint


def __getattr__(name):
    # Diagnostics are an optional SDK surface. Minimal SDK-only copies must still import normally.
    if name != "LogEmitter":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    try:
        from vqro_logs import Emitter
    except ModuleNotFoundError as error:
        if error.name in {"vqro_logs", "vqro_logs_worker"}:
            raise ImportError("LogEmitter requires installed SDK helpers vqro_logs.py and vqro_logs_worker.py") from error
        raise
    return Emitter


def _watch_lifetime():
    """Managed stdin is a lifetime pipe, never extension input or the RPC wire."""
    try:
        # The raw fd, not sys.stdin.buffer: a daemon thread blocked inside the buffered reader holds
        # its lock, and interpreter shutdown then aborts ("Fatal Python error: _enter_buffered_busy").
        while os.read(0, 4096):
            pass
    finally:
        # Exit every thread, even if startup/commands are blocked outside RPC.
        # The parent may have crashed, so no cleanup callback can be required.
        os._exit(0)


if os.environ.get("VQRO_EXTENSION_LIFETIME") == "stdin":
    threading.Thread(target=_watch_lifetime, daemon=True, name="vqro-lifetime").start()

# A reply not received by then is `timeout` (outcome indeterminate). Tests shorten it; raising it
# would only hide a slow core. Callers distinguish it from protocol/state errors (TRANSIENT).
CALL_DEADLINE = float(os.environ.get("VQRO_EXT_DEADLINE_S") or 60)
TRANSIENT = ("timeout", "overloaded")  # no answer yet / not admitted: retry later, never a crash
RESEND_SAFE = {"hello", "workspace.snapshot", "command.register", "events.subscribe", "view.publish"}
DEADLINE_METHODS = {'command.invoke', 'resource.spawn', 'resource.kill', 'resource.invoke',
                    'resource.attach', 'resource.forget', 'resource.forget_cached'}


def _resend_safe(method, params):
    """Resending cannot duplicate an effect: reads, registrations, live views, and workspace
    writes whose every op is compare-and-set (a duplicate then fails with `conflict`)."""
    if method == "hello" and isinstance(params, dict) and "observation_context" in params:
        return False  # observer attempts never reconnect/retry, even in patient mode
    if method in RESEND_SAFE:
        return True
    ops = (params or {}).get("ops") if isinstance(params, dict) else None
    return method == "workspace.apply" and bool(ops) and all(isinstance(op, dict) and op.get("expect") is not None for op in ops)


MAX_RECORD_BYTES = 64 * 1024 * 1024
STREAM_NOTES = ("stream.data", "stream.closed", "stream.gap", "stream.error")
MAX_REQUEST_BYTES = 4 * 1024 * 1024
NOTIFICATION_BYTES = 4 * 1024 * 1024
MAX_PENDING = 128


def supervision_hello(params=None):
    """Explicitly present configured supervision credentials; only core verifies their lifetime."""
    params = dict(params or {})
    if "extension" not in params and "extension_token" not in params:
        name, token = os.environ.get("VQRO_EXTENSION"), os.environ.get("VQRO_EXTENSION_TOKEN")
        if name is not None and token is not None:
            params.update(extension=name, extension_token=token)
    return params


def extension_names_hello(params=None):
    """Explicit canonical public facts; never change supervision credentials or owner identity."""
    params = dict(params or {})
    params["features"] = list(dict.fromkeys([*params.get("features", []), "extension-names@1"]))
    return params


def host_context_hello(params=None):
    """Opt in for a host-launched tool, never overriding a selected principal or explicit context."""
    params = dict(params or {})
    known = os.environ.get("VQRO_PRINCIPAL")
    if "identity" not in params and "host_context" not in params and known in (None, "undeclared"):
        token = os.environ.get("VQRO_HOST_CONTEXT")
        if token:
            params["host_context"] = token
    return params


def observation_hello(params=None):
    """Explicit pane-only proof, never inherited owner/supervisor/host identity.

    No explicit endpoint/context -> None (inert). Caller owns one 200ms total
    transport attempt and must not discover/start a core. Generic clients do not
    opt in merely because the environment contains the proof.
    """
    token = os.environ.get("VQRO_OBSERVATION_CONTEXT")
    if not token or not os.environ.get("VQRO_SOCKET"):
        return None
    params = dict(params or {})
    if any(key in params for key in ("identity", "extension", "extension_token", "host_context", "token", "bridge_token", "resume_token", "observation_context", "invocation", "on_behalf_of")):
        return None
    params["observation_context"] = token
    return params


def observation_verified(hello):
    """Require explicit support plus complete verified core provenance; never guess."""
    if not isinstance(hello, dict) or not isinstance(hello.get("provides"), list):
        return False
    binding = hello.get("observation")
    return ("ability/vqro.terminal-observation@1" in hello["provides"]
            and isinstance(binding, dict) and binding.get("verified") is True
            and all(isinstance(binding.get(key), str) and bool(binding[key])
                    for key in ("resource", "provider", "terminal_incarnation", "context_id", "epoch")))


def spawn_shell(vqro, params=None):
    """Optional observation for bundled shells; at most one native spawn.

    Only the core's explicit pre-dispatch unsupported/no-effect refusal permits
    selecting a plain shell. Never retry an uncertain or dispatched operation.
    """
    plain = dict(params or {})
    plain.pop("observation", None)
    if sys.platform == "win32":
        return vqro.call("resource.spawn", plain)  # integration release is Linux/macOS only
    try:
        return vqro.call("resource.spawn", dict(plain, observation=True))
    except VqroError as error:
        data = error.data if isinstance(error.data, dict) else {}
        if (error.kind != "unsupported" or data.get("outcome") != "rejected"
                or data.get("reason") != "observation_env_unsupported" or "effect" in data
                or plain.get("bridge") or plain.get("env")):
            raise
        return vqro.call("resource.spawn", plain)


class Vqro:
    """JSON-RPC over lines. The core may send us requests (command.invoke) and notifications."""

    def __init__(self, path, handler, *, recover_notifications=False, principal=None):
        self.principal = os.environ.get("VQRO_PRINCIPAL") if principal is None else principal
        self.endpoint = path
        self.sock = connect_endpoint(path)
        # SocketIO.readline on an unbuffered stream performs one recv per byte.
        # Only the reader uses this bounded buffer; writes stay on sendall below.
        self.file = self.sock.makefile("rb", buffering=64 * 1024)
        self.lock = threading.Lock()  # pending/reply tables only; never socket I/O
        self.send_lock = threading.Lock()
        self.next = 1
        self.waiting = {}
        self.handler = handler
        self._command_context = threading.local()
        self.notes = queue.Queue(maxsize=128)  # ordered; byte charge remains through callback execution
        self.note_lock = threading.Lock()
        self.note_bytes = 0
        # Extension opts in: its missed handler snapshots/fences cache state.
        # Raw Vqro users retain explicit disconnect rather than silently dropping events.
        self.recover_notifications = recover_notifications
        self.note_gap = None
        self.handlers = threading.BoundedSemaphore(32)
        # Attached streams: id -> sink. Stream notifications go to the sink on the reader thread, in order and
        # outside the event queue, so a busy extension can't turn stream data into an event gap. Sinks must
        # not block or call the core (the reply would wait behind them).
        self.streams = {}
        self.early, self.early_bytes = {}, 0  # notes for a stream whose attach reply is not read yet (bounded)
        self.evicted = set()  # streams whose early notes were dropped: reported as a gap when they register
        self.closed = collections.deque(maxlen=256)  # streams closed here: late notes are dropped
        self.closed_lock = threading.Lock()  # stream bookkeeping never takes the write lock
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._notes, daemon=True).start()

    def snapshot_once(self):
        """One authoritative snapshot on a separate read-only connection.

        Two-second transport budget, 64 KiB hello / 4 MiB snapshot cap, no
        startup retry, subscriptions or cache fallback. Missing endpoint is
        unsupported. The hello supplies the same connection's epoch/state root.
        """
        endpoint = getattr(self, 'endpoint', None)
        if endpoint is None:
            raise VqroError('authoritative snapshot endpoint unavailable', 'unsupported')
        end = time.monotonic() + 2.0
        def remaining():
            left = end - time.monotonic()
            if left <= 0:
                raise VqroError('authoritative snapshot deadline', 'timeout')
            return left
        sock = connect_endpoint(endpoint, timeout=remaining())
        try:
            results = []
            for ident, method, params, cap in ((1, 'hello', {'client': 'vqro-facts-read'}, 65536),
                                               (2, 'workspace.snapshot', {}, 4 * 1024 * 1024)):
                sock.settimeout(remaining())
                sock.sendall(json.dumps({'jsonrpc': '2.0', 'id': ident, 'method': method, 'params': params}).encode() + b'\n')
                wire = bytearray()
                while b'\n' not in wire:
                    sock.settimeout(remaining())
                    part = sock.recv(min(65536, cap - len(wire) + 1))
                    if not part:
                        raise VqroError('authoritative snapshot disconnected', 'disconnected')
                    wire.extend(part)
                    if len(wire) > cap:
                        raise VqroError('authoritative snapshot exceeds consumer bound', 'too_large')
                if wire.find(b'\n') != len(wire) - 1:
                    raise VqroError('unexpected authoritative reply framing', 'protocol')
                message = json.loads(wire)
                remaining()
                if not isinstance(message, dict) or type(message.get('id')) is not int or message['id'] != ident:
                    raise VqroError('unexpected authoritative reply', 'protocol')
                if 'error' in message:
                    raise VqroError('authoritative snapshot refused', 'unavailable')
                result = message.get('result')
                if not isinstance(result, dict):
                    raise VqroError('malformed authoritative snapshot', 'protocol')
                results.append(result)
            return tuple(results)
        finally:
            sock.close()

    @contextlib.contextmanager
    def _locked(self, lock=None, *, budgeted=True):
        # Both admission locks are budgeted, but socket I/O must never hold the
        # pending-table lock needed by the independent reply reader.
        lock = self.lock if lock is None else lock
        acquired = lock.acquire(timeout=self._budget_remaining()) if budgeted else lock.acquire()
        if not acquired:
            raise VqroError('request admission deadline; request not sent', 'timeout',
                            data={'outcome': 'rejected', 'sent': False, 'reason': 'callback_admission_deadline'})
        try:
            if budgeted:
                self._budget_remaining()  # lock contention may have consumed it
            yield
        finally:
            lock.release()

    def _send(self, msg, *, dispatch_guard=None):
        request = 'method' in msg
        wire = (json.dumps(msg) + "\n").encode()
        cap = MAX_REQUEST_BYTES if request else MAX_RECORD_BYTES
        if len(wire) > cap:
            raise VqroError("request exceeds 4 MiB; not sent" if request else "reply exceeds recovery envelope; handler may have already run", "too_large")
        # Do not alter the shared reader socket's timeout. Once sendall begins,
        # failure/expiry is indeterminate; it must never become a retry.
        with contextlib.ExitStack() as cut:
            # Local guard precedes the send lock: cache users already acquire cache -> send.
            # It covers the sole physical write, never the response wait or a retry.
            if dispatch_guard is not None:cut.enter_context(dispatch_guard())
            cut.enter_context(self._locked(self.send_lock, budgeted=request))
            if request:
                remaining = self._budget_remaining()
                params = msg.get('params')
                if self._budget_deadline() is not None and msg['method'] in DEADLINE_METHODS and isinstance(params, dict):
                    requested = params.get('deadline_ms', 30000)
                    if type(requested) is int and 1 <= requested <= 300000:
                        millis = int(remaining * 1000)
                        if millis < 1:
                            raise VqroError('callback budget expired before write; request not sent', 'timeout',
                                            data={'outcome': 'rejected', 'sent': False})
                        msg = dict(msg, params=dict(params, deadline_ms=min(requested, millis)))
                        wire = (json.dumps(msg) + "\n").encode()
                        if len(wire) > cap:
                            raise VqroError('request exceeds 4 MiB; not sent', 'too_large')
                self._budget_remaining()  # serialization/contention must not admit an expired write
            try:
                self.sock.sendall(wire)
            except OSError:
                if not request:
                    raise  # preserve reply transport failures; never try a second reply
                raise VqroError('transport write failed after admission; outcome indeterminate, never replay', 'disconnected',
                                data={'outcome': 'indeterminate', 'sent': True}) from None
            # An admitted write itself is outside cancellation: do not change
            # the shared reader's socket timeout. _call checks the remaining
            # budget after return, unless its reply has ALREADY been observed.
            # A begun failed/expired write without a receipt is indeterminate.

    def _budget_deadline(self):
        context = getattr(self, '_command_context', None)
        values = [getattr(context, key, None) for key in ('deadline', 'budget_deadline')]
        return min(value for value in values if value is not None) if any(value is not None for value in values) else None

    def _budget_remaining(self, *, sent=False):
        context = getattr(self, '_command_context', None)
        cancelled = any(event.is_set() for event in getattr(context, 'budget_cancel', ()))
        deadline = self._budget_deadline()
        left = None if deadline is None else deadline - time.monotonic()
        if cancelled or (left is not None and left <= 0):
            raise VqroError('callback cancelled or budget expired; ' + ('outcome indeterminate' if sent else 'request not sent'),
                            'unavailable' if cancelled else 'timeout',
                            data={'outcome': 'indeterminate' if sent else 'rejected', 'sent': sent,
                                  'reason': 'callback_cancelled' if cancelled else 'callback_budget_expired'})
        return CALL_DEADLINE if left is None else min(CALL_DEADLINE, left)

    @contextlib.contextmanager
    def budget(self, deadline, *, cancel=None):
        """Further limit this thread's RPC waits/dispatch, never extend its proof.

        deadline is local monotonic time. An optional Event cancels requests not
        yet sent; already-sent effects remain indeterminate, never replayed.
        Detached threads do not inherit this scope or any caller authority.
        """
        context = self._command_context
        previous_deadline = getattr(context, 'budget_deadline', None)
        previous_cancel = getattr(context, 'budget_cancel', ())
        context.budget_deadline = deadline if previous_deadline is None else min(previous_deadline, deadline)
        context.budget_cancel = previous_cancel + ((cancel,) if cancel is not None else ())
        try:
            yield
        finally:
            context.budget_deadline = previous_deadline
            context.budget_cancel = previous_cancel

    def call(self, method, params=None, on_result=None):
        """One request. While `patient` (extension startup), a TRANSIENT failure of a request that is
        safe to resend (reads, registrations, compare-and-set writes) is retried with jittered
        backoff (0.5 s doubling, 30 s cap) instead of raising: a slow core must not burn the crash
        budget before the extension is even up. Anything else raises as before."""
        n = 0
        while True:
            try:
                return self._call(method, params, on_result)
            except VqroError as e:
                if (self._budget_deadline() is not None or e.kind not in TRANSIENT
                        or not getattr(self, "patient", False) or not _resend_safe(method, params)):
                    raise
                n += 1
                delay = min(30.0, 0.5 * 2 ** n) * (0.5 + random.random())
                print(f"vqro: {getattr(self, 'name', 'ext')}: {method}: {e.kind} (core slow); retrying in {delay:.1f}s", file=sys.stderr, flush=True)
                time.sleep(delay)

    def guarded_call(self, method, params, guard):
        """One non-retried request; guard() is a local-only context held just through sendall.

        Guard entry may refuse before any write. A begun write failure stays indeterminate.
        Never perform I/O in the guard. The caller defines and owns its local lock ordering.
        """
        return self._call(method,params,dispatch_guard=guard)

    def _call(self, method, params=None, on_result=None, *, dispatch_guard=None):
        """`on_result(result)` runs on the reader thread as the reply arrives, before anything after it is read
        (used to register a stream's sink before its first data)."""
        timing_started = time.monotonic()
        if getattr(self, "_observation_only", False) and method not in ("hello", "terminal.observe"):
            raise VqroError("observation client permits only hello/publication", "forbidden")
        if params is None or isinstance(params, dict):
            params = dict(params or {})
            if method == "hello" and "observation_context" in params:
                self._observation_only = True
            known = None if getattr(self, "_observation_only", False) else getattr(self, "principal", os.environ.get("VQRO_PRINCIPAL"))
            if method == "hello":
                if known and known != "undeclared":
                    params.setdefault("identity", {"kind": "principal", "principal": known})
        proof = getattr(getattr(self, "_command_context", None), "invocation", None)
        if proof is not None and method in ("workspace.apply", "workspace.revert", "operational.register", "operational.apply", "command.invoke", "resource.spawn", "resource.kill", "resource.invoke", "resource.forget", "resource.forget_cached", "resource.attach") and (params is None or isinstance(params, dict)):
            params = dict(params or {})
            params.setdefault("invocation", proof)
        if method == 'command.invoke' and isinstance(params, dict):
            inherited = getattr(getattr(self, '_command_context', None), 'interaction', None)
            if inherited == 'script':
                if params.get('interaction', 'script') != 'script':
                    raise VqroError('nested command cannot downgrade script interaction; command not invoked', 'invalid',
                                    data={'outcome': 'rejected'})
                params = dict(params, interaction='script')
            if params.get('interaction') == 'script' and 'ability/vqro.command-interaction@1' not in (getattr(self, '_core_abilities', ()) or ()):
                raise VqroError('core does not support strict script interaction; command not invoked', 'unsupported',
                                data={'outcome': 'rejected', 'next': {'text': 'inspect command help; --legacy-interaction allows choosers without script safety guarantees',
                                      'argv': ['vqro', 'help', params.get('name', '')]}})
        # A nested command acts on the same window's layout as the command that runs it.
        layout = getattr(getattr(self, "_command_context", None), "layout", None)
        if layout and method == "command.invoke" and isinstance(params, dict) and isinstance(params.get("args", {}), dict) \
                and "context" not in (params.get("args") or {}):
            params = dict(params, args=dict(params.get("args") or {}, context={"layout": layout}))
        remaining = self._budget_remaining()
        if self._budget_deadline() is not None and method in DEADLINE_METHODS and isinstance(params, dict):
            requested = params.get('deadline_ms', 30000)
            if type(requested) is int and 1 <= requested <= 300000:
                millis = int(remaining * 1000)
                if millis < 1:
                    raise VqroError('callback budget expired; request not sent', 'timeout',
                                    data={'outcome': 'rejected', 'sent': False, 'reason': 'callback_budget_expired'})
                params = dict(params, deadline_ms=min(requested, millis))
        ev = threading.Event()
        with self._locked():
            if len(self.waiting) >= MAX_PENDING:
                raise VqroError("pending request limit; not sent", "overloaded")
            i = self.next
            self.next += 1
            slot = self.waiting[i] = [ev, None, on_result]
        try:
            message={"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}
            if dispatch_guard is None:self._send(message)
            else:self._send(message,dispatch_guard=dispatch_guard)
            # Receipt already observed is evidence, even if scheduling consumed
            # the remaining budget meanwhile. Otherwise the wait shares the
            # whole callback budget, not a fresh 60 seconds per nested call.
            if not ev.is_set() and not ev.wait(self._budget_remaining(sent=True)):
                raise VqroError("response deadline; outcome indeterminate, never resend automatically", "timeout")
            msg = slot[1]
            if "error" in msg:
                error = msg["error"]
                if not isinstance(error, dict):
                    raise VqroError("malformed JSON-RPC error object", "protocol", wire_error=error)
                data = error.get("data")
                kind = data.get("kind") if isinstance(data, dict) else None
                raise VqroError(error.get("message"), kind, data=data, wire_error=error)
            result = msg.get("result")
            if method == 'hello':
                abilities = result.get('provides') if isinstance(result, dict) else None
                self._core_abilities = abilities if isinstance(abilities, list) else []
            if method == "hello" and getattr(self, "_observation_only", False):
                if not observation_verified(result):
                    raise VqroError("core did not verify pane observation binding; no fallback authentication", "unsupported")
            return result
        finally:
            with self.lock:
                self.waiting.pop(i, None)
            observer = getattr(getattr(self, '_command_context', None), 'rpc_timing', None)
            if observer is not None:
                try:
                    observer(i, time.monotonic() - timing_started)
                except Exception:
                    pass  # bounded diagnostic observers cannot replace an RPC outcome

    def _queue_note(self, msg, wire_bytes):
        charge = max(64, wire_bytes)
        with self.note_lock:
            recover = getattr(self, "recover_notifications", False)
            if recover and self.note_gap is not None:
                return True  # One pending snapshot will cover this dropped prefix.
            # Reserve a small gap marker even while a maximum-size callback is active.
            limit = NOTIFICATION_BYTES - (64 if recover else 0)
            if self.note_bytes + charge <= limit:
                try:
                    self.notes.put_nowait((msg, charge))
                    self.note_bytes += charge
                    return True
                except queue.Full:
                    pass
            if not recover:
                return False
            # Keep the active callback charged; discard only callbacks not yet dispatched.
            while True:
                try:
                    _, old_charge = self.notes.get_nowait()
                    self.note_bytes -= old_charge
                except queue.Empty:
                    break
            marker = {"method": "missed", "params": {"reason": "notification_backlog"}}
            self.note_gap = marker
            self.notes.put_nowait((marker, 64))
            self.note_bytes += 64
            return True

    def _read(self):
        try:
            while True:
                line = self.file.readline(MAX_RECORD_BYTES + 1)
                if not line or len(line) > MAX_RECORD_BYTES or not self._line(json.loads(line), len(line)):
                    break
        finally:
            os._exit(0)  # core/transport failed; supervisor restarts, never replays calls

    def _line(self, msg, size):
        """Handle one message from the core on the reader thread; False ends the connection."""
        if "method" in msg:
            if size > MAX_REQUEST_BYTES:
                return False
            if "id" not in msg and msg["method"] in STREAM_NOTES:
                self._stream_note(msg["method"], msg.get("params") or {})
            elif "id" not in msg:
                if not self._queue_note(msg, size):
                    return False  # explicit disconnect/gap, never silent cache divergence
            elif self.handlers.acquire(blocking=False):
                # Anchor optional command budgets at receipt, not when the worker
                # eventually gets scheduled. This is local metadata, never wire input.
                msg['_received_at'] = time.monotonic()
                threading.Thread(target=self._request, args=(msg,), daemon=True).start()
            else:
                self._send({"jsonrpc":"2.0", "id":msg["id"], "error":{"code":-32000,"message":"handler limit; not dispatched","data":{"kind":"overloaded"}}})
            return True
        with self.lock:
            slot = self.waiting.get(msg.get("id"))
        result = msg.get("result")
        if slot is None and isinstance(result, dict) and type(result.get("stream")) is int and "initial" in result:
            # A stream attach whose caller already gave up (timeout): close it rather than leak it in the core.
            with self.closed_lock:
                self.closed.append(result["stream"])
            with self.lock:
                i, self.next = self.next, self.next + 1  # nobody waits for this reply
            self._send({"jsonrpc": "2.0", "id": i, "method": "stream.close", "params": {"stream": result["stream"]}})
            return True
        if slot is not None:
            if slot[2] is not None and isinstance(msg.get("result"), dict):
                try:
                    slot[2](msg["result"])
                except Exception:  # a broken hook must not kill the reader
                    traceback.print_exc()
            slot[1] = msg
            slot[0].set()
        return True

    def register_stream(self, stream, sink):
        """Route a stream's notes to `sink`, first replaying any that arrived before its attach reply. Runs on the
        reader thread (from an `on_result` hook), so nothing can interleave."""
        self.streams[stream] = sink
        if stream in self.evicted:  # some of its early notes were dropped: tell the sink, which reattaches
            self.evicted.discard(stream)
            self.early_bytes -= sum(len(p.get("data") or "") for _, p in self.early.pop(stream, ()))
            self._stream_note("stream.gap", {"stream": stream, "reason": {"reason": "early_overflow"}})
            return
        for method, params in self.early.pop(stream, ()):
            self.early_bytes -= len(params.get("data") or "")
            self._stream_note(method, params)

    def _stream_note(self, method, params):
        sink = self.streams.get(params.get("stream"))
        if sink is None:
            # Possibly ahead of its attach reply: keep a little (256 KiB); beyond that it is lost, and the
            # viewer sees missing records and reattaches. Notes for streams never ours are dropped this way too.
            stream, size = params.get("stream"), len(params.get("data") or "")
            with self.closed_lock:
                closed = stream in self.closed
            if closed:
                return
            if size > 256 * 1024:
                self.evicted.add(stream)
                return
            if stream in self.evicted:
                return  # already lost notes: its registration reports a gap
            while self.early and (self.early_bytes + size > 256 * 1024 or len(self.early) >= 64):
                oldest = next(iter(self.early))  # evict the oldest stream's notes, and remember it lost some
                for _, old in self.early.pop(oldest):
                    self.early_bytes -= len(old.get("data") or "")
                self.evicted.add(oldest)
                while len(self.evicted) > 256:
                    self.evicted.pop()
            self.early.setdefault(stream, []).append((method, params))
            self.early_bytes += size
            return
        try:
            if method == "stream.data":
                sink.data(base64.b64decode(params.get("data") or ""))
            elif method == "stream.error":
                sink.error(params.get("error"))
            else:
                self.streams.pop(params.get("stream"), None)
                sink.ended(method[len("stream."):], params.get("reason"))
        except Exception:
            traceback.print_exc()

    def _request(self, msg):
        try:
            self._dispatch(msg)
        finally:
            self.handlers.release()

    def defer(self, msg, delay):
        """Queue a local notification after `delay` seconds, behind every event already queued, so
        its handler sees caches those events updated. A recovery gap may discard it; the gap's own
        `missed` then reruns everything."""
        def put():
            with self.note_lock:
                self.note_bytes += 64
            self.notes.put((msg, 64))
        timer = threading.Timer(delay, put)
        timer.daemon = True
        timer.start()

    def _note(self, msg, charge):
        with self.note_lock:
            local_gap = getattr(self, "note_gap", None) is msg
            if local_gap:
                # Buffer events that arrive during snapshot acquisition. The cache
                # fences them against snapshot.seq; overflow schedules another gap.
                self.note_gap = None
        try:
            if not self._dispatch(msg) and local_gap:
                print("vqro: notification recovery failed; disconnecting rather than using a divergent cache", file=sys.stderr, flush=True)
                self.sock.shutdown(socket.SHUT_RDWR)
                return False
            return True
        finally:
            with self.note_lock:
                self.note_bytes -= charge

    def _notes(self):
        while True:
            if not self._note(*self.notes.get()):
                return  # Failed recovery closed the transport; never apply stale queued deltas.

    def _dispatch(self, msg):
        context = getattr(self, "_command_context", None)
        if context is None:
            context = self._command_context = threading.local()
        previous = getattr(context, "invocation", None)
        previous_layout = getattr(context, "layout", None)
        previous_interaction = getattr(context, 'interaction', None)
        previous_caller = getattr(context, "caller", None)
        previous_deadline = getattr(context, "deadline", None)
        previous_received_at = getattr(context, "received_at", None)
        previous_diagnostic = getattr(context, 'diagnostic', None)
        previous_budget = getattr(context, 'budget_deadline', None), getattr(context, 'budget_cancel', ())
        context.budget_deadline, context.budget_cancel = None, ()
        params = msg.get("params") or {}
        command = msg.get("method") == "command.invoke" and isinstance(params, dict)
        context.invocation = params.get("invocation") if command else None
        context.interaction = params.get('interaction') if command else None
        context.diagnostic = params.get('diagnostic') if command else None
        # The core's record of who invoked this command (D24 envelope): never read from args.
        context.caller = {k: params.get(k) for k in ("author", "actor", "principal", "initiator")} if command else None
        budget = params.get('deadline_ms') if command else None
        context.received_at = msg.get('_received_at', time.monotonic()) if command else None
        context.deadline = (context.received_at + budget / 1000
                            if type(budget) is int and 0 <= budget <= 300000 else None)
        # The layout the invoking window shows (`args.context.layout`), for nested commands and helpers.
        ctx = ((params.get("args") or {}) if command and isinstance(params.get("args"), dict) else {}).get("context")
        context.layout = ctx.get("layout") if isinstance(ctx, dict) and isinstance(ctx.get("layout"), str) else None
        try:
            try:
                result = self.handler(msg["method"], msg.get("params") or {})
                if context.interaction == 'script' and isinstance(result, dict) and isinstance(result.get('client'), dict) and result['client'].get('popup'):
                    raise VqroError('handler returned a popup in script interaction; effects unknown', 'unsupported',
                                    data={'outcome': 'indeterminate', 'result': result, 'next': {'text': 'inspect the original delivery; do not resend.'}})
                if "id" in msg:
                    reply = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
                    # Preserve result serialization/size fallback, before I/O.
                    if len((json.dumps(reply) + "\n").encode()) > MAX_RECORD_BYTES:
                        raise VqroError("reply exceeds recovery envelope; handler may have already run", "too_large")
                handled = True
            except Exception as e:  # handler or pre-I/O formatting failure only
                handled = False
                if "id" in msg:
                    fallback = "extension failed; error details unavailable"
                    try:
                        kind = getattr(e, "kind", None) or "extension"
                        metadata = getattr(e, "data", None)
                        data = dict(metadata) if isinstance(metadata, dict) else {}
                        data["kind"] = kind  # exception classification is authoritative
                        message = str(e)  # render once, still before any transport I/O
                    except Exception:
                        kind, message = "extension", fallback
                        data = {"kind": kind, "incomplete": True}
                    error = {"code": -32000, "message": message, "data": data}
                    reply = {"jsonrpc": "2.0", "id": msg["id"], "error": error}
                    # Fallback may omit a result that cannot be encoded, but cannot erase
                    # known effect uncertainty or turn it into a clean-rejection-looking error.
                    try:
                        compact_kind = kind if isinstance(kind, str) and len(kind.encode('utf-8')) <= 128 else 'extension'
                    except UnicodeError:
                        compact_kind = 'extension'
                    compact = {'kind': compact_kind, 'incomplete': True}
                    outcome = data.get('outcome')
                    if isinstance(outcome, str) and outcome in ('rejected', 'recorded', 'dispatched', 'accepted', 'observed', 'indeterminate'):
                        compact['outcome'] = outcome
                    elif 'outcome' in data:
                        compact['outcome'] = 'unknown'
                    if compact.get('outcome') not in (None, 'rejected'):
                        compact['next'] = {'text': 'inspect the original delivery; do not resend.'}
                    elif compact.get('outcome') == 'rejected':
                        compact['next'] = {'text': 'inspect usage with vqro --help'}
                    for message, details in ((message, data), (message, compact), (fallback, compact)):
                        error.update(message=message, data=details)
                        try:
                            json.dumps(reply, ensure_ascii=False, allow_nan=False).encode("utf-8")
                            if len((json.dumps(reply) + "\n").encode()) <= MAX_RECORD_BYTES:
                                break
                        except (TypeError, ValueError, OverflowError, RecursionError, UnicodeError):
                            pass
            if "id" in msg:
                # A failed/uncertain write is never a handler error and must not
                # trigger another reply, for success and error envelopes alike.
                self._send(reply)
            return handled
        finally:
            context.invocation = previous
            context.layout = previous_layout
            context.interaction = previous_interaction
            context.caller = previous_caller
            context.deadline = previous_deadline
            context.received_at = previous_received_at
            context.diagnostic = previous_diagnostic
            context.budget_deadline, context.budget_cancel = previous_budget


# Namespaces an activation's contribute() reconciles (owner-tagged entries only).
CONTRIBUTION_NAMESPACES = ("menu/", "binding/", "view/")


class VqroError(RuntimeError):
    def __init__(self, message, kind=None, *, data=None, wire_error=None):
        super().__init__(message)
        self.kind = kind
        # References to the already-decoded, MAX_RECORD_BYTES-bounded reply;
        # retain the original evidence without serializing or copying its payload.
        # Callers should treat these as read-only and avoid logging sensitive data.
        self.data = data
        self.wire_error = wire_error


def command_payload(args):
    """Opt-in semantic payload for strict commands; UI context is never authority.

    Keep context on the public SDK envelope for layout propagation. Only handlers
    which do not consume it use this copy before validating their semantic keys.
    """
    if not isinstance(args,dict) or 'context' in args and not isinstance(args['context'],dict):
        raise VqroError('command payload/context must be objects','invalid')
    return {key:value for key,value in args.items() if key!='context'}


def _extension_entry_key(extension, key):
    """Cache helpers remain usable on the existing entries-only public facades."""
    if not key.startswith("extension/"):
        return key
    header = getattr(extension, "snapshot_header", {})
    snapshot = dict(header if isinstance(header, dict) else {}, entries=extension.entries)
    info = getattr(extension, "info", {})
    return projected_extension_key(key, snapshot,
                                   isinstance(info, dict) and info.get("extension_names") == "canonical")


class Extension:
    def __init__(self, name=None, event_types=None, view_content=None, *, public_names=False):
        """event_types: only these types; None for all. view_content: optional {names, prefixes}
        allowlist for live view events. Caches follow only subscribed facts between snapshots."""
        self.name = os.environ.get("VQRO_EXTENSION", name or "ext")
        self.event_types = event_types
        self.view_content = view_content
        self.handlers = {}
        self.titles = {}
        self.inputs = {}
        self.command_metadata = {}
        self.listeners = []
        self.entries = {}
        self.resources = {}
        self.providers = {}
        self.cache_lock = threading.RLock()
        self.vqro = Vqro(os.environ["VQRO_SOCKET"], self._handle, recover_notifications=True,
                         principal=os.environ.get("VQRO_PRINCIPAL"))
        # A slow core delays startup (until run() subscribes); it must not burn the crash budget.
        # A dead connection still exits (the reader's EOF).
        self.vqro.name, self.vqro.patient = self.name, True
        hello = {"extension": self.name, "extension_token": os.environ.get("VQRO_EXTENSION_TOKEN")}
        self.info = self.vqro.call("hello", extension_names_hello(hello) if public_names else hello)
        if public_names and self.info.get("extension_names") != "canonical":
            raise VqroError("core does not support canonical extension names", "unsupported")
        self._load(self.vqro.call("workspace.snapshot"))

    @property
    def public_name(self):
        """Current public fact, separate from self.name (the authenticated backing identity)."""
        for name, facts in self.snapshot_header.get("extensions", {}).items():
            if facts.get("backing", name) == self.name:
                return name
        return self.name

    # -- setup --------------------------------------------------------------------------------

    def command(self, name, title, input=None, *, description=None, args_schema=None, examples=None, execution=None, careful=None):
        """Register a command; input hints palettes, optional metadata describes discovery.

        args_schema is a descriptive JSON Schema object, not a core argument validator.
        examples is a list of {args: object, description?: string}, never shell fragments.
        careful is one optional short impact warning (at most 512 UTF-8 bytes), not core policy.
        execution={'script': True} qualifies a handler that never opens script choosers.
        That qualification is lean discovery data; descriptive metadata is detailed-only.
        The core bounds each field and the registering extension's total metadata.
        """
        def deco(fn):
            self.handlers[name] = fn
            self.titles[name] = title
            self.inputs[name] = input
            # Also support entries-only test/public facades made with __new__.
            if not hasattr(self, "command_metadata"):
                self.command_metadata = {}
            self.command_metadata[name] = {key: value for key, value in (
                ("description", description), ("args_schema", args_schema), ("examples", examples), ("execution", execution), ("careful", careful))
                if value is not None}
            return fn
        return deco

    def on_event(self, fn):
        """Call fn(type, data) for every core event, after the caches are updated.

        fn must be safe to rerun: after a `missed` gap (or a write conflict) it is called as
        fn("missed", {...}) and should recompute from the caches. A `conflict` from its writes is
        retried that way with bounded backoff; other exceptions are logged. Neither stops other
        listeners or the extension."""
        self.listeners.append(fn)
        return fn

    def on_snapshot(self, fn):
        """Opt in to cache-continuity loss BEFORE any snapshot/cursor replacement.

        fn(metadata) must only invalidate local observations: it runs under the
        cache lock, must not perform I/O, and must not interpret snapshots as live
        transitions. metadata.resources is read-only replacement data for future
        baselines only, never evidence of a live publication. An exception aborts
        replacement rather than hiding a lost cut.
        """
        self.__dict__.setdefault('snapshot_listeners', []).append(fn)
        return fn

    def contribute(self, entries, exclusive=None):
        """Set entries (menu items, bindings, views, ...) owned by this extension; only writes changes.

        Reconciled on activation: the first call of a run is, by default, the extension's whole declared
        set, so entries it owns (`owner` = this extension) under menu/, binding/ and view/ that are not in
        the set are deleted in the same transaction. A new version that stops contributing an item leaves
        no ghost menu item or binding. Later calls only add or update. An extension that builds its
        contributions over several calls passes exclusive=False (or reconciles later with
        exclusive=True and its full set). Every write is compare-and-set; on a conflict the caches are
        reloaded and the whole set is recomputed and retried. Entries owned by others are never touched.
        """
        if exclusive is None:
            exclusive = not getattr(self, "_contributed", False)
        self._contributed = True
        wanted = {key: dict(value, owner=self.name) for key, value in entries.items()}

        def attempt():
            with self.cache_lock:
                ops = [{"op": "set", "key": key, "value": value, "expect": self.version(key)}
                       for key, value in wanted.items() if self.value(key) != value]
                if exclusive:
                    ops += [{"op": "delete", "key": key, "expect": e["version"]}
                            for key, e in self.entries.items()
                            if key.startswith(CONTRIBUTION_NAMESPACES) and key not in wanted
                            and isinstance(e.get("value"), dict) and e["value"].get("owner") == self.name]
            if not ops:
                return None
            result = self.apply(ops, f"{self.name}: contribute")
            # Keep the cache current until the matching event arrives (a later call compares with it).
            versions = {c["key"]: c.get("version") for c in (result or {}).get("changes", [])}
            with self.cache_lock:
                for op in ops:
                    if op["op"] == "delete":
                        self.entries.pop(op["key"], None)
                    elif versions.get(op["key"]) is not None:
                        self.entries[op["key"]] = {"version": versions[op["key"]], "value": op["value"]}
            return result

        return self.retrying(attempt)

    def run(self, *, on_ready=None):
        """Register recovery surfaces before optional nonblocking startup work."""
        for name, title in self.titles.items():
            params = {"name": name, "title": title}
            if self.inputs.get(name) is not None:
                params["input"] = self.inputs[name]
            params.update(getattr(self, "command_metadata", {}).get(name, {}))
            self.vqro.call("command.register", params)
        sub = {"from": self.seq, "epoch": self.epoch, "partial_resources": True}
        if self.event_types is not None:
            sub["types"] = list(self.event_types)
        if self.view_content is not None:
            sub["view_content"] = self.view_content
        try:
            self.vqro.call("events.subscribe", sub)
        except VqroError as e:
            if e.kind != "conflict":
                raise  # `conflict`: an earlier attempt that timed out did subscribe
        self.vqro.patient = False  # running: later calls report timeouts to their callers
        if on_ready is not None:
            on_ready()
        threading.Event().wait()

    # -- workspace helpers --------------------------------------------------------------------

    def apply(self, ops, note, *, durability=None, preconditions=None):
        """Apply one transaction with optional durability and read-only version fences."""
        params = {"ops": ops, "note": note}
        if durability is not None:
            params["durability"] = durability
        if preconditions is not None:
            params['preconditions']=preconditions
        return self.vqro.call("workspace.apply", params)

    def fresh(self):
        """Reload caches from the core (after a compare-and-set conflict)."""
        # Serialize snapshot acquisition/application with notifications, including command threads.
        with self.cache_lock:
            self._load(self.vqro.call("workspace.snapshot"))

    def retrying(self, fn, attempts=3):
        """Run fn(); on a `conflict` reload the caches and try again, with a short jittered backoff.

        Inside an event listener whose caches follow `entries` events, a conflict is raised at
        once instead: the listener is rerun after the conflicting write's events arrive, which
        costs no snapshot reload (`_listen`)."""
        listening = getattr(self.__dict__.get("_listening"), "active", False)
        types = getattr(self, "event_types", None)
        if listening and (types is None or "entries" in types):
            attempts = 1
        for i in range(attempts):
            try:
                return fn()
            except VqroError as e:
                if e.kind != "conflict" or i == attempts - 1:
                    raise
                time.sleep(0.02 * 2 ** i * (0.5 + random.random()))
                self.fresh()

    def publish(self, view, content):
        """Set a view's live content (merged over its entry; not saved, not in history,
        cleared if this extension disconnects). Use for derived, frequently changing UI."""
        return self.vqro.call("view.publish", {"view": view, "content": content})

    def attach_items(self, resource, sink, after=None):
        """Attach a resource's item stream (agent-v0 section 4). `sink` gets `data(bytes)`, `error(error)` and
        `ended(kind, reason)` (kind `closed` or `gap`) on the reader thread, in received wire order; errors are
        asynchronous, not data-position barriers. Callbacks must not block or call the core. Returns the attach reply (`stream`, `epoch`, `initial`). Reattach after `ended` with `after`."""
        params = {"resource": resource, "items": {"after": after} if after else {}}
        return self.vqro.call("resource.attach", params,
                              on_result=lambda r: self.vqro.register_stream(r["stream"], sink) if "stream" in r else None)

    def close_stream(self, stream):
        """Stop receiving a stream; its sink gets nothing more."""
        with self.vqro.closed_lock:
            self.vqro.closed.append(stream)
        if self.vqro.streams.pop(stream, None) is not None:
            try:
                self.vqro.call("stream.close", {"stream": stream})
            except VqroError:
                pass  # already closed by the core

    def notify(self, text, style=None):
        """A short message every client shows briefly (style: ok, warn, error)."""
        return self.vqro.call("ui.notify", {"text": text, "style": style})

    def invoke(self, name, args=None, *, owner=None, interaction=None):
        params = {"name": name, "args": args or {}}
        if interaction is not None:
            if interaction not in ('script', 'interactive'):
                raise VqroError('interaction must be script or interactive', 'invalid', data={'outcome': 'rejected'})
            abilities = getattr(self, 'info', {}).get('provides')
            if not isinstance(abilities, list) or 'ability/vqro.command-interaction@1' not in abilities:
                raise VqroError('core does not support strict command interaction; command not invoked', 'unsupported', data={'outcome': 'rejected'})
            params['interaction'] = interaction
        if owner is not None:
            if 'ability/vqro.command-owner@1' not in getattr(self, 'info', {}).get('provides', []):
                raise VqroError('core does not support atomic command-owner preconditions; nothing invoked', 'unsupported')
            params['owner'] = owner
        return self.vqro.call("command.invoke", params)

    def script_mode(self):
        """Core callback interaction control; never inferred from args, layout or a TTY."""
        return getattr(getattr(self.vqro, '_command_context', None), 'interaction', None) == 'script'

    def refuse(self, message, next_text, *, argv=None, kind='invalid', **details):
        """Raise only BEFORE effects; next is display-only and never executed by the CLI."""
        next_step = {'text': next_text}
        if argv is not None:
            next_step['argv'] = argv
        raise VqroError(message, kind, data=dict(details, kind=kind, outcome='rejected', next=next_step))

    def caller(self):
        """The core's record of the command being handled, `{author, actor, principal, initiator}` (D24), or None
        outside a command. `principal` is the effective principal. Never taken from the command's args."""
        context = getattr(self.vqro, "_command_context", None)
        return getattr(context, "caller", None) if context is not None else None

    def command_diagnostic(self):
        """Bounded core request locator for logs only, never a proof or caller authority."""
        value = getattr(getattr(self.vqro, '_command_context', None), 'diagnostic', None)
        if not isinstance(value, dict) or set(value) != {'connection', 'request', 'ts_unix_ms'}:
            return None
        if any(type(value[key]) is not int or not 0 <= value[key] < 2**64 for key in ('connection', 'ts_unix_ms')):
            return None
        request = value['request']
        if not isinstance(request, str) or not 0 < len(request) <= 32 or any(c not in '0123456789abcdefh:.-+no' for c in request):
            return None
        return dict(value)

    def command_deadline(self, *, default_ms=None):
        """Local monotonic callback deadline, or None outside commands/on older cores.

        The optional core budget already includes ancestor expiry. It is anchored
        when the SDK receives the request; transport delay is not measurable here.
        An explicit default_ms assumes an older core's budget, still anchored at
        receipt, never after slow work in the callback. No observation or fallback
        extends the invocation proof's actual lifetime.
        """
        context = getattr(self.vqro, '_command_context', None)
        deadline = getattr(context, 'deadline', None) if context is not None else None
        received_at = getattr(context, 'received_at', None) if context is not None else None
        if deadline is None and received_at is not None and type(default_ms) is int and 1 <= default_ms <= 300000:
            deadline = received_at + default_ms / 1000
        return deadline

    def owner(self):
        """The workspace owner principal (`doc/principals/owner`), or None when it is unset or not a valid assertable
        principal, never guessed. Mirrors the core's principal guard: 1-256 UTF-8 bytes; no whitespace, Unicode Cc
        controls or Cf format characters (bidi, zero-width); not a reserved name, compared ASCII case-insensitively
        (`undeclared`, `owner-unset`, `system`, `system:*`, `extension:*`, `host:*`)."""
        value = self.value("doc/principals/owner")
        if not isinstance(value, str) or not 0 < len(value.encode()) <= 256:
            return None
        if any(c.isspace() or unicodedata.category(c) in ("Cc", "Cf") for c in value):
            return None
        folded = value.encode("ascii", "replace").decode().lower()  # ASCII case folding only
        if folded in ("undeclared", "owner-unset", "system") or folded.startswith(("system:", "extension:", "host:")):
            return None
        return value

    def value(self, key, default=None):
        e = self.entries.get(_extension_entry_key(self, key))
        return e["value"] if e else default

    def version(self, key):
        e = self.entries.get(_extension_entry_key(self, key))
        return e["version"] if e else 0

    def active_layout(self):
        """One coherent (key, version, deep copy) of the active layout, or None.

        Notifications and fresh() replace caches concurrently with command threads.
        Never pair a new version with an old/deleted value; do not hold this lock over RPC.
        """
        with self.cache_lock:
            a = self.value("workspace/active")
            if not a:
                return None
            key = f"layout/{a['layout']}"
            entry = self.entries.get(key)
            if entry is None:
                return None
            return key, entry["version"], json.loads(json.dumps(entry["value"]))

    def layout_settings(self, layout=None):
        """A layout's optional settings, `doc/layout/<name>` = {cwd?, title?} ({} when unset).

        `layout` is a layout name; without one, the active layout's. Kept beside the layout, not in
        its tree, so writers that replace a layout's root node can't drop them."""
        if layout is None:
            layout = (self.value("workspace/active") or {}).get("layout")
        value = self.value(f"doc/layout/{layout}") if isinstance(layout, str) and layout else None
        return value if isinstance(value, dict) else {}

    def invocation_layout(self, args=None):
        """The layout the invoking window shows: `args.context.layout`, else the running command's
        (nested commands inherit it), else None (event listeners, callers without a window)."""
        ctx = (args or {}).get("context") if isinstance(args, dict) else None
        name = ctx.get("layout") if isinstance(ctx, dict) else None
        if not name:
            name = getattr(getattr(getattr(self, "vqro", None), "_command_context", None), "layout", None)
        return name if isinstance(name, str) and name else None

    def context_layout(self, args=None):
        """Like active_layout(), for the layout the invoking window shows (see invocation_layout);
        the shared active layout when there is none or it no longer exists."""
        name = self.invocation_layout(args)
        if name:
            with self.cache_lock:
                entry = self.entries.get(f"layout/{name}")
                if entry is not None:
                    return f"layout/{name}", entry["version"], json.loads(json.dumps(entry["value"]))
        return self.active_layout()

    def layout_folder(self, args=None):
        """The starting folder for something new: the invoking window's layout (see
        invocation_layout), else the active layout; None when that layout names none."""
        cwd = self.layout_settings(self.invocation_layout(args)).get("cwd")
        return cwd if isinstance(cwd, str) and cwd else None

    def files_shared_posix(self, resource):
        """One fresh bounded read, never a cached positive or subscription inference.

        Observation is scoped to the challenged directory and directly proves
        the nonce file only, NOT machine identity or arbitrary/current/future
        artifact access. Consumers must put all required artifacts under that
        root or probe each path; verification of every required artifact on the
        backend is mandatory even for artifacts staged under the root.
        """
        rid = resource if isinstance(resource, str) else resource.get('id') if isinstance(resource, dict) else None
        if not isinstance(rid, str) or not rid:
            return 'unknown'
        try:
            hello, snapshot = self.vqro.snapshot_once()
        except (AttributeError, OSError, VqroError, ValueError, TypeError, RecursionError):
            return 'unknown'
        if not isinstance(hello, dict) or not isinstance(snapshot, dict):
            return 'unknown'
        epoch = snapshot.get('epoch')
        if not isinstance(epoch, str) or not epoch or hello.get('epoch') != epoch:
            return 'unknown'
        resources, providers = snapshot.get('resources'), snapshot.get('providers')
        if not isinstance(resources, list) or not isinstance(providers, dict):
            return 'unknown'
        resource = next((row for row in resources if isinstance(row, dict) and row.get('id') == rid), None)
        if not resource or resource.get('available') is not True or resource.get('stale'):
            return 'unknown'
        provider_name = resource.get('provider')
        provider = providers.get(provider_name) if isinstance(provider_name, str) else None
        if not isinstance(provider, dict) or provider.get('connected') is not True:
            return 'unknown'
        generation, current = resource.get('provider_generation'), provider.get('generation')
        if type(generation) is not int or type(current) is not int or not 1 <= generation <= 2**64 - 1 or generation != current:
            return 'unknown'
        proof, machine = resource.get('files_shared'), resource.get('machine')
        if not isinstance(proof, dict) or not isinstance(machine, dict):
            return 'unknown'
        if proof.get('epoch') != epoch or not isinstance(proof.get('connection'), str) or not proof['connection']:
            return 'unknown'
        root, local = proof.get('root'), hello.get('state_dir')
        if not isinstance(root, str) or not root or not isinstance(local, str) or not local or root != local:
            return 'unknown'
        if proof.get('state') == 'no' or machine.get('os_family') == 'windows':
            return 'no'
        if proof.get('state') == 'yes' and machine.get('os_family') == 'posix':
            return 'yes'
        return 'unknown'

    def log(self, *a):
        print(f"[{self.name}]", *a, file=sys.stderr, flush=True)

    # -- internals ----------------------------------------------------------------------------

    def _load(self, snap):
        prior=self.__dict__.get('_snapshot_replacing',False)
        self._snapshot_replacing=True
        try:Extension._replace_snapshot(self,snap)
        finally:self._snapshot_replacing=prior

    def _replace_snapshot(self, snap):
        for fn in tuple(self.__dict__.get('snapshot_listeners', ())):
            fn({'epoch':snap.get('epoch'),'seq':snap.get('seq'),'reason':'SDK snapshot replacement',
                'resources':snap.get('resources',[])})
        # Generic snapshot facts, not live counters. Preserve unknown headers
        # without duplicating the large independently cached collections.
        self.snapshot_header = copy.deepcopy({key: value for key, value in snap.items()
                                             if key not in ("entries", "resources", "providers", "live")})
        self.entries = dict(snap["entries"])
        # Live view content from every extension: also a way to share derived data.
        self.live = dict(snap.get("live") or {})
        self.resources = {r["id"]: r for r in snap["resources"]}
        self.providers = dict(snap.get("providers") or {})
        self.seq = snap["seq"]
        self.epoch = snap["epoch"]

    def _handle(self, method, params):
        if method in ("event", "missed"):
            # Only a cache failure is a failed recovery (it raises: disconnect, never diverge).
            # A slow core is not one: keep the last cache, degrade, retry (`_degrade`).
            with self.cache_lock:
                try:
                    event = self._notification(method, params)
                except VqroError as e:
                    if e.kind not in TRANSIENT:
                        raise
                    event = None
                    self._degrade(f"{e.kind} reloading the workspace")
                if event is not None and event[0] == "missed" and self.__dict__.get("_degraded"):
                    self._recovered()  # this reload already made the cache current
            # Extension code may call commands on other threads; never hold the cache lock there.
            # While degraded the cache is known to miss events: no reactions on stale facts.
            if event is not None and not self.__dict__.get("_degraded"):
                for fn in self.listeners:
                    self._listen(fn, event)
            return None
        if method == "vqro.recover":
            self._recover()
            return None
        if method == "vqro.retry":
            # Deferred reactions rerun as `missed`: recompute from the (now current) caches.
            for fn in list(getattr(self, "_deferred", {})):
                self._listen(fn, ("missed", {"reason": "retry"}), retry=True)
            return None
        if method == "command.invoke":
            fn = self.handlers.get(params["name"])
            if fn is None:
                raise VqroError(f"unknown command {params['name']}", "not_found")
            return fn(params.get("args") or {}) or {"ok": True}
        return None

    def _degrade(self, reason):
        """Keep the last cache (events still apply on top: newer full values, never regressions),
        suppress listeners, and schedule a snapshot reload with bounded jittered backoff."""
        if self.__dict__.get("_degraded"):
            return
        self._degraded = reason
        self._recover_attempts = 0
        print(f"vqro: {getattr(self, 'name', 'ext')}: degraded: {reason}; keeping the last state and retrying", file=sys.stderr, flush=True)
        threading.Thread(target=self._say, args=(f"{getattr(self, 'name', 'ext')}: core is slow; keeping the last state and retrying", "warn"), daemon=True).start()
        self._schedule_recover()

    def _say(self, text, style):
        try:
            self.notify(text, style)
        except Exception:
            pass  # best effort on a slow core

    def _schedule_recover(self):
        n = self._recover_attempts = self.__dict__.get("_recover_attempts", 0) + 1
        self.vqro.defer({"method": "vqro.recover", "params": {}}, min(30.0, 0.5 * 2 ** n) * (0.5 + random.random()))

    def _recover(self):
        if not self.__dict__.get("_degraded"):
            return  # another reload already recovered
        try:
            with self.cache_lock:
                self._load(self.vqro.call("workspace.snapshot"))
        except VqroError as e:
            if e.kind in TRANSIENT:
                print(f"vqro: {getattr(self, 'name', 'ext')}: still degraded ({e.kind}); retrying", file=sys.stderr, flush=True)
                self._schedule_recover()
                return
            # A state/protocol error: never continue on a divergent cache; supervision restarts us.
            print(f"vqro: {getattr(self, 'name', 'ext')}: notification recovery failed ({e.kind}: {e}); disconnecting", file=sys.stderr, flush=True)
            self.vqro.sock.shutdown(socket.SHUT_RDWR)
            return
        self._recovered()
        for fn in self.listeners:
            self._listen(fn, ("missed", {"reason": "recovered"}))

    def _recovered(self):
        print(f"vqro: {getattr(self, 'name', 'ext')}: recovered after: {self._degraded}", file=sys.stderr, flush=True)
        self._degraded = None
        self._recover_attempts = 0

    @property
    def degraded(self):
        """None, or why the caches are known stale (a slow core); reactions resume on recovery."""
        return self.__dict__.get("_degraded")

    def _listen(self, fn, event, retry=False):
        """Run one listener. Its writes are policy reacting to facts, not cache recovery: a failure
        never stops other listeners or counts as a failed recovery. A compare-and-set conflict
        (someone else wrote first) is normal under concurrent edits: rerun it later with bounded
        backoff, after the events of that write have updated the caches."""
        deferred = self.__dict__.setdefault("_deferred", {})
        local = self.__dict__.setdefault("_listening", threading.local())
        local.active = True
        try:
            fn(*event)
            if retry or event[0] == "missed":
                deferred.pop(fn, None)  # a full recompute succeeded; other events may not redo it
        except VqroError as e:
            if e.kind != "conflict" and e.kind not in TRANSIENT:
                print(f"vqro: {getattr(self, 'name', 'ext')}: listener failed: {e.kind}: {e}", file=sys.stderr, flush=True)
                return
            # A conflict, or no answer yet from a slow core: rerun later (writes are CAS-guarded).
            n = deferred[fn] = deferred.get(fn, 0) + 1
            delay = min(5.0 if e.kind == "conflict" else 30.0, 0.1 * 2 ** n) * (0.5 + random.random())
            what = "conflicted" if e.kind == "conflict" else f"got {e.kind}"
            print(f"vqro: {getattr(self, 'name', 'ext')}: listener write {what} ({n}); retrying in {delay:.2f}s", file=sys.stderr, flush=True)
            self.vqro.defer({"method": "vqro.retry", "params": {}}, delay)
        except Exception:
            print(f"vqro: {getattr(self, 'name', 'ext')}: listener failed:\n{traceback.format_exc()}", file=sys.stderr, flush=True)
        finally:
            local.active = False

    def _notification(self, method, params):
        if method == "event":
            if params["epoch"] != self.epoch:
                self.fresh()
            if params["epoch"] != self.epoch or params["seq"] <= self.seq:
                return None
            self.seq = params["seq"]
            t, d = params["type"], params["data"]
            if t == "resource":
                if params.get("partial"):
                    # Only changed fields (we subscribe with partial_resources): merge onto the cache.
                    base = self.resources.get(d["id"])
                    if base is None:
                        # No base: our cache is not what the core assumed. Reload.
                        self._load(self.vqro.call("workspace.snapshot"))
                        return "missed", {}
                    d = dict(base, **d)
                self.resources[d["id"]] = d
            elif t == "resource.removed":
                self.resources.pop(d["id"], None)
            elif t == "provider":
                self.providers[d["name"]] = d["state"]
            elif t == "view.content":
                if d["content"] is None:
                    self.live.pop(d["view"], None)
                else:
                    self.live[d["view"]] = d["content"]
            elif t == "entries":
                for c in d["changes"]:
                    if c["value"] is None:
                        self.entries.pop(c["key"], None)
                    else:
                        self.entries[c["key"]] = {"version": c["version"], "value": c["value"]}
            return t, d
        if method == "missed":
            self._load(self.vqro.call("workspace.snapshot"))
            return "missed", params
        return None


# -- layout tree helpers (shared by the layout extensions) ----------------------------------------

def node_at(root, path):
    n = root
    for i in path:
        if "children" in n:
            n = n["children"][i]
        elif "tabs" in n:
            n = n["tabs"][i]["node"]
        else:
            return None
    return n


def replace_at(root, path, new):
    """Return root with the node at path replaced."""
    if not path:
        return new
    parent = node_at(root, path[:-1])
    i = path[-1]
    if "children" in parent:
        parent["children"][i] = new
    else:
        parent["tabs"][i]["node"] = new
    return root


def is_stack(node):
    """The compatible Stack variant shares tabs' one authoritative child list."""
    return isinstance(node, dict) and node.get("presentation") == "stack"


def stack_ancestor(root, path):
    """Nearest (container path, Stack node, entry) on the ORIGINAL occurrence path."""
    node, found = root, None
    for depth, index in enumerate(path):
        if "tabs" in node:
            entry = node["tabs"][index]
            if is_stack(node):
                found = (path[:depth], node, entry)
            node = entry["node"]
        elif "children" in node:
            node = node["children"][index]
        else:
            return None
    return found


def layout_occurrences(root, view=None):
    """All leaf contexts; canonical selectors use qualified Stack entries, outermost first."""
    result = []
    def walk(node, path, entries, context):
        if 'view' in node:
            if view is None or node['view'] == view:
                result.append(dict(context, path=path, view=node['view'],
                                   occurrence={'entries': copy.deepcopy(entries), 'view': node['view']}))
            return
        for index, child in enumerate(node.get('children', [])):
            walk(child, path + [index], entries, context)
        for index, entry in enumerate(node.get('tabs', [])):
            if is_stack(node):
                identity = {'stack_id': node['id'], 'stack_entry_id': entry['id']}
                child_context = dict(context, stack_path=path, **identity)
                child_entries = entries + [identity]
            else:
                child_context = dict(context, tab_path=path, tab_index=index)
                child_entries = entries
            child_context['title'] = entry.get('title') or context.get('title', '')
            walk(entry['node'], path + [index], child_entries, child_context)
    walk(root, [], [], {})
    return result


def stack_menu_context(root, layout, version, stack_path, entry_id=None):
    """Structural title menus never invent a first descendant to manufacture a leaf selector."""
    try:
        container = node_at(root, stack_path)
    except (IndexError, KeyError, TypeError):
        raise VqroError('Stack menu target is gone', 'conflict') from None
    if not is_stack(container):
        raise VqroError('Stack menu target is gone', 'conflict')
    context = {'layout': layout, 'layout_version': version, 'stack_path': list(stack_path),
               'stack_id': container['id'], 'occurrence': None}
    if entry_id is None:
        return context
    matches = [(i, e) for i, e in enumerate(container['tabs']) if e['id'] == entry_id]
    if len(matches) != 1:
        raise VqroError('Stack child menu target is gone or ambiguous', 'conflict')
    index, entry = matches[0]
    path = list(stack_path) + [index]
    context.update(stack_entry_id=entry_id, path=path)
    if 'view' in entry['node']:
        leaf = next(c for c in layout_occurrences(root) if c['path'] == path)
        context.update(view=leaf['view'], occurrence=leaf['occurrence'])
        for key in ('tab_path', 'tab_index'):
            if key in leaf:
                context[key] = leaf[key]
    return context


def select_occurrence(root, view, occurrence=None):
    """Never choose the first repeated view, even if duplicate selectors occur inside one subtree."""
    if occurrence is not None:
        entries = occurrence.get('entries') if isinstance(occurrence, dict) else None
        if (not isinstance(occurrence, dict) or set(occurrence) != {'entries', 'view'} or occurrence.get('view') != view
                or not isinstance(entries, list) or len(entries) > 32
                or any(not isinstance(e, dict) or set(e) != {'stack_id', 'stack_entry_id'}
                       or any(not isinstance(e[k], str) or not e[k] or len(e[k].encode()) > 128
                              for k in ('stack_id', 'stack_entry_id')) for e in entries)):
            raise VqroError('invalid occurrence selector', 'invalid')
    matches = [context for context in layout_occurrences(root, view)
               if occurrence is None or context['occurrence'] == occurrence]
    if len(matches) > 1:
        raise VqroError('view matches several occurrences; choose the labelled occurrence, never the first', 'invalid')
    if not matches and occurrence is not None:
        raise VqroError('that occurrence is gone or moved; select it again', 'conflict')
    return matches[0] if matches else None


def first_tabs(n):
    """First real tab group, descending through Stacks without selecting them."""
    if "tabs" in n and not is_stack(n):
        return n
    children = n.get("children", []) if "tabs" not in n else [t["node"] for t in n["tabs"]]
    for c in children:
        t = first_tabs(c)
        if t is not None:
            return t
    return None


def views_in(n, out=None):
    """Every view named in a layout node, depth-first."""
    out = [] if out is None else out
    if "view" in n:
        out.append(n["view"])
    for c in n.get("children", []):
        views_in(c, out)
    for t in n.get("tabs", []):
        views_in(t["node"], out)
    return out
