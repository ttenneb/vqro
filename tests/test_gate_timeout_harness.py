"""Deterministic timeout regressions; no core, backend or native agent processes."""
import ast
import json
from pathlib import Path
import tempfile
import time
import socket
import threading
import unittest
from unittest.mock import patch

import e2e_upgrade as upgrade


class GateTimeoutTests(unittest.TestCase):
    def launcher(self, replies):
        obj = upgrade.Upgrade.__new__(upgrade.Upgrade)
        obj.root = Path('/private-fixture')
        obj.deadline = time.monotonic() + 120
        obj.step = {'case': 'seed', 'loop_index': 7}
        calls = []
        def call(method, params=None, **kwargs):
            calls.append((method, params))
            if method == 'command.invoke':
                return replies.pop(0)
            if params == {'id': 'host'}:
                return {'resources': [{'id': 'host', 'kind': 'terminal', 'state': 'live', 'available': True,
                                       'provider': 'fake', 'instance': 'one', 'backend_ref': 'host', 'incarnation': 'i1'}]}
            if params == {'host': 'host'}:
                # First observation witnesses delayed registration, not a second spawn.
                count = sum(p == {'host': 'host'} for _, p in calls)
                return {'resources': [] if count == 1 else [
                    {'id': 'agent', 'host': 'host', 'kind': 'agent', 'available': True}]}
            raise AssertionError((method, params))
        obj.call = call
        return obj, calls

    def test_delayed_registration_finishes_once_without_respawn(self):
        starting = {'host': 'host', 'ready': False, 'state': 'starting', 'outcome': 'observed',
                    'finish_launch': {'command': 'agents.finish_launch', 'args': {'host': 'host', 'launcher': 'pi'}}}
        ready = {'host': 'host', 'agent': 'agent', 'ready': True, 'setup_confirmed': True}
        obj, calls = self.launcher([starting, ready])
        with patch.object(upgrade.time, 'sleep'):
            self.assertEqual(obj.launch_agent('upgrade-7')['agent'], 'agent')
        commands = [params for method, params in calls if method == 'command.invoke']
        self.assertEqual([p['name'] for p in commands], ['pi.new', 'agents.finish_launch'])
        self.assertTrue(all(0 < p['deadline_ms'] < 25000 for p in commands))
        self.assertEqual(commands[1]['args'], {'host': 'host', 'launcher': 'pi'})

    def test_observed_identified_partial_is_seeded_without_finish_or_replay(self):
        reply = {'host': 'host', 'agent': 'agent', 'outcome': 'observed', 'ready': False,
                 'state': 'partial', 'setup_confirmed': False, 'notice': 'Setup cut short (unavailable)',
                 'request_route': {'configured': 'human', 'confirmed': True}}
        obj, calls = self.launcher([reply])
        self.assertEqual(obj.launch_agent('upgrade-7'), reply)
        self.assertEqual([p['name'] for method, p in calls if method == 'command.invoke'], ['pi.new'])

    def test_partial_without_host_or_agent_is_refused_without_finish(self):
        for missing in ('host', 'agent'):
            reply = {'host': 'host', 'agent': 'agent', 'outcome': 'observed', 'ready': False, 'state': 'partial'}
            reply.pop(missing)
            obj, calls = self.launcher([reply])
            with self.assertRaisesRegex(AssertionError, 'unidentified'):
                obj.launch_agent('upgrade-7')
            self.assertEqual(len(calls), 1)

    def test_partial_receipt_evidence_keeps_notice_and_confirmation_bounded(self):
        import harness_evidence as evidence
        trace = evidence.Trace()
        trace.sent('command.invoke', 1, 'owner', {'case': 'seed', 'loop_index': 6})
        trace.launch_result(1, 'owner', {'outcome': 'observed', 'state': 'partial', 'host': 'host',
            'agent': 'agent', 'setup_confirmed': False, 'notice': 'n' * 1000, 'args': 'NEVER_CAPTURE'})
        row = trace.records[-1]
        self.assertEqual((row['event'], row['loop_index']), ('launch.result', 6))
        self.assertEqual(row['result']['state'], 'partial')
        self.assertIs(row['result']['setup_confirmed'], False)
        self.assertEqual(len(row['result']['notice']), 512)
        self.assertNotIn('NEVER_CAPTURE', json.dumps(row))

    def test_indeterminate_launch_is_never_finished_or_replayed(self):
        for state in ('partial', 'indeterminate', 'starting'):
            obj, calls = self.launcher([{'host': 'host', 'agent': 'agent', 'ready': False, 'state': state, 'outcome': 'indeterminate'}])
            with self.assertRaisesRegex(AssertionError, 'launch'):
                obj.launch_agent('upgrade-7')
            self.assertEqual(len(calls), 1)

    def test_changed_host_or_mismatching_finished_agent_refuses_without_second_effect(self):
        starting = {'host': 'host', 'ready': False, 'state': 'starting', 'outcome': 'observed',
                    'finish_launch': {'command': 'agents.finish_launch', 'args': {'host': 'host'}}}
        obj, calls = self.launcher([starting, {'host': 'host', 'agent': 'other', 'ready': True}])
        with patch.object(upgrade.time, 'sleep'), self.assertRaisesRegex(AssertionError, 'agent'):
            obj.launch_agent('upgrade-7')
        self.assertEqual(sum(m == 'command.invoke' for m, _ in calls), 2)
        obj, calls = self.launcher([starting])
        original = obj.call
        def replaced(method, params=None, **kwargs):
            value = original(method, params, **kwargs)
            if params == {'id': 'host'} and sum(p == params for _, p in calls) > 1:
                value['resources'][0]['incarnation'] = 'replacement'
            return value
        obj.call = replaced
        with patch.object(upgrade.time, 'sleep'), self.assertRaisesRegex(AssertionError, 'identity changed'):
            obj.launch_agent('upgrade-7')
        self.assertEqual(sum(m == 'command.invoke' for m, _ in calls), 1)

    def test_expired_fixture_budget_sends_no_launch(self):
        obj, calls = self.launcher([])
        obj.deadline = time.monotonic() - 1
        with self.assertRaisesRegex(AssertionError, 'deadline'):
            obj.launch_agent('upgrade-7')
        self.assertEqual(calls, [])

    def test_coordination_delayed_commit_stops_dependent_cases(self):
        import harness_evidence as evidence
        source = Path(__file__).with_name('e2e_coordination_review.py')
        tree = ast.parse(source.read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'run_cases')
        trace = evidence.Trace()
        visited = []
        def delayed():
            visited.append('first')
            token = trace.sent('workspace.apply', 101, 'owner', {'case': 'first', 'loop_index': 'unreachable'})
            trace.failed(token, TimeoutError('durability still pending'))
            raise TimeoutError('late durable commit')
        ns = {'CASES': {'first': delayed, 'dependent': lambda: visited.append('dependent')},
              'STEP': {}, 'OUT': {'cases': {}}, 'TRACE': trace}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), ns)
        ns['run_cases'](['first', 'dependent'])
        self.assertEqual(visited, ['first'])
        self.assertIn('uncertain', ns['OUT']['stopped_after'])
        self.assertIn('first', ns['OUT']['cases'])

    def test_actual_client_timeout_keeps_late_receipt_and_blocks_new_effect(self):
        import harness_evidence as evidence
        source = Path(__file__).with_name('e2e_coordination_review.py')
        selected = [node for node in ast.parse(source.read_text()).body
                    if isinstance(node, (ast.ClassDef, ast.FunctionDef))
                    and node.name in ('RPCError', 'Client', 'describe_timeout')]
        with tempfile.TemporaryDirectory(prefix='late-commit-') as temporary:
            trace = evidence.Trace()
            ns = dict(ROOT=Path(temporary), TRACE=trace, MUTATIONS=evidence.MUTATIONS,
                      STEP={'case': 'recovery', 'loop_index': 1},
                      socket=socket, threading=threading, time=time, json=json)
            exec(compile(ast.Module(body=selected, type_ignores=[]), str(source), 'exec'), ns)
            listener = socket.socket(socket.AF_UNIX)
            listener.bind(str(Path(temporary) / 'p')); listener.listen()
            release, replied = threading.Event(), threading.Event()
            def server():
                connection, _ = listener.accept()
                with connection, connection.makefile('rb') as wire:
                    hello = json.loads(wire.readline())
                    connection.sendall((json.dumps({'id': hello['id'], 'result': {}}) + '\n').encode())
                    commit = json.loads(wire.readline())
                    release.wait(2)
                    connection.sendall((json.dumps({'id': commit['id'], 'result': {'txn': 16}}) + '\n').encode())
                    replied.set()
            worker = threading.Thread(target=server); worker.start()
            client = None
            try:
                client = ns['Client']()
                with self.assertRaises(TimeoutError):
                    client.call('workspace.apply', {'ops': []}, timeout=.02)
                release.set()
                self.assertTrue(replied.wait(1))
                with client.cv:
                    client.cv.wait_for(lambda: 2 in client.replies, timeout=1)
                self.assertEqual(client.replies[2]['result'], {'txn': 16})
                with self.assertRaisesRegex(RuntimeError, 'uncertain'):
                    client.call('workspace.apply', {'ops': []})
                self.assertEqual([r['event'] for r in trace.records if r['request_id'] == 2], ['send', 'failed', 'reply'])
            finally:
                release.set()
                if client: client.close()
                listener.close(); worker.join(2)
                self.assertFalse(worker.is_alive())

    def test_health_evidence_is_byte_bounded_and_omits_native_payloads(self):
        import harness_evidence as evidence
        trace = evidence.Trace()
        agents = ['r' + str(i) for i in range(64)]
        reply = {'entry': {'version': 1, 'value': {'state': 'blocked_elsewhere',
            'session': 's' * 10000, 'prompt': 'NEVER_COPY_PAYLOAD',
            'refusal': {'kind': 'running_elsewhere', 'resources': ['r' * 10000] * 100}}}}
        attempts = {rid: {'attempt': reply, 'handback': reply} for rid in agents}
        for _ in range(10):
            trace.health_failure('restart', {}, agents, attempts)
        with tempfile.TemporaryDirectory(prefix='health-cap-') as temporary:
            root = Path(temporary)
            (root / 'state').mkdir()
            trace.capture(root, root / 'out', 'post-stop')
            text = (root / 'out/post-stop/health-failures.json').read_text()
            self.assertLessEqual(len(text.encode()), evidence.FILE_BYTES)
            self.assertNotIn('NEVER_COPY_PAYLOAD', text)
            health = json.loads(text)
            self.assertLessEqual(len(health['failures']), 4)
            self.assertTrue(health['failures'][-1]['agents_truncated'])
            refusal = health['failures'][-1]['agents'][0]['attempts']['attempt']['fields']['refusal']
            self.assertEqual(refusal['resources_count'], 100)
            self.assertTrue(refusal['resources_truncated'])

    def test_health_evidence_retains_scalar_lifecycle_cuts_not_payloads(self):
        import harness_evidence as evidence
        secret = 'NEVER_RETAIN_RUNTIME_PAYLOAD'
        snapshot = {'epoch': 'epoch-a', 'entries': {
            'doc/agent-restore/views/agents-r13': {'value': {'resource': 'r13', 'host': 'r12',
                'provider': 'backend', 'runtime': 'pi', 'argv': [secret]}},
            'view/agents-r13': {'version': 9, 'value': {'resource': 'r13'}}},
            'resources': [{'id': 'r13', 'kind': 'agent', 'available': False, 'stale': True,
                           'state': 'live', 'provider': 'runtime', 'data': {'prompt': secret}},
                          {'id': 'r12', 'kind': 'terminal', 'available': True, 'stale': False,
                           'state': 'finished', 'provider': 'backend', 'provider_generation': 7,
                           'exit': {'reason': 'exited', 'exit_code': 1, 'message': secret}}],
            'providers': {'backend': {'role': 'backend', 'connected': True, 'synced': True,
                'generation': 7, 'identity_persistence': {'state': 'ok', 'error': secret}},
                'runtime': {'role': 'runtime', 'connected': False, 'generation': 4}}}
        trace = evidence.Trace()
        trace.health_failure('upgrade', snapshot, ['r13'], {})
        self.assertIn('lifecycle', trace.health_failures[0]['agents'][0])
        row = trace.health_failures[0]['agents'][0]['lifecycle']
        self.assertEqual(row['source']['available'], False)
        self.assertEqual(row['host']['exit'], {'reason': 'exited', 'exit_code': 1})
        self.assertEqual(row['backend']['synced'], True)
        self.assertEqual(row['backend']['identity_persistence'], {'state': 'ok'})
        self.assertEqual(row['runtime_provider']['connected'], False)
        self.assertEqual(trace.health_failures[0]['snapshot_epoch'], 'epoch-a')
        self.assertNotIn(secret, json.dumps(list(trace.health_failures)))

    def test_failed_diagnostic_reads_are_metadata_not_retried_effects(self):
        import harness_evidence as evidence
        obj = upgrade.Upgrade.__new__(upgrade.Upgrade)
        obj.trace = evidence.Trace()
        calls = []
        def failed(method, params, **kwargs):
            calls.append(method)
            raise TimeoutError('NEVER_COPY_ERROR_PAYLOAD')
        obj.call = failed
        obj.capture_health_failure('restart', ['r13'], {})
        self.assertEqual(calls, ['operational.get', 'operational.get', 'operational.get'])
        row = obj.trace.health_failures[0]['agents'][0]
        self.assertEqual(row['attempts']['attempt'], {'capture_error': 'TimeoutError'})
        self.assertNotIn('NEVER_COPY_ERROR_PAYLOAD', json.dumps(row))

    def test_late_reply_and_bounded_labelled_pre_post_evidence(self):
        import harness_evidence as evidence
        with tempfile.TemporaryDirectory(prefix='gate-evidence-') as temporary:
            root = Path(temporary) / 'root'; out = Path(temporary) / 'evidence'
            (root / 'state').mkdir(parents=True)
            log = root / 'core.log'; log.write_text('before\n')
            (root / 'state/workspace.json').write_text(json.dumps({'rev': 2, 'history': [
                {'id': 1, 'at_ms': 17, 'changes': [{'key': 'extension/coord', 'after_version': 2}]}]}))
            (root / 'state/events.jsonl').write_text('old\n' * 100000)
            trace = evidence.Trace(limit=12)
            token = trace.sent('workspace.apply', 101, 'owner', {'case': 'recovery', 'loop_index': 1})
            trace.failed(token, TimeoutError())
            trace.capture(root, out, 'pre-cleanup')
            log.write_text('before\nlate commit\n')
            trace.received(101, 'owner', False)
            trace.capture(root, out, 'post-stop')
            self.assertNotIn('late commit', (out / 'pre-cleanup/core.log').read_text())
            self.assertIn('late commit', (out / 'post-stop/core.log').read_text())
            self.assertLess((out / 'post-stop/state/events.jsonl').stat().st_size, 70000)
            rows = json.loads((out / 'post-stop/rpc.json').read_text())['records']
            self.assertEqual(rows[-1]['event'], 'reply')
            self.assertEqual(rows[-1]['request_id'], 101)
            for row in rows:
                self.assertEqual((row['case'], row['loop_index']), ('recovery', 1))
                self.assertIn('wall_ns', row['clock'])
                self.assertLessEqual(row['clock']['monotonic_before_ns'], row['clock']['monotonic_after_ns'])
            for i in range(50):
                trace.sent('workspace.get', i, 'owner', {})
            self.assertLessEqual(len(trace.records), 12)


if __name__ == '__main__':
    unittest.main()
