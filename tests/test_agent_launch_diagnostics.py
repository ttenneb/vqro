"""Typed partial-setup evidence only; fake core, no native runtime or transport."""
import collections
import copy
import json
import threading
import types
import unittest
from unittest.mock import patch

from test_agent_launch_events import EventCore
from agent_launch import launch, initialize_request_route
from agent_launch_wait import Launches
import agent_launch_timing as timing
from agent_restore import adopt_live_views, PREFIX
from vqro_ext import VqroError
from vqro_logs import _event

NOTICE = 'Setup cut short (unavailable); some steps may have happened. No setup effect will be replayed.'


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        clock = patch.object(timing, 'time', types.SimpleNamespace(monotonic=lambda:0.01))
        clock.start()
        self.addCleanup(clock.stop)

    def facade(self, callback):
        self.events = []
        ext = types.SimpleNamespace(epoch='fixture-epoch', info={},
            _launch_timing=types.SimpleNamespace(try_emit=self.events.append),
            command_diagnostic=lambda: {'connection':7,'request':'3','ts_unix_ms':1})
        manager = object.__new__(Launches)
        manager.ext, manager.changed = ext, threading.Condition()
        manager.records, manager.completed = {}, collections.OrderedDict()
        manager.retiring, manager.wake = set(), threading.Event()
        record = {'host':{'id':'host'}, 'principal':'owner', 'initiator':'owner',
            'stage':'setting_up', 'terminal':None, 'cancel':threading.Event(),
            'outcome':'observed', 'progress':{}, 'setup_step':'restart_metadata', 'complete':callback}
        manager.records['host'] = record
        return manager, record

    def complete_error(self, kind, category):
        def callback(*_, **__):
            raise VqroError('PRIVATE: /native/file secret_ref argv payload', kind)
        manager, record = self.facade(callback)
        if kind in ('unavailable','timeout','disconnected'):
            answer = manager.complete(record, {'id':'agent'}, deferred=False)
        else:
            with self.assertRaises(VqroError) as error:
                manager.complete(record, {'id':'agent'}, deferred=False)
            self.assertEqual(error.exception.kind, kind)  # propagation unchanged
            answer = manager.completed['host']['answer']
        self.assertEqual(answer['setup_diagnostic'], {'step':'restart_metadata','category':category})
        self.assertEqual(record['progress']['setup_diagnostic'], answer['setup_diagnostic'])
        self.assertNotIn('PRIVATE', json.dumps(answer['setup_diagnostic']))
        return answer

    def test_rpc_unavailable_is_typed_but_notice_is_unchanged(self):
        answer = self.complete_error('unavailable', 'rpc_unavailable')
        self.assertEqual(answer['notice'], NOTICE)

    def test_timeout_category_keeps_original_notice_and_exception_policy(self):
        answer = self.complete_error('timeout', 'timeout')
        self.assertEqual(answer['notice'], NOTICE.replace('(unavailable)','(timeout)'))

    def test_conflict_rejected_is_not_misreported_as_rpc_unavailable(self):
        self.complete_error('conflict', 'conflict_rejected')

    def test_other_error_category_is_bounded_unknown(self):
        self.complete_error('forbidden', 'unknown')

    def test_conflict_with_explicit_uncertain_outcome_does_not_claim_rejection(self):
        manager,record=self.facade(lambda *_,**__: (_ for _ in ()).throw(
            VqroError('PRIVATE','conflict',data={'outcome':'indeterminate','sent':True})))
        with self.assertRaises(VqroError):
            manager.complete(record,{'id':'agent'},deferred=False)
        self.assertEqual(manager.completed['host']['answer']['setup_diagnostic']['category'],'unknown')
        self.assertEqual(self.events[0]['error_kind'],'unknown')

    def test_record_unconfirmed_is_not_claimed_as_a_failed_rpc(self):
        manager, record = self.facade(lambda *_, **__: {'setup_confirmed':False})
        answer = manager.complete(record, {'id':'agent'}, deferred=False)
        self.assertEqual(answer['setup_diagnostic'], {'step':'record_confirm','category':'record_unconfirmed'})
        self.assertEqual(answer['notice'], NOTICE)

    def test_cancellation_after_callback_success_is_distinct(self):
        manager, record = self.facade(None)
        def callback(*_, **__):
            record['cancel'].set()
            return {'setup_confirmed':True}
        record['complete'] = callback
        answer = manager.complete(record, {'id':'agent'}, deferred=False)
        self.assertEqual(answer['setup_diagnostic'], {'step':'record_confirm','category':'cancelled'})
        self.assertEqual(answer['notice'], NOTICE)

    def test_cancellation_during_a_step_does_not_turn_into_a_timeout_cause(self):
        manager,record=self.facade(None)
        def callback(*_,**__):
            record['cancel'].set()
            raise VqroError('private','timeout')
        record['complete']=callback
        answer=manager.complete(record,{'id':'agent'},deferred=False)
        self.assertEqual(answer['setup_diagnostic'],{'step':'restart_metadata','category':'cancelled'})
        self.assertEqual(answer['notice'],NOTICE.replace('(unavailable)','(timeout)'))

    def test_subsecond_failure_offers_one_existing_schema_event(self):
        self.complete_error('unavailable', 'rpc_unavailable')
        events = [row for row in self.events if row['kind']=='launch.result']
        self.assertEqual(len(events),1)
        self.assertEqual({k:events[0][k] for k in ('stage','outcome','error_kind')},
                         {'stage':'setup','outcome':'unconfirmed','error_kind':'unavailable'})
        self.assertEqual(events[0]['resource'],'host')
        self.assertEqual(events[0]['parent'], {'kind':'request','id':'7:3','epoch':'fixture-epoch',
                                             'endpoint':'core','provenance':'adapter'})
        self.assertIsInstance(_event(events[0]),dict)
        self.assertNotIn('PRIVATE',json.dumps(events))
        self.assertNotIn('setup_diagnostic',events[0])  # exact pair remains in result, not new log enums

    def test_logger_failure_or_absence_cannot_replace_original_outcome(self):
        for absent in (True,False):
            manager, record = self.facade(lambda *_, **__: (_ for _ in ()).throw(VqroError('private','unavailable')))
            if absent:
                del manager.ext._launch_timing
            else:
                manager.ext._launch_timing.try_emit = lambda _: (_ for _ in ()).throw(RuntimeError('logger'))
            answer = manager.complete(record, {'id':'agent'}, deferred=False)
            self.assertEqual(answer['notice'],NOTICE)
            self.assertEqual(answer['setup_diagnostic']['category'],'rpc_unavailable')

    def test_unknown_exception_remains_raised_and_fast_failure_observed(self):
        manager, record = self.facade(lambda *_, **__: (_ for _ in ()).throw(RuntimeError('PRIVATE')))
        with self.assertRaisesRegex(RuntimeError,'PRIVATE'):
            manager.complete(record, {'id':'agent'}, deferred=False)
        self.assertEqual(manager.completed['host']['answer']['setup_diagnostic']['category'],'unknown')
        self.assertEqual(len(self.events),1)

    def test_unrecognized_existing_diagnostic_is_reduced_to_closed_constants(self):
        manager, record = self.facade(lambda *_, **__: {'setup_confirmed':False})
        record['progress']['setup_diagnostic']={'step':'PRIVATE/path','category':'secret_ref','payload':'PRIVATE'}
        answer=manager.complete(record,{'id':'agent'},deferred=False)
        self.assertEqual(answer['setup_diagnostic'],{'step':'unknown','category':'unknown'})
        self.assertNotIn('PRIVATE',json.dumps(self.events))

    def test_missing_request_context_is_not_fabricated(self):
        manager, record = self.facade(lambda *_, **__: (_ for _ in ()).throw(VqroError('private','timeout')))
        del manager.ext.command_diagnostic
        manager.complete(record,{'id':'agent'},deferred=False)
        self.assertEqual(len(self.events),1)
        self.assertNotIn('parent',self.events[0])

    def test_success_is_not_given_a_failure_category_or_failure_event(self):
        manager, record = self.facade(lambda *_, **__: {'ready':True,'setup_confirmed':True})
        answer = manager.complete(record, {'id':'agent'}, deferred=False)
        self.assertEqual(answer,{'ready':True,'setup_confirmed':True})
        self.assertEqual(self.events,[])


class AdopterConflictTests(unittest.TestCase):
    def core(self):
        ext=EventCore()
        ext.before_spawn_reply=ext.register_agent
        return ext

    def start(self, ext, **kwargs):
        return launch(ext,{'bridge':True,'argv':['fixture']},brand='Pi',
                      initialize_route=kwargs.pop('initialize_route',lambda _: {'confirmed':True}),**kwargs)

    def test_actual_route_show_and_notice_boundaries_are_attributed(self):
        for step in ('route','show','launch_notice_setup'):
            with self.subTest(step=step):
                ext=self.core()
                fail=lambda *_,**__: (_ for _ in ()).throw(VqroError('PRIVATE','unavailable'))
                args={}
                if step=='route':args['initialize_route']=fail
                if step=='show':ext.fail_agents=True;args['show_terminal']=fail
                with patch('agent_notices_setup.finish_launch',side_effect=fail if step=='launch_notice_setup' else
                           lambda *_: {'notices':{'state':'not set up'}}):
                    answer=self.start(ext,**args)
                self.assertEqual(answer['setup_diagnostic'],{'step':step,'category':'rpc_unavailable'})
                self.assertEqual(sum(m=='resource.spawn' for m,_ in ext.calls),1)

    def test_final_notification_failure_is_attributed_without_new_effects(self):
        for launch_label in (None, 'fake'):
            with self.subTest(launch_label=launch_label):
                ext=self.core()
                original=ext.notify
                def notify(text,style=None):
                    if text.partition(' · ')[0] == 'r2 started':raise VqroError('PRIVATE','unavailable')
                    return original(text,style)
                with patch.object(ext,'notify',side_effect=notify):
                    answer=self.start(ext,launch_label=launch_label)
                self.assertIn('no finish notice will reach you — next:', answer['notice'])
                self.assertFalse(answer['setup_confirmed'])
                self.assertEqual(answer['state'],'partial')
                self.assertEqual(answer['setup_diagnostic'],{'step':'notify','category':'rpc_unavailable'})
                self.assertEqual(sum(m=='resource.spawn' for m,_ in ext.calls),1)
                self.assertIsNotNone(ext.value(PREFIX+'agents-r2'))

    def test_adopted_or_written_readback_never_authorizes_retry_of_unknown_ack(self):
        import agent_restore
        for kind,category in (('unavailable','rpc_unavailable'),('durability_unconfirmed','unknown')):
            with self.subTest(kind=kind):
                ext=self.core()
                original=agent_restore.record_launch
                calls=[]
                def unknown(*args,**kwargs):
                    calls.append(True)
                    original(*args,**kwargs)
                    raise VqroError('PRIVATE lost ACK',kind)
                with patch.object(agent_restore,'record_launch',side_effect=unknown):
                    answer=self.start(ext)
                self.assertIn('no finish notice will reach you — next:', answer['notice'])
                self.assertEqual(answer['setup_diagnostic'],{'step':'restart_metadata','category':category})
                self.assertEqual(len(calls),1)
                self.assertIsNotNone(ext.value(PREFIX+'agents-r2'))
                self.assertEqual(sum(m=='resource.spawn' for m,_ in ext.calls),1)

    def test_adopter_wins_exact_record_cas_without_promotion_or_replay(self):
        ext = EventCore()
        def ready():
            ext.register_agent()
            session = {'id':'fixture-native','native':{'file':'PRIVATE-native-ref'}}
            ext.resources['r2']['data']['agent']['session'] = copy.deepcopy(session)
            ext.inventory['r2']['data']['agent']['session'] = copy.deepcopy(session)
        ext.before_spawn_reply = ready
        ext.providers['other'].update(role='runtime',software={'name':'vqro-bridge-pi'})
        original_invoke, original_apply = ext.invoke, ext.apply
        attempts, offers, adopted = [], [], []
        key = PREFIX + 'agents-r2'
        def invoke(name, args=None, **kwargs):
            result = original_invoke(name,args,**kwargs)
            if name=='agents.show':
                ext.entries['view/agents-r2']={'version':1,'value':{'kind':'panel','owner':'agents','resource':'r2'}}
            return result
        def apply(ops, note, **kwargs):
            if any(op['key']==key for op in ops):
                attempts.append(copy.deepcopy(ops))
                if not adopted:
                    adopted.append(True)  # precise barrier: foreground expect already computed
                    self.assertEqual(ops[0]['expect'],0)
                    adopt_live_views(ext,set())
                    self.assertTrue(ext.value(key)['adopted'])
            return original_apply(ops,note,**kwargs)
        ext._launch_timing=types.SimpleNamespace(try_emit=offers.append)
        with patch.object(ext,'invoke',side_effect=invoke), patch.object(ext,'apply',side_effect=apply):
            answer=launch(ext,{'bridge':True,'argv':['fixture']},brand='Pi',
                initialize_route=lambda rid: initialize_request_route(ext,rid,brand='Pi'))
        self.assertEqual(answer['state'],'partial')
        self.assertIn('no finish notice will reach you — next:', answer['notice'])
        self.assertEqual(answer['setup_diagnostic'],{'step':'restart_metadata','category':'conflict_rejected'})
        self.assertTrue(answer['request_route']['confirmed'])
        self.assertTrue(ext.value(key)['adopted'])
        self.assertEqual(len(attempts),2)  # one foreground rejection, one adopter write; NO promotion
        self.assertEqual(sum(m=='resource.spawn' for m,_ in ext.calls),1)
        self.assertEqual(sum(m=='coord.request_route' and a.get('action')=='initialize' for m,a in ext.calls),1)
        self.assertEqual(len([e for e in offers if e['kind']=='launch.result']),1)
        self.assertEqual([e for e in offers if e['kind']=='launch.result'][0]['error_kind'],'conflict')
        before=copy.deepcopy(ext.calls)
        again=ext._agent_launches.completed_reply(ext._agent_launches.completed['r1'],'r1',float('inf'))
        self.assertEqual(again['setup_diagnostic'],answer['setup_diagnostic'])
        self.assertFalse(any(m in ('resource.spawn','resource.invoke') for m,_ in ext.calls[len(before):]))
        self.assertEqual(len([e for e in offers if e['kind']=='launch.result']),1)


if __name__=='__main__':
    unittest.main()
