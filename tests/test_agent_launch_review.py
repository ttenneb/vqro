"""Review regressions for scoped, bounded, event-driven launch completion."""
import copy
import threading
import time
import types
import unittest
from unittest.mock import patch

from test_agent_launch_events import EventCore
from codex import Codex
import agent_launch_wait as launch_wait
from vqro_ext import VqroError


class LaunchReviewTests(unittest.TestCase):
    def setUp(self):
        self.core = EventCore()
        self.launcher = Codex(self.core)

    def start(self, principal='owner'):
        self.core.caller_record = {'principal': principal, 'actor': principal, 'initiator': principal}
        now = [0.0]
        self.core.command_deadline = lambda **_: 20.0
        previous = getattr(self.core, 'before_spawn_reply', None)
        def spawned():
            if previous is not None:
                previous()
            now[0] = 20.0
        self.core.before_spawn_reply = spawned
        try:
            with patch.object(launch_wait, 'time', types.SimpleNamespace(monotonic=lambda: now[0])):
                return self.core.handlers['codex.new']({})
        finally:
            del self.core.command_deadline
            if previous is None:
                del self.core.before_spawn_reply
            else:
                self.core.before_spawn_reply = previous

    def setup_effects(self):
        return [(method, args) for method, args in self.core.calls
                if method in ('resource.invoke', 'coord.request_route', 'agents.show')]

    def test_other_principal_cannot_claim_the_original_launch(self):
        self.start('p:starter')
        self.core.register_agent()
        self.core.caller_record = {'principal': 'p:other', 'actor': 'p:other', 'initiator': 'p:other'}
        with self.assertRaises(VqroError) as refused:
            launch_wait.finish(self.core, {'host': 'r1'})
        self.assertEqual(refused.exception.kind, 'forbidden')
        self.assertEqual(self.setup_effects(), [])
        self.core.caller_record = {'principal': 'p:starter', 'actor': 'p:starter', 'initiator': 'p:starter'}
        self.assertEqual(launch_wait.finish(self.core, {'host': 'r1'})['agent'], 'r2')

    def test_mutable_locator_cannot_forward_to_a_different_command_owner(self):
        self.start()
        self.core.register_agent()
        original = self.core.call
        def call(method, args=None):
            if method == 'command.list':
                return {'commands': [{'name': 'codex.finish_launch', 'owner': 'ext:other', 'available': True}]}
            return original(method, args)
        with patch.object(self.core, 'call', side_effect=call):
            with self.assertRaises(VqroError) as refused:
                launch_wait.finish(self.core, {'host': 'r1'})
        self.assertEqual(refused.exception.kind, 'forbidden')
        self.assertEqual(self.setup_effects(), [])

    def test_late_readiness_does_not_start_a_sequence_without_setup_reserve(self):
        self.core.before_spawn_reply = self.core.register_agent
        self.core.command_deadline = lambda **_: 100.0
        clock = types.SimpleNamespace(monotonic=lambda: 98.0)
        with patch.object(launch_wait, 'time', clock):
            answer = self.core.handlers['codex.new']({})
        self.assertEqual(answer['state'], 'starting')
        self.assertFalse(answer['ready'])
        self.assertIn('NOT set up yet', answer['notice'])
        self.assertEqual(self.setup_effects(), [])

    def test_exhausted_post_spawn_reply_does_not_call_status_or_notify(self):
        now, forbidden = [0.0], []
        self.core.command_deadline = lambda **_: 10.0
        self.core.before_spawn_reply = lambda: now.__setitem__(0, 10.0)
        original_call, original_notify, original_apply = self.core.call, self.core.notify, self.core.apply
        def call(method, args=None):
            if now[0] >= 10 and method == 'resource.list':
                forbidden.append(method)
            return original_call(method, args)
        def notify(*args):
            # Autonomous worker notices are allowed; the command thread must
            # return without waiting for one after its budget has run out.
            if now[0] >= 10 and threading.current_thread() is threading.main_thread():
                forbidden.append('ui.notify')
            return original_notify(*args)
        def apply(ops, note, **kwargs):
            if now[0] >= 10 and threading.current_thread() is threading.main_thread():
                forbidden.append('workspace.apply')
            return original_apply(ops, note, **kwargs)
        with patch.object(launch_wait, 'time', types.SimpleNamespace(monotonic=lambda: now[0])), \
             patch.object(self.core, 'call', side_effect=call), patch.object(self.core, 'notify', side_effect=notify), \
             patch.object(self.core, 'apply', side_effect=apply):
            answer = self.core.handlers['codex.new']({})
        self.assertEqual(answer['state'], 'starting')
        self.assertEqual(forbidden, [], 'an exhausted reply starts no blocking status/notification RPC')
        self.assertEqual(self.setup_effects(), [])

    def test_ended_deferred_host_deletes_index_and_releases_admission_capacity(self):
        deleted = threading.Event()
        original_apply = self.core.apply
        def apply(ops, note, **kwargs):
            result = original_apply(ops, note, **kwargs)
            if any(op['op'] == 'delete' and op['key'] == launch_wait.PREFIX + 'r1' for op in ops):
                deleted.set()
            return result
        with patch.object(self.core, 'apply', side_effect=apply), patch.object(launch_wait, 'LIMIT', 1):
            self.start()
            self.core.emit('resource', dict(self.core.host, state='finished', exit={'code': 0}))
            self.assertTrue(deleted.wait(5), 'the event-driven worker must retire ended pending hosts')
            self.assertIsNone(self.core.value(launch_wait.PREFIX + 'r1'))
            self.core.host['id'] = 'next-host'
            self.core.host['incarnation'] = 'next-incarnation'
            self.assertEqual(self.start()['host'], 'next-host')

    def test_pre_reply_removal_under_tombstone_pressure_never_uses_creation_as_liveness(self):
        def gone():
            self.core.register_agent()
            self.core.emit('resource.removed', {'id': 'r1', 'reason': {'reason': 'closed'}})
            for index in range(8):
                self.core.emit('resource.removed', {'id': 'unrelated-' + str(index), 'reason': {'reason': 'closed'}})
        self.core.before_spawn_reply = gone
        original = self.core.call
        def unavailable(method, args=None):
            if method == 'resource.list' and (args or {}).get('id') == 'r1':
                raise VqroError('host observation unavailable', 'unavailable')
            return original(method, args)
        with patch.object(launch_wait, 'LIMIT', 2), patch.object(self.core, 'call', side_effect=unavailable):
            answer = self.core.handlers['codex.new']({})
        self.assertFalse(answer['ready'])
        self.assertEqual(self.setup_effects(), [])

    def test_pre_reply_authoritative_absence_is_not_a_not_yet_observed_host(self):
        def absent():
            self.core.register_agent()
            self.core.inventory.pop('r1')
            self.core.event_seq += 1
            self.core._handle('missed', {'reason': 'host-absent-before-reply'})
        self.core.before_spawn_reply = absent
        original = self.core.call
        def unavailable(method, args=None):
            if method == 'resource.list' and (args or {}).get('id') == 'r1':
                raise VqroError('host observation unavailable', 'unavailable')
            return original(method, args)
        with patch.object(self.core, 'call', side_effect=unavailable):
            answer = self.core.handlers['codex.new']({})
        self.assertFalse(answer['ready'])
        self.assertEqual(self.setup_effects(), [])


if __name__ == '__main__':
    unittest.main()
