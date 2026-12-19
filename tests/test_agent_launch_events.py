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
import types
import unittest
from unittest.mock import patch

EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(EXT))
import agent_launch
from codex import Codex
from test_codex_launcher import Core
from vqro_ext import Extension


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
        self.host = {'id': 'r1', 'kind': 'terminal', 'state': 'live', 'available': True,
                     'provider': 'fixture', 'instance': 'one', 'backend_ref': 'host-one',
                     'incarnation': 'inc-one'}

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

    def call(self, method, args):
        if method == 'resource.spawn':
            self.calls.append((method, copy.deepcopy(args)))
            self.inventory['r1'] = copy.deepcopy(self.host)
            self.resources['r1'] = copy.deepcopy(self.host)
            self.spawned.set()
            if self.listeners:
                self.publish_allowed.set()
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
        # Reuse the session-capable Codex fixture's observed agent facts.
        self.add_agent()
        row = self.resources.pop('r2')
        if missed:
            self.inventory['r2'] = row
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

    def test_host_ends_without_agent_reports_plain_failure_with_pi_launch_error(self):
        def finish():
            self.core.emit('resource', dict(self.core.host, state='finished', exit={'code': 23, 'success': False}))
        answer = self.controlled_launch(finish, pi=True)
        self.assertFalse(answer['ready'])
        self.assertNotIn('agent', answer)
        self.assertEqual(answer['launch_error']['classification'], 'bridge_nonzero')
        self.assertEqual(answer['launch_error']['bridge_exit'], {'code': 23, 'success': False})
        self.assertTrue(self.core.listeners, 'host completion must end an event wait, not a clock cutoff')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))


if __name__ == '__main__':
    unittest.main()
