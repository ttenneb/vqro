"""Optional scope narrowing never widens selection or opens unavailable endpoints."""
import copy
import unittest
from test_coordination_engine import open_gates
import test_coordination_engine as fixtures
from coordination_engine import CoordinationError, Coordinator
from coordination_policy import MEMBERS


class ScopeNarrowing(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.EngineTests(); self.f.setUp()
        for rid, parent in (('r1', None), ('r2', 'r1'), ('r3', 'r1')):
            self.f.resources[rid] = dict(fixtures.resource(rid), state='live')
            self.f.config[MEMBERS + rid] = {'version': 1, 'value': {'project': 'p', 'reports_to': parent}}

    def scope(self, action='resume', **extra):
        return self.f.engine.scope({'op': self.f.op(), 'action': action, 'scope': 'team:r1',
                                    'expect': self.f.engine.scope_preview('team:r1')['expect'], **extra}, fixtures.OWNER)

    def test_absent_fields_preserve_existing_all_member_gate_behavior(self):
        self.f.resources['r2']['available'] = False
        result = self.scope()
        self.assertEqual(result['targets'], ['r1', 'r2', 'r3'])
        self.assertEqual(open_gates(self.f.engine), {'r1', 'r2', 'r3'})
        self.assertNotIn('skipped', result)

    def test_only_and_availability_can_only_narrow_and_report_each_skip(self):
        self.f.resources['r2']['available'] = False
        result = self.scope(only=['r2', 'r1'], available_only=True)
        self.assertEqual(result['targets'], ['r1'])
        self.assertEqual(open_gates(self.f.engine), {'r1'})
        self.assertEqual({row['agent']:row['reason'] for row in result['skipped']},
                         {'r2':'unavailable', 'r3':'not_selected'})
        self.assertFalse(self.f.store.get('control')['value']['gates'].get('r2', False))
        recovered = self.f.engine.scope_result(result['receipt'])
        self.assertEqual(recovered['skipped'], result['skipped'])
        self.assertFalse(self.f.ledger)

    def test_invalid_narrowing_cannot_change_control(self):
        for args in ({'only':['r4']}, {'only':['r1','r1']}, {'only':[{}]},
                     {'available_only':'yes'}, {'only':['r1'], 'action':'pause'}):
            before = copy.deepcopy(self.f.store.get('control'))
            action = args.pop('action', 'resume')
            with self.subTest(args=args), self.assertRaises(CoordinationError):
                self.scope(action, **args)
            self.assertEqual(self.f.store.get('control'), before)

    def test_pause_provenance_changes_for_newer_human_pause_and_stop(self):
        restart = self.scope('pause', reason='restart')
        before = self.f.engine.scope_preview('agent:r2')['gates']['r2']
        self.assertEqual(before['receipt'], restart['receipt'])
        self.assertEqual(before['reason'], 'restart')
        self.scope('pause', reason='human review')
        after = self.f.engine.scope_preview('agent:r2')['gates']['r2']
        self.assertFalse(after['open'])
        self.assertNotEqual(after['receipt'], before['receipt'])
        self.assertEqual(after['reason'], 'human review')
        self.f.engine.control({'op':self.f.op(), 'target':'r2', 'action':'retire'}, fixtures.OWNER)
        retired = self.f.engine.scope_preview('agent:r2')['gates']['r2']
        self.assertEqual(retired['reason'], 'retire')
        self.assertNotEqual(retired['receipt'], after['receipt'])

    def test_handover_invalidates_the_old_restart_pause_receipt(self):
        sent = self.f.send()
        paused = self.scope('pause', reason='restart')
        self.f.resources['r1']['data']['agent']['lifecycle'] = 'ended'
        self.f.resources['r2']['data']['agent']['session'] = {'id':'s2'}
        self.f.engine.handover({'op':self.f.op(), 'from':{'agent':'r1','incarnation':'i1'},
            'to':{'agent':'r2','incarnation':'i1'}, 'deliveries':[sent['delivery']]}, fixtures.OWNER)
        current = self.f.engine.scope_preview('agent:r1')['gates']['r1']
        self.assertFalse(current['open'])
        self.assertEqual(current['reason'], 'handover')
        self.assertNotEqual(current['receipt'], paused['receipt'])
        self.assertFalse(self.f.ledger)

    def test_new_core_boot_does_not_carry_old_pause_marks_or_permits(self):
        self.scope('pause', reason='restart')
        self.scope(only=['r1'])
        restarted = Coordinator(self.f.store, config=lambda:self.f.config, resources=lambda:self.f.resources,
                                core_epoch='different-core', owner_incarnation='next')
        self.assertFalse(open_gates(restarted))
        for gate in restarted.scope_preview('team:r1')['gates'].values():
            self.assertFalse(gate['open'])
            self.assertEqual(gate['reason'], 'default_closed')
            self.assertIsNone(gate['receipt'])
        self.assertFalse(self.f.ledger)

    def test_availability_is_checked_at_mutation_not_only_preview(self):
        preview = self.f.engine.scope_preview('team:r1')
        self.f.resources['r2']['available'] = False
        result = self.f.engine.scope({'op':self.f.op(), 'action':'resume', 'scope':'team:r1',
            'expect':preview['expect'], 'only':['r1','r2','r3'], 'available_only':True}, fixtures.OWNER)
        self.assertEqual(result['targets'], ['r1','r3'])
        self.assertNotIn('r2', open_gates(self.f.engine))
