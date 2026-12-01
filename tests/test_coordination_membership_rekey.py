"""Generic identity re-key uses ordinary attributed membership CAS, never native input."""
import copy
import unittest
import test_coordination_engine as fixtures
from test_coordination_policy import entry, grant
from coordination_policy import Policy, MEMBERS, GRANTS, MEMBERSHIP_REVISION
from vqro_ext import VqroError

CALLER = {'principal': 'extension:agent-restore', 'actor': 'extension:agent-restore',
          'author': 'client:rekey', 'kind': 'extension'}


class RekeyEffects(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.EngineTests(); self.f.setUp()
        self.f.config[MEMBERS + 'r1'] = entry({'project': 'p', 'reports_to': None})
        self.f.config[GRANTS + 'source'] = entry(grant(CALLER['principal'], ['membership.rekey'], 'agent:r1'))
        self.f.resources['r11'] = dict(fixtures.resource('r11'), state='live')
        self.calls = []
        self.f.engine.config_apply = self.apply

    def apply(self, ops, context):
        self.calls.append((copy.deepcopy(ops), copy.deepcopy(context)))
        if any(self.f.config.get(op['key'], {}).get('version', 0) != op['expect'] for op in ops):
            data = {'kind': 'conflict', 'outcome': 'rejected'}
            raise VqroError('membership changed', 'conflict', data=data,
                            wire_error={'code': -32000, 'message': 'membership changed', 'data': data})
        for op in ops:
            if op['op'] == 'delete':
                self.f.config.pop(op['key'], None)
            else:
                self.f.config[op['key']] = entry(copy.deepcopy(op['value']), op['expect'] + 1)
        return {'transaction': len(self.calls)}

    def args(self):
        return {'op': self.f.op(), 'action': 'rekey', 'moves': [{'from': 'r1', 'to': 'r11'}],
                'references': [], 'membership_revision': self.f.engine.configuration_status()['membership_revision']}

    def test_one_attributed_transaction_and_no_replayed_effect(self):
        args = self.args()
        self.assertEqual(self.f.engine.config_action('membership', args, CALLER)['state'], 'accepted')
        self.assertTrue(self.f.engine.config_action('membership', args, CALLER)['historical'])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][1]['actor'], CALLER['actor'])
        self.assertIn(MEMBERSHIP_REVISION, {op['key'] for op in self.calls[0][0]})
        self.assertEqual(self.f.config[MEMBERS + 'r11']['value']['rekey']['source'], 'r1')
        self.assertNotIn(MEMBERS + 'r1', self.f.config)
        self.assertFalse(self.f.ledger)

    def test_concurrent_public_membership_change_wins_without_lost_edge(self):
        original = self.apply
        def race(ops, context):
            policy = Policy(self.f.config, self.f.resources, now_ms=0)
            public = policy.membership_ops('p:owner', 'r1', 'human-project', None, expect=1,
                                           membership_revision=policy.membership_revision)
            original(public, fixtures.OWNER)
            return original(ops, context)
        self.f.engine.config_apply = race
        result = self.f.engine.config_action('membership', self.args(), CALLER)
        self.assertEqual(result['state'], 'rejected')
        self.assertEqual(self.f.config[MEMBERS + 'r1']['value']['project'], 'human-project')
        self.assertNotIn(MEMBERS + 'r11', self.f.config)
        self.assertFalse(self.f.ledger)

    def test_lost_reply_is_not_reapplied(self):
        def lost(ops, context):
            self.apply(ops, context)
            raise VqroError('reply lost', 'io', data={'outcome': 'indeterminate'})
        self.f.engine.config_apply = lost
        args = self.args()
        self.assertEqual(self.f.engine.config_action('membership', args, CALLER)['state'], 'unknown')
        self.f.engine.config_action('membership', args, CALLER)
        self.assertEqual(len(self.calls), 1)
        self.assertIn(MEMBERS + 'r11', self.f.config)
        self.assertFalse(self.f.ledger)
