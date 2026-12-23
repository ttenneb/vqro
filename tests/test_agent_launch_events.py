"""Controlled launch-resource events, without a native process, socket or sleep.

The fixture uses the SDK's actual notification/cache path. Its publisher is
released by listener admission (new path), or by the legacy clock crossing its
12-second cutoff after an empty lookup (RED evidence). Thus the old launcher
cannot accidentally pass because the fixture registered an agent too early.
"""
import copy
import os
from pathlib import Path
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(EXT))
import agent_launch
from codex import Codex
from test_codex_launcher import Core
from vqro_ext import Extension, VqroError
from agent_launch_wait import finish, remember


class EventCore(Core):
    """Authoritative inventory and SDK cache can deliberately diverge until missed."""
    _handle = Extension._handle
    _notification = Extension._notification
    _load = Extension._load
    _listen = Extension._listen

    def __init__(self):
        super().__init__()
        self.make_agent = False
        self.listeners = []
        self.epoch, self.seq = 'launch-events', 0
        self.event_seq = 0
        self.inventory = {}
        self.spawned = threading.Event()
        self.publish_allowed = threading.Event()
        self.events_delivered = []
        self.clock_reads = 0
        self.legacy_expired = False
        self.index_published = threading.Event()
        self.index_deleted = threading.Event()
        self.host = {'id': 'r1', 'kind': 'terminal', 'state': 'live', 'available': True,
                     'provider': 'fixture', 'instance': 'one', 'backend_ref': 'host-one',
                     'incarnation': 'inc-one'}

    def apply(self, ops, note, **kwargs):
        result = super().apply(ops, note, **kwargs)
        changes = []
        for op in ops:
            if op['key'].startswith('doc/agent-launch/pending/'):
                changes.append({'key': op['key'], 'value': None if op['op'] == 'delete' else copy.deepcopy(op['value'])})
                (self.index_deleted if op['op'] == 'delete' else self.index_published).set()
        if changes:
            remember(self, 'entries', {'changes': changes})  # the generic agents cache sees the same locator events
        return result

    def invoke(self, name, args=None, *, owner=None):
        if owner is not None and owner != getattr(self, 'dispatch_owner', 'ext:' + self.name):
            raise VqroError('command owner changed at dispatch', 'conflict')
        if name == self.name + '.finish_launch':
            self.calls.append((name, copy.deepcopy(args)))
            return self.handlers[name](args)
        return super().invoke(name, args)

    def on_event(self, fn):
        self.listeners.append(fn)
        if self.spawned.is_set():
            self.publish_allowed.set()
        return fn

    def monotonic(self):
        self.clock_reads += 1
        if self.clock_reads == 1:
            return 0
        # Legacy has already decided there is no agent in its first lookup.
        self.legacy_expired = True
        self.publish_allowed.set()
        return 13

    def fresh(self):
        with self.cache_lock:
            self._load(self.call('workspace.snapshot', {}))

    def call(self, method, args=None):
        args = args or {}
        if method == 'command.list' and args.get('name') in self.handlers:
            self.calls.append((method, copy.deepcopy(args)))
            return {'commands': [{'name': args['name'], 'owner': 'ext:' + self.name, 'available': True}]}
        if method == 'resource.spawn':
            self.calls.append((method, copy.deepcopy(args)))
            self.inventory[self.host['id']] = copy.deepcopy(self.host)
            self.resources[self.host['id']] = copy.deepcopy(self.host)
            self.spawned.set()
            if self.listeners:
                self.publish_allowed.set()
            if hasattr(self, 'before_spawn_reply'):
                self.before_spawn_reply()
            return {'outcome': 'observed', 'resource': copy.deepcopy(self.host)}
        if method == 'workspace.snapshot':
            self.calls.append((method, copy.deepcopy(args)))
            return {'epoch': self.epoch, 'seq': self.event_seq,
                    'entries': copy.deepcopy(self.entries), 'resources': copy.deepcopy(list(self.inventory.values())),
                    'providers': copy.deepcopy(self.providers)}
        if method == 'resource.list':
            self.calls.append((method, copy.deepcopy(args)))
            return {'resources': [copy.deepcopy(row) for row in self.inventory.values()
                                  if all(row.get(key) == value for key, value in args.items())]}
        result = super().call(method, args)
        if method == 'resource.invoke' and args.get('resource') in self.resources:
            self.inventory[args['resource']] = copy.deepcopy(self.resources[args['resource']])
        return result

    def emit(self, kind, data):
        self.event_seq += 1
        if kind == 'resource':
            self.inventory[data['id']] = copy.deepcopy(data)
        elif kind == 'resource.removed':
            self.inventory.pop(data['id'], None)
        self._handle('event', {'epoch': self.epoch, 'seq': self.event_seq,
                               'type': kind, 'data': copy.deepcopy(data)})
        self.events_delivered.append(kind)

    def register_agent(self, *, missed=False, duplicate=False):
        # Build authoritative facts away from the LIVE SDK cache. Nothing is
        # visible to the launcher until emit()/missed actually adopts the row.
        source = Core()
        source.add_agent()
        row = copy.deepcopy(source.resources['r2'])
        row.update(id=getattr(self, 'agent_id', 'r2'), host=self.host['id'])
        if missed:
            self.inventory[row['id']] = row
            self.event_seq += 1
            self._handle('missed', {'reason': 'controlled-gap'})
            self.events_delivered.append('missed')
        else:
            self.emit('resource', row)
        if duplicate:
            # Duplicate facts at a NEW sequence, not a cursor-deduplicated event.
            self.emit('resource', row)


class LaunchEventTests(unittest.TestCase):
    def setUp(self):
        self.core = EventCore()
        self.launcher = Codex(self.core)
        self.published = threading.Event()
        self.publisher_errors = []

    def controlled_launch(self, publish, *, pi=False):
        def publisher():
            try:
                if not self.core.publish_allowed.wait(5):
                    raise AssertionError('launcher neither subscribed nor reached its legacy cutoff')
                publish()
            except BaseException as error:
                self.publisher_errors.append(error)
            finally:
                self.published.set()
        thread = threading.Thread(target=publisher, daemon=True)
        thread.start()
        # Only the old implementation reads this fake clock. No elapsed-time wait
        # and no enlarged timeout: five seconds is a deadlock guard, not readiness.
        clock = types.SimpleNamespace(monotonic=self.core.monotonic,
                                      sleep=lambda _: self.fail('launch must not sleep/poll'))
        with patch.object(agent_launch, 'time', clock, create=True):
            if pi:
                answer = agent_launch.launch(self.core, {}, brand='Pi',
                    initialize_route=lambda _: self.fail('host ended without an agent'))
            else:
                answer = self.core.handlers['codex.new']({})
        self.assertTrue(self.published.wait(5), 'controlled publisher did not finish')
        thread.join(5)
        self.assertFalse(thread.is_alive())
        if self.publisher_errors:
            raise self.publisher_errors[0]
        return answer

    def assert_setup_once(self, answer):
        self.assertEqual(answer.get('agent'), 'r2',
                         'legacy ready:false skipped route/session even after the registration event')
        routes = [args for method, args in self.core.calls
                  if method == 'coord.request_route' and args.get('action') == 'initialize']
        sessions = [args for method, args in self.core.calls
                    if method == 'resource.invoke' and args.get('op') == 'agent.session']
        self.assertEqual(len(routes), 1)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(self.core.value('doc/agents/request-routes/r2'), {'route': 'human'})
        self.assertEqual(self.core.resources['r2']['data']['agent']['session'], {'id': 'fixture-session'})
        self.assertEqual(self.core.value('doc/agent-restore/views/agents-r2')['session']['id'], 'fixture-session')
        self.assertEqual(sum(method == 'resource.spawn' for method, _ in self.core.calls), 1)

    def starting_launch(self):
        self.core.command_deadline = lambda **_: time.monotonic() + 5
        self.core.index_published.clear()
        try:
            answer = self.core.handlers['codex.new']({})
        finally:
            del self.core.command_deadline
        self.assertTrue(self.core.index_published.wait(5), 'locator publication barrier')
        self.assertEqual(answer['state'], 'starting')
        self.assertFalse(answer['ready'])
        self.assertIn('NOT set up yet', answer['notice'])
        self.assertIn('agents.finish_launch', answer['notice'])
        self.assertIsNone(self.core.value('doc/agents/request-routes/r2'))
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        return answer

    def test_early_reply_denies_other_principal_then_generic_finish_sets_up_once(self):
        self.starting_launch()
        still_starting = finish(self.core, {'host': 'r1'})
        self.assertEqual(still_starting['state'], 'starting')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        self.core.register_agent()
        self.core.caller_record = {'principal': 'coordinator:finish', 'actor': 'coordinator:finish'}
        with self.assertRaises(VqroError) as denied:
            finish(self.core, {'host': 'r1'})
        self.assertEqual(denied.exception.kind, 'forbidden')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        self.core.caller_record = {'principal': 'owner', 'actor': 'owner', 'initiator': 'owner'}
        answer = finish(self.core, {'host': 'r1'})
        self.assertEqual(answer['agent'], 'r2')
        self.assertEqual(answer['request_route']['route'], 'human')
        self.assertEqual(answer['session'], {'confirmed': True, 'created': True})
        before = copy.deepcopy(self.core.calls)
        again = finish(self.core, {'host': 'r1'})
        self.assertEqual(again['state'], 'already_set_up')
        self.assertEqual(again['finish_notice']['state'], 'not_armed')
        self.assertIn('no finish notice will reach you', again['notice'])
        effects = lambda rows: [(method, args) for method, args in rows
                                if method in ('resource.spawn', 'resource.invoke', 'coord.request_route', 'agents.show')]
        self.assertEqual(effects(before), effects(self.core.calls))
        self.assertEqual(self.core.value('doc/agent-restore/views/agents-r2')['session']['id'], 'fixture-session')

    def test_concurrent_finish_calls_cannot_enter_setup_twice(self):
        self.starting_launch()
        self.core.register_agent()
        entered, release = threading.Event(), threading.Event()
        original = self.core.invoke
        answers, errors = [], []
        def invoke(name, args=None, **kwargs):
            if name == 'coord.request_route' and args.get('action') == 'initialize':
                entered.set()
                if not release.wait(5):
                    raise AssertionError('setup release barrier was not opened')
            return original(name, args, **kwargs)
        def run():
            try:
                answers.append(finish(self.core, {'host': 'r1'}))
            except BaseException as error:
                errors.append(error)
        with patch.object(self.core, 'invoke', side_effect=invoke):
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            try:
                self.assertTrue(entered.wait(5))
                concurrent = finish(self.core, {'host': 'r1'})
                self.assertEqual(concurrent['state'], 'setting_up')
            finally:
                release.set()
                worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assert_setup_once(answers[0])

    def test_pending_metadata_cannot_redirect_finish_to_a_launch_command(self):
        self.starting_launch()
        key = 'doc/agent-launch/pending/r1'
        self.core.entries[key]['value']['command'] = 'codex.new'
        with self.assertRaises(VqroError) as denied:
            finish(self.core, {'host': 'r1'})
        self.assertEqual(denied.exception.kind, 'forbidden')
        self.assertEqual(sum(method == 'resource.spawn' for method, _ in self.core.calls), 1)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_finish_does_not_guess_after_the_launcher_loses_its_callback_record(self):
        self.starting_launch()
        self.core.register_agent()
        self.core._agent_launches.records.clear()  # same loss as an extension restart
        answer = finish(self.core, {'host': 'r1'})
        self.assertEqual(answer['state'], 'lost')
        self.assertIn('lost when codex restarted', answer['notice'])
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_finish_rejects_another_incarnation_and_never_spawns(self):
        self.starting_launch()
        self.core.register_agent()
        self.core.emit('resource', dict(self.core.host, incarnation='replacement'))
        answer = finish(self.core, {'host': 'r1'})
        self.assertEqual(answer['state'], 'replaced')
        self.assertFalse(answer['ready'])
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        self.assertEqual(sum(method == 'resource.spawn' for method, _ in self.core.calls), 1)

    def test_host_loss_and_missed_recovery_before_spawn_reply_are_not_lost(self):
        def gone():
            self.core.inventory.clear()
            self.core.event_seq += 1
            self.core._handle('missed', {'reason': 'host-ended-before-reply'})
        self.core.before_spawn_reply = gone
        answer = self.core.handlers['codex.new']({})
        self.assertEqual(answer['state'], 'ended')
        self.assertFalse(answer['ready'])
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_finish_unknown_or_ended_host_is_plain(self):
        unknown = finish(self.core, {'host': 'unknown'})
        self.assertEqual(unknown['state'], 'unknown')
        self.starting_launch()
        self.core.emit('resource', dict(self.core.host, state='finished', exit={'code': 1}))
        ended = finish(self.core, {'host': 'r1'})
        self.assertEqual(ended['state'], 'ended')
        self.assertFalse(ended['ready'])

    def test_registration_event_after_legacy_cutoff_finishes_route_and_session(self):
        answer = self.controlled_launch(self.core.register_agent)
        self.assert_setup_once(answer)

    def test_duplicate_registration_facts_do_not_repeat_setup(self):
        answer = self.controlled_launch(self.core.register_agent)
        self.core.emit('resource', copy.deepcopy(self.core.inventory['r2']))
        self.core.emit('resource', copy.deepcopy(self.core.inventory['r2']))
        self.assert_setup_once(answer)

    def test_missed_event_recovers_registration_from_snapshot(self):
        answer = self.controlled_launch(lambda: self.core.register_agent(missed=True))
        self.assert_setup_once(answer)
        self.assertIn('missed', self.core.events_delivered)
        self.assertTrue(any(method == 'workspace.snapshot' for method, _ in self.core.calls))

    def test_host_removal_or_unavailability_ends_the_event_wait(self):
        for removed in (True, False):
            with self.subTest(removed=removed):
                self.setUp()
                def stop():
                    if removed:
                        self.core.emit('resource.removed', {'id': 'r1', 'reason': {'reason': 'closed'}})
                    else:
                        self.core.emit('resource', dict(self.core.host, available=False))
                answer = self.controlled_launch(stop)
                self.assertEqual(answer['state'], 'ended' if removed else 'unavailable')
                self.assertFalse(answer['ready'])
                self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_host_ends_without_agent_reports_plain_failure_with_pi_launch_error(self):
        def finish():
            self.core.emit('resource', dict(self.core.host, state='finished', exit={'code': 23, 'success': False}))
        answer = self.controlled_launch(finish, pi=True)
        self.assertFalse(answer['ready'])
        self.assertNotIn('agent', answer)
        self.assertEqual(answer['launch_error']['classification'], 'bridge_nonzero')
        self.assertEqual(answer['launch_error']['bridge_exit'], {'code': 23, 'success': False})
        self.assertEqual(answer['headline'], 'Pi could not finish starting. Nothing was sent.')
        self.assertIn('resource-event', answer['details'])
        self.assertTrue(self.core.listeners, 'host completion must end an event wait, not a clock cutoff')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))


if __name__ == '__main__':
    unittest.main()
