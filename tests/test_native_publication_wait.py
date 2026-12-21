"""Native publication waits use SDK resource events, not repeated inventory RPCs.

No processes, sockets, credentials or native sessions; EventCore drives the actual
SDK cache/notification path. Real short deadlines also catch legacy timeout loops.
"""
import copy
import threading
import time
import types
import unittest
from unittest.mock import patch

from test_agent_launch_events import EventCore
from test_codex_launcher import Codex
import test_claude_restore
import agent_launch_wait


class PublicationTests(unittest.TestCase):
    def codex(self, publish=None, result_session=None):
        core = EventCore()
        launcher = Codex(core)
        core.register_agent()
        original = core.call
        invoked = threading.Event()
        def call(method, args=None):
            if method == 'resource.invoke' and args.get('op') == 'agent.session':
                core.calls.append((method, copy.deepcopy(args)))
                invoked.set()
                if publish:
                    publish(core)
                return {'outcome': 'observed', 'data': {'session': {'id': result_session or 'exact'}}}
            return original(method, args)
        core.call = call
        return core, lambda: launcher.initialize_session('r2', None), invoked

    def claude(self, publish=None):
        fixture = test_claude_restore.RestoreTests()
        fixture.setUp()
        core = EventCore()
        Codex(core)  # installs the shared event listener before effects
        fixture.obj.ext = core
        invoked = threading.Event()
        original = core.call
        def call(method, args=None):
            if method == 'workspace.snapshot':
                return original(method, args)
            if method == 'resource.spawn':
                fixture.calls.append((method, copy.deepcopy(args)))
                invoked.set()
                if publish:
                    publish(core)
                return {'resource': {'id': 'host-new'}}
            if method == 'resource.list' and args:
                fixture.calls.append((method, copy.deepcopy(args)))
                return {'resources': []}
            return fixture.call(method, args)
        core.call = call
        core.calls = fixture.calls
        return core, fixture.restore, invoked

    @staticmethod
    def publish(core, *, session='exact', host='r1', available=True, rid='r2', missed=False):
        row = copy.deepcopy(core.resources.get(rid, {'id': rid}))
        row.update(kind='agent', host=host, available=available,
                   data={'agent': {'session': {'id': session}}})
        if missed:
            core.inventory[rid] = row
            core._handle('missed', {'reason': 'publication-test'})
        else:
            core.emit('resource', row)

    def run_wait(self, kind, publish=None):
        core, run, _ = getattr(self, kind)(publish)
        core.command_deadline = lambda **_: time.monotonic() + .35
        started = time.monotonic()
        result = run()
        elapsed = time.monotonic() - started
        reads = sum(method == 'resource.list' for method, _ in core.calls)
        print(f'{kind}: resource.list={reads}, elapsed={elapsed:.3f}s, result={result}')
        self.assertLessEqual(reads, 1, 'publication must not poll resource.list')
        self.assertLess(elapsed, .5, 'caller deadline must bound the callback')
        self.assertEqual(sum(method == ('resource.invoke' if kind == 'codex' else 'resource.spawn')
                             for method, _ in core.calls), 1, 'native effect must happen exactly once')
        return result, core

    def test_wait_keeps_local_caps_and_remaining_callback_budget(self):
        # Logical clock: neither the 3 s nor 12 s cap costs wall-clock waiting.
        # The facade has no transport, so even one unexpected RPC fails the test.
        for cap in (3, 12):
            for deadline in (100, 1, .1):
                with self.subTest(cap=cap, deadline=deadline):
                    now, waits = [0.0], []
                    manager = agent_launch_wait.Launches.__new__(agent_launch_wait.Launches)
                    manager.ext = types.SimpleNamespace(cache_lock=threading.RLock(), resources={})
                    manager.changed = threading.Condition()
                    def wait(timeout):
                        waits.append(timeout)
                        now[0] += timeout
                    with patch.object(agent_launch_wait, 'time', types.SimpleNamespace(monotonic=lambda: now[0])), \
                         patch.object(manager.changed, 'wait', side_effect=wait):
                        self.assertIsNone(manager.wait_resource(lambda _: True, timeout=cap, deadline=deadline))
                    self.assertEqual(waits, [min(cap, deadline - agent_launch_wait.REPLY_MARGIN)] if deadline > .25 else [])

    def test_codex_timeout_is_bounded_without_repeated_fact_rpc(self):
        result, core = self.run_wait('codex')
        self.assertEqual(result, {'confirmed': False})
        self.assertIn('Do not replay', core.notices[-1][0])

    def test_claude_timeout_is_bounded_without_repeated_list_rpc(self):
        result, _ = self.run_wait('claude')
        self.assertEqual(result['outcome'], 'could_not_resume')
        self.assertIn('no prompt sent; do not retry', result['reason'])

    def test_codex_event_before_effect_reply(self):
        result, _ = self.run_wait('codex', lambda c: self.publish(c))
        self.assertEqual(result, {'confirmed': True, 'created': True})

    def test_claude_event_before_spawn_reply(self):
        result, _ = self.run_wait('claude', lambda c: self.publish(c, session='exact-session', host='host-new'))
        self.assertEqual(result, {'outcome': 'resumed', 'resource': 'r2', 'host': 'host-new'})

    def test_wrong_identity_and_unavailable_events_cannot_confirm(self):
        for kind in ('codex', 'claude'):
            for field, value in (('session', 'wrong'), ('host', 'elsewhere'), ('available', False)):
                with self.subTest(kind=kind, field=field):
                    values = {'session': 'exact' if kind == 'codex' else 'exact-session',
                              'host': 'r1' if kind == 'codex' else 'host-new'}
                    values[field] = value
                    result, _ = self.run_wait(kind, lambda c: self.publish(c, **values))
                    self.assertFalse(result.get('confirmed', result.get('outcome') == 'resumed'))

    def test_fresh_snapshot_with_cursor_suppressed_event_is_observed_at_timeout(self):
        # Review repro: ordinary fresh() advances the SDK cursor without calling
        # event listeners. Its queued publication is then legitimately suppressed.
        for kind in ('codex', 'claude'):
            with self.subTest(kind=kind):
                core, run, invoked = getattr(self, kind)()
                core.command_deadline = lambda **_: time.monotonic() + .6
                manager = core._agent_launches
                waiting = threading.Event()
                original = manager.changed.wait
                def wait(timeout=None):
                    waiting.set()
                    return original(timeout)
                errors = []
                expected = 'exact' if kind == 'codex' else 'exact-session'
                def publisher():
                    try:
                        if not waiting.wait(2):
                            raise AssertionError('callback did not enter event wait')
                        row = copy.deepcopy(core.inventory.get('r2', {'id': 'r2'}))
                        row.update(kind='agent', available=True,
                                   host='r1' if kind == 'codex' else 'host-new',
                                   data={'agent': {'session': {'id': expected}}})
                        with core.cache_lock:
                            core.inventory['r2'] = row
                            core.event_seq += 1
                            core.fresh()
                        core._handle('event', {'epoch': core.epoch, 'seq': core.event_seq,
                                              'type': 'resource', 'data': row})
                    except BaseException as error:
                        errors.append(error)
                thread = threading.Thread(target=publisher)
                thread.start()
                try:
                    with patch.object(manager.changed, 'wait', side_effect=wait):
                        result = run()
                finally:
                    thread.join(3)
                self.assertFalse(thread.is_alive())
                if errors:
                    raise errors[0]
                self.assertTrue(invoked.is_set())
                self.assertEqual(core.resources['r2']['data']['agent']['session']['id'], expected)
                self.assertTrue(result.get('confirmed', result.get('outcome') == 'resumed'), result)
                self.assertEqual(sum(m == 'resource.list' for m, _ in core.calls), 1)

    def test_delayed_event_and_missed_snapshot_wake_waiter(self):
        for kind in ('codex', 'claude'):
            for missed in (False, True):
                with self.subTest(kind=kind, missed=missed):
                    core, run, invoked = getattr(self, kind)()
                    core.command_deadline = lambda **_: time.monotonic() + 1
                    manager = core._agent_launches
                    waiting = threading.Event()
                    original = manager.changed.wait
                    def wait(timeout=None):
                        waiting.set()
                        return original(timeout)
                    values = {'session': 'exact' if kind == 'codex' else 'exact-session',
                              'host': 'r1' if kind == 'codex' else 'host-new', 'missed': missed}
                    errors = []
                    def publisher():
                        try:
                            if not waiting.wait(2):
                                raise AssertionError('callback did not enter event wait')
                            self.publish(core, **values)
                        except BaseException as error:
                            errors.append(error)
                    thread = threading.Thread(target=publisher)
                    thread.start()
                    try:
                        with patch.object(manager.changed, 'wait', side_effect=wait):
                            result = run()
                    finally:
                        thread.join(3)
                    self.assertFalse(thread.is_alive())
                    if errors:
                        raise errors[0]
                    self.assertTrue(invoked.is_set())
                    self.assertTrue(result.get('confirmed', result.get('outcome') == 'resumed'))
                    self.assertLessEqual(sum(m == 'resource.list' for m, _ in core.calls), 1)


if __name__ == '__main__':
    unittest.main()
