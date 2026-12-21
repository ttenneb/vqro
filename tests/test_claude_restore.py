"""Reboot restore uses fake public primitives, no login or native files."""
import copy
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch
from test_claude_code_launcher import MODULE, launcher


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.obj = launcher([{'name': 'claude', 'argv': ['claude']}])
        self.record = {'runtime': 'claude-code', 'configuration': 'claude',
                       'provider': 'private', 'cwd': '/work', 'principal': 'p:restored',
                       'session': {'id': 'exact-session'}, 'account': None,
                       'model': {'id': 'model', 'effort': 'high'}}
        self.durable = copy.deepcopy(self.record)
        self.calls = []
        self.existing = []
        self.confirm = True
        self.obj.ext.vqro.call = self.call
        # The real launcher installs this manager before effects. This policy
        # fixture bypasses __init__, so provide its cache/condition explicitly.
        from agent_launch_wait import Launches
        ext = self.obj.ext
        ext.cache_lock = threading.RLock()
        ext.resources = {}
        manager = Launches.__new__(Launches)
        manager.ext, manager.changed = ext, threading.Condition()
        ext._agent_launches = manager

    def call(self, method, args):
        self.calls.append((method, args))
        if method == 'workspace.get':
            if args['key'].startswith('doc/agent-restore/'):
                return {'value': self.durable}
            return {'value': {'runtimes': [{'name': 'claude', 'argv': ['claude']}]}}
        if method == 'resource.spawn':
            self.obj.ext.resources['agent-new'] = {'id': 'agent-new', 'host': 'host-new',
                'kind': 'agent', 'available': True,
                'data': {'agent': {'session': {'id': 'exact-session' if self.confirm else 'wrong'}}}}
            return {'resource': {'id': 'host-new'}}
        if method == 'resource.list':
            if not args:
                return {'resources': self.existing}
            return {'resources': [{'id': 'agent-new', 'kind': 'agent', 'available': True,
                     'data': {'agent': {'session': {'id': 'exact-session' if self.confirm else 'wrong'}}}}]}
        raise AssertionError(method)

    def restore(self):
        return self.obj.restore({'view': 'agents-r1', 'record': self.record})

    def test_concurrent_direct_restores_reserve_and_launch_once(self):
        first_check = threading.Event()
        release_first = threading.Event()
        second_started = threading.Event()
        second_check = threading.Event()
        class PausedReservation(set):
            def __contains__(attempts, session):
                if not first_check.is_set():
                    first_check.set()
                    if not release_first.wait(5):
                        raise AssertionError('reservation test release timed out')
                else:
                    second_check.set()
                return super().__contains__(session)
        self.obj._restore_attempts = PausedReservation()
        def second():
            second_started.set()
            return self.restore()
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix='restore-test') as pool:
            one = pool.submit(self.restore)
            self.assertTrue(first_check.wait(2))
            two = pool.submit(second)
            try:
                self.assertTrue(second_started.wait(2))
                self.assertFalse(second_check.wait(.25), 'second restore entered reservation while first held it')
            finally:
                release_first.set()
            results = [one.result(timeout=5), two.result(timeout=5)]
        self.assertCountEqual([r['outcome'] for r in results], ['resumed', 'could_not_resume'])
        self.assertEqual(sum(m == 'resource.spawn' for m, _ in self.calls), 1)
        self.assertIn('already attempted', next(r['reason'] for r in results if r['outcome'] == 'could_not_resume'))

    def test_unknown_account_after_switch_refuses_direct_restore(self):
        self.record['account_unknown'] = True
        self.durable = copy.deepcopy(self.record)
        result = self.restore()
        self.assertEqual(result['outcome'], 'could_not_resume')
        self.assertIn('account binding unknown after a switch', result['reason'])
        self.assertFalse(any(method == 'resource.spawn' for method, _ in self.calls))

    def test_exact_resume_no_delivery_or_gate_open(self):
        self.assertEqual(self.restore(), {'outcome': 'resumed', 'resource': 'agent-new', 'host': 'host-new'})
        params = next(args for method, args in self.calls if method == 'resource.spawn')
        self.assertEqual(params['provider'], 'private')
        self.assertEqual(params['env']['VQRO_PRINCIPAL'], 'p:restored')
        argv = params['argv']
        self.assertEqual(argv[argv.index('--restore-session') + 1], 'exact-session')
        self.assertEqual(argv[-4:], ['--model', 'model', '--effort', 'high'])
        self.assertEqual(sum(m == 'resource.spawn' for m, _ in self.calls), 1)
        self.assertTrue(all(m in ('workspace.get', 'resource.list', 'resource.spawn') for m, _ in self.calls))

    def test_repeated_attempt_never_spawns_a_second_host(self):
        self.restore()
        self.assertEqual(self.restore()['outcome'], 'could_not_resume')
        self.assertEqual(sum(m == 'resource.spawn' for m, _ in self.calls), 1)

    def test_changed_record_cannot_spawn(self):
        self.durable['cwd'] = '/other'
        self.assertEqual(self.restore()['outcome'], 'could_not_resume')
        self.assertFalse(any(m == 'resource.spawn' for m, _ in self.calls))

    def test_existing_session_cannot_spawn(self):
        self.existing = [{'kind': 'agent', 'available': True,
                          'data': {'agent': {'session': self.record['session']}}}]
        self.assertEqual(self.restore()['outcome'], 'could_not_resume')
        self.assertFalse(any(m == 'resource.spawn' for m, _ in self.calls))

    def test_unavailable_session_without_end_evidence_cannot_spawn(self):
        self.existing = [{'kind': 'agent', 'available': False, 'state': 'unknown',
                          'data': {'agent': {'session': self.record['session'], 'lifecycle': 'disconnected'}}}]
        result = self.restore()
        self.assertEqual(result['outcome'], 'could_not_resume')
        self.assertIn('may still be running elsewhere', result['reason'])
        self.assertFalse(any(m == 'resource.spawn' for m, _ in self.calls))

    def test_original_host_without_session_facts_must_be_proven_finished(self):
        self.record['host'] = 'old-host'
        self.durable = copy.deepcopy(self.record)
        self.existing = [{'id': 'old-host', 'kind': 'terminal', 'available': False, 'state': 'unknown'}]
        result = self.restore()
        self.assertEqual(result['outcome'], 'could_not_resume')
        self.assertIn('may still be running elsewhere', result['reason'])
        self.assertFalse(any(m == 'resource.spawn' for m, _ in self.calls))

    def test_original_endpoint_without_session_facts_must_be_proven_ended(self):
        self.record['resource'] = 'old-endpoint'
        self.durable = copy.deepcopy(self.record)
        self.existing = [{'id': 'old-endpoint', 'kind': 'agent', 'available': False, 'state': 'unknown'}]
        self.assertEqual(self.restore()['outcome'], 'could_not_resume')
        self.assertFalse(any(m == 'resource.spawn' for m, _ in self.calls))

    def test_proven_finished_original_host_does_not_block_restore(self):
        self.record['host'] = 'old-host'
        self.durable = copy.deepcopy(self.record)
        self.existing = [{'id': 'old-host', 'kind': 'terminal', 'available': False, 'state': 'finished'}]
        self.assertEqual(self.restore()['outcome'], 'resumed')

    def test_proven_ended_matching_endpoint_does_not_block_restore(self):
        self.existing = [{'kind': 'agent', 'available': False, 'state': 'finished',
                          'data': {'agent': {'session': self.record['session'], 'lifecycle': 'ended'}}}]
        self.assertEqual(self.restore()['outcome'], 'resumed')

    def test_named_account_exact_binding_uses_existing_named_launch(self):
        binding = {'account': 'named', 'ref': {'secret_ref': 'a' * 32, 'host': 'private'}, 'revision': 7}
        self.record['account'] = binding
        self.durable = copy.deepcopy(self.record)
        account = {'id': 'named', 'kind': 'subscription', 'runtime': 'claude', 'provider': 'anthropic',
                   'label': 'Private', 'secret_ref': 'a' * 32, 'host': 'private'}
        with patch.object(MODULE, 'account_snapshot', return_value=([account], 7)), \
             patch.object(MODULE, 'credential_backend') as backend:
            self.assertEqual(self.restore()['outcome'], 'resumed')
        backend.assert_called_once_with(self.obj.ext, 'private')
        params = next(a for m, a in self.calls if m == 'resource.spawn')
        self.assertIn('--launch-credential', params['argv'])

    def test_named_account_revision_change_refuses_without_spawn(self):
        self.record['account'] = {'account': 'named', 'ref': {}, 'revision': 6}
        self.durable = copy.deepcopy(self.record)
        with patch.object(MODULE, 'account_snapshot', return_value=([], 7)):
            self.assertEqual(self.restore()['outcome'], 'could_not_resume')
        self.assertFalse(any(m == 'resource.spawn' for m, _ in self.calls))

    def test_wrong_native_readback_is_not_success_or_retried(self):
        self.confirm = False
        self.obj.ext.command_deadline = lambda **_: time.monotonic() + .25
        result = self.restore()
        self.assertEqual(result['outcome'], 'could_not_resume')
        self.assertEqual(result['host'], 'host-new')
        self.assertEqual(sum(m == 'resource.spawn' for m, _ in self.calls), 1)


if __name__ == '__main__':
    unittest.main()
