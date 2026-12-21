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
        self.core.index_published.clear()
        previous = getattr(self.core, 'before_spawn_reply', None)
        def spawned():
            if previous is not None:
                previous()
            now[0] = 20.0
        self.core.before_spawn_reply = spawned
        try:
            clock = types.SimpleNamespace(monotonic=lambda: now[0])
            # The pre-spawn discovery read and launch waiter share this callback's
            # absolute clock; the spawn reply then exhausts that same budget.
            with patch.object(launch_wait, 'time', clock), patch('vqro_ext.time', clock):
                answer = self.core.handlers['codex.new']({})
            self.assertTrue(self.core.index_published.wait(5), 'locator publication barrier')
            return answer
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

    def test_dispatch_precondition_covers_owner_replacement_for_row_and_hint(self):
        for hinted in (False, True):
            with self.subTest(hinted=hinted):
                self.core = EventCore()
                self.launcher = Codex(self.core)
                self.start()
                self.core.register_agent()
                if hinted:
                    self.core.entries.pop(launch_wait.PREFIX + 'r1')
                    self.core.__dict__.pop('_launch_addresses', None)
                command = 'codex.finish_launch'
                genuine = self.core.handlers[command]
                reached = []
                original = self.core.call
                def discovery(method, args=None):
                    if method == 'command.list':
                        self.core.dispatch_owner = 'ext:replacement'
                        self.core.handlers[command] = lambda args: reached.append(args) or {'wrong_owner': True}
                        return {'commands': [{'name': command, 'owner': 'ext:codex', 'available': True}]}
                    return original(method, args)
                args = {'host': 'r1', **({'launcher': 'codex'} if hinted else {})}
                with patch.object(self.core, 'call', side_effect=discovery):
                    with self.assertRaises(VqroError) as refused:
                        launch_wait.finish(self.core, args)
                self.assertEqual(refused.exception.kind, 'conflict')
                self.assertEqual(reached, [])
                self.assertEqual(self.setup_effects(), [])
                self.core.dispatch_owner = 'ext:codex'
                self.core.handlers[command] = genuine
                self.assertTrue(launch_wait.finish(self.core, {'host': 'r1', 'launcher': 'codex'})['ready'])

    def test_late_readiness_does_not_start_a_sequence_without_setup_reserve(self):
        self.core.before_spawn_reply = self.core.register_agent
        self.core.command_deadline = lambda **_: 100.0
        clock = types.SimpleNamespace(monotonic=lambda: 98.0)
        with patch.object(launch_wait, 'time', clock), patch('vqro_ext.time', clock):
            answer = self.core.handlers['codex.new']({})
        self.assertEqual(answer['state'], 'starting')
        self.assertFalse(answer['ready'])
        self.assertIn('NOT set up yet', answer['notice'])
        self.assertEqual(self.setup_effects(), [])

    def test_late_wake_cannot_start_setup_without_strict_reserve(self):
        now = [0.0]
        self.core.command_deadline = lambda **_: 30.0
        clock = types.SimpleNamespace(monotonic=lambda: now[0])
        def late_wait(timeout=None):
            self.core.register_agent()
            now[0] = 29.5
            return False
        with patch.object(launch_wait, 'time', clock), patch('vqro_ext.time', clock), \
             patch.object(self.core._agent_launches.changed, 'wait', side_effect=late_wait):
            answer = self.core.handlers['codex.new']({})
        self.assertFalse(answer['ready'])
        self.assertEqual(answer['state'], 'starting')
        self.assertIn('agent registered', answer['notice'])
        self.assertEqual(self.setup_effects(), [])

    def test_wake_just_below_setup_reserve_remains_finishable(self):
        now = [0.0]
        self.core.command_deadline = lambda **_: 30.0
        clock = types.SimpleNamespace(monotonic=lambda: now[0])
        def late_wait(timeout=None):
            self.core.register_agent()
            now[0] = 30.0 - launch_wait.REPLY_MARGIN - launch_wait.SETUP_RESERVE + .001
            return False
        with patch.object(launch_wait, 'time', clock), patch('vqro_ext.time', clock), \
             patch.object(self.core._agent_launches.changed, 'wait', side_effect=late_wait):
            answer = self.core.handlers['codex.new']({})
        self.assertFalse(answer['ready'])
        self.assertEqual(answer['state'], 'starting')
        self.assertEqual(answer['finish_launch']['command'], 'agents.finish_launch')
        self.assertEqual(self.setup_effects(), [])

    def test_setup_reserve_allows_exact_boundary_after_wait(self):
        now = [0.0]
        self.core.command_deadline = lambda **_: 30.0
        clock = types.SimpleNamespace(monotonic=lambda: now[0])
        def boundary_wait(timeout=None):
            self.core.register_agent()
            now[0] = 30.0 - launch_wait.REPLY_MARGIN - launch_wait.SETUP_RESERVE
            return False
        with patch.object(launch_wait, 'time', clock), patch('vqro_ext.time', clock), \
             patch.object(self.core._agent_launches.changed, 'wait', side_effect=boundary_wait):
            answer = self.core.handlers['codex.new']({})
        self.assertTrue(answer['ready'], answer)
        self.assertTrue(self.setup_effects())

    def test_waiting_callback_cannot_start_setup_after_its_deadline(self):
        now = [0.0]
        self.core.command_deadline = lambda **_: 30.0
        clock = types.SimpleNamespace(monotonic=lambda: now[0])
        def expired_wait(timeout=None):
            self.core.register_agent()
            now[0] = 30.0
            return False
        with patch.object(launch_wait, 'time', clock), patch('vqro_ext.time', clock), \
             patch.object(self.core._agent_launches.changed, 'wait', side_effect=expired_wait):
            answer = self.core.handlers['codex.new']({})
        self.assertFalse(answer['ready'])
        self.assertEqual(answer['state'], 'starting')
        self.assertIn('agent registered', answer['notice'])
        self.assertEqual(self.setup_effects(), [])

    def test_budget_expiry_during_setup_reports_partial_and_is_never_replayed(self):
        now = [0.0]
        self.core.command_deadline = lambda **_: 30.0
        self.core.before_spawn_reply = self.core.register_agent
        original = self.core.call
        def call(method, args=None):
            result = original(method, args)
            if method == 'resource.invoke' and (args or {}).get('op') == 'agent.session':
                now[0] = 30.0  # cached publication is evidence; no budget remains for later phases
            return result
        # The SDK facade now enforces budget too: both sides must share logical time.
        clock=types.SimpleNamespace(monotonic=lambda:now[0])
        with patch.object(launch_wait,'time',clock),patch('vqro_ext.time',clock), \
             patch.object(self.core, 'call', side_effect=call):
            answer = self.core.handlers['codex.new']({})
            self.assertEqual(answer['state'], 'partial')
            self.assertFalse(answer['ready'])
            self.assertEqual(answer['session'], {'confirmed': True, 'created': True})
            self.assertFalse(any(method == 'agents.show' for method, _ in self.core.calls))
            before = copy.deepcopy(self.setup_effects())
            now[0] = 0.0  # a new callback has a fresh budget, NOT permission to replay
            again = launch_wait.finish(self.core, {'host': 'r1', 'launcher': 'codex'})
            self.assertEqual(again['state'], 'partial')
            self.assertEqual(self.setup_effects(), before)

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
        clock = types.SimpleNamespace(monotonic=lambda: now[0])
        with patch.object(launch_wait, 'time', clock), patch('vqro_ext.time', clock), \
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
            manager = self.core._agent_launches
            with manager.changed:
                self.assertTrue(manager.changed.wait_for(lambda: 'r1' not in manager.retiring, 5))
            self.core.host['id'] = 'next-host'
            self.core.host['incarnation'] = 'next-incarnation'
            self.assertEqual(self.start()['host'], 'next-host')

    def test_pre_reply_removal_under_tombstone_pressure_never_uses_creation_as_liveness(self):
        with patch.object(launch_wait, 'JOURNAL_LIMIT', 4, create=True):
            self.core = EventCore()
            self.launcher = Codex(self.core)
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

    def test_completed_launches_leave_bounded_memory_and_no_durable_pending_rows(self):
        with patch.object(launch_wait, 'LIMIT', 3):
            self.core = EventCore()
            self.launcher = Codex(self.core)
            manager = self.core._agent_launches
            self.core.before_spawn_reply = self.core.register_agent
            for index in range(9):
                host = 'host-' + str(index)
                self.core.host.update(id=host, backend_ref=host, incarnation='inc-' + str(index))
                self.core.agent_id = 'agent-' + str(index)
                answer = self.core.handlers['codex.new']({})
                self.assertTrue(answer['ready'], answer)
                with manager.changed:
                    self.assertTrue(manager.changed.wait_for(lambda: host not in manager.retiring, 5))
                self.assertIsNone(self.core.value(launch_wait.PREFIX + host))
                self.assertLessEqual(len(manager.completed), 3)
                self.assertLessEqual(len(manager.addresses()), 3)
            self.assertEqual(manager.addresses(), {})

    def test_restart_cleanup_waits_for_positive_provider_inventory(self):
        self.start()
        key = launch_wait.PREFIX + 'r1'
        saved = copy.deepcopy(self.core.entries[key])
        with patch.object(launch_wait, 'LIMIT', 1):
            self.core = EventCore()
            self.core.entries[key] = saved
            self.core.providers['fixture'] = {'connected': True, 'synced': False}
            self.launcher = Codex(self.core)
            manager = self.core._agent_launches
            manager.reconcile()  # deterministic unknown-state pass; no native/setup work
            self.assertIsNotNone(self.core.value(key))
            with self.assertRaises(VqroError) as full:
                manager.reserve()
            self.assertEqual(full.exception.kind, 'overloaded')
            self.core.emit('provider', {'name': 'fixture', 'state': {'connected': True, 'synced': True}})
            self.assertTrue(self.core.index_deleted.wait(5), 'positive synced absence retires the old row')
            self.assertIsNone(self.core.value(key))
            self.assertEqual(self.setup_effects(), [])

    def test_snapshot_captured_before_creation_does_not_mean_the_later_host_ended(self):
        def older_snapshot():
            self.core.inventory.clear()
            self.core.event_seq += 1
            self.core._handle('missed', {'reason': 'snapshot-before-host-creation'})
            self.core.inventory['r1'] = copy.deepcopy(self.core.host)
            self.core.register_agent()
        self.core.before_spawn_reply = older_snapshot
        answer = self.core.handlers['codex.new']({})
        self.assertTrue(answer['ready'], answer)
        self.assertEqual(answer['agent'], 'r2')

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
