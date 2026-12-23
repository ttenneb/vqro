"""Protected-review regressions, entirely in-memory; no native processes or servers."""
import copy
import unittest
from unittest import mock

from test_agent_notices_auto import AutoExt
from agent_launch import launch
from agent_notices import AgentNotices
from agent_notices_setup import describe_notices, finish_launch, require_notice_result
from test_agent_notices import resource, receipt
from test_agent_notices_launch import Core
import test_coordination_restart_continuity as continuity
from test_required_parent_notices import prepared
from vqro_ext import VqroError
import pi


class ReviewTests(unittest.TestCase):
    def test_held_parent_refuses_before_account_write_or_spawn_without_writes(self):
        fixture = continuity.RestartContinuityTests(); fixture.setUp(); fixture.launch(); fixture.reserve('r1')
        before = copy.deepcopy(fixture.ext.vqro.store.snapshot())
        resolved = fixture.command('notice.parent', {})
        self.assertEqual(fixture.ext.vqro.store.snapshot(), before)
        self.assertEqual(resolved['state'], 'held')
        ext = AutoExt(); service = AgentNotices(ext)
        ext.resources = copy.deepcopy(fixture.ext.resources)
        ext.providers = copy.deepcopy(fixture.ext.providers)
        ext.invoke = mock.Mock(return_value=resolved)
        core = Core(); app = pi.Pi(core)
        original = core.invoke
        core.invoke = lambda name,args=None,**kw: service.prepare({}) if name == 'agent-notices.prepare' else original(name,args)
        core.apply([{'op':'set','key':'doc/settings/accounts','value':{'accounts':[
            {'id':'held','label':'Held','runtime':'pi','kind':'subscription','provider':'anthropic','native_provider':'vqro-account-held'}]}},
            {'op':'set','key':'doc/settings/accounts-policy','value':{'new_agents':'round_robin'}}], 'fixture')
        before_choice = copy.deepcopy((core.entries,core.transactions,core.live))
        with mock.patch('pi.choose_account',wraps=pi.choose_account) as choose:
            with self.assertRaises(VqroError): app.new({'notify_parent':True})
        choose.assert_called_once()  # read-only eligibility; admission precedes AUTO's cursor write
        self.assertEqual((core.entries,core.transactions,core.live),before_choice)
        self.assertFalse(any(name == 'resource.spawn' for name,_ in core.calls))

    def test_real_inner_arm_acknowledgement_keeps_uncertainty_through_required_result(self):
        for kind, data in (('timeout', {'outcome':'unknown'}), ('overloaded', {'outcome':'unknown'}),
                           ('timeout', {}), ('no_grant', {'outcome':'rejected'})):
            with self.subTest(kind=kind, data=data):
                ext = AutoExt(); service = AgentNotices(ext); original = ext.invoke; attempts = []
                def invoke(name,args):
                    if name == 'coordination.notice.arm':
                        attempts.append(copy.deepcopy(args))
                        raise VqroError('lost or rejected arm reply', kind, data=data)
                    return original(name,args)
                ext.invoke = invoke
                outer = mock.Mock()
                outer.caller.return_value = {'initiator':'p:parent'}
                outer.owner.return_value = 'p:owner'
                def outer_invoke(name,args):
                    if name.endswith('window'): return {'epoch':'window'}
                    if name == 'coordination.notice.launch': return {'state':'recorded','receipt':'l:r1'}
                    if name == 'agent-notices.setup': return service.auto.setup(args)
                    raise AssertionError(name)
                outer.invoke.side_effect = outer_invoke
                notices = finish_launch(outer, {'id':'r1','host':'r10'},
                    {'outcome':'observed','effect':'e:spawn','resource':{'id':'r10'}})['notices']
                answer = describe_notices({'agent':'r1','notices':notices,'setup_confirmed':True}, required=True)
                expected = 'not_armed' if data.get('outcome') == 'rejected' else 'unknown'
                self.assertEqual(answer['finish_notice']['state'], expected)
                with self.assertRaises(VqroError) as caught: require_notice_result(outer, answer)
                self.assertEqual(caught.exception.data['finish_notice']['state'], expected)
                if expected == 'unknown':
                    self.assertEqual(caught.exception.data['outcome'], 'indeterminate')
                    self.assertNotIn('no finish notice will reach you', answer['notice'])
                service.auto.reconcile('unchanged')
                self.assertEqual(len(attempts), 1)
                self.assertEqual(outer.invoke.call_count, 3)

    def test_late_nonwhitelisted_error_preserves_original_error_and_observed_launch(self):
        for raised in (VqroError('notification full','overloaded',data={'detail':'capacity'}),
                       VqroError('setup acknowledgement lost','indeterminate',data={'outcome':'unknown'}),
                       RuntimeError('notification failed')):
            with self.subTest(error=type(raised).__name__):
                core = Core(); core.caller_record = dict.fromkeys(('principal','actor','initiator'),'p:parent')
                original = core.invoke
                core.invoke = lambda name,args=None,**kw: prepared() if name == 'agent-notices.prepare' else original(name,args)
                notify = core.notify
                def fail(text, style=None):
                    if text.partition(' · ')[0] == 'r2 started': raise raised
                    return notify(text,style)
                core.notify = fail
                with self.assertRaises(VqroError) as caught: pi.Pi(core).new({'account':'normal','notify_parent':True})
                error = caught.exception
                self.assertEqual(error.kind, raised.kind if isinstance(raised,VqroError) else 'extension')
                self.assertEqual(str(error),str(raised))
                self.assertEqual(error.data['result']['agent'],'r2')
                self.assertEqual(error.data['result']['host'],'r1')
                self.assertEqual(error.data['result']['finish_notice']['state'],'armed')
                self.assertFalse(error.data['result']['setup_confirmed'])
                self.assertEqual(error.data['outcome'],'indeterminate' if error.kind == 'indeterminate' else 'observed')
                self.assertEqual(sum(name == 'resource.spawn' for name,_ in core.calls),1)
                self.assertEqual(error.data['result'],core._agent_launches.completed['r1']['answer'])

    def test_status_scopes_both_collections_to_the_same_protected_authorization(self):
        ext = AutoExt(); service = AgentNotices(ext)
        ext.resources['r3'] = resource('r3','p:other-child')
        ext.providers['pi-r3'] = {'generation':1,'connected':True}
        ext.receipt_rows.append(receipt('r3',initiator='p:other-launcher'))
        service.auto.reconcile('fixture',force=True,refresh=True)
        for caller, expected in (('p:parent',{'r1'}), ('p:other-launcher',{'r3'}), ('p:none',set()), ('p:owner',{'r1','r2','r3'})):
            ext.context = dict.fromkeys(('principal','actor','initiator'),caller)
            answer = service.status({})
            self.assertEqual(set(answer['agents']),expected)
            self.assertLessEqual({row['agent'] for row in answer['arms']},expected)
        ext.context = dict.fromkeys(('principal','actor','initiator'),'p:parent')
        answer = service.status({'agent':'r3'})
        self.assertEqual(answer['arms'],[]); self.assertEqual(answer['agents'],{})

    def test_cached_finish_keeps_failed_notice_warning_without_replay(self):
        core = Core(); core.failure = 'no_grant'
        core.caller_record = dict.fromkeys(('principal','actor','initiator'),'p:parent')
        answer = launch(core,{'bridge':True,'argv':['never-run']},brand='Pi',initialize_route=lambda _: {'confirmed':True})
        before = copy.deepcopy(core.calls)
        again = core._agent_launches.finish({'host':answer['host']})
        self.assertEqual(again['state'],'already_set_up')
        self.assertIn('no finish notice will reach you',again['notice'])
        self.assertEqual(again['finish_notice'],answer['finish_notice'])
        self.assertFalse(any(name in ('resource.spawn','coordination.notice.launch','agent-notices.setup') for name,_ in core.calls[len(before):]))


if __name__ == '__main__': unittest.main()
