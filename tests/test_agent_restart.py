"""Bulk restart policy fakes: one confirmation, idle-only dispatch, cancellation, no replay."""
import copy
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from agent_fixture import FakeCore
from agent_restart import AgentRestarts
from agent_restart_text import HUMAN_CONFIRM
from vqro_ext import VqroError


class Bulk(unittest.TestCase):
    def setUp(self):
        self.ext = FakeCore('agents')
        self.calls = []
        self.states = {'r1': 'ready', 'r2': 'waiting'}
        self.ext.resources = {rid: {'id': rid, 'kind': 'agent', 'state': 'live', 'available': True,
                                    'data': {'agent': {'session': {'id': 'native-' + rid}}}} for rid in ('r1', 'r2', 'r3')}
        for rid in self.ext.resources:
            self.ext.entries['view/pane-' + rid] = {'version': 1, 'value': {'owner': 'agents', 'kind': 'panel', 'resource': rid}}
            self.ext.entries['doc/agent-restore/views/pane-' + rid] = {'version': 1, 'value': {'runtime': 'pi' if rid != 'r3' else 'codex', 'resource': rid}}
        self.ext.entries['layout/main'] = {'version':1,'value':{'tabs':[{'node':{'view':'pane-'+rid}} for rid in self.ext.resources]}}
        def invoke(name, args):
            self.calls.append((name, copy.deepcopy(args)))
            if name == 'pi.restart.prepare':
                return {'ticket': args['resource'], 'state': self.states[args['resource']],
                        **({'paused_restore_recovery': True} if args.get('recover_paused') else {})}
            if name == 'pi.restart.authorize': return {'state':'authorized','ticket':args['ticket']}
            if name == 'pi.restart.inspect': return {'state': self.states[args['ticket']]}
            if name == 'pi.restart.cancel': return {'state': 'cancelled'}
            raise AssertionError(name)
        self.ext.invoke = invoke
        self.executed = []
        self.flow = AgentRestarts(self.ext, asynchronous=False, executor=self.execute)

    def execute(self, row):
        self.executed.append(row['resource'])
        return {'state': 'restarted', 'resource': row['resource'], 'notice': 'Launch-notice relations to and from this agent do not carry over yet.'}

    def test_unplaced_adopted_canonical_view_does_not_hide_the_original_pane_from_bulk(self):
        # agent-restore can adopt the new resource's canonical panel before the
        # restart launcher CAS-binds the original pane; that canonical view has
        # no placement and must not make the next bulk restart ambiguous.
        self.ext.entries['view/agents-r1'] = {'version':1,'value':{'kind':'panel','owner':'agents','resource':'r1'}}
        self.ext.entries['doc/agent-restore/views/agents-r1'] = {'version':1,'value':{'runtime':'pi','resource':'r1','adopted':True}}
        plan = self.flow.prepare({})
        row = self.flow.report({'job':plan['job']})['agents'][0]
        self.assertEqual(row['state'], 'waiting')
        self.assertEqual(row['view'], 'pane-r1')

    def test_multiple_placed_panes_disclose_all_follow_instead_of_skipping(self):
        self.ext.entries['view/other-r1']={'version':1,'value':{'kind':'panel','owner':'agents','resource':'r1'}}
        self.ext.entries['doc/agent-restore/views/other-r1']={'version':1,'value':{'runtime':'pi','resource':'r1'}}
        self.ext.entries['layout/main']['value']['tabs'].append({'title':'Other','node':{'view':'other-r1'}})
        plan=self.flow.prepare({'resource':'r1'})
        row=self.flow.report({'job':plan['job']})['agents'][0]
        self.assertEqual(row['state'],'waiting')
        self.assertEqual(row['view'],'pane-r1')
        text=str(self.ext.live['agents-restart-confirm'])
        self.assertIn('2 placed panes',text)
        self.assertIn('all 2 placed panes follow',text)
        self.assertNotIn('only pane-r1',text)
        self.assertIn('other-r1',text)

    def test_explicit_visible_pane_wins_over_another_placed_pane(self):
        self.ext.entries['view/other-r1']={'version':1,'value':{'kind':'panel','owner':'agents','resource':'r1'}}
        self.ext.entries['doc/agent-restore/views/other-r1']={'version':1,'value':{'runtime':'pi','resource':'r1'}}
        self.ext.entries['layout/main']['value']['tabs'].append({'node':{'view':'other-r1'}})
        plan=self.flow.prepare({'resource':'r1','view':'other-r1'})
        self.assertEqual(self.flow.report({'job':plan['job']})['agents'][0]['view'],'other-r1')

    def test_absent_saved_view_and_missing_resume_record_have_distinct_reasons(self):
        self.ext.entries['layout/main']['value']['tabs']=[{'node':{'view':'pane-r2'}}]
        del self.ext.entries['view/pane-r1']
        del self.ext.entries['doc/agent-restore/views/pane-r1']
        absent=self.flow.prepare({'resource':'r1'})
        self.assertIn('no placed agent pane',self.flow.report({'job':absent['job']})['agents'][0]['reason'])
        del self.ext.entries['doc/agent-restore/views/pane-r2']
        missing=self.flow.prepare({'resource':'r2'})
        reason=self.flow.report({'job':missing['job']})['agents'][0]['reason']
        self.assertIn('saved resume record',reason)
        self.assertIn('pane-r2',reason)

    def test_requested_pane_change_does_not_silently_restart_a_different_pane(self):
        plan=self.flow.prepare({'resource':'r1','view':'no-longer-bound'})
        row=self.flow.report({'job':plan['job']})['agents'][0]
        self.assertEqual(row['state'],'skipped')
        self.assertIn('selected pane',row['reason'])

    def test_report_does_not_offer_cancel_waiting_when_every_agent_was_skipped(self):
        plan=self.flow.prepare({'resource':'r3'})
        self.flow.report({'job':plan['job']})
        text=str(self.ext.live['agents-restart-report'])
        self.assertNotIn('Cancel all waiting restarts',text)
        self.assertNotIn('0 waiting',text)
        self.flow.report({'job': plan['job'], 'details': True})
        self.assertIn('0 waiting', str(self.ext.live['agents-restart-details']))

    def test_other_owned_visible_panel_is_named_instead_of_claiming_no_pane(self):
        self.ext.entries['view/pane-r1']['value']['owner']='native-provider'
        plan=self.flow.prepare({'resource':'r1'})
        reason=self.flow.report({'job':plan['job']})['agents'][0]['reason']
        self.assertIn('pane-r1',reason)
        self.assertIn('not agent-owned',reason)

    def test_all_skipped_confirmation_has_no_misleading_restart_action(self):
        self.flow.prepare({'resource':'r3'})
        popup=self.ext.live['agents-restart-confirm']
        self.assertFalse(any(item.get('command')=='agents.restart.confirm' for item in popup['items']))
        self.assertIn('Nothing can be restarted',str(popup))

    def test_exact_r199_unplaced_saved_agent_is_allowed_with_new_pane_disclosure(self):
        rid='r199'; view='agents-r199'
        self.ext.resources={rid:dict(self.ext.resources['r1'],id=rid)}; self.states[rid]='ready'
        self.ext.entries['view/'+view]={'version':1,'value':{'kind':'panel','owner':'agents','resource':rid}}
        self.ext.entries['doc/agent-restore/views/'+view]={'version':1,'value':{'runtime':'pi','resource':rid}}
        self.ext.entries['layout/main']['value']={'tabs':[]}
        plan=self.flow.prepare({}); row=self.flow.report({'job':plan['job']})['agents'][0]
        self.assertEqual(row['state'],'waiting')
        self.assertEqual(row['view'],view)
        text=str(self.ext.live['agents-restart-confirm'])
        self.assertIn('not shown in any pane',text)
        self.assertIn('use Open running agent',text)
        self.assertIn('usual pane',text)
        self.assertFalse(any(name=='tabs.show' for name,_ in self.calls))

    def test_exact_r201_prefers_canonical_without_promising_hidden_record_aliases(self):
        rid='r201'; view='agents-r201'
        self.ext.resources={rid:dict(self.ext.resources['r1'],id=rid,host='r200')}; self.states[rid]='ready'
        self.ext.entries['view/'+view]={'version':1,'value':{'kind':'panel','owner':'agents','resource':rid}}
        old='doc/agent-restore/views/agents-r165'; canonical='doc/agent-restore/views/'+view
        self.ext.entries[old]={'version':4,'value':{'runtime':'pi','resource':rid,'host':'r200','pause_reason':'restart'}}
        self.ext.entries[canonical]={'version':3,'value':{'runtime':'pi','resource':rid,'host':'r200','adopted':True}}
        self.ext.entries['layout/main']['value']={'tabs':[]}
        before=copy.deepcopy({old:self.ext.entries[old],canonical:self.ext.entries[canonical]})
        plan=self.flow.prepare({}); row=self.flow.report({'job':plan['job']})['agents'][0]
        self.assertEqual(row['state'],'waiting')
        self.assertEqual(row['view'],view)
        self.assertEqual(next(args['view'] for name,args in self.calls if name=='pi.restart.prepare'),view)
        text=str(self.ext.live['agents-restart-confirm'])
        self.assertNotIn('agents-r165',text)
        self.assertNotIn('All its panes follow the restarted agent',text)
        self.assertNotIn('left unchanged',text)
        self.assertIn('not shown in any pane',text)
        self.assertEqual({old:self.ext.entries[old],canonical:self.ext.entries[canonical]},before)
        self.assertFalse(self.executed)

    def test_unrelated_resource_record_is_never_borrowed_for_an_unplaced_agent(self):
        rid='r201'; view='agents-r201'
        self.ext.resources={rid:dict(self.ext.resources['r1'],id=rid)}
        self.ext.entries['view/'+view]={'version':1,'value':{'kind':'panel','owner':'agents','resource':rid}}
        self.ext.entries['doc/agent-restore/views/'+view]={'version':3,'value':{'runtime':'pi','resource':'r165'}}
        self.ext.entries['layout/main']['value']={'tabs':[]}
        plan=self.flow.prepare({}); row=self.flow.report({'job':plan['job']})['agents'][0]
        self.assertEqual(row['state'],'skipped')
        self.assertIn('agents-r201',row['reason'])
        self.assertIn('matching resource r201',row['reason'])
        self.assertFalse(any(name=='pi.restart.prepare' for name,_ in self.calls))

    def test_no_matching_record_refuses_naming_both_candidate_records(self):
        rid='r201'; self.ext.resources={rid:dict(self.ext.resources['r1'],id=rid)}
        for view,wrong in (('agents-r201','r199'),('agents-r165','r165')):
            self.ext.entries['view/'+view]={'version':1,'value':{'kind':'panel','owner':'agents','resource':rid}}
            self.ext.entries['doc/agent-restore/views/'+view]={'version':1,'value':{'runtime':'pi','resource':wrong}}
        self.ext.entries['layout/main']['value']={'tabs':[]}
        plan=self.flow.prepare({}); row=self.flow.report({'job':plan['job']})['agents'][0]
        self.assertEqual(row['state'],'skipped')
        for name in ('agents-r201','agents-r165'): self.assertIn(name,row['reason'])
        self.assertFalse(any(name=='pi.restart.prepare' for name,_ in self.calls))

    def test_bulk_only_arms_legacy_wait_and_never_supplies_per_agent_human_confirmation(self):
        invoke=self.ext.invoke; ready=set()
        def legacy(name,args):
            if name=='pi.restart.prepare':
                self.calls.append((name,copy.deepcopy(args)))
                return {'ticket':args['resource'],'state':'waiting','path':'bridge publication wait','human_available':True,
                        'legacy_notice':'This older agent cannot confirm it is idle.'}
            if name=='pi.restart.arm':self.calls.append((name,copy.deepcopy(args))); return {'state':'armed'}
            if name=='pi.restart.confirm_idle':
                self.calls.append((name,copy.deepcopy(args))); ready.add(args['ticket'])
                return {'state':'confirmed','authorization':{'kind':'human_confirmation','principal':'owner','resource':args['ticket'],'at_ms':1}}
            if name=='pi.restart.inspect':return {'state':'ready' if args['ticket'] in ready else 'waiting','human_available':True}
            return invoke(name,args)
        self.ext.invoke=legacy
        plan=self.flow.prepare({}); self.flow.confirm({'job':plan['job']})
        self.assertEqual(self.executed,[])
        self.assertEqual(sum(name=='pi.restart.arm' for name,_ in self.calls),2)
        self.assertFalse(any(name=='pi.restart.confirm_idle' for name,_ in self.calls))
        self.assertIn(repr(HUMAN_CONFIRM), str(self.ext.live['agents-restart-report']))
        self.flow.confirm_idle({'job':plan['job'],'resource':'r1'})
        self.assertEqual(self.executed,['r1'])
        self.assertEqual([args['ticket'] for name,args in self.calls if name=='pi.restart.confirm_idle'],['r1'])

    def test_native_unknown_wait_offers_the_same_per_agent_human_action(self):
        invoke = self.ext.invoke
        ready = set()
        def unknown(name, args):
            if name == 'pi.restart.prepare':
                return {'ticket': args['resource'], 'state': 'waiting', 'path': 'native guarded', 'human_available': True}
            if name == 'pi.restart.inspect':
                return {'state': 'ready' if args['ticket'] in ready else 'waiting', 'human_available': True}
            if name == 'pi.restart.confirm_idle':
                self.calls.append((name, copy.deepcopy(args)))
                ready.add(args['ticket'])
                return {'state': 'confirmed', 'authorization': {'kind': 'human_confirmation', 'principal': 'owner'}}
            return invoke(name, args)
        self.ext.invoke = unknown
        plan = self.flow.prepare({'resource': 'r1'})
        self.flow.confirm({'job': plan['job']})
        report = str(self.ext.live['agents-restart-report'])
        self.assertIn("vqro can't confirm r1 is idle.", report)
        self.assertIn(repr(HUMAN_CONFIRM), report)
        actions = [item['command'] for item in self.ext.live['agents-restart-report']['items'] if item.get('command')]
        self.assertEqual(actions[:2], ['agents.restart.cancel', 'agents.restart.confirm_idle'])
        self.assertEqual(self.executed, [])
        self.flow.confirm_idle({'job': plan['job'], 'resource': 'r1'})
        self.assertEqual(self.executed, ['r1'])

    def test_worker_cannot_press_a_human_confirmation_button(self):
        self.ext.caller_record=dict.fromkeys(('principal','actor','initiator'),'extension:agents')
        with self.assertRaises(VqroError):self.flow.confirm_idle({'job':'anything','resource':'r1'})
        self.assertFalse(any(name=='pi.restart.confirm_idle' for name,_ in self.calls))
    def test_global_worker_cannot_dispatch_a_job_while_owner_authorization_is_in_flight(self):
        plan = self.flow.prepare({})
        invoke = self.ext.invoke
        def authorizing(name,args):
            if name == 'pi.restart.authorize':
                self.flow.pump()
                self.assertEqual(self.executed, [], 'a global worker must not race the live owner admission')
            return invoke(name,args)
        self.ext.invoke = authorizing
        self.flow.confirm({'job':plan['job']})
        self.assertEqual(self.executed,['r1'])

    def test_cancel_during_authorization_cannot_reconfirm_or_reacquire_its_gate(self):
        plan = self.flow.prepare({})
        invoke = self.ext.invoke
        def cancelling(name,args):
            if name == 'pi.restart.authorize':
                self.flow.cancel({'job':plan['job']})
                raise VqroError('owner callback ended after cancellation','timeout')
            return invoke(name,args)
        self.ext.invoke = cancelling
        self.flow.confirm({'job':plan['job']})
        self.assertEqual(self.executed,[])
        self.assertFalse(self.flow.blocked)
        self.assertFalse(self.flow.reservations)
        self.assertEqual(self.flow.jobs[plan['job']]['state'],'cancelled')

    def test_confirmation_authorizes_waiting_sources_before_any_worker_effect(self):
        plan = self.flow.prepare({})
        self.assertFalse(any(name == 'pi.restart.authorize' for name, _ in self.calls))
        execute = self.flow.executor
        def checked(row):
            self.assertIn(('pi.restart.authorize', {'ticket':row['ticket']}), self.calls)
            return execute(row)
        self.flow.executor = checked
        self.flow.confirm({'job':plan['job']})
        authorized = [args['ticket'] for name,args in self.calls if name == 'pi.restart.authorize']
        self.assertEqual(authorized, ['r1','r2'])

    def test_one_bulk_confirmation_lists_supported_waiting_and_unsupported(self):
        plan = self.flow.prepare({})
        self.assertEqual(self.executed, [])
        popup = self.ext.live['agents-restart-confirm']
        text = str(popup)
        for rid in ('r1', 'r2', 'r3'): self.assertIn(rid, text)
        self.assertIn('not supported yet', text)
        self.assertIn('No earlier input is resent.', text)
        self.assertNotIn('Protected launch-notice', text)
        self.assertNotIn('attested same-session', text)
        self.flow.confirm({'job': plan['job']})
        self.assertEqual(self.executed, ['r1'])
        report = self.flow.report({'job': plan['job']})
        self.assertEqual([row['state'] for row in report['agents']], ['restarted', 'waiting', 'skipped'])

    def test_idle_bulk_starts_independently_before_either_runtime_finishes(self):
        self.states['r2'] = 'ready'
        self.flow.asynchronous = True
        both, release = threading.Event(), threading.Event()
        lock = threading.Lock()
        entered = []
        def execute(row):
            with lock:
                entered.append(row['resource'])
                if len(entered) == 2: both.set()
            self.assertTrue(release.wait(3), 'fixture release never arrived')
            return {'state':'restarted'}
        self.flow.executor = execute
        plan = self.flow.prepare({})
        result = []
        thread = threading.Thread(target=lambda: result.append(self.flow.confirm({'job': plan['job']})))
        thread.start()
        try:
            self.assertTrue(both.wait(2), 'one idle runtime blocked the other restart')
        finally:
            release.set()
            thread.join(4)
        self.assertFalse(thread.is_alive())
        self.assertEqual(sorted(entered), ['r1', 'r2'])
        self.assertEqual([row['state'] for row in result[0]['agents']], ['restarted', 'restarted', 'skipped'])

    def test_settle_wakes_waiting_once_and_no_new_agent_is_added(self):
        plan = self.flow.prepare({})
        self.flow.confirm({'job': plan['job']})
        self.states['r2'] = 'ready'
        self.ext.resources['r4'] = {'id': 'r4', 'kind': 'agent', 'state': 'live'}
        self.flow.pump()
        self.flow.pump()
        self.assertEqual(self.executed, ['r1', 'r2'])
        with self.assertRaises(VqroError): self.flow.confirm({'job': plan['job']})
        self.assertEqual(self.executed, ['r1', 'r2'])

    def test_overlapping_single_and_bulk_jobs_cannot_share_or_release_a_source_reservation(self):
        first = self.flow.prepare({'resource':'r1'})
        original = self.flow.jobs[first['job']]['agents'][0]
        self.flow.jobs[first['job']]['state'] = 'confirmed'
        original['state'] = 'restarting'  # first native operation is paused before stop
        self.flow.block('r1', original['reservation'])
        calls_before = list(self.calls)
        second = self.flow.prepare({})
        second_row = self.flow.jobs[second['job']]['agents'][0]
        self.assertEqual(second_row['state'], 'skipped')
        self.assertIn('already restarting', second_row['reason'])
        self.assertFalse(any(name == 'pi.restart.prepare' and args['resource'] == 'r1' for name, args in self.calls[len(calls_before):]))
        self.flow.release('r1', 'some-other-attempt')
        self.assertIn('r1', self.flow.blocked)
        self.flow.confirm({'job':second['job']})
        self.assertIn('r1', self.flow.blocked, 'a losing bulk job cannot reopen the active single restart')
        self.flow.release('r1', original['reservation'])
        self.assertNotIn('r1', self.flow.blocked)

    def test_unknown_launcher_callback_keeps_its_owned_admission_closed(self):
        original = self.ext.invoke
        def invoke(name, args):
            if name == 'pi.restart.cancel': return {'state':'already attempted'}
            return original(name, args)
        self.ext.invoke = invoke
        self.flow.executor = lambda _row: (_ for _ in ()).throw(VqroError('launcher reply lost', 'timeout'))
        first = self.flow.prepare({'resource':'r1'})
        self.flow.confirm({'job':first['job']})
        self.assertIn('r1', self.flow.blocked)
        second = self.flow.prepare({'resource':'r1'})
        self.assertIn('already restarting', self.flow.report({'job':second['job']})['agents'][0]['reason'])
        self.assertEqual(self.flow.report({'job':first['job']})['agents'][0]['stop_requested'], True)

    def test_unknown_attempt_report_is_not_evicted_while_it_owns_admission(self):
        original = self.ext.invoke
        self.ext.invoke = lambda name, args: {'state':'already attempted'} if name == 'pi.restart.cancel' else original(name, args)
        self.flow.executor = lambda _row: (_ for _ in ()).throw(VqroError('launcher reply lost', 'timeout'))
        first = self.flow.prepare({'resource':'r1'})
        self.flow.confirm({'job':first['job']})
        for _ in range(9): self.flow.prepare({'resource':'r3'})  # unsupported/completed previews may be evicted
        self.assertIn(first['job'], self.flow.jobs)
        self.assertIn('r1', self.flow.blocked)

    def test_cancel_waiting_target_does_not_recall_completed_restart(self):
        plan = self.flow.prepare({})
        self.flow.confirm({'job': plan['job']})
        self.flow.cancel({'job': plan['job']})
        self.states['r2'] = 'ready'
        self.flow.pump()
        self.assertEqual(self.executed, ['r1'])
        report = self.flow.report({'job': plan['job']})
        self.assertEqual(report['agents'][0]['state'], 'restarted')
        self.assertEqual(report['agents'][1]['state'], 'skipped')
        self.assertIn('cancelled', report['agents'][1]['reason'])

    def test_unconfirmed_native_ticket_cancellation_cannot_release_its_admission(self):
        first = self.flow.prepare({'resource':'r2'})
        original = self.ext.invoke
        self.ext.invoke = lambda name, args: {'state':'already attempted'} if name == 'pi.restart.cancel' else original(name, args)
        self.flow.cancel({'job':first['job']})
        self.assertIn('r2', self.flow.blocked)
        report = self.flow.report({'job':first['job']})['agents'][0]
        self.assertTrue(report['stop_requested'])
        self.assertIn('unconfirmed', report['reason'])

    def test_cancel_unconfirmed_job_stops_nothing(self):
        plan = self.flow.prepare({})
        self.flow.cancel({'job': plan['job']})
        self.flow.pump()
        self.assertEqual(self.executed, [])
        with self.assertRaises(VqroError): self.flow.confirm({'job': plan['job']})

    def test_owner_change_cancels_waiting_work(self):
        plan = self.flow.prepare({})
        self.flow.confirm({'job': plan['job']})
        self.ext.entries['doc/principals/owner']['version'] += 1
        self.states['r2'] = 'ready'
        self.flow.pump()
        self.assertEqual(self.executed, ['r1'])
        self.assertIn('owner changed', self.flow.report({'job': plan['job']})['agents'][1]['reason'])

    def test_stale_waiting_session_is_skipped_not_replaced(self):
        plan = self.flow.prepare({})
        self.flow.confirm({'job': plan['job']})
        original = self.ext.invoke
        def stale(name, args):
            if name == 'pi.restart.inspect': raise VqroError('session changed', 'conflict')
            return original(name, args)
        self.ext.invoke = stale
        self.flow.pump()
        self.assertEqual(self.executed, ['r1'])
        self.assertEqual(self.flow.report({'job': plan['job']})['agents'][1]['state'], 'skipped')

    def test_only_owner_can_confirm_and_preview_alone_never_executes(self):
        plan = self.flow.prepare({})
        self.ext.caller_record = {'principal': 'p:agent', 'actor': 'p:agent', 'initiator': 'p:agent'}
        with self.assertRaises(VqroError): self.flow.confirm({'job': plan['job']})
        self.assertEqual(self.executed, [])

    def test_local_composer_and_queue_refuse_while_restarting(self):
        from agents import Agents
        policy = Agents(self.ext)
        policy.restarts.blocked.add('r1')
        for action in (lambda: policy.compose({'resource': 'r1', 'text': 'must not send'}),
                       lambda: policy.effect('clear_queue', {'resource': 'r1'})):
            with self.assertRaises(VqroError) as error: action()
            self.assertIn('restarting', str(error.exception))
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.ext.calls))

    def test_closing_local_admission_drains_already_admitted_ui_requests(self):
        entered, release, closing, closed = (threading.Event() for _ in range(4))
        class ObservedSet(set):
            def add(self, item):
                super().add(item)
                closing.set()
        self.flow.blocked = ObservedSet()
        original = self.ext.call
        def call(method, args):
            if method == 'resource.invoke':
                entered.set()
                if not release.wait(3): raise AssertionError('fixture release missing')
                return {'outcome':'accepted'}
            return original(method, args)
        self.ext.call = call
        sending = threading.Thread(target=lambda: self.flow.dispatch({'resource':'r1','op':'agent.send','args':{}}))
        sending.start()
        self.assertTrue(entered.wait(1))
        closer = threading.Thread(target=lambda: (self.flow.admission({'resource':'r1'}), closed.set()))
        closer.start()
        try:
            self.assertTrue(closing.wait(1))
            self.assertFalse(closed.is_set(), 'closure must wait for prior admitted RPCs')
            with self.assertRaises(VqroError): self.flow.dispatch({'resource':'r1','op':'agent.queue','args':{}})
        finally:
            release.set()
            sending.join(3)
            closer.join(3)
        self.assertTrue(closed.is_set())
        self.assertEqual(self.flow.in_flight, {})

    def test_paused_recovery_preview_forwards_explicit_owner_intent_to_existing_runtime(self):
        self.ext.entries['view/pane-r1']['value']['publication_paused'] = True
        self.ext.entries['doc/agent-restore/views/pane-r1']['value']['pause_reason'] = 'restart'
        plan = self.flow.prepare({'resource': 'r1', 'view': 'pane-r1', 'recover_paused': True})
        row = self.flow.jobs[plan['job']]['agents'][0]
        prepare = next(args for name, args in self.calls if name == 'pi.restart.prepare')
        self.assertTrue(prepare['recover_paused'])
        self.assertTrue(row['paused_restore_recovery'])
        self.assertFalse(self.executed)

    def test_paused_recovery_never_moves_pending_inbox_even_in_live_owner_callback(self):
        plan = self.flow.prepare({'resource': 'r1'})
        row = self.flow.jobs[plan['job']]['agents'][0]
        row.update(job=plan['job'], in_callback=True, paused_restore_recovery=True)
        native = self.ext.call
        def call(method, args):
            if method == 'command.invoke':
                return {'state': 'restarted', 'resumed': True, 'bound': True, 'agent': 'r9', 'host': 'r8',
                        'paused_restore_recovery': True}
            return native(method, args)
        self.ext.call = call
        with patch('agent_restart_inbox.capture', return_value={'source': 'r1'}), \
             patch('agent_restart_inbox.pending', return_value=[{'delivery': 'd:pending'}]), \
             patch('agent_restart_inbox.finish', return_value={'state': 'moved', 'moved': 1}) as finish:
            result = self.flow.restart_one(row)
        finish.assert_not_called()
        self.assertIn('not moved', result['inbox_notice'])
        self.assertTrue(result['resumed'])

    def test_paused_recovery_cannot_later_move_old_inbox_from_retained_ui_metadata(self):
        plan = self.flow.prepare({'resource': 'r1'})
        row = self.flow.jobs[plan['job']]['agents'][0]
        row.update(paused_restore_recovery=True, resumed=True, inbox={'source': 'r1', 'destination': 'r9', 'pending': []})
        with patch('agent_restart_inbox.finish', return_value={'state': 'moved'}) as finish:
            with self.assertRaises(VqroError):
                self.flow.move_inbox({'job': plan['job'], 'resource': 'r1'})
        finish.assert_not_called()

    def test_worker_defers_inbox_handover_to_an_explicit_owner_click(self):
        plan = self.flow.prepare({})
        row = self.flow.jobs[plan['job']]['agents'][0]
        row.update(job=plan['job'], in_callback=False)
        native = self.ext.call
        def call(method, args):
            if method == 'command.invoke':
                return {'state': 'restarted', 'resumed': True, 'bound': True, 'agent': 'r9', 'host': 'r8'}
            return native(method, args)
        self.ext.call = call
        with patch('agent_restart_inbox.capture', return_value={'source':'r1'}), \
             patch('agent_restart_inbox.pending', return_value=[{'delivery':'d:pending'}]), \
             patch('agent_restart_inbox.finish', return_value={'state':'moved','moved':1}) as finish:
            result = self.flow.restart_one(row)
            finish.assert_not_called()
            self.assertEqual(result['inbox_notice'], '1 pending messages for r1 were not moved')
            row.update(result)
            self.flow.move_inbox({'job': plan['job'], 'resource': 'r1'})
            self.assertEqual(finish.call_count, 1)
            with self.assertRaises(VqroError): self.flow.move_inbox({'job':plan['job'], 'resource':'r1'})

    def test_unbound_successor_never_moves_names_or_inbox(self):
        plan = self.flow.prepare({'resource': 'r1'})
        row = self.flow.jobs[plan['job']]['agents'][0]
        call = self.ext.call
        self.ext.call = lambda method, args: ({'state': 'failed', 'resumed': True, 'bound': False,
            'agent': 'r9', 'host': 'r8'} if method == 'command.invoke' else call(method, args))
        with patch('agent_restart_inbox.capture', return_value={'source': 'r1'}), \
             patch('agent_restart_inbox.finish') as move, patch('agent_restart_inbox.pending') as pending:
            self.flow.restart_one(row)
            move.assert_not_called()
            pending.assert_not_called()

    def test_initial_startup_failure_is_visible_under_details(self):
        plan = self.flow.prepare({'resource': 'r1'})
        row = self.flow.jobs[plan['job']]['agents'][0]
        row.update(state='pending', stopped=True, finish_host='new-host',
                   startup={'state': 'ended', 'notice': 'Pi restart agent not ready (host ended).'})
        self.flow.report({'job': plan['job'], 'details': True})
        self.assertIn('host ended', str(self.ext.live['agents-restart-details']))

    def test_uncertain_binding_is_not_reported_as_a_changed_pane(self):
        plan = self.flow.prepare({'resource': 'r1'})
        row = self.flow.jobs[plan['job']]['agents'][0]
        row.update(state='failed', stopped=True, resumed=True, bound=False,
                   binding_attempted=True, reason='binding reply lost', error='timeout')
        self.flow.report({'job': plan['job']})
        text = str(self.ext.live['agents-restart-report'])
        self.assertNotIn('original pane changed', text)
        self.assertIn('unconfirmed', text)

    def test_stale_pending_finish_reply_cannot_overwrite_completed_recovery(self):
        plan = self.flow.prepare({'resource': 'r1'})
        row = self.flow.jobs[plan['job']]['agents'][0]
        row.update(state='pending', finish_host='observed-host', inbox={'source': 'r1'})
        pending_read, completed = threading.Event(), threading.Event()
        original = self.ext.call
        def call(method, args):
            if method != 'command.invoke':
                return original(method, args)
            if threading.current_thread().name == 'pending-finish':
                pending_read.set()
                self.assertTrue(completed.wait(2))
                return {'state': 'pending', 'finish_host': 'observed-host', 'resumed': False, 'bound': False}
            self.assertTrue(pending_read.wait(2))
            return {'state': 'restarted', 'resumed': True, 'bound': True, 'agent': 'r9'}
        self.ext.call = call
        errors = []
        def run_pending():
            try:
                self.flow.finish({'job': plan['job'], 'resource': 'r1'})
            except Exception as error:
                errors.append(error)
        thread = threading.Thread(target=run_pending, name='pending-finish')
        with patch.object(self.flow, 'after_resume', side_effect=lambda _row, result, _binding: result):
            thread.start()
            self.flow.finish({'job': plan['job'], 'resource': 'r1'})
            completed.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(row['state'], 'restarted')
        self.assertNotIn('finish_host', row)

    def test_pending_observation_does_not_invalidate_earlier_inflight_completion(self):
        plan = self.flow.prepare({'resource': 'r1'})
        row = self.flow.jobs[plan['job']]['agents'][0]
        row.update(state='pending', finish_host='observed-host', inbox={'source': 'r1'})
        started, pending_returned = threading.Event(), threading.Event()
        original = self.ext.call
        def call(method, args):
            if method != 'command.invoke':
                return original(method, args)
            if threading.current_thread().name == 'completed-finish':
                started.set()
                self.assertTrue(pending_returned.wait(2))
                return {'state': 'restarted', 'resumed': True, 'bound': True, 'agent': 'r9'}
            self.assertTrue(started.wait(2))
            return {'state': 'pending', 'finish_host': 'observed-host', 'resumed': False, 'bound': False}
        self.ext.call = call
        errors = []
        def complete():
            try:
                self.flow.finish({'job': plan['job'], 'resource': 'r1'})
            except Exception as error:
                errors.append(error)
        thread = threading.Thread(target=complete, name='completed-finish')
        with patch.object(self.flow, 'after_resume', side_effect=lambda _row, result, _binding: result) as continuation:
            thread.start()
            self.flow.finish({'job': plan['job'], 'resource': 'r1'})
            pending_returned.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(row['state'], 'restarted')
        self.assertNotIn('finish_host', row)
        self.assertEqual(continuation.call_count, 1)

    def test_protected_reservation_finish_keeps_fencing_in_both_reply_orders(self):
        for pending_first in (False, True):
            with self.subTest(pending_first=pending_first):
                self.setUp()
                plan = self.flow.prepare({'resource': 'r1'})
                row = self.flow.jobs[plan['job']]['agents'][0]
                row.update(state='pending', finish_reservation='reserved:fixture', inbox={'source': 'r1'})
                entered, release = threading.Event(), threading.Event()
                original = self.ext.call
                pending = {'state':'pending', 'finish_reservation':'reserved:fixture', 'resumed':False, 'bound':False}
                complete = {'state':'restarted', 'resumed':True, 'bound':True, 'agent':'r9'}
                def call(method, args):
                    if method != 'command.invoke':
                        return original(method, args)
                    self.assertEqual(args['args'], {'reservation':'reserved:fixture'})
                    if threading.current_thread().name == 'slow-reservation-finish':
                        entered.set()
                        self.assertTrue(release.wait(3))
                        return dict(complete if pending_first else pending)
                    self.assertTrue(entered.wait(3))
                    return dict(pending if pending_first else complete)
                self.ext.call = call
                errors = []
                def slow():
                    try: self.flow.finish({'job':plan['job'], 'resource':'r1'})
                    except Exception as error: errors.append(error)
                thread = threading.Thread(target=slow, name='slow-reservation-finish')
                with patch.object(self.flow, 'after_resume', side_effect=lambda _row, result, _binding: result) as continuation:
                    thread.start()
                    try: self.flow.finish({'job':plan['job'], 'resource':'r1'})
                    finally: release.set()
                    thread.join(4)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(row['state'], 'restarted')
                self.assertNotIn('finish_host', row)
                self.assertNotIn('finish_reservation', row)
                self.assertEqual(continuation.call_count, 1)

    def test_final_result_replaces_the_old_panes_live_finish_action(self):
        for terminal in (True, False):
            with self.subTest(terminal=terminal):
                self.setUp()
                plan = self.flow.prepare({'resource': 'r1'})
                row = self.flow.jobs[plan['job']]['agents'][0]
                row.update(state='pending', finish_host='observed-host')
                self.flow.report({'job': plan['job']})
                self.assertIn('Finish restart', str(self.ext.live[row['view']]))
                row.pop('finish_host')
                row.update(state='failed', resumed=True, bound=False, binding_attempted=not terminal)
                if terminal:
                    row.update(startup_terminal=True, final_message='The replacement stopped.',
                               next_step='Use Restore to reopen the saved conversation.')
                self.flow.report({'job': plan['job']})
                panel = self.ext.live[row['view']]
                self.assertFalse(any(item.get('command') == 'agents.restart.finish' for item in panel['items']))
                self.assertIn('saved conversation' if terminal else 'unconfirmed', str(panel))
                self.assertNotIn('agents.restart.finish', str(self.flow.pending_panel('r1')))

    def test_pending_report_is_short_and_details_keep_diagnostics(self):
        plan = self.flow.prepare({'resource': 'r1'})
        row = self.flow.jobs[plan['job']]['agents'][0]
        row.update(state='pending', finish_host='observed-host', stopped=True, stop_reply='accepted',
                   path='native guarded', reason='raw internal detail', old_exit={'code': 0})
        self.flow.report({'job': plan['job']})
        plain = str(self.ext.live['agents-restart-report'])
        self.assertIn('Restart unfinished — stopped', plain)
        self.assertIn('Finish restart', plain)
        self.assertIn('Full diagnostics', plain)
        self.assertFalse(self.ext.live['agents-restart-report']['items'][0]['expanded'])
        for detail in ('native guarded', 'raw internal detail', 'Stop reply:', 'Launch-notice'):
            self.assertNotIn(detail, plain)
        report = self.flow.report({'job': plan['job'], 'details': True})
        self.assertEqual(report['client']['popup']['view'], 'agents-restart-details')
        self.assertIn('raw internal detail', str(self.ext.live['agents-restart-details']))
        self.assertIn('Stop reply:', str(self.ext.live['agents-restart-details']))
        self.assertIn('Finish restart', str(self.flow.pending_panel('r1')))

    def test_missing_native_guard_bulk_confirmation_is_capability_based_and_explicit(self):
        original = self.ext.invoke
        def older(name, args):
            answer = original(name, args)
            if name == 'pi.restart.prepare':
                answer.update(path='external idle check', launcher_notice='A custom bridge_argv must load the restart guard itself to get the safe path.')
            return answer
        self.ext.invoke = older
        plan = self.flow.prepare({})
        self.assertIn('messages sent another way could be interrupted', str(self.ext.live['agents-restart-confirm']))
        self.assertIn('Missing safe restart check', str(self.ext.live['agents-restart-confirm']))
        self.assertIn('Custom launchers must include their own restart check.', str(self.ext.live['agents-restart-confirm']))
        self.assertNotIn('bridge_argv', str(self.ext.live['agents-restart-confirm']))
        self.assertNotIn('predates', str(self.ext.live['agents-restart-confirm']))
        with self.assertRaises(VqroError): self.flow.confirm({'job':plan['job']})
        self.assertEqual(self.executed, [])
        self.flow.confirm({'job': plan['job'], 'older_confirmed': True})
        self.assertEqual(self.executed, ['r1'])

    def test_failed_effect_is_a_per_agent_report_and_never_replayed(self):
        def failure(_row): raise VqroError('effect unknown', 'indeterminate')
        self.flow.executor = failure
        plan = self.flow.prepare({})
        self.flow.confirm({'job': plan['job']})
        self.assertEqual(self.flow.report({'job': plan['job']})['agents'][0]['state'], 'failed')
        self.flow.executor = self.execute
        self.flow.pump()
        self.assertEqual(self.executed, [])


if __name__ == '__main__': unittest.main()
