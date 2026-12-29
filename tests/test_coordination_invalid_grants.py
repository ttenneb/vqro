"""Invalid ordinary grant snapshots: pure policy/fake engine only, no live effects."""
import copy
import unittest

import test_coordination_policy as policy_fixture
import test_coordination_engine as engine_fixture
from coordination_policy import Policy, PolicyError, OWNER, GRANTS, MAX_GRANTS, encoded


class InvalidGrantPolicyTests(unittest.TestCase):
    setUp = policy_fixture.Fixture.setUp
    policy = policy_fixture.Fixture.policy
    rejects = policy_fixture.Fixture.rejects

    def row(self, identifier, value):
        self.entries[GRANTS + identifier] = policy_fixture.entry(value)

    def test_audit_probe_valid_send_grant_survives_unknown_right_row(self):
        self.row('good', {'who': 'p:a', 'can': ['send:*'], 'on': 'agent:r2'})
        self.row('bad', {'who': 'p:x', 'can': ['future.right'], 'on': '*'})
        before = copy.deepcopy(self.entries)
        policy = self.policy()
        self.assertTrue(policy.has('p:a', 'send:start', 'r2'))
        self.assertFalse(policy.has('p:x', 'send:start', 'r2'))
        self.assertEqual(policy.grant_error_count, 1)
        self.assertEqual(policy.grant_errors[0]['key'], GRANTS + 'bad')
        self.assertEqual(self.entries, before)

    def test_malformed_rows_grant_nothing_and_do_not_remove_owner_right(self):
        base = {'who': 'p:a', 'can': ['answer'], 'on': 'agent:r2'}
        invalid = [None, [], 7, 'bad', {}, dict(base, who=[]), dict(base, on='unknown:scope'),
                   dict(base, can=[]), dict(base, can=['answer', 'answer']), dict(base, until_ms=True),
                   dict(base, until_ms=-1), dict(base, can=['task.work']), dict(base, can=['future.right'])]
        for value in invalid:
            with self.subTest(value=value):
                self.row('bad', value)
                policy = self.policy()
                self.assertFalse(policy.has('p:a', 'answer', 'r2'))
                self.assertTrue(policy.has('p:owner', 'resume', 'r2'))
                self.assertEqual(policy.grant_error_count, 1)

    def test_mixed_known_and_unknown_rights_skip_the_entire_row(self):
        self.row('mixed', {'who': 'p:a', 'can': ['answer', 'future.right'], 'on': '*'})
        policy = self.policy()
        self.assertFalse(policy.has('p:a', 'answer', 'r2'))
        self.assertEqual(policy.grants, [])
        self.assertEqual(policy.grant_error_count, 1)

    def test_valid_union_and_expiry_semantics_remain_additive(self):
        self.row('one', {'who': 'p:a', 'can': ['answer'], 'on': 'agent:r2'})
        self.row('two', {'who': 'p:a', 'can': ['stop'], 'on': 'agent:r2', 'until_ms': 1001})
        self.row('expired', {'who': 'p:a', 'can': ['resume'], 'on': '*', 'until_ms': 999})
        self.row('bad', {'who': '*', 'can': ['unknown'], 'on': '*'})
        policy = self.policy()
        self.assertTrue(policy.has('p:a', 'answer', 'r2'))
        self.assertTrue(policy.has('p:a', 'stop', 'r2'))
        self.assertFalse(policy.has('p:a', 'resume', 'r2'))
        self.assertFalse(policy.has('p:b', 'stop', 'r2'))

    def test_task_rights_keep_project_scope_and_invalid_row_grants_no_partial_work(self):
        self.row('good', {'who': 'p:a', 'can': ['task.work'], 'on': 'project:p'})
        self.row('bad', {'who': 'p:b', 'can': ['task.work', 'future.right'], 'on': 'project:p'})
        policy = self.policy()
        self.assertTrue(policy.has_task('p:a', 'task.work', 'p'))
        self.assertFalse(policy.has_task('p:b', 'task.work', 'p'))
        self.assertFalse(policy.has_task('p:a', 'task.work', 'q'))

    def test_unknown_right_still_refuses_strict_new_grant_issuance(self):
        policy = self.policy()
        self.rejects('invalid', policy.grant_ops, 'p:owner', 'new',
                     {'who': 'p:a', 'can': ['answer', 'future.right'], 'on': '*'}, expect=0)
        self.assertNotIn(GRANTS + 'new', self.entries)

    def test_invalid_rows_still_count_toward_raw_grant_quota(self):
        for number in range(MAX_GRANTS + 1):
            self.row(str(number), {'who': '*', 'can': ['future.right'], 'on': '*'})
        with self.assertRaises(PolicyError) as caught:
            self.policy()
        self.assertEqual(caught.exception.kind, 'quota')

    def test_diagnostics_are_counted_bounded_details_not_raw_payloads(self):
        for number in range(40):
            self.row(('k' * 1000) + str(number), {'who': '*', 'can': ['future.right'],
                                                   'on': '*', 'private_payload': 'NEVER_ECHO_THIS'})
        policy = self.policy()
        self.assertEqual(policy.grant_error_count, 40)
        self.assertLessEqual(len(policy.grant_errors), 8)
        self.assertLessEqual(len(encoded(policy.grant_errors)), 8192)
        self.assertTrue(policy.grant_errors_incomplete)
        self.assertNotIn('NEVER_ECHO_THIS', str(policy.grant_errors))

    def test_valid_only_snapshot_has_explicit_empty_diagnostics(self):
        self.row('good', {'who': 'p:a', 'can': ['answer'], 'on': '*'})
        policy = self.policy()
        self.assertEqual(policy.grant_error_count, 0)
        self.assertEqual(policy.grant_errors, [])
        self.assertFalse(policy.grant_errors_incomplete)

    def test_other_invalid_configuration_is_not_silently_ignored(self):
        self.entries['doc/agents/names/@bad'] = policy_fixture.entry(7)
        with self.assertRaises(PolicyError) as caught:
            self.policy()
        self.assertEqual(caught.exception.kind, 'invalid')


class InvalidGrantOwnerRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.f = engine_fixture.EngineTests()
        self.f.setUp()
        self.f.config[GRANTS + 'bad'] = policy_fixture.entry({'who': 'p:x', 'can': ['future.right'], 'on': '*'})

    def test_owner_preview_pause_resume_do_not_depend_on_malformed_grant_parsing(self):
        f = self.f
        self.assertEqual(f.engine.scope_preview('workspace')['targets'], ['r1'])
        self.assertEqual(f.resume(action='pause')['state'], 'accepted')
        self.assertFalse(f.engine.gate_open('r1'))
        self.assertEqual(f.resume(action='resume')['state'], 'accepted')
        self.assertTrue(f.engine.gate_open('r1'))
        self.assertEqual(f.ledger, [])
        self.assertIn(GRANTS + 'bad', f.config, 'reading/recovery never repairs the ordinary row')

    def test_existing_status_reports_invalid_grant_details_without_fencing_owner(self):
        status = self.f.engine.configuration_status()
        self.assertFalse(status['grants_valid'])
        self.assertEqual(status['grant_error_count'], 1)
        self.assertEqual(status['grant_errors'][0]['key'], GRANTS + 'bad')
        self.assertFalse(status['grant_errors_incomplete'])
        self.assertTrue(status['membership_valid'])
        self.assertEqual(self.f.ledger, [])

    def test_bad_row_and_body_owner_name_do_not_authorize_an_ungranted_caller(self):
        f = self.f
        preview = f.engine.scope_preview('workspace')
        with self.assertRaises(PolicyError) as caught:
            f.engine.scope({'op': f.op(), 'action': 'resume', 'scope': 'workspace',
                            'expect': preview['expect'], 'principal': 'p:owner'}, engine_fixture.WORKER)
        self.assertEqual(caught.exception.kind, 'no_grant')
        self.assertEqual(f.ledger, [])


if __name__ == '__main__':
    unittest.main()
