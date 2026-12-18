"""Bounded slow-send diagnostics; monotonic measurement only, no payloads or new timers."""
from contextlib import contextmanager
import hashlib
import queue
import threading
import time
import uuid

THRESHOLD = 1.0
INTERVAL = 1.0
STAGES = ('snapshot', 'inventory', 'lock_wait', 'lock_hold', 'second_snapshot', 'invoke', 'notify')
_MAX_MS = 2 ** 32 - 1
_queue = queue.Queue(maxsize=1)
_worker = None
_worker_lock = threading.Lock()


def _enqueue(log, line):
    global _worker
    # At most one queued line plus one in flight. A blocked stderr cannot block sending.
    if _worker is None:
        if not _worker_lock.acquire(blocking=False):
            return False
        try:
            if _worker is None:
                def write():
                    while True:
                        logger, text = _queue.get()
                        try:
                            logger(text)
                        except Exception:
                            pass  # Diagnostics never change the command outcome.
                thread = threading.Thread(target=write, name='vqro-send-log', daemon=True)
                try:
                    thread.start()
                except RuntimeError:
                    return False
                _worker = thread
        finally:
            _worker_lock.release()
    try:
        _queue.put_nowait((log, line))
        return True
    except queue.Full:
        return False


class Reporter:
    def __init__(self, sink):
        self.sink = sink
        self.last = None
        self.suppressed = 0
        self.lock = threading.Lock()

    @classmethod
    def extension(cls, ext):
        return cls(lambda line: _enqueue(lambda text: ext.log(text), line))

    def offer(self, send_id, total, stages, now=None, delivery=None):
        if total <= THRESHOLD or not self.lock.acquire(blocking=False):
            return False
        try:
            now = time.monotonic() if now is None else now
            if self.last is not None and now - self.last < INTERVAL:
                self.suppressed = min(2 ** 64 - 1, self.suppressed + 1)
                return False
            ms = lambda seconds: min(_MAX_MS, max(0, int(seconds * 1000)))
            fields = {stage: stages.get(stage, 0.0) for stage in STAGES}
            fields['other'] = max(0.0, total - sum(fields.values()))
            slow = max(fields, key=fields.get)
            correlation = 'vqro-send:' + hashlib.sha256(send_id.encode(errors='replace')).hexdigest()
            # Every logging boundary hashes wire-shaped material again: a valid-looking caller value is not
            # proof that its producer actually hashed it. Match the client's and bridge's short hash.
            identity = hashlib.sha256(correlation.encode()).hexdigest()[:16]
            native = 'h:' + hashlib.sha256(delivery.encode()).hexdigest()[:16] if delivery else 'none'
            line = f'slow_send_agents send=h:{identity} delivery={native} total_ms={ms(total)}'
            line += ''.join(f' {stage}_ms={ms(value)}' for stage, value in fields.items())
            # Sample producer observation time before the detached logging handoff.
            timestamp = min(2 ** 64 - 1, max(0, time.time_ns() // 1_000_000))
            line += f' slow={slow} suppressed={self.suppressed} ts_unix_ms={timestamp}'
            assert len(line.encode()) + len('[agents] \n') <= 512
            try:
                accepted = self.sink(line)
            except Exception:
                accepted = False
            if not accepted:
                self.suppressed = min(2 ** 64 - 1, self.suppressed + 1)
                return False
            self.last = now
            self.suppressed = 0
            return True
        finally:
            self.lock.release()

    @contextmanager
    def trace(self, args=None, inherited=None):
        if inherited is not None:
            yield inherited
            return
        context = args.get('context') if isinstance(args, dict) else None
        send_id = context.get('send_id') if isinstance(context, dict) else None
        if (not isinstance(send_id, str) or not 1 <= len(send_id) <= 256
                or len(send_id.encode(errors='replace')) > 256):
            send_id = 'd:' + uuid.uuid4().hex
        trace = Trace(send_id)
        try:
            yield trace
        finally:
            # Even errors are measured; no error strings enter the record.
            now = time.monotonic()
            self.offer(send_id, now - trace.started, trace.times, now, delivery=trace.delivery)


class Trace:
    def __init__(self, send_id):
        self.delivery = None
        # The existing causal correlation envelope is only a diagnostic link. Never use client context as the
        # semantic delivery id: repeated diagnostic ids must not trip native dedupe/no-replay fences.
        self.correlation = 'vqro-send:' + hashlib.sha256(send_id.encode(errors='replace')).hexdigest()
        self.started = time.monotonic()
        self.times = {}

    @contextmanager
    def stage(self, name):
        assert name in STAGES
        start = time.monotonic()
        try:
            yield
        finally:
            self.times[name] = self.times.get(name, 0.0) + time.monotonic() - start

    @contextmanager
    def held(self, lock):
        with self.stage('lock_wait'):
            lock.acquire()
        with self.stage('lock_hold'):
            try:
                yield
            finally:
                lock.release()
