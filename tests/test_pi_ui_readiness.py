"""Startup registration is not launcher completion; transient notices are not readiness frames."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

import pi_provider_e2e as e2e

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))


class StartupDone(Exception):
    pass


class StartupProbe(e2e.E2E):
    def __init__(self):
        self.env, self.tracked, self.log = {}, [], []
        self.args = SimpleNamespace(vqro=Path('vqro'))
        self.completed = False
        self.completion = 'started.'
        self.reason = None
        self.agent_record = {'id': 'r2', 'kind': 'agent', 'host': 'r1', 'available': True}

    def snapshot(self):
        return {'epoch': 'e', 'seq': 1, 'resources': [self.agent_record], 'entries': {}}

    def ui(self, *args):
        return '0' if args[0] == 'display-message' else ''

    def wait(self, predicate, *args, **kwargs):
        return predicate()

    def audit_error(self, cursor, outcome, event_method='resource.invoke', *, ready=None, timeout=None):
        self.assert_launch = (cursor, outcome, event_method, timeout)
        assert ready is not None, 'startup must observe completion, not mere availability'
        assert ready('resource', self.agent_record) is None
        assert ready('notify', {'text': 'Pi agent r2 created (indeterminate)'}) is None
        assert ready('notify', {'text': 'Pi agent r2 created (observed); no prompt sent.'}) is None, 'old unconditional creation is not setup evidence'
        if self.reason:
            assert ready('notify', {'text': self.reason}) is None
        self.completed = True
        record = ready('notify', {'text': 'r2 ' + self.completion})
        assert record is not None, 'truthful launcher completion was not accepted'
        return {'outcome': 'observed'}, record

    def ui_frame(self, name, *texts):
        if name == 'agent-ready':
            assert self.completed, 'agent exists but launcher navigation is still pending: No layout yet.'
            assert texts == ('Ready for a prompt',), 'do not require overlap with a four-second toast'

    def ui_navigation(self, *args):
        raise StartupDone()


class Readiness(unittest.TestCase):
    def test_registered_agent_does_not_start_frame_wait_before_launch_completion(self):
        probe = StartupProbe()
        with patch.object(e2e, 'identity', return_value=None), self.assertRaises(StartupDone):
            probe.ui_launch()
        self.assertEqual(probe.assert_launch, ({'epoch': 'e', 'seq': 1}, 'observed', 'resource.spawn', 15))

    def test_unconfirmed_setup_completion_retains_its_reason(self):
        probe = StartupProbe()
        probe.completion = 'started; setup unconfirmed.'
        probe.reason = 'Pi agent r2 exists; request route initialization unconfirmed (coordination command is unavailable); use human Control and do not replay the launch.'
        with patch.object(e2e, 'identity', return_value=None), self.assertRaises(StartupDone):
            probe.ui_launch()
        observed = next(row['ui_launch_completion'] for row in probe.log if 'ui_launch_completion' in row)
        self.assertFalse(observed['setup_confirmed'])
        self.assertIn('coordination command is unavailable', observed['reason'])

    def test_legacy_recorded_and_plain_completions_keep_setup_classification(self):
        fixture = json.loads((Path(__file__).parent/'fixtures/pi/ui-launch-completion.json').read_text())
        for case in fixture['cases']:
            with self.subTest(source=case['source']):
                probe = StartupProbe()
                probe.completion, probe.reason = case['completion'], case.get('reason')
                with patch.object(e2e, 'identity', return_value=None), self.assertRaises(StartupDone):
                    probe.ui_launch()
                observed = next(row['ui_launch_completion'] for row in probe.log if 'ui_launch_completion' in row)
                self.assertEqual(observed['setup_confirmed'], case['setup_confirmed'])
                if probe.reason:
                    self.assertEqual(observed['reason'], probe.reason)
                self.assertEqual(probe.assert_launch[-1], 15, 'runtime labels do not extend the startup budget')

    def test_plain_notice_uses_leading_state_not_display_name(self):
        for name in ('Pi (Opus 5.5)', 'fake', 'setup unconfirmed'):
            for confirmed, status in ((True, 'started'), (False, 'started · setup unconfirmed')):
                with self.subTest(name=name, confirmed=confirmed):
                    probe = StartupProbe()
                    probe.completion = status + ' · ' + name
                    if not confirmed:
                        probe.reason = 'Pi agent r2 exists; request route initialization unconfirmed (coordination command is unavailable).'
                    with patch.object(e2e, 'identity', return_value=None), self.assertRaises(StartupDone):
                        probe.ui_launch()
                    observed = next(row['ui_launch_completion'] for row in probe.log if 'ui_launch_completion' in row)
                    self.assertEqual(observed['setup_confirmed'], confirmed)
                    self.assertEqual(probe.assert_launch[-1], 15)

    def test_labelled_unconfirmed_completion_still_requires_a_reason(self):
        probe = StartupProbe()
        probe.completion = 'started · setup unconfirmed · fake'
        with patch.object(e2e, 'identity', return_value=None), self.assertRaisesRegex(AssertionError, 'unconfirmed launcher completion has no reason'):
            probe.ui_launch()

    def test_labelled_completion_requires_the_stable_completed_state(self):
        for text in ('started.again [runtime "fake"]', 'started. trailing',
                     'started but failed. [runtime "fake"]', 'created (observed). [runtime "fake"]',
                     'startedness · fake', 'started but failed · fake'):
            with self.subTest(text=text):
                probe = StartupProbe(); probe.completion = text
                with patch.object(e2e, 'identity', return_value=None), self.assertRaisesRegex(AssertionError, 'truthful launcher completion was not accepted'):
                    probe.ui_launch()

    def test_unconfirmed_completion_without_a_reason_is_not_setup_evidence(self):
        probe = StartupProbe()
        probe.completion = 'started; setup unconfirmed.'
        with patch.object(e2e, 'identity', return_value=None), self.assertRaisesRegex(AssertionError, 'unconfirmed launcher completion has no reason'):
            probe.ui_launch()

    def test_rust_ui_checks_structured_startup_without_running_legacy_script(self):
        probe = StartupProbe()
        probe.args.rust_bridge = True
        probe.args.real_pi_metadata = False
        probe.trace = lambda: []
        frames = []
        def frame(name, *texts):
            if name == 'agent-ready':
                self.assertTrue(probe.completed, 'completion barrier still precedes frame')
                frames.append(texts)
        probe.ui_frame = frame
        probe.ui_navigation = lambda *args: self.fail('legacy navigation/input script cannot run on the v0 profile')
        with patch.object(e2e, 'identity', return_value=None):
            result = probe.ui_launch()
        self.assertEqual(result, {'outcome': 'observed', 'host': 'r1', 'agent': 'r2'})
        self.assertEqual(frames, [('Skills', 'Message Pi…', '● idle')])
        self.assertEqual(probe.assert_launch[-1], 15, 'no startup budget increase')

    def coordinated_probe(self, *, recorded_session='s1', route='human'):
        probe = StartupProbe()
        probe.args.rust_bridge, probe.args.real_pi_metadata, probe.args.with_coordination = True, False, True
        probe.agent_record['data'] = {'agent': {'session': {'id': 's1'}}}
        probe.resource = lambda rid: probe.agent_record
        probe.snapshot = lambda: {'epoch': 'e', 'seq': 1, 'resources': [probe.agent_record], 'entries': {
            'doc/agent-restore/views/agents-r2': {'value': {'session': {'id': recorded_session}}}}}
        def call(method, params):
            self.assertEqual((method, params), ('command.invoke', {'name': 'coord.request_route', 'args': {'action': 'inspect', 'agent': 'r2'}}))
            return {'configured': 'human', 'route': route}
        probe.call = call
        probe.trace = lambda: []
        probe.ui_frame = lambda *args: None
        return probe

    def test_coordination_case_checks_the_route_and_observed_native_session(self):
        probe = self.coordinated_probe()
        with patch.object(e2e, 'identity', return_value=None):
            probe.ui_launch()
        proof = next(row['ui_setup_verified'] for row in probe.log if 'ui_setup_verified' in row)
        self.assertEqual(proof, {'agent': 'r2', 'route': 'human', 'session': 's1', 'prompts': 0})

    def test_coordination_case_does_not_upgrade_labelled_unconfirmed_completion(self):
        probe = self.coordinated_probe()
        probe.completion = 'started · setup unconfirmed · fake'
        probe.reason = 'Pi agent r2 exists; request route initialization unconfirmed (coordination command is unavailable).'
        with patch.object(e2e, 'identity', return_value=None), self.assertRaises(AssertionError):
            probe.ui_launch()

    def test_unavailable_agent_does_not_complete_from_a_labelled_notice(self):
        probe = StartupProbe()
        probe.agent_record['available'] = False
        probe.completion = 'started · fake'
        with patch.object(e2e, 'identity', return_value=None), self.assertRaisesRegex(AssertionError, 'truthful launcher completion was not accepted'):
            probe.ui_launch()

    def test_coordination_case_refuses_an_unconfirmed_route(self):
        probe = self.coordinated_probe(route=None)
        with patch.object(e2e, 'identity', return_value=None), self.assertRaisesRegex(AssertionError, 'request route is not confirmed'):
            probe.ui_launch()

    def test_coordination_case_refuses_a_different_recorded_session(self):
        probe = self.coordinated_probe(recorded_session='other-session')
        with patch.object(e2e, 'identity', return_value=None), self.assertRaisesRegex(AssertionError, 'observed native session'):
            probe.ui_launch()

    def test_nonmatching_frame_is_preserved_in_failure_diagnostic(self):
        probe = object.__new__(e2e.E2E)
        probe.log = []
        probe.ui = lambda *args: 'No layout yet.\n'
        def fail(predicate, *args, **kwargs):
            predicate()
            raise AssertionError('last=None')
        probe.wait = fail
        with self.assertRaisesRegex(AssertionError, 'No layout yet'):
            probe.ui_frame('agent-ready', 'Ready for a prompt')
        self.assertEqual(probe.log[-1]['missing'], ['Ready for a prompt'])


class RouteDiagnostics(unittest.TestCase):
    def test_missing_coordination_command_is_plain_but_missing_agent_is_not_mislabelled(self):
        from agent_launch import initialize_request_route
        from vqro_ext import VqroError
        for missing_window in (True, False):
            with self.subTest(missing_window=missing_window):
                notices = []
                def invoke(name, args):
                    if name == 'coord.inbox.window' and not missing_window:
                        return {'epoch': 'e'}
                    raise VqroError('not present', 'not_found')
                ext = SimpleNamespace(invoke=invoke, notify=lambda text, style: notices.append(text))
                self.assertEqual(initialize_request_route(ext, 'r2', brand='Pi'), {'confirmed': False})
                if missing_window:
                    self.assertIn('coordination command is unavailable', notices[0])
                else:
                    self.assertNotIn('coordination command is unavailable', notices[0])
                    self.assertIn('not_found', notices[0])


class Wire:
    def __init__(self, rows):
        self.rows, self.writes = iter(rows), []
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def write(self, data): self.writes.append(json.loads(data))
    def readline(self):
        row = next(self.rows, None)
        return (json.dumps(row) + '\n').encode() if row is not None else b''


class Socket:
    def __init__(self, rows): self.wire = Wire(rows)
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def settimeout(self, timeout): pass
    def connect(self, path): pass
    def makefile(self, *args, **kwargs): return self.wire
    def sendall(self, data): self.wire.write(data)


class EventBarrier(unittest.TestCase):
    def test_recorded_labelled_notice_completes_only_the_observed_spawn_barrier(self):
        case = json.loads((Path(__file__).parent/'fixtures/pi/ui-launch-completion.json').read_text())['cases'][1]
        probe = StartupProbe()
        probe.env = {'VQRO_SOCKET': 'unused.sock'}
        probe.args.rust_bridge, probe.args.real_pi_metadata = True, False
        probe.trace, probe.ui_frame = lambda: [], lambda *args: None
        probe.audit_error = e2e.E2E.audit_error.__get__(probe, e2e.E2E)
        rows = [{'id': 1, 'result': {}}, {'id': 2, 'result': {}}]
        for kind, data in (
                ('effect', {'method': 'resource.spawn', 'outcome': 'observed'}),
                ('resource', probe.agent_record), ('notify', {'text': case['reason']}),
                ('notify', {'text': 'r2 ' + case['completion']})):
            rows.append({'method': 'event', 'params': {'type': kind, 'data': data}})
        with patch.object(e2e, 'identity', return_value=None), \
             patch.object(e2e.socket, 'AF_UNIX', 0, create=True), \
             patch.object(e2e.socket, 'socket', return_value=Socket(rows)):
            result = probe.ui_launch()
        self.assertEqual(result, {'outcome': 'observed', 'host': 'r1', 'agent': 'r2'})
        completion = next(row['ui_launch_completion'] for row in probe.log if 'ui_launch_completion' in row)
        self.assertFalse(completion['setup_confirmed'])
        self.assertEqual(completion['reason'], case['reason'])
        self.assertTrue(any('audited_effect' in row for row in probe.log))

    def test_observed_effect_alone_does_not_complete_readiness(self):
        probe = object.__new__(e2e.E2E)
        probe.env, probe.log = {'VQRO_SOCKET': 'unused.sock'}, []
        events = [{'id': 1, 'result': {}}, {'id': 2, 'result': {}}]
        for kind, data in [('effect', {'method': 'resource.spawn', 'outcome': 'observed'}),
                           ('resource', {'id': 'r2', 'kind': 'agent', 'available': True}),
                           ('notify', {'text': 'creation completed'})]:
            events.append({'method': 'event', 'params': {'type': kind, 'data': data}})
        seen = []
        def ready(kind, data):
            seen.append(kind)
            return {'id': 'r2'} if kind == 'notify' else None
        sock = Socket(events)
        with patch.object(e2e.socket, 'AF_UNIX', 0, create=True), patch.object(e2e.socket, 'socket', return_value=sock):
            effect, agent = probe.audit_error({'epoch': 'e', 'seq': 1}, 'observed', 'resource.spawn', ready=ready, timeout=15)
        self.assertEqual(effect['outcome'], 'observed')
        self.assertEqual(agent['id'], 'r2')
        self.assertEqual(seen, ['effect', 'resource', 'notify'])
        self.assertEqual([row['method'] for row in sock.wire.writes], ['hello', 'events.subscribe'])

    def test_creation_notice_does_not_substitute_for_observed_spawn(self):
        probe = object.__new__(e2e.E2E)
        probe.env, probe.log = {'VQRO_SOCKET': 'unused.sock'}, []
        rows = [{'id': 1, 'result': {}}, {'id': 2, 'result': {}},
                {'method': 'event', 'params': {'type': 'notify', 'data': {'text': 'created'}}}]
        with patch.object(e2e.socket, 'AF_UNIX', 0, create=True), patch.object(e2e.socket, 'socket', return_value=Socket(rows)):
            with self.assertRaisesRegex(AssertionError, 'core closed'):
                probe.audit_error({'epoch': 'e', 'seq': 1}, 'observed', 'resource.spawn',
                                  ready=lambda *args: {'id': 'r2'}, timeout=15)

    def test_rejected_spawn_still_fails_before_readiness(self):
        probe = object.__new__(e2e.E2E)
        probe.env, probe.log = {'VQRO_SOCKET': 'unused.sock'}, []
        rows = [{'id': 1, 'result': {}}, {'id': 2, 'result': {}},
                {'method': 'event', 'params': {'type': 'effect', 'data': {'method': 'resource.spawn', 'outcome': 'rejected'}}}]
        with patch.object(e2e.socket, 'AF_UNIX', 0, create=True), patch.object(e2e.socket, 'socket', return_value=Socket(rows)):
            with self.assertRaises(AssertionError):
                probe.audit_error({'epoch': 'e', 'seq': 1}, 'observed', 'resource.spawn',
                                  ready=lambda *args: {'id': 'r2'}, timeout=15)
