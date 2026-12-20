"""Snapshot fencing regressions for the stdlib extension helper (no running core)."""
import json
import pathlib
import queue
import sys
import threading
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "extensions"))
from vqro_ext import Extension, Vqro, VqroError, NOTIFICATION_BYTES


def snapshot(seq, value):
    return {"epoch": "boot", "seq": seq, "entries": {"doc/test/value": {"version": seq, "value": value}}, "resources": []}


def event(seq, value):
    return {"epoch": "boot", "seq": seq, "type": "entries", "data": {"changes": [{"key": "doc/test/value", "version": seq, "value": value}]}}


class ApplyDurability(unittest.TestCase):
    def test_apply_passes_read_only_version_preconditions_to_the_same_transaction(self):
        from types import SimpleNamespace
        ext=Extension.__new__(Extension); calls=[]
        ext.vqro=SimpleNamespace(call=lambda method,params:calls.append((method,params)) or {'txn':1})
        fences=[{'key':'layout/other','expect':4}]
        ext.apply([{'op':'set','key':'layout/main','value':{'tabs':[]}}],'guarded',preconditions=fences)
        self.assertEqual(calls[0][1]['preconditions'],fences)
        self.assertEqual(len(calls),1)

    def test_apply_passes_optional_durability_without_changing_the_default(self):
        from types import SimpleNamespace
        ext = Extension.__new__(Extension)
        calls = []
        ext.vqro = SimpleNamespace(call=lambda method, params: calls.append((method, params)) or {"txn": 1})
        ops = [{"op": "set", "key": "doc/view", "value": 1}]
        self.assertEqual(ext.apply(ops, "default"), {"txn": 1})
        self.assertEqual(ext.apply(ops, "navigation", durability="deferred"), {"txn": 1})
        self.assertEqual(calls, [
            ("workspace.apply", {"ops": ops, "note": "default"}),
            ("workspace.apply", {"ops": ops, "note": "navigation", "durability": "deferred"})])


class CommandInputHints(unittest.TestCase):
    def test_run_registers_optional_hint_and_replacement_clears_it(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        ext = Extension.__new__(Extension)
        ext.handlers, ext.titles, ext.inputs = {}, {}, {}
        ext.seq, ext.epoch, ext.event_types, ext.view_content = 0, "boot", [], None
        calls = []
        ext.vqro = SimpleNamespace(call=lambda method, params: calls.append((method, params)))
        ext.command("hinted", "Needs text", input="Message")(lambda args: None)
        ext.command("plain", "No text")(lambda args: None)
        with patch("vqro_ext.threading.Event"):
            ext.run()
        self.assertEqual(calls[:2], [
            ("command.register", {"name": "hinted", "title": "Needs text", "input": "Message"}),
            ("command.register", {"name": "plain", "title": "No text"})])
        calls.clear()
        ext.command("hinted", "No longer needs text")(lambda args: None)
        with patch("vqro_ext.threading.Event"):
            ext.run()
        self.assertNotIn("input", calls[0][1])


class LayoutSnapshotCoherence(unittest.TestCase):
    def test_active_layout_cannot_mix_a_version_with_a_concurrent_delete(self):
        ext=Extension.__new__(Extension)
        ext.cache_lock=threading.RLock()
        root={"tabs":[{"title":"old","node":{"view":"old"}}],"active":0}
        reached,done=threading.Event(),threading.Event()
        testcase=self
        class Entries(dict):
            def get(self,key,default=None):
                if key=="layout/main":
                    reached.set()
                    if not ext.cache_lock._is_owned():
                        testcase.assertTrue(done.wait(2))
                return super().get(key,default)
        ext.entries=Entries({"workspace/active":{"version":1,"value":{"layout":"main"}},
                             "layout/main":{"version":7,"value":root}})
        def writer():
            if reached.wait(2):
                with ext.cache_lock:
                    ext.entries={}
                done.set()
        thread=threading.Thread(target=writer)
        thread.start()
        try:
            result=ext.active_layout()
        finally:
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertTrue(done.is_set(),"concurrent cache replacement ran")
        self.assertEqual(result,("layout/main",7,root),"a cache race must not return version0/None to tabs.show")


class InvocationAttribution(unittest.TestCase):
    def vqro(self, handler):
        vqro = Vqro.__new__(Vqro)
        vqro.lock = threading.Lock()
        vqro.send_lock = threading.Lock()
        vqro.next = 1
        vqro.waiting = {}
        vqro._command_context = threading.local()
        vqro.handler = handler
        messages = []
        def send(message):
            messages.append(message)
            if "method" in message:
                slot = vqro.waiting[message["id"]]
                slot[1] = {"result": {"ok": True}}
                slot[0].set()
        vqro._send = send
        return vqro, messages

    def test_child_generic_hello_never_implicitly_attaches_supervision(self):
        from unittest.mock import patch
        with patch.dict("os.environ", {"VQRO_EXTENSION":"managed", "VQRO_EXTENSION_TOKEN":"fixture-token", "VQRO_PRINCIPAL":"extension:managed"}, clear=True):
            vqro, messages = self.vqro(None)
            vqro.call("hello", {"features":["child"]})
            hello = messages[-1]["params"]
            self.assertNotIn("extension", hello)
            self.assertNotIn("extension_token", hello)
            self.assertEqual(hello["identity"], {"kind":"principal", "principal":"extension:managed"}, "a reserved assertion is refused by core, never silently promoted")

    def test_generic_hello_explicitly_opts_into_configured_supervision(self):
        from unittest.mock import patch
        from vqro_ext import supervision_hello
        with patch.dict("os.environ", {"VQRO_EXTENSION":"managed", "VQRO_EXTENSION_TOKEN":"fixture-token", "VQRO_PRINCIPAL":"extension:managed"}, clear=True):
            vqro, messages = self.vqro(None)
            params = {"features":["fixture"]}
            vqro.call("hello", supervision_hello(params))
            hello = messages[-1]["params"]
            self.assertEqual((hello["extension"], hello["extension_token"]), ("managed", "fixture-token"))
            self.assertEqual(hello["identity"], {"kind":"principal", "principal":"extension:managed"})
            self.assertEqual(params, {"features":["fixture"]})
            explicit = {"extension":"other", "extension_token":"explicit", "identity":{"kind":"principal", "principal":"explicit"}}
            vqro.call("hello", explicit)
            self.assertEqual(messages[-1]["params"], explicit)
        with patch.dict("os.environ", {}, clear=True):
            vqro, messages = self.vqro(None)
            vqro.call("hello", {})
            self.assertEqual(messages[-1]["params"], {})

    def test_command_context_covers_workspace_and_nested_calls_without_mutating_params(self):
        params = {"ops": []}
        def handler(method, args):
            vqro.call("workspace.apply", params)
            vqro.call("workspace.revert", {"txn": 1})
            vqro.call("operational.register", {"name": "state"})
            vqro.call("operational.apply", {"domain": "state", "ops": []})
            vqro.call("command.invoke", {"name": "nested"})
            vqro.call("workspace.snapshot")
        vqro, messages = self.vqro(handler)
        vqro._dispatch({"id": 100, "method": "command.invoke", "params": {"invocation": "proof"}})
        requests = [msg for msg in messages if "method" in msg]
        self.assertEqual([msg["params"].get("invocation") for msg in requests], ["proof", "proof", "proof", "proof", "proof", None])
        self.assertNotIn("invocation", params)
        vqro.call("workspace.apply", params)
        self.assertNotIn("invocation", messages[-1]["params"], "scope ends with reply")

    def test_command_deadline_is_anchored_at_receipt_and_does_not_leak_to_events(self):
        seen, assumed = [], []
        def handler(method, args):
            seen.append(ext.command_deadline())
            assumed.append(ext.command_deadline(default_ms=30000))
            if method == 'command.invoke':
                vqro._dispatch({'method': 'event', 'params': {}})
                seen.append(ext.command_deadline())
        vqro, _ = self.vqro(handler)
        ext = Extension.__new__(Extension)
        ext.vqro = vqro
        vqro._dispatch({'id': 100, 'method': 'command.invoke', '_received_at': 10.0,
                       'params': {'invocation': 'proof', 'deadline_ms': 1250}})
        self.assertEqual(seen, [11.25, None, 11.25])
        self.assertIsNone(ext.command_deadline())
        self.assertIsNone(ext.command_deadline(default_ms=30000))
        self.assertEqual(assumed, [11.25, None])
        seen.clear()
        assumed.clear()
        vqro._dispatch({'id': 101, 'method': 'command.invoke', '_received_at': 10.0, 'params': {}})
        self.assertEqual(seen, [None, None, None], 'old cores do not invent a deadline')
        self.assertEqual(assumed, [40.0, None], 'explicit old-core fallback is anchored at receipt too')

    def test_guarded_invoke_requires_support_and_preserves_the_owner_precondition(self):
        vqro, messages = self.vqro(lambda *_: None)
        ext = Extension.__new__(Extension)
        ext.vqro, ext.info = vqro, {'provides': []}
        with self.assertRaises(VqroError) as unsupported:
            ext.invoke('launcher.finish_launch', {'host': 'r1'}, owner='ext:launcher')
        self.assertEqual(unsupported.exception.kind, 'unsupported')
        self.assertEqual(messages, [])
        ext.info['provides'] = ['ability/vqro.command-owner@1']
        ext.invoke('launcher.finish_launch', {'host': 'r1'}, owner='ext:launcher')
        self.assertEqual(messages[-1]['params']['owner'], 'ext:launcher')

    def test_slot_and_send_lock_contention_cannot_dispatch_after_the_budget(self):
        from unittest.mock import patch
        for send_lock in (False, True):
            with self.subTest(send_lock=send_lock):
                now, errors = [0.0], []
                attempted = threading.Event()
                class Lock:
                    def __init__(self):
                        self.raw, self.timeouts = threading.Lock(), []
                    def acquire(self, *args, **kwargs):
                        self.timeouts.append(kwargs.get('timeout'))
                        attempted.set()
                        return self.raw.acquire(*args, **kwargs)
                    def release(self): self.raw.release()
                    def __enter__(self): self.acquire(); return self
                    def __exit__(self, *_): self.release()
                def handler(method, args):
                    vqro.call('command.invoke', {'name': 'must-not-dispatch-after-contention'})
                vqro, messages = self.vqro(handler)
                lock = Lock()
                if send_lock:
                    vqro.send_lock = lock
                    class Socket:
                        def sendall(self, wire):
                            message = json.loads(wire)
                            messages.append(message)
                            if 'method' in message:
                                slot = vqro.waiting[message['id']]
                                slot[1] = {'result': {'ok': True}}
                                slot[0].set()
                    vqro.sock = Socket()
                    vqro._send = Vqro._send.__get__(vqro, Vqro)
                else:
                    vqro.lock = lock
                lock.raw.acquire()
                def run():
                    try:
                        vqro._dispatch({'id': 100, 'method': 'command.invoke', '_received_at': 0.0,
                                        'params': {'invocation': 'proof', 'deadline_ms': 1000}})
                    except BaseException as error:
                        errors.append(error)
                with patch('vqro_ext.time.monotonic', side_effect=lambda: now[0]):
                    worker = threading.Thread(target=run, daemon=True)
                    worker.start()
                    try:
                        self.assertTrue(attempted.wait(5))
                        now[0] = 2.0  # deadline passes while the actual lock is held
                    finally:
                        if lock.raw.locked(): lock.raw.release()
                        worker.join(5)
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
                self.assertFalse(any('method' in message for message in messages), messages)
                self.assertTrue(any(value is not None and value <= 1 for value in lock.timeouts), lock.timeouts)
                self.assertEqual(vqro.waiting, {})

    def test_blocked_admitted_writer_does_not_block_another_arrived_reply(self):
        from unittest.mock import patch
        now, errors, reader_errors = [0.0], [], []
        writing, release, delivered = threading.Event(), threading.Event(), threading.Event()
        vqro, _ = self.vqro(lambda *_: None)
        other = threading.Event()
        vqro.waiting[99] = [other, None, None]
        test = self
        class Socket:
            def sendall(self, wire):
                message = json.loads(wire)
                test.assertIn(message['id'], vqro.waiting, 'pending entry must precede write admission')
                writing.set()
                release.wait()  # only the test releases this admitted write
        vqro.sock = Socket()
        vqro._send = Vqro._send.__get__(vqro, Vqro)
        def write():
            try:
                with vqro.budget(1.0):
                    vqro.call('resource.invoke', {'resource': 'r1', 'op': 'agent.session'})
            except BaseException as error:
                errors.append(error)
        def read():
            try:
                vqro._line({'id': 99, 'result': {'other_reply': True}}, 64)
                delivered.set()
            except BaseException as error:
                reader_errors.append(error)
        with patch('vqro_ext.time.monotonic', side_effect=lambda: now[0]):
            writer = threading.Thread(target=write, daemon=True)
            reader = threading.Thread(target=read, daemon=True)
            writer.start()
            try:
                self.assertTrue(writing.wait(5))
                now[0] = 2.0  # admitted write is outside cancellation, not outside no-replay
                reader.start()
                self.assertTrue(delivered.wait(5), 'reader must deliver while the writer is STILL held')
                self.assertTrue(other.is_set())
                self.assertTrue(writer.is_alive())
                self.assertEqual(vqro.waiting[99][1]['result'], {'other_reply': True})
            finally:
                release.set()
                writer.join(5)
                if reader.ident is not None: reader.join(5)
        self.assertFalse(writer.is_alive())
        self.assertFalse(reader.is_alive())
        self.assertEqual(reader_errors, [])
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], VqroError)
        self.assertEqual(errors[0].data['outcome'], 'indeterminate')
        self.assertTrue(errors[0].data['sent'])
        self.assertNotIn(1, vqro.waiting)

    def test_reply_arriving_during_an_admitted_write_is_not_lost_on_expiry(self):
        from unittest.mock import patch
        now = [0.0]
        vqro, _ = self.vqro(lambda *_: None)
        # Isolate receipt preservation from the independent-reader regression:
        # reentrancy lets the old shared-lock implementation reach this case.
        vqro.lock = threading.RLock()
        class Socket:
            def sendall(self, wire):
                message = json.loads(wire)
                vqro._line({'id': message['id'], 'result': {'observed': True}}, 64)
                now[0] = 2.0
        vqro.sock = Socket()
        vqro._send = Vqro._send.__get__(vqro, Vqro)
        with patch('vqro_ext.time.monotonic', side_effect=lambda: now[0]), vqro.budget(1.0):
            result = vqro.call('resource.invoke', {'resource': 'r1', 'op': 'agent.session'})
        self.assertEqual(result, {'observed': True})
        self.assertEqual(vqro.waiting, {})

    def test_write_failure_after_admission_is_indeterminate_and_not_replayed(self):
        from unittest.mock import patch
        attempts = []
        def handler(method, args):
            vqro.call('resource.invoke', {'resource': 'r1', 'op': 'agent.session'})
        vqro, messages = self.vqro(handler)
        class Socket:
            def sendall(self, wire):
                message = json.loads(wire)
                if 'method' in message:
                    attempts.append(message)
                    raise BrokenPipeError('synthetic write may have begun')
                messages.append(message)
        vqro.sock = Socket()
        vqro._send = Vqro._send.__get__(vqro, Vqro)
        with patch('vqro_ext.time.monotonic', return_value=0.0):
            vqro._dispatch({'id': 100, 'method': 'command.invoke', '_received_at': 0.0,
                           'params': {'invocation': 'proof', 'deadline_ms': 10000}})
        self.assertEqual(len(attempts), 1)
        self.assertEqual(messages[-1]['error']['data']['outcome'], 'indeterminate')
        self.assertTrue(messages[-1]['error']['data']['sent'])
        self.assertEqual(vqro.waiting, {})

    def test_nested_invokes_and_effects_receive_only_the_remaining_callback_budget(self):
        from unittest.mock import patch
        def handler(method, args):
            vqro.call('command.invoke', {'name': 'nested', 'deadline_ms': 9000})
            vqro.call('resource.invoke', {'resource': 'r1', 'op': 'agent.session', 'deadline_ms': 8000})
        vqro, messages = self.vqro(handler)
        with patch('vqro_ext.time.monotonic', return_value=10.5):
            vqro._dispatch({'id': 100, 'method': 'command.invoke', '_received_at': 10.0,
                           'params': {'invocation': 'proof', 'deadline_ms': 1250}})
        calls = [message for message in messages if 'method' in message]
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(0 < message['params']['deadline_ms'] <= 750 for message in calls), calls)

    def test_scoped_budget_caps_reply_wait_and_cancellation_stops_later_steps(self):
        from unittest.mock import patch
        cancelled, waits = threading.Event(), []
        def handler(method, args):
            with vqro.budget(10.6, cancel=cancelled):
                vqro.call('workspace.apply', {'ops': []})
                cancelled.set()
                vqro.call('command.invoke', {'name': 'must-not-dispatch'})
        vqro, messages = self.vqro(handler)
        original_send = vqro._send
        def send(message):
            if 'method' in message:
                messages.append(message)
            else:
                original_send(message)
        def reply(event, timeout=None):
            waits.append(timeout)
            slot = next(iter(vqro.waiting.values()))
            slot[1] = {'result': {'ok': True}}
            event.set()
            return True
        vqro._send = send
        with patch('vqro_ext.time.monotonic', return_value=10.5), \
             patch('vqro_ext.threading.Event.wait', autospec=True, side_effect=reply):
            vqro._dispatch({'id': 100, 'method': 'command.invoke', '_received_at': 10.0,
                           'params': {'invocation': 'proof', 'deadline_ms': 1250}})
        self.assertEqual(len(waits), 1)
        self.assertGreater(waits[0], 0)
        self.assertLessEqual(waits[0], 0.10001)
        self.assertEqual([message['method'] for message in messages if 'method' in message], ['workspace.apply'])
        self.assertEqual(messages[-1]['error']['data']['reason'], 'callback_cancelled')
        self.assertFalse(messages[-1]['error']['data']['sent'])

    def test_expired_callback_sends_no_nested_request(self):
        from unittest.mock import patch
        def handler(method, args):
            vqro.call('command.invoke', {'name': 'too-late'})
        vqro, messages = self.vqro(handler)
        with patch('vqro_ext.time.monotonic', return_value=12.0):
            vqro._dispatch({'id': 100, 'method': 'command.invoke', '_received_at': 10.0,
                           'params': {'invocation': 'proof', 'deadline_ms': 1250}})
        self.assertFalse(any('method' in message for message in messages))
        self.assertEqual(messages[-1]['error']['data']['kind'], 'timeout')

    def test_nested_commands_inherit_the_invoking_window_layout_unless_given_one(self):
        def handler(method, args):
            vqro.call("command.invoke", {"name": "nested", "args": {"x": 1}})
            vqro.call("command.invoke", {"name": "explicit", "args": {"context": {"layout": "other"}}})
            vqro.call("command.invoke", {"name": "bare"})
        vqro, messages = self.vqro(handler)
        vqro._dispatch({"id": 100, "method": "command.invoke", "params": {"invocation": "proof", "args": {"context": {"layout": "ws-a", "path": [0]}}}})
        sent = {m["params"]["name"]: m["params"].get("args") for m in messages if m.get("method") == "command.invoke"}
        self.assertEqual(sent, {"nested": {"x": 1, "context": {"layout": "ws-a"}}, "explicit": {"context": {"layout": "other"}},
                                "bare": {"context": {"layout": "ws-a"}}})
        vqro.call("command.invoke", {"name": "after"})
        self.assertNotIn("args", messages[-1]["params"], "scope ends with reply")

    def test_events_and_detached_threads_do_not_inherit_a_user_command(self):
        def handler(method, args):
            if method == "command.invoke":
                vqro._dispatch({"method": "event", "params": {}})
                thread = threading.Thread(target=lambda: vqro.call("workspace.apply", {"note": "background"}))
                thread.start(); thread.join(2)
                self.assertFalse(thread.is_alive())
                vqro.call("workspace.apply", {"note": "command"})
            else:
                vqro.call("workspace.apply", {"note": "event"})
        vqro, messages = self.vqro(handler)
        vqro._dispatch({"id": 100, "method": "command.invoke", "params": {"invocation": "proof"}})
        requests = [msg["params"] for msg in messages if msg.get("method") == "workspace.apply"]
        self.assertEqual({p["note"]: p.get("invocation") for p in requests}, {"event": None, "background": None, "command": "proof"})

    def test_failed_handler_clears_context_and_explicit_claims_are_not_rewritten(self):
        def handler(method, args):
            vqro.call("workspace.apply", {"on_behalf_of": "explicit-invalid-proof"})
            raise RuntimeError("failed after work")
        vqro, messages = self.vqro(handler)
        vqro._dispatch({"id": 100, "method": "command.invoke", "params": {"invocation": "proof"}})
        self.assertEqual(messages[0]["params"]["on_behalf_of"], "explicit-invalid-proof")
        self.assertIn("error", messages[-1])
        vqro.call("workspace.apply", {})
        self.assertNotIn("on_behalf_of", messages[-1]["params"])

    def test_concurrent_invocations_keep_their_own_context(self):
        from concurrent.futures import ThreadPoolExecutor
        barrier = threading.Barrier(2)
        def handler(method, args):
            barrier.wait(2)
            vqro.call("workspace.apply", {"note": args["name"]})
        vqro, messages = self.vqro(handler)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(vqro._dispatch, {"id": i, "method": "command.invoke", "params": {"invocation": name, "name": name}})
                       for i, name in enumerate(("a", "b"), 100)]
            for future in futures: future.result(3)
        requests = [msg["params"] for msg in messages if msg.get("method") == "workspace.apply"]
        self.assertEqual({p["note"]: p.get("invocation") for p in requests}, {"a": "a", "b": "b"})
        self.assertFalse(any("error" in msg for msg in messages))


class InboundBounds(unittest.TestCase):
    def test_notification_bytes_stay_charged_until_callback_finishes(self):
        vqro = Vqro.__new__(Vqro)
        vqro.notes = queue.Queue(maxsize=128)
        vqro.note_lock = threading.Lock()
        vqro.note_bytes = 0
        vqro.handler = lambda method, params: None
        msg = {"method":"event", "params":{}}
        accepted = 0
        while vqro._queue_note(msg, 65536):
            accepted += 1
        self.assertEqual(accepted, NOTIFICATION_BYTES // 65536)
        self.assertLessEqual(vqro.note_bytes, NOTIFICATION_BYTES)
        vqro._note(*vqro.notes.get_nowait())
        self.assertTrue(vqro._queue_note(msg, 65536))
        while not vqro.notes.empty():
            vqro._note(*vqro.notes.get_nowait())
        self.assertEqual(vqro.note_bytes, 0)

    def test_tiny_notifications_have_a_metadata_and_count_bound(self):
        vqro = Vqro.__new__(Vqro)
        vqro.notes = queue.Queue(maxsize=128)
        vqro.note_lock = threading.Lock()
        vqro.note_bytes = 0
        count = 0
        while vqro._queue_note({}, 1):
            count += 1
        self.assertEqual(count, 128)
        self.assertEqual(vqro.note_bytes, 128*64)


class NotificationRecovery(unittest.TestCase):
    def vqro(self):
        vqro = Vqro.__new__(Vqro)
        vqro.notes = queue.Queue(maxsize=128)
        vqro.note_lock = threading.Lock()
        vqro.note_bytes = 0
        vqro.recover_notifications = True
        vqro.note_gap = None
        vqro.handler = lambda *_: None
        return vqro

    def test_overflow_collapses_waiting_notifications_into_one_local_gap(self):
        vqro = self.vqro()
        msg = {"method": "event", "params": event(2, "obsolete")}
        for _ in range(129):
            self.assertTrue(vqro._queue_note(msg, 64), "recovering extensions must not disconnect")
        self.assertEqual(vqro.notes.qsize(), 1)
        marker, charge = vqro.notes.get_nowait()
        self.assertEqual(marker["method"], "missed")
        self.assertEqual(marker["params"]["reason"], "notification_backlog")
        self.assertEqual(vqro.note_bytes, 64)
        for _ in range(100):
            self.assertTrue(vqro._queue_note(msg, 64))
        self.assertTrue(vqro.notes.empty(), "one pending gap replaces the dropped prefix")
        vqro._note(marker, charge)
        self.assertEqual(vqro.note_bytes, 0)

    def test_failed_recovery_disconnects_instead_of_continuing_with_a_divergent_cache(self):
        vqro = self.vqro()
        class Socket:
            closed = False
            def shutdown(self, _): self.closed = True
        vqro.sock = Socket()
        def failed(*_): raise VqroError("snapshot overloaded", "overloaded")
        vqro.handler = failed
        vqro._queue_note({}, NOTIFICATION_BYTES)
        self.assertFalse(vqro._note(*vqro.notes.get_nowait()))
        self.assertTrue(vqro.sock.closed)
        self.assertEqual(vqro.note_bytes, 0)

    def test_snapshot_fences_dropped_events_but_retains_events_during_recovery(self):
        vqro = self.vqro()
        ext = Extension.__new__(Extension)
        ext.cache_lock = threading.RLock()
        ext.listeners = []
        ext._load(snapshot(1, "old"))
        def snapshot_call(method):
            self.assertIsNone(vqro.note_gap, "recovery must buffer new deltas before requesting its snapshot")
            vqro._queue_note({"method": "event", "params": event(11, "after snapshot")}, 64)
            return snapshot(10, "snapshot")
        ext.vqro = type("Core", (), {"call": staticmethod(snapshot_call)})()
        vqro.handler = ext._handle
        vqro._queue_note({"method": "event", "params": event(2, "in flight")}, 2*1024*1024)
        active = vqro.notes.get_nowait()
        vqro._queue_note({"method": "event", "params": event(3, "dropped")}, 3*1024*1024)
        self.assertLessEqual(vqro.note_bytes, NOTIFICATION_BYTES)
        vqro._note(*active)
        vqro._note(*vqro.notes.get_nowait())
        self.assertEqual(ext.seq, 10)
        vqro._note(*vqro.notes.get_nowait())
        self.assertEqual(ext.seq, 11)
        self.assertEqual(ext.value("doc/test/value"), "after snapshot")
        self.assertEqual(vqro.note_bytes, 0)


class SnapshotFence(unittest.TestCase):
    def extension(self):
        ext = Extension.__new__(Extension)
        ext.cache_lock = threading.RLock()
        ext.listeners = []
        ext._load(snapshot(1, "old"))
        return ext

    def test_queued_pre_snapshot_event_cannot_regress_cache(self):
        ext = self.extension()

        class Vqro:
            def call(self, method):
                return snapshot(3, "current")

        ext.vqro = Vqro()
        ext._handle("missed", {})
        ext._handle("event", event(2, "stale"))
        self.assertEqual(ext.value("doc/test/value"), "current")
        ext._handle("event", event(4, "new"))
        self.assertEqual(ext.value("doc/test/value"), "new")
        self.assertEqual(ext.seq, 4)

    def test_listeners_do_not_hold_cache_lock_across_extension_code(self):
        ext = self.extension()

        class Vqro:
            def call(self, method):
                return snapshot(3, "fresh")

        ext.vqro = Vqro()

        def listener(kind, data):
            thread = threading.Thread(target=ext.fresh)
            thread.start()
            thread.join(1)
            self.assertFalse(thread.is_alive(), "a listener must not block command-thread refreshes")

        ext.listeners.append(listener)
        ext._handle("event", event(2, "event"))
        self.assertEqual(ext.seq, 3)

    def test_command_thread_snapshot_is_serialized_with_notifications(self):
        ext = self.extension()
        requested = threading.Event()
        release = threading.Event()
        attempted = threading.Event()

        class Vqro:
            def call(self, method):
                requested.set()
                if not release.wait(2):
                    raise AssertionError("snapshot was not released")
                return snapshot(2, "snapshot")

        ext.vqro = Vqro()
        fresh = threading.Thread(target=ext.fresh)
        fresh.start()
        self.assertTrue(requested.wait(2))

        def notify():
            attempted.set()
            ext._handle("event", event(3, "new"))

        notification = threading.Thread(target=notify)
        notification.start()
        self.assertTrue(attempted.wait(2))
        release.set()
        fresh.join(2)
        notification.join(2)
        self.assertFalse(fresh.is_alive())
        self.assertFalse(notification.is_alive())
        self.assertEqual(ext.value("doc/test/value"), "new")
        self.assertEqual(ext.seq, 3)


class PartialResources(unittest.TestCase):
    def test_partial_resource_events_merge_onto_the_cached_record(self):
        ext = SnapshotFence.extension(self)
        ext._handle("event", {"epoch": "boot", "seq": 2, "type": "resource", "data": {"id": "r1", "argv": ["pi"], "status": {"state": "idle"}}})
        ext._handle("event", {"epoch": "boot", "seq": 3, "type": "resource", "partial": True, "data": {"id": "r1", "status": {"state": "working"}}})
        self.assertEqual(ext.resources["r1"], {"id": "r1", "argv": ["pi"], "status": {"state": "working"}})

    def test_partial_event_without_a_base_reloads_the_snapshot(self):
        ext = SnapshotFence.extension(self)

        class Vqro:
            calls = 0

            def call(self, method):
                Vqro.calls += 1
                return dict(snapshot(5, "x"), resources=[{"id": "r9", "argv": ["sh"], "status": None}])

        ext.vqro = Vqro()
        ext._handle("event", {"epoch": "boot", "seq": 2, "type": "resource", "partial": True, "data": {"id": "r9", "status": "busy"}})
        self.assertEqual(Vqro.calls, 1)
        self.assertEqual(ext.resources["r9"]["argv"], ["sh"])


class FakeCore:
    """workspace.apply with versions and compare-and-set, like the core (src/store.rs)."""

    def __init__(self, entries):
        self.entries = {k: {"version": 1, "value": v} for k, v in entries.items()}
        self.applied = []
        self.interfere = None  # one-shot: a concurrent writer's (key, value) applied before the next apply

    def call(self, method, params=None):
        from vqro_ext import VqroError
        if method == "workspace.snapshot":
            return {"epoch": "boot", "seq": 1, "entries": {k: dict(e) for k, e in self.entries.items()}, "resources": []}
        assert method == "workspace.apply", method
        if self.interfere:
            key, value = self.interfere
            self.interfere = None
            old = self.entries.get(key, {"version": 0})
            self.entries[key] = {"version": old["version"] + 1, "value": value}
        for op in params["ops"]:
            current = self.entries.get(op["key"], {"version": 0})["version"]
            if op.get("expect") is not None and op["expect"] != current:
                raise VqroError(f"{op['key']}: version {current}, expected {op['expect']}", "conflict")
        changes = []
        for op in params["ops"]:
            if op["op"] == "set":
                version = self.entries.get(op["key"], {"version": 0})["version"] + 1
                self.entries[op["key"]] = {"version": version, "value": op["value"]}
                changes.append({"key": op["key"], "version": version})
            else:
                self.entries.pop(op["key"], None)
                changes.append({"key": op["key"], "version": None})
        self.applied.append(params["ops"])
        return {"txn": len(self.applied), "changes": changes}


class Contributions(unittest.TestCase):
    def extension(self, entries, name="tabs"):
        core = FakeCore(entries)
        ext = Extension.__new__(Extension)
        ext.name = name
        ext.cache_lock = threading.RLock()
        ext.listeners = []
        ext.vqro = core
        ext._load(core.call("workspace.snapshot"))
        return ext, core

    def test_first_contribution_removes_entries_this_extension_no_longer_declares(self):
        ext, core = self.extension({
            "menu/tabs.new": {"label": "New", "command": "tabs.open", "owner": "tabs"},
            "menu/tabs.old": {"label": "Old item", "command": "tabs.old", "owner": "tabs"},
            "binding/tabs.old": {"key": "o", "command": "tabs.old", "owner": "tabs"},
            "view/tabs.old": {"kind": "panel", "owner": "tabs"},
        })
        ext.contribute({"menu/tabs.new": {"label": "New", "command": "tabs.open"}})
        self.assertEqual(set(core.entries), {"menu/tabs.new"})
        self.assertEqual(len(core.applied), 1, "one transaction")
        self.assertTrue(all(op["op"] == "delete" and op["expect"] == 1 for op in core.applied[0]))
        self.assertEqual(set(ext.entries), {"menu/tabs.new"}, "the cache follows")

    def test_entries_of_others_and_unowned_or_other_namespaces_are_never_touched(self):
        ext, core = self.extension({
            "menu/panes.split": {"label": "Split", "command": "panes.split", "owner": "panes"},
            "binding/keys.n": {"key": "n", "command": "tabs.open", "owner": "keys"},
            "view/term-r1": {"kind": "terminal", "resource": "r1"},
            "doc/tabs/state": {"owner": "tabs", "last": 3},
            "layout/main": {"tabs": [], "owner": "tabs"},
        })
        before = {k: dict(e) for k, e in core.entries.items()}
        ext.contribute({"menu/tabs.new": {"label": "New", "command": "tabs.open"}})
        for key, e in before.items():
            self.assertEqual(core.entries[key], e, key)
        self.assertIn("menu/tabs.new", core.entries)

    def test_incremental_contributions_opt_out_and_later_calls_only_add(self):
        ext, core = self.extension({"menu/tabs.kept": {"label": "Kept", "command": "x", "owner": "tabs"}})
        ext.contribute({"menu/tabs.a": {"label": "A", "command": "a"}}, exclusive=False)
        ext.contribute({"menu/tabs.b": {"label": "B", "command": "b"}})  # not the first call: adds only
        self.assertEqual(set(core.entries), {"menu/tabs.kept", "menu/tabs.a", "menu/tabs.b"})
        # An explicit exclusive call with the full set reconciles.
        ext.contribute({"menu/tabs.a": {"label": "A", "command": "a"}, "menu/tabs.b": {"label": "B", "command": "b"}}, exclusive=True)
        self.assertEqual(set(core.entries), {"menu/tabs.a", "menu/tabs.b"})

    def test_unchanged_set_writes_nothing_and_a_conflict_refreshes_and_retries(self):
        ext, core = self.extension({"menu/tabs.new": {"label": "New", "command": "tabs.open", "owner": "tabs"}})
        ext.contribute({"menu/tabs.new": {"label": "New", "command": "tabs.open"}})
        self.assertEqual(core.applied, [])
        ext2, core2 = self.extension({"menu/tabs.old": {"label": "Old", "command": "o", "owner": "tabs"}})
        # Someone else edits the stale item just before our delete lands: we reload and retry.
        core2.interfere = ("menu/tabs.old", {"label": "Old (edited)", "command": "o", "owner": "tabs"})
        ext2.contribute({"menu/tabs.new": {"label": "New", "command": "tabs.open"}})
        self.assertEqual(set(core2.entries), {"menu/tabs.new"})
        self.assertEqual(len(core2.applied), 1, "the conflicting attempt applied nothing")


class ListenerConflicts(unittest.TestCase):
    """Soak 2 P1-A: a listener's compare-and-set conflict during missed-recovery marked tabs failed."""

    def setup(self, conflicts):
        vqro = NotificationRecovery.vqro(self)
        class Socket:
            closed = False
            def shutdown(self, _): self.closed = True
        vqro.sock = Socket()
        core = FakeCore({"layout/main": {"view": "a"}})
        core.snapshots = 0
        apply = core.call
        busy = {"left": conflicts}
        def call(method, params=None):
            if method == "workspace.snapshot":
                core.snapshots += 1
            elif busy["left"] > 0:  # a concurrent writer lands just before each of our writes
                busy["left"] -= 1
                core.interfere = ("layout/main", {"view": "other", "n": busy["left"]})
            return apply(method, params)
        deferred = []
        transport = type("Transport", (), {"call": staticmethod(call), "defer": staticmethod(lambda msg, delay: deferred.append((msg, delay)))})()
        ext = Extension.__new__(Extension)
        ext.name = "tabs"
        ext.event_types = ["entries", "resource", "resource.removed"]
        ext.cache_lock = threading.RLock()
        ext.listeners = []
        ext.vqro = transport
        ext._load(core.call("workspace.snapshot"))
        vqro.handler = ext._handle
        writes = []
        @ext.on_event
        def mark(kind, data):
            # Like tabs.resource_state: rewrite layout/main from the cache with compare-and-set.
            def attempt():
                ext.apply([{"op": "set", "key": "layout/main", "value": {"view": "marked"}, "expect": ext.version("layout/main")}], "mark")
                writes.append(kind)
            ext.retrying(attempt)
        return vqro, core, ext, deferred, writes

    def test_conflicts_during_local_gap_recovery_defer_instead_of_disconnecting(self):
        vqro, core, ext, deferred, writes = self.setup(conflicts=5)
        vqro._queue_note({}, NOTIFICATION_BYTES)  # overflow: one local gap marker
        marker = vqro.notes.get_nowait()
        self.assertEqual(marker[0]["method"], "missed")
        self.assertTrue(vqro._note(*marker), "a write conflict is not a failed cache recovery")
        self.assertFalse(vqro.sock.closed)
        self.assertEqual(writes, [])
        self.assertEqual(len(deferred), 1, "the reaction is retried later, not dropped")
        # Later events bring the concurrent writes into the cache; the deferred retry converges.
        for _ in range(10):
            if writes:
                break
            ext._load(core.call("workspace.snapshot"))  # stands in for the entries events
            msg, delay = deferred.pop(0)
            self.assertLessEqual(delay, 7.5, "bounded backoff")
            vqro._queue_note(msg, 64)
            self.assertTrue(vqro._note(*vqro.notes.get_nowait()))
        self.assertEqual(writes, ["missed"])
        self.assertEqual(core.entries["layout/main"]["value"], {"view": "marked"})
        self.assertEqual(deferred, [], "nothing left pending once it converged")

    def test_listener_conflicts_do_not_reload_the_snapshot_when_events_keep_the_cache(self):
        vqro, core, ext, deferred, writes = self.setup(conflicts=1)
        before = core.snapshots
        vqro._queue_note({"method": "event", "params": event(2, "x")}, 64)
        self.assertTrue(vqro._note(*vqro.notes.get_nowait()))
        self.assertEqual(core.snapshots, before, "entries events, not a multi-MB snapshot, catch the cache up")
        self.assertEqual(len(deferred), 1)

    def test_other_listeners_still_run_after_one_fails(self):
        vqro, core, ext, deferred, writes = self.setup(conflicts=0)
        seen = []
        ext.listeners.insert(0, lambda *_: (_ for _ in ()).throw(ValueError("bug in a listener")))
        ext.on_event(lambda kind, data: seen.append(kind))
        vqro._queue_note({"method": "event", "params": event(2, "x")}, 64)
        self.assertTrue(vqro._note(*vqro.notes.get_nowait()))
        self.assertEqual(seen, ["entries"])
        self.assertEqual(writes, ["entries"])


@unittest.skipIf(sys.platform == "win32", "scripted child/core fixture uses AF_UNIX; thread/cache unit controls remain portable")
class ListenerConflictsOverASocket(unittest.TestCase):
    """The same soak sequence with real Vqro threads and timers, against a scripted core: a slow
    listener lets 300 events overflow the queue (local gap), then the recovery's layout write
    conflicts 4 times with a concurrent writer. The child must stay connected and converge."""

    CHILD = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
from vqro_ext import Extension
ext = Extension("tabs", event_types=["entries"])
slow = [True]
@ext.on_event
def mark(kind, data):
    if slow[0]:
        slow[0] = False
        time.sleep(1.0)  # the queue overflows meanwhile
    if kind != "missed" or ext.value("layout/main") == {"marked": True}:
        return
    ext.retrying(lambda: ext.apply([{"op": "set", "key": "layout/main", "value": {"marked": True}, "expect": ext.version("layout/main")}], "mark"))
time.sleep(30)
'''

    def test_recovery_conflicts_converge_without_disconnecting(self):
        import json, os, socket, subprocess, tempfile
        d = tempfile.mkdtemp(prefix="pext")
        path = os.path.join(d, "s")
        srv = socket.socket(socket.AF_UNIX); srv.bind(path); srv.listen(1)
        ext_dir = str(pathlib.Path(__file__).resolve().parents[1] / "extensions")
        child = subprocess.Popen([sys.executable, "-c", self.CHILD, ext_dir], env={"PATH": os.environ.get("PATH", ""), "VQRO_SOCKET": path},
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        conn = None
        try:
            srv.settimeout(10); conn, _ = srv.accept()
            state = {"seq": 1, "version": 1, "value": {"tabs": []}, "conflicts": 4, "applied": None}
            def send(obj): conn.sendall((json.dumps(obj) + "\n").encode())
            buf = [b""]
            def readline():
                while b"\n" not in buf[0]:
                    data = conn.recv(65536)
                    if not data: return b""
                    buf[0] += data
                line, buf[0] = buf[0].split(b"\n", 1)
                return line
            def entries_event():
                state["seq"] += 1
                send({"jsonrpc": "2.0", "method": "event", "params": {"epoch": "E", "seq": state["seq"], "type": "entries", "data": {"changes": [
                    {"key": "layout/main", "version": state["version"], "value": state["value"]}]}}})
            def snap():
                return {"epoch": "E", "seq": state["seq"], "entries": {"layout/main": {"version": state["version"], "value": state["value"]}}, "resources": []}
            flooded = False
            deadline = time.time() + 25
            conn.settimeout(1)
            while time.time() < deadline and state["applied"] is None:
                try: line = readline()
                except socket.timeout: continue
                if not line: break
                m = json.loads(line)
                method, i = m.get("method"), m.get("id")
                if method == "hello": send({"jsonrpc": "2.0", "id": i, "result": {"epoch": "E", "seq": 1}})
                elif method == "workspace.snapshot":
                    send({"jsonrpc": "2.0", "id": i, "result": snap()})
                    if not flooded:
                        flooded = True
                        for _ in range(300):
                            state["version"] += 1; state["value"] = {"tabs": [], "n": state["version"]}; entries_event()
                elif method == "workspace.apply":
                    op = m["params"]["ops"][0]
                    if state["conflicts"] > 0:  # a concurrent writer lands first, its event arrives too
                        state["conflicts"] -= 1
                        state["version"] += 1; state["value"] = {"tabs": [], "other": state["conflicts"]}; entries_event()
                    if op["expect"] != state["version"]:
                        send({"jsonrpc": "2.0", "id": i, "error": {"code": -32000, "message": "layout/main moved", "data": {"kind": "conflict"}}})
                    else:
                        state["version"] += 1; state["value"] = op["value"]; state["applied"] = state["version"]
                        send({"jsonrpc": "2.0", "id": i, "result": {"txn": 1, "changes": [{"key": "layout/main", "version": state["version"]}]}})
                        entries_event()
                elif i is not None:
                    send({"jsonrpc": "2.0", "id": i, "result": {}})
            time.sleep(0.3)
            alive = child.poll() is None
        finally:
            child.kill(); out = child.communicate()[0].decode(errors="replace")
            if conn is not None:
                conn.close()
            srv.close()
            import shutil; shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(conn.fileno(), -1, "the accepted core socket is owned by this fixture too")
        self.assertTrue(flooded)
        self.assertNotIn("notification recovery failed", out)
        self.assertTrue(alive, "the extension must not exit over a write conflict:\n" + out)
        self.assertIsNotNone(state["applied"], "the deferred reaction converged:\n" + out)
        self.assertEqual(state["value"], {"marked": True})
        self.assertIn("listener write conflicted", out)


class LayoutHelpers(unittest.TestCase):
    def test_views_in_walks_splits_and_tabs(self):
        # Regression: views_in lost its recursion and return in f553c6c, which broke panes.close.
        from vqro_ext import views_in
        layout = {"children": [{"view": "sidebar"}, {"active": 0, "tabs": [
            {"title": "a", "node": {"split": "h", "children": [{"view": "term-r1"}, {"view": "term-r2"}]}},
            {"title": "b", "node": {"view": "agents-r8"}}]}]}
        self.assertEqual(views_in(layout), ["sidebar", "term-r1", "term-r2", "agents-r8"])
        self.assertEqual(views_in({"view": "x"}), ["x"])


if __name__ == "__main__":
    unittest.main()
