"""Restart handover uses exact pending intent and the current owner's public callbacks."""
import copy
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from agent_fixture import FakeCore
from agent_restart_inbox import capture, pending, finish
from vqro_ext import VqroError


class Inbox(unittest.TestCase):
    def setUp(self):
        self.ext = FakeCore('agents')
        native = {'lifecycle': 'live', 'session': {'id': 'native'}, 'tool_principal': 'p:original'}
        self.ext.resources = {'r1': {'id': 'r1', 'incarnation': 'old', 'data': {'agent': native}},
                              'r2': {'id': 'r2', 'incarnation': 'new', 'available': True,
                                     'data': {'agent': dict(copy.deepcopy(native), epoch='new')}}}
        self.messages = [{'delivery': 'd:' + str(n), 'revision': 1, 'state': state,
                          'to': {'agent': 'r1', 'incarnation': 'old', 'session': 'native'}}
                         for n, state in enumerate(('held', 'recorded', 'claimed', 'unknown', 'inserted'))]
        self.calls = []
        self.gate_open = False
        def invoke(name, args):
            self.calls.append((name, copy.deepcopy(args)))
            if name == 'coord.inbox.window': return {'epoch': 'window'}
            if name == 'coord.inbox.list': return {'items': copy.deepcopy(self.messages), 'next': None}
            if name == 'coord.inbox.get': return copy.deepcopy(next(row for row in self.messages if row['delivery'] == args['delivery']))
            if name == 'coord.scope' and args.get('action') == 'inspect':
                return {'gates': {args['scope'].removeprefix('agent:'): {'open': self.gate_open}}, 'expect': {}}
            if name == 'coord.handover':
                if args.get('action') == 'complete': return {'state': 'completed'}
                if args.get('action') == 'stage': return {'state': 'accepted'}
                return {'state': 'held', 'plan': 'handover:test'}
            raise AssertionError(name)
        self.ext.invoke = invoke

    def plan(self):
        plan = capture(self.ext, 'r1')
        self.ext.resources['r1']['data']['agent']['lifecycle'] = 'ended'
        plan.update(destination='r2', pending=pending(self.ext, 'r1'))
        return plan

    def test_restart_executor_uses_prearm_capture_without_reloading_armed_event_cut(self):
        from agent_restart import AgentRestarts
        from unittest.mock import patch
        before_arm = capture(self.ext, 'r1')
        row = {'resource': 'r1', 'ticket': 'ticket', 'inbox_before_stop': before_arm}
        flow = AgentRestarts(self.ext, asynchronous=False)
        call = self.ext.call
        def invoke(method, args):
            if method == 'command.invoke' and args['name'] == 'pi.restart':
                return {'state': 'failed', 'resumed': False}
            return call(method, args)
        self.ext.call = invoke
        with patch('agent_restart_inbox.capture', side_effect=AssertionError('fresh after arm revokes stop cut')):
            result = flow.restart_one(row)
        self.assertEqual(result['inbox'], before_arm)

    def test_typed_notices_are_not_taken_by_the_ordinary_owner_handover(self):
        self.messages[0]['launch_notice'] = {'receipt':'protected-notice'}
        result = finish(self.ext,self.plan())
        self.assertEqual(result['moved'],1)
        args = next(args for name,args in self.calls if name == 'coord.handover' and not args.get('action'))
        self.assertEqual(args['deliveries'],['d:1'])

    def test_only_recorded_and_held_are_handed_over(self):
        result = finish(self.ext, self.plan())
        self.assertEqual(result['moved'], 2)
        args = next(args for name, args in self.calls if name == 'coord.handover' and not args.get('action'))
        self.assertEqual(args['deliveries'], ['d:0', 'd:1'])
        self.assertEqual(args['from'], {'agent': 'r1', 'incarnation': 'old'})
        self.assertEqual(args['to'], {'agent': 'r2', 'incarnation': 'new'})
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.calls))

    def test_pending_changed_before_owner_click_refuses_without_handover(self):
        plan = self.plan()
        self.messages[0]['state'] = 'claimed'
        with self.assertRaises(VqroError): finish(self.ext, plan)
        self.assertFalse(any(name == 'coord.handover' for name, _ in self.calls))

    def test_human_pause_during_replacement_is_not_overridden(self):
        self.gate_open = True
        plan = self.plan()
        self.gate_open = False
        result = finish(self.ext, plan)
        self.assertFalse(result['inbox_open'])
        self.assertFalse(any(name == 'coord.scope' and args.get('action') == 'resume' for name, args in self.calls))

    def test_partial_batch_failure_reports_confirmed_progress_not_all_unmoved(self):
        self.messages = [{'delivery':'d:'+str(n), 'revision':1, 'state':'held',
                          'to':{'agent':'r1','incarnation':'old','session':'native'}} for n in range(59)]
        plan = self.plan()
        invoke = self.ext.invoke
        batches = []
        def fail_second(name, args):
            if name == 'coord.handover' and not args.get('action'):
                batches.append(args)
                if len(batches) == 2: raise VqroError('second batch outcome unknown', 'indeterminate')
            return invoke(name, args)
        self.ext.invoke = fail_second
        with self.assertRaises(VqroError) as error: finish(self.ext, plan)
        self.assertEqual(error.exception.data['handover']['completed'], 58)
        from agent_restart import AgentRestarts
        report = {}
        AgentRestarts.handover_failure(report, error.exception)
        self.assertIn('58 of 59', report['inbox_notice'])
        self.assertTrue(report['inbox_move_attempted'])
        self.assertNotIn('were not moved', report['inbox_notice'])

    def test_same_session_not_same_principal_is_not_a_valid_successor(self):
        plan = self.plan()
        self.ext.resources['r2']['data']['agent']['tool_principal'] = 'different'
        with self.assertRaises(VqroError): finish(self.ext, plan)
        self.assertFalse(any(name == 'coord.handover' for name, _ in self.calls))

    def test_composition_against_real_coordination_engine_preserves_claimed_work_and_rebinds_names(self):
        import test_coordination_engine as fixtures
        fixture = fixtures.EngineTests()
        fixture.setUp()
        fixture.resources['r1'].update(state='live', principal='p:original')
        fixture.resources['r1']['data']['agent']['tool_principal'] = 'p:original'
        fixture.config['doc/agents/names/@worker'] = {'version': 1, 'value': {'agent':'r1','principal':'p:original'}}
        claimed_delivery = fixture.send(send_new=True)['delivery']
        pending_delivery = fixture.send(send_new=True)['delivery']
        fixture.resume()
        fixture.engine.claim_one()
        self.assertEqual(fixture.engine.get(claimed_delivery)['state'], 'claimed')
        ext = FakeCore('agents')
        ext.entries, ext.resources = fixture.config, fixture.resources
        def apply(ops, _context):
            for op in ops:
                if ext.version(op['key']) != op['expect']: raise VqroError('CAS changed', 'conflict')
            for op in ops:
                ext.entries[op['key']] = {'version': ext.version(op['key']) + 1, 'value': copy.deepcopy(op['value'])}
            return {}
        fixture.engine.config_apply = apply
        def invoke(name, args):
            if name == 'coord.inbox.window': return fixture.engine.window()
            if name == 'coord.inbox.list': return fixture.engine.listing(args)
            if name == 'coord.inbox.get': return fixture.engine.get(args['delivery'])
            if name == 'coord.handover': return fixture.engine.handover(args, fixtures.OWNER)
            if name == 'coord.scope':
                return fixture.engine.scope_preview(args['scope']) if args['action'] == 'inspect' else fixture.engine.scope(args, fixtures.OWNER)
            raise AssertionError(name)
        ext.invoke = invoke
        plan = capture(ext, 'r1')
        fixture.resources['r1']['data']['agent']['lifecycle'] = 'ended'
        fixture.engine.lifecycle_sweep()
        fixture.resources.pop('r1')  # immediate retention; protected inbox tombstone remains
        fixture.resources['r2'] = fixtures.resource('r2')
        fixture.resources['r2'].update(state='live', principal='p:original')
        fixture.resources['r2']['data']['agent']['tool_principal'] = 'p:original'
        plan.update(destination='r2', pending=pending(ext, 'r1'))
        report = finish(ext, plan)
        self.assertEqual(report['moved'], 1)
        self.assertEqual(fixture.engine.get(pending_delivery)['to']['agent'], 'r2')
        self.assertEqual(fixture.engine.get(claimed_delivery)['to']['agent'], 'r1')
        self.assertEqual(fixture.engine.get(claimed_delivery)['state'], 'claimed')
        self.assertEqual(ext.value('doc/agents/names/@worker')['agent'], 'r2')
        self.assertEqual(fixture.ledger, [], 'handover never replays native input')

    def test_live_predecessor_never_hands_over(self):
        plan = self.plan()
        self.ext.resources['r1']['data']['agent']['lifecycle'] = 'live'
        with self.assertRaises(VqroError): finish(self.ext, plan)
        self.assertFalse(any(name == 'coord.handover' for name, _ in self.calls))


if __name__ == '__main__': unittest.main()
