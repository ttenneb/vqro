"""Bounded stdlib asyncio provider SDK: provider-v0.md section 9, no replay.

Importing vqro_ext reuses its managed stdin EOF watcher without connecting.
"""
import asyncio
from collections import deque
from dataclasses import dataclass
import inspect
import json
import math
import os
import re
import unicodedata
import vqro_ext  # managed extension lifetime watcher
from vqro_transport import open_endpoint

MAX_RECORD = 1048576
MAX_DATA = 65536
OUTCOMES = frozenset({"dispatched", "accepted", "observed", "rejected"})


_CREDENTIAL_FIELDS = frozenset({"resume_token", "token", "extension_token", "bridge_token", "host_context", "observation_context", "VQRO_OBSERVATION_CONTEXT"})


def _diagnostic_text(value):
    secrets = set()
    def collect(node):
        if isinstance(node, dict):
            for key, item in node.items():
                if key in _CREDENTIAL_FIELDS and isinstance(item, str) and item:
                    secrets.add(item)
                collect(item)
        elif isinstance(node, list):
            for item in node:
                collect(item)
    collect(value)
    # One pass over original text: never re-scan replacement markers with a second secret.
    pattern = re.compile('|'.join(re.escape(item) for item in sorted(secrets, key=lambda item: (-len(item), item)))) if secrets else None
    return lambda item: pattern.sub(lambda _: '[redacted]', item) if pattern else item


def diagnostic_data(value):
    """Diagnostic copy: redact values and DROP literal secret-keyed entries.

    Dropping avoids key collisions/overwrites; raw evidence and wire data remain unchanged.
    """
    text = _diagnostic_text(value)
    def redact(node):
        if isinstance(node, dict):
            return {key: "[redacted]" if key in _CREDENTIAL_FIELDS else redact(item)
                    for key, item in node.items() if not isinstance(key, str) or text(key) == key}
        if isinstance(node, list):
            return [redact(item) for item in node]
        return text(node) if isinstance(node, str) else node
    return redact(value)


class ProviderError(Exception):
    def __init__(self, kind, message, *, remote=False, data=None):
        super().__init__(message)
        self.kind, self.message = kind, str(message)
        self.remote = remote  # An explicit RPC error reply, not a local transport gap.
        self.data = dict(data or {})  # Raw evidence: never feed diagnostics back into the wire.

    def diagnostic_data(self):
        # Fixed envelope tags are not provider-controlled keys. Preserve its schema
        # even when a synthetic short credential happens to equal "data"/"kind".
        text = _diagnostic_text(self.data)
        return {"kind": text(self.kind) if isinstance(self.kind, str) else "<invalid kind>",
                "message": text(self.message), "remote": self.remote,
                "data": diagnostic_data(self.data)}

    def __str__(self):
        return _diagnostic_text(self.data)(self.message)

    def __repr__(self):
        return f"ProviderError({self.diagnostic_data()!r})"


class _IdentityLedger:
    """Bound active + recent identities; never evict a handler/stream that is still active."""
    def __init__(self):
        self.seen, self.active, self.recent = set(), set(), deque()

    def __contains__(self, ident):
        return ident in self.seen

    def __len__(self):
        return len(self.seen)

    def add(self, ident, capacity):
        if ident in self.seen:
            raise ProviderError("conflict", "duplicate identity; never executed twice")
        while len(self.seen) >= capacity:
            if not self.recent:
                raise ProviderError("overloaded", "all identity slots are active; not started")
            self.seen.remove(self.recent.popleft())
        self.seen.add(ident)
        self.active.add(ident)

    def finish(self, ident):
        if ident in self.active:
            self.active.remove(ident)
            self.recent.append(ident)


@dataclass(frozen=True)
class Limits:
    max_streams: int = 512
    stream_window_bytes: int = 262144
    pending: int = 64
    identities: int = 65536
    outgoing_bytes: int = 2097152
    stream_queue_bytes: int = 262144
    stream_queue_items: int = 128
    deadline: float = 30.0

    def __post_init__(self):
        if any(type(v) is not int or v <= 0 for k, v in vars(self).items() if k != "deadline"):
            raise ValueError("count/byte limits must be positive integers")
        if not isinstance(self.deadline, (int, float)) or not math.isfinite(self.deadline) or self.deadline <= 0:
            raise ValueError("deadline must be finite and positive")


@dataclass(frozen=True)
class Effect:
    id: str
    op: str
    ref: str | None
    incarnation: str
    deadline: float
    author: str | None = None
    actor: str | None = None
    principal: str | None = None
    initiator: str | None = None
    label: str | None = None
    cause: dict | None = None
    correlation: str | None = None

    @property
    def remaining(self):
        return max(0, self.deadline - asyncio.get_running_loop().time())

    @property
    def expired(self):
        return self.remaining == 0


# Unicode16 General_Category=Cf from Python unicodedata16.0.0, pinned with Rust by
# tests/fixtures/text_controls.json. Keep this SDK self-contained and independent of host UCD version.
_FORMAT_RANGES = ((173,173),(1536,1541),(1564,1564),(1757,1757),(1807,1807),(2192,2193),(2274,2274),(6158,6158),(8203,8207),(8234,8238),(8288,8292),(8294,8303),(65279,65279),(65529,65531),(69821,69821),(69837,69837),(78896,78911),(113824,113827),(119155,119162),(917505,917505),(917536,917631))


def _text_controls(value):
    return any(unicodedata.category(char) == "Cc" or (ord(char) >= 173 and any(first <= ord(char) <= last for first, last in _FORMAT_RANGES)) for char in value)


def causal_links(params):
    """Same generic shape bounds as core; preserve links and provenance without inferring evidence."""
    def text(value, field):
        try:
            valid = isinstance(value, str) and 1 <= len(value.encode("utf-8")) <= 256 and not _text_controls(value)
        except UnicodeError:
            valid = False
        if not valid:
            raise ProviderError("invalid", f"{field} must be a string of 1..=256 bytes without control characters")
        return value
    cause = params.get("cause")
    if "cause" in params:
        if not isinstance(cause, dict):
            raise ProviderError("invalid", "cause must be an object")
        # One iterator per ancestor; a wide object does not allocate an unbounded pending list.
        pending = [iter((cause,))]
        while pending:
            try:
                value = next(pending[-1])
            except StopIteration:
                pending.pop()
                continue
            if isinstance(value, (dict, list)):
                if len(pending) > 64:
                    raise ProviderError("invalid", "cause exceeds 64 containers")
                pending.append(iter(value.values() if isinstance(value, dict) else value))
        try:
            size = len(json.dumps(cause, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"))
        except (ValueError, TypeError, UnicodeError):
            raise ProviderError("invalid", "cause must contain JSON values") from None
        if size > 4096:
            raise ProviderError("invalid", "cause exceeds 4096 encoded bytes")
        for field in ("kind", "id", "provenance"):
            text(cause.get(field), f"cause.{field}")
        for field in ("endpoint", "epoch", "boot"):
            if field in cause:
                text(cause[field], f"cause.{field}")
        required = ("endpoint", "epoch") if cause["kind"] in ("entity", "request") else ("boot",) if cause["kind"] == "effect" else ()
        for field in required:
            text(cause.get(field), f"cause.{field}")
    correlation = text(params["correlation"], "correlation") if "correlation" in params else None
    return cause, correlation


def integer(value, minimum=0, maximum=2**64 - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ProviderError("invalid", "integer outside allowed range")
    return value


def reason(value):
    if not isinstance(value, dict) or not isinstance(value.get("reason"), str):
        raise ProviderError("invalid", "reason must contain reason string")
    return value


def facts(value):
    if not isinstance(value, dict):
        raise ProviderError("invalid", "facts must be an object")
    for key in ("ref", "kind"):
        if not isinstance(value.get(key), str) or not value[key]:
            raise ProviderError("invalid", f"facts requires {key}")
    if value.get("state") not in ("live", "finished") or not isinstance(value.get("incarnation", ""), str):
        raise ProviderError("invalid", "bad state/incarnation")
    for key in ("name", "title", "cwd"):
        if value.get(key) is not None and not isinstance(value[key], str):
            raise ProviderError("invalid", f"bad {key}")
    argv = value.get("argv")
    if argv is not None and (not isinstance(argv, list) or any(not isinstance(v, str) for v in argv)):
        raise ProviderError("invalid", "argv must be null or a list of strings")
    for key in ("status", "exit"):
        if value.get(key) is not None and not isinstance(value[key], dict):
            raise ProviderError("invalid", f"bad {key}")
    data = value.get("data", {})
    if not isinstance(data, dict) or len(json.dumps(data, ensure_ascii=False, allow_nan=False).encode()) > MAX_DATA:
        raise ProviderError("invalid", "facts data must be object <=64 KiB")
    return value


async def maybe_await(value):
    return await value if inspect.isawaitable(value) else value


def _request_context(params):
    """Core-supplied diagnostic context, not authority; validate before effect/open admission."""
    provenance = [params.get(key) for key in ("author", "actor", "principal", "initiator", "label")]
    if any(value is not None and not isinstance(value, str) for value in provenance):
        raise ProviderError("invalid", "request provenance fields must be strings")
    label = params.get("label")
    if label is not None:
        try:
            valid = len(label.encode("utf-8")) <= 256 and not _text_controls(label)
        except UnicodeError:
            valid = False
        if not valid:
            raise ProviderError("invalid", "label must be a bounded string without control/format characters")
    cause, correlation = causal_links(params)
    return (*provenance, cause, correlation)


class Provider:
    def __init__(self, name, instance, capabilities, *, role="backend", software=None,
                 provider_version="0.1.0", token=None, limits=None, principal=None, host_context=False):
        if not isinstance(capabilities, dict) or any(not isinstance(v, dict) for v in capabilities.values()):
            raise ValueError("capability values must be objects")
        if type(host_context) is not bool:
            raise ValueError("host_context must be boolean")
        self.host_context = host_context
        self.name, self.instance, self.role = name, instance, role
        self.principal = os.environ.get("VQRO_PRINCIPAL") if principal is None else principal
        self.capabilities = capabilities
        self.software = software or {"name": name, "version": "0"}
        self.provider_version, self.token = provider_version, token
        self.limits = limits or Limits()
        self.generation = None
        self.registration = {}
        self.window = min(self.limits.stream_window_bytes, 262144)
        self.max_record = MAX_RECORD
        self.effects = {}
        self.open_stream = None
        self.streams = {}
        self._effect_ids, self._stream_ids = _IdentityLedger(), _IdentityLedger()
        self._pending, self._tasks, self._workers = {}, set(), set()
        self._sequence = 0
        self._outgoing = 0
        self._flushes = set()  # drains owned by the provider: bounded by their write deadline, settled by close()
        self._writer_lock = asyncio.Lock()
        self._closed = asyncio.Event()
        self._reader_task = None
        self._sync_started = False
        self.failure = None

    def effect(self, op):
        def register(fn):
            self.effects[op] = fn
            return fn
        return register

    async def connect(self, path=None, *, sock=None):
        if self._reader_task is not None:
            raise ProviderError("conflict", "connect once; create a new Provider to reconnect")
        if sock is not None:
            self.reader, self.writer = await asyncio.open_connection(sock=sock, limit=MAX_RECORD + 1)
        else:
            self.reader, self.writer = await open_endpoint(path or os.environ["VQRO_SOCKET"], limit=MAX_RECORD + 1)
        self._reader_task = asyncio.create_task(self._read())
        try:
            await self.call("hello", {"extension": os.environ.get("VQRO_EXTENSION", self.name), "extension_token": os.environ.get("VQRO_EXTENSION_TOKEN")})
            params = {"name": self.name, "instance": self.instance, "role": self.role,
                      "software": self.software, "provider_version": self.provider_version,
                      "capabilities": self.capabilities, "host_context": self.host_context,
                      "limits": {"max_streams": self.limits.max_streams, "stream_window_bytes": self.window,
                                 "stream_credit_min_bytes": 64}}
            if self.token is not None:
                params["token"] = self.token
            result = await self.call("provider.register", params)
            self.registration = result
            self.generation = integer(result["generation"], 1)
            self.window = integer(result["limits"]["stream_window_bytes"], 1, self.window)
            self.max_record = integer(result["limits"]["max_record_bytes"], 1, MAX_RECORD)
            return self
        except BaseException:
            await self.close()
            raise

    def tool_context_env(self, socket):
        """Sensitive map for tool children ONLY, never human shells/services or endpoint attribution."""
        token = self.registration.get("host_context")
        if not isinstance(token, str) or not token:
            return None
        return {"VQRO_SOCKET": str(socket), "VQRO_SOCKET_SOURCE": "", "VQRO_PRINCIPAL": "undeclared", "VQRO_HOST_CONTEXT": token}

    def _spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(lambda done: self._completed(self._tasks, done))
        return task

    def _work(self, coroutine):
        task = asyncio.create_task(coroutine)
        self._workers.add(task)
        task.add_done_callback(lambda done: self._completed(self._workers, done))
        return task

    def _completed(self, collection, task):
        collection.discard(task)
        if not task.cancelled() and task.exception() is not None:
            self._disconnect(f"handler failure: {task.exception()}")

    async def _write(self, record, deadline=None, on_written=None):
        if self._closed.is_set():
            raise ProviderError("unavailable", self.failure or "closed")
        wire = json.dumps(record, ensure_ascii=False, allow_nan=False).encode() + b"\n"
        if len(wire) > self.max_record:
            raise ProviderError("invalid", "record exceeds negotiated byte limit")
        if self._outgoing + len(wire) > self.limits.outgoing_bytes:
            raise ProviderError("overloaded", "outgoing byte bound full; not written")
        self._outgoing += len(wire)
        charged = True
        try:
            deadline = deadline if deadline is not None else asyncio.get_running_loop().time() + self.limits.deadline
            async with asyncio.timeout_at(deadline):
                async with self._writer_lock:
                    if self._closed.is_set():
                        raise ProviderError("unavailable", "connection closed")
                    self.writer.write(wire)
                    if on_written is not None:
                        # The whole line is queued: it counts as sent from here, whatever the flush or this
                        # caller (cancelled, timed out) does next. Refused earlier, it never ran.
                        on_written()
                    # write() queued the whole line, so framing is intact whatever happens to
                    # this caller. The flush outlives a cancelled caller and keeps the line
                    # charged to the outgoing bound until the transport has taken it.
                    flushed = asyncio.ensure_future(self._flush(deadline))
                    self._flushes.add(flushed)
                    charged = False
                    flushed.add_done_callback(lambda done, n=len(wire): self._flushed(done, n))
                    # wait() rather than shield(): a cancelled caller leaves the flush running
                    # without logging its later outcome as unretrieved.
                    await asyncio.wait({flushed})
                    if flushed.cancelled():
                        # close() settled the flush, not this caller: a closed connection, never a
                        # cancellation of a task that was not cancelled (it would end a bridge publisher).
                        raise ProviderError("unavailable", "connection closed; delivery unknown")
                    flushed.result()
        except asyncio.CancelledError:
            # Only this caller loses its answer. Closing the connection here would also drop
            # later records, such as a bridge's resource.gone after its publisher was
            # cancelled mid-drain.
            raise
        except (TimeoutError, OSError):
            self._disconnect("writer failed; delivery unknown")
            raise ProviderError("unavailable", "writer failed; delivery unknown") from None
        finally:
            if charged:
                self._outgoing -= len(wire)

    async def _flush(self, deadline):
        # The write's own deadline still bounds the flush after its caller is gone: a peer that
        # stops reading fails the connection exactly as an uncancelled writer would.
        async with asyncio.timeout_at(deadline):
            await self.writer.drain()

    def _flushed(self, done, size):
        self._flushes.discard(done)
        self._outgoing -= size
        if not done.cancelled() and done.exception() is not None:
            self._disconnect("writer failed; delivery unknown")

    async def call(self, method, params, timeout=None, on_written=None):
        params = dict(params)
        if method == "hello" and self.principal and self.principal != "undeclared":
            params.setdefault("identity", {"kind": "principal", "principal": self.principal})
        timeout = self.limits.deadline if timeout is None else timeout
        if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ProviderError("invalid", "timeout must be finite and positive")
        deadline = asyncio.get_running_loop().time() + timeout
        if len(self._pending) >= self.limits.pending:
            raise ProviderError("overloaded", "pending call bound full")
        if self.generation is not None:
            params = {**params, "generation": self.generation}
        self._sequence += 1
        ident = f"p-{self._sequence}"
        future = asyncio.get_running_loop().create_future()
        self._pending[ident] = (method, future)
        try:
            # The caller's deadline bounds only this caller's wait. The write keeps the writer's own deadline: a
            # short answer deadline that runs out while the line waits for the writer lock or flushes is this
            # caller's timeout, never a writer failure that would close the connection for everyone.
            async with asyncio.timeout_at(deadline):
                await self._write({"jsonrpc": "2.0", "id": ident, "method": method, "params": params},
                                  on_written=on_written)
                return await asyncio.shield(future)
        except TimeoutError:
            raise ProviderError("timeout", "answer deadline; delivery unknown, never resent") from None
        finally:
            self._pending.pop(ident, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()  # retrieve failure even when the write raised first

    async def notify(self, method, params):
        if self.generation is None:
            raise ProviderError("unavailable", "not registered")
        await self._write({"jsonrpc": "2.0", "method": method, "params": {**params, "generation": self.generation}})

    async def sync(self, resources, *, final=True):
        rows = [facts(row) for row in resources]
        if not isinstance(final, bool):
            raise ProviderError("invalid", "final must be a boolean")
        # Started once its whole line is queued for the wire (before the flush, the reply, or this caller resuming or
        # being cancelled): the core may mark the provider synced, and a client may send it an effect (whose handler
        # upserts), first. Messages keep their order on the wire. A sync refused before its line was queued (the
        # pending bound, a full outgoing queue) has not started.
        def started():
            self._sync_started = True
        return await self.call("provider.sync", {"generation": self.generation, "resources": rows, "final": final},
                               on_written=started)

    async def full_sync(self, resources):
        chunk, size = [], 0
        for row in resources:
            row = facts(row)
            length = len(json.dumps(row, ensure_ascii=False).encode())
            if chunk and size + length > self.max_record - 512:
                await self.sync(chunk, final=False)
                chunk, size = [], 0
            chunk.append(row)
            size += length + 1
        await self.sync(chunk, final=True)

    async def upsert(self, value):
        if not self._sync_started:
            raise ProviderError("conflict", "first sync must start before upsert")
        await self.notify("resource.upsert", {"facts": facts(value)})

    async def gone(self, ref, incarnation="", why=None):
        await self.notify("resource.gone", {"ref": ref, "incarnation": incarnation,
                                         "reason": reason(why or {"reason": "closed"})})

    async def _reply(self, ident, result=None, error=None):
        row = {"jsonrpc": "2.0", "id": ident}
        if error is None:
            row["result"] = result
        else:
            row["error"] = {"code": -32601 if error.kind == "unknown_method" else -32602 if error.kind == "invalid" else -32000,
                            "message": error.message, "data": {"kind": error.kind}}
        await self._write(row)

    def _generation(self, params):
        if self.generation is None or type(params.get("generation")) is not int or params["generation"] != self.generation:
            raise ProviderError("stale_generation", "wrong provider generation")

    async def _read(self):
        try:
            while True:
                wire = await self.reader.readuntil(b"\n")
                if len(wire) > self.max_record:
                    raise ProviderError("invalid", "record exceeds byte limit")
                row = json.loads(wire, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
                if not isinstance(row, dict) or row.get("jsonrpc") != "2.0":
                    raise ProviderError("invalid", "invalid JSON-RPC record")
                if "method" not in row:
                    ident = row.get("id")
                    pending = self._pending.get(ident) if isinstance(ident, (str, int)) else None
                    if pending is not None:
                        pending_method, future = pending
                    if pending is not None and not future.done():
                        if "error" in row:
                            error = row["error"]
                            details = error.get("data") if isinstance(error.get("data"), dict) else {}
                            future.set_exception(ProviderError(details.get("kind", "backend"), error.get("message", "core error"), remote=True, data=details))
                        else:
                            result = row.get("result")
                            if pending_method == "provider.register":
                                self.registration = result
                                # Activate before reading the next record: a core
                                # request may follow this reply in the same read.
                                self.generation = integer(result["generation"], 1)
                                self.window = integer(result["limits"]["stream_window_bytes"], 1, self.window)
                                self.max_record = integer(result["limits"]["max_record_bytes"], 1, MAX_RECORD)
                            future.set_result(result)
                    continue
                params = row.get("params", {})
                if not isinstance(params, dict):
                    raise ProviderError("invalid", "params must be object")
                try:
                    self._generation(params)
                except ProviderError as error:
                    if "id" not in row:
                        raise
                    await self._reply(row["id"], error=error)
                    continue
                if "id" in row:
                    if len(self._tasks) >= self.limits.pending:
                        await self._reply(row["id"], error=ProviderError("overloaded", "handler bound full"))
                    else:
                        self._spawn(self._request(row["id"], row["method"], params))
                else:
                    self._notification(row["method"], params)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError, TypeError, KeyError, AttributeError, RecursionError, ProviderError, OSError) as error:
            self._disconnect(str(error) or "connection EOF")

    async def _request(self, ident, method, params):
        stream = None
        try:
            if method == "effect.invoke":
                result = await self._effect(params)
            elif method == "stream.open":
                stream, result = await self._open(params)
            else:
                raise ProviderError("unknown_method", f"unknown method {method}")
            await self._reply(ident, result)
            if stream is not None:
                stream._ready.set()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if stream is not None:
                stream._finish()
            error = error if isinstance(error, ProviderError) else ProviderError("backend", str(error))
            if not self._closed.is_set():
                await self._reply(ident, error=error)

    async def _effect(self, params):
        ident, op, args = params.get("effect"), params.get("op"), params.get("args")
        if not isinstance(ident, str) or not isinstance(op, str) or not isinstance(args, dict):
            raise ProviderError("invalid", "effect/op/args required")
        duration = integer(params.get("deadline_ms"), 1, 300000)
        if ident in self._effect_ids:
            raise ProviderError("conflict", "duplicate effect; never executed again")
        if op not in self.capabilities or op not in self.effects:
            raise ProviderError("unsupported", f"unsupported op {op}")
        if params.get("ref") is not None and not isinstance(params["ref"], str):
            raise ProviderError("invalid", "ref must be a string")
        if not isinstance(params.get("incarnation", ""), str):
            raise ProviderError("invalid", "incarnation must be a string")
        context = _request_context(params)
        ctx = Effect(ident, op, params.get("ref"), params.get("incarnation", ""),
                     asyncio.get_running_loop().time() + duration / 1000, *context)
        # Exactly one eventual reply, even after the core deadline. Never cancel
        # or retry a possibly dispatched backend effect merely because it expired.
        self._effect_ids.add(ident, self.limits.identities)
        try:
            result = await maybe_await(self.effects[op](ctx, args))
            if not isinstance(result, dict) or result.get("outcome") not in OUTCOMES:
                raise ProviderError("backend", "handler did not return a v0 native outcome")
            if result["outcome"] == "rejected":
                error = result.get("error")
                if not isinstance(error, dict) or not isinstance(error.get("kind"), str) or not isinstance(error.get("message"), str):
                    raise ProviderError("backend", "rejected outcome needs kind/message")
            return result
        finally:
            self._effect_ids.finish(ident)

    async def _open(self, params):
        from vqro_provider_stream import Stream
        if "terminal.output" not in self.capabilities or self.open_stream is None:
            raise ProviderError("unsupported", "terminal output unsupported")
        ident = integer(params.get("stream"))
        if ident in self._stream_ids:
            raise ProviderError("conflict", "stream id already used")
        if len(self.streams) >= self.limits.max_streams:
            raise ProviderError("overloaded", "stream bound full")
        integer(params.get("cols"), 1, 9999)
        integer(params.get("rows"), 1, 9999)
        integer(params.get("history_lines"), 0, 2**32 - 1)
        window = integer(params.get("window_bytes"), 1, self.window)
        minimum = integer(params.get("stream_credit_min_bytes", 1), 1, window)
        if minimum not in (1, 64):
            raise ProviderError("invalid", "unsupported stream credit minimum")
        if not isinstance(params.get("ref"), str) or not isinstance(params.get("incarnation"), str):
            raise ProviderError("invalid", "ref/incarnation required")
        context = _request_context(params)
        self._stream_ids.add(ident, self.limits.identities)
        stream = Stream(self, params, context)
        self.streams[ident] = stream
        try:
            initial = await maybe_await(self.open_stream(stream))
            if initial not in ("none", "history", "repaint"):
                raise ProviderError("backend", "bad initial kind")
            return stream, {"initial": initial}
        except BaseException:
            stream._finish()
            raise

    def _notification(self, method, params):
        if method not in {"stream.credit", "stream.input", "stream.resize", "stream.close"}:
            raise ProviderError("unknown_method", f"unknown notification {method}")
        stream = self.streams.get(integer(params.get("stream")))
        if stream is None:
            return
        try:
            if method == "stream.credit":
                stream._credit(integer(params.get("bytes"), 1, 2**32 - 1))
            else:
                stream._enqueue(method, params)
        except ProviderError as error:
            if len(self._tasks) >= self.limits.pending:
                raise ProviderError("overloaded", "notification error bound full")
            self._spawn(stream.error(error))

    def _disconnect(self, message):
        if self._closed.is_set():
            return
        self.failure = message
        self._closed.set()
        for _, future in self._pending.values():
            if not future.done():
                future.set_exception(ProviderError("unavailable", message))
        for stream in list(self.streams.values()):
            stream._finish()
        for task in list(self._tasks):
            if task is not asyncio.current_task():
                task.cancel()
        self.writer.close()

    async def wait_closed(self):
        await self._closed.wait()

    async def close(self):
        if self._reader_task is None:
            return
        self._disconnect("provider closed")
        if self._reader_task is not asyncio.current_task():
            self._reader_task.cancel()
            await asyncio.gather(self._reader_task, return_exceptions=True)
        tasks = list(self._tasks | self._workers)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        try:
            # Shielded: a timed-out wait must not cancel the transport's shared close future,
            # which would make every later wait_closed() (a second close) raise CancelledError.
            await asyncio.wait_for(asyncio.shield(self.writer.wait_closed()), 1)
        except (TimeoutError, OSError):
            pass
        if self._flushes or self.writer.transport.get_write_buffer_size() > 0:
            # The peer did not take the queued lines within the close grace: abort the transport
            # (delivery unknown, never resent) and settle the drains so nothing outlives close(),
            # including bytes below the high-water mark that no drain was waiting for.
            self.writer.transport.abort()
            flushes = list(self._flushes)
            for flush in flushes:
                flush.cancel()
            await asyncio.gather(*flushes, return_exceptions=True)
