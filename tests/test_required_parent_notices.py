"""Required notice admission uses existing protected parent evidence, never caller IDs."""
import copy
import unittest
from unittest import mock

import test_coordination_launch_notices as protected
from test_agent_notices_auto import AutoExt
from agent_notices import AgentNotices
from agent_fixture import FakeCore
from test_agent_notices_launch import Core as LaunchCore
from agent_launch import launch
from vqro_ext import VqroError
import pi


def prepared(parent='r3'):
    return {'state':'ready','source':'protected_launch_receipt','parent':{'id':parent,'incarnation':'i-parent'},
            'pin':{'agent':parent,'incarnation':'i-parent','epoch':'e-parent','session':'s-parent',
                   'generation':1,'core_epoch':'core-boot'}}


class ParentTests(unittest.TestCase):
    setUp = protected.LaunchNoticeTests.setUp
    command = protected.LaunchNoticeTests.command
    fresh = protected.LaunchNoticeTests.fresh

    def test_parent_query_joins_protected_rpc_receipt_without_writes(self):
        self.ext.resources['r1']['principal'] = None
        self.command('notice.launch', self.fresh(child='r1',spawn='r11',effect='e:parent'), 'p:owner')
        before = copy.deepcopy(self.ext.vqro.store.snapshot())
        result = self.command('notice.parent', {})
        self.assertEqual(result['state'], 'bound')
        self.assertEqual(result['parent']['id'], 'r1')
        self.assertEqual(result['source'], 'protected_launch_receipt')
        self.assertEqual(self.ext.vqro.store.snapshot(), before)

    def test_parent_query_never_accepts_parent_claim_and_unknown_stays_unknown(self):
        self.ext.resources['r1']['principal'] = None
        self.ext.resources['r11']['principal'] = None
        result = self.command('notice.parent', {})
        self.assertEqual(result['state'], 'unbound')
        with self.assertRaises(protected.fixture.PolicyError):
            self.command('notice.parent', {'parent':'r1'})

    def test_owner_is_workspace_recipient_not_an_agent_parent(self):
        self.assertEqual(self.command('notice.parent', {}, 'p:owner')['state'], 'owner')

    def test_protected_arm_capacity_is_reported_before_new_child_exists(self):
        with mock.patch('coordination_launch_notices.MAX_NOTICE_ARMS', 0):
            result = self.command('notice.parent', {})
        self.assertEqual(result['state'], 'bound')
        self.assertFalse(result['capacity']['available'])

    def test_multiple_explicit_endpoints_are_ambiguous_not_first_match(self):
        self.ext.resources['r2']['principal'] = 'p:lead'
        self.assertEqual(self.command('notice.parent', {})['state'], 'ambiguous')


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.ext = AutoExt(); self.service = AgentNotices(self.ext)
        self.ext.resources['r2']['data']['agent']['caps']['agent.send'] = {'modes':{'start':{}}}
        self.ext.invoke = mock.Mock(return_value={
            'state':'bound','source':'protected_launch_receipt','parent':{'id':'r2','provider':'pi-r2','incarnation':'i-r2'},
            'pin':{'agent':'r2','incarnation':'i-r2','epoch':'e-r2','session':'s-r2','generation':1,'core_epoch':'core-boot'},
            'capacity':{'available':True}})

    def test_prepare_is_read_only_and_does_not_clear_existing_offers(self):
        self.service.queue.append(('keep','offer'))
        before = copy.deepcopy((self.ext.entries, self.service.arms, self.service.queue))
        answer = self.ext.handlers['agent-notices.prepare']({})
        self.assertEqual(answer['state'], 'ready')
        self.assertEqual(answer['parent']['id'], 'r2')
        self.assertEqual((self.ext.entries, self.service.arms, self.service.queue), before)
        self.ext.invoke.assert_called_once_with('coordination.notice.parent', {})

    def test_off_degraded_and_capacity_are_known_preflight_refusals(self):
        for failure in ('off','degraded','capacity'):
            ext = AutoExt(); service = AgentNotices(ext)
            ext.invoke = self.ext.invoke
            if failure == 'off': ext.entries['extension/agent-notices'] = {'version':1,'value':{'enabled':False}}
            if failure == 'degraded': ext.degraded = 'missed'
            if failure == 'capacity': service.arms.update({str(n):{} for n in range(32)})
            with self.assertRaises(VqroError): service.ext.handlers['agent-notices.prepare']({})
            self.assertEqual(ext.calls, [])

    def test_read_only_status_and_prepare_are_script_qualified(self):
        core = FakeCore('agent-notices'); AgentNotices(core)
        for name in ('agent-notices.status','agent-notices.prepare'):
            self.assertEqual(core.command_metadata[name]['execution'], {'script':True})

    def test_parent_epoch_or_provider_change_is_not_ready(self):
        self.ext.resources['r2']['data']['agent']['epoch'] = 'new-epoch'
        with self.assertRaises(VqroError): self.ext.handlers['agent-notices.prepare']({})


class RequiredPiTests(unittest.TestCase):
    def core(self, state='ready'):
        core = FakeCore('pi'); app = pi.Pi(core)
        original = core.invoke
        def invoke(name, args=None, **kwargs):
            if name == 'agent-notices.prepare':
                core.calls.append((name, copy.deepcopy(args)))
                self.assertEqual(kwargs.get('owner'), 'ext:agent-notices')
                return prepared() if state == 'ready' else {'state':state,'reason':'no protected parent'}
            return original(name, args)
        core.invoke = invoke
        return core, app

    def test_required_unbound_refuses_before_spawn_and_account_rotation(self):
        core, app = self.core('unbound')
        core._command_context.interaction = 'script'
        core.apply([{'op':'set','key':'doc/settings/accounts','value':{'accounts':[
            {'id':'a','label':'A','runtime':'pi','kind':'subscription','provider':'anthropic','native_provider':'vqro-account-a'}]}},
            {'op':'set','key':'doc/settings/accounts-policy','value':{'new_agents':'round_robin'}}], 'fixture')
        before = copy.deepcopy((core.entries, core.transactions, core.live))
        with self.assertRaises(VqroError) as error: app.new({'notify_parent':True})
        self.assertEqual(error.exception.data['outcome'], 'rejected')
        self.assertIn('next', error.exception.data)
        self.assertEqual((core.entries, core.transactions, core.live), before)
        self.assertFalse(any(name == 'resource.spawn' for name, _ in core.calls))

    def test_required_preflight_is_rechecked_before_physical_spawn(self):
        core, app = self.core()
        replies = iter([prepared(), prepared('replacement')])
        original = core.invoke
        def invoke(name, args=None, **kwargs):
            return next(replies) if name == 'agent-notices.prepare' else original(name,args,**kwargs)
        core.invoke = invoke
        with self.assertRaises(VqroError): app.new({'account':'normal','notify_parent':True})
        self.assertFalse(any(name == 'resource.spawn' for name, _ in core.calls))

    def test_required_armed_success_and_cached_finish_do_not_repeat_setup(self):
        core = LaunchCore(); app = pi.Pi(core)
        core.caller_record = dict.fromkeys(('principal','actor','initiator'), 'p:parent')
        original = core.invoke
        def invoke(name, args=None, **kwargs):
            return prepared() if name == 'agent-notices.prepare' else original(name,args)
        core.invoke = invoke
        answer = app.new({'account':'normal','notify_parent':True})
        self.assertEqual(answer['finish_notice']['state'], 'armed')
        self.assertTrue(answer['finish_notice']['required'])
        self.assertEqual(answer['finish_notice']['recipient'], 'caller')
        registered = [args for name,args in core.calls if name=='coordination.notice.launch']
        self.assertEqual(len(registered),1)
        self.assertEqual(registered[0]['requested_finish'],{key:prepared()[key] for key in ('parent','pin')})
        before = copy.deepcopy(core.calls)
        again = core._agent_launches.finish({'host':answer['host']})
        self.assertEqual(again['finish_notice'], answer['finish_notice'])
        self.assertFalse(any(name in ('resource.spawn','agent-notices.setup','coordination.notice.launch') for name,_ in core.calls[len(before):]))

    def test_required_post_spawn_failure_preserves_observed_child(self):
        core = LaunchCore(); core.failure = 'no_grant'; app = pi.Pi(core)
        core.caller_record = dict.fromkeys(('principal','actor','initiator'), 'p:parent')
        core._command_context.interaction = 'script'
        original = core.invoke
        core.invoke = lambda name,args=None,**kwargs: prepared() if name == 'agent-notices.prepare' else original(name,args)
        with self.assertRaises(VqroError) as error: app.new({'account':'normal','notify_parent':True})
        self.assertEqual(error.exception.kind, 'notice_incomplete')
        self.assertEqual(error.exception.data['result']['agent'], 'r2')
        self.assertEqual(error.exception.data['outcome'], 'observed')
        self.assertEqual(error.exception.data['finish_notice']['state'], 'not_armed')
        self.assertEqual(sum(name == 'resource.spawn' for name,_ in core.calls), 1)
        self.assertNotIn('nothing launched', str(error.exception))

    def test_invalid_notify_value_refuses_without_reads_or_effects(self):
        core, app = self.core()
        core.calls.clear()  # exclude extension initialization, not part of the rejected call
        for value in ('true', 1, [], None):
            with self.assertRaises(VqroError): app.new({'notify_parent':value})
        self.assertEqual(core.calls, [])

    def test_runtime_chooser_retains_required_option(self):
        core, app = self.core()
        core.apply([{'op':'set','key':pi.SETTINGS,'value':{'runtimes':[
            {'name':'one','argv':['pi1']},{'name':'two','argv':['pi1']}]}}], 'fixture')
        app.new({'notify_parent':True})
        self.assertTrue(all(row['args']['notify_parent'] is True for row in core.live['pi-runtimes']['items']))


class PartialTests(unittest.TestCase):
    def run_launch(self, failure=None, route=False):
        core = LaunchCore(); core.failure = failure
        core.caller_record = dict.fromkeys(('principal','actor','initiator'), 'p:parent')
        result = launch(core, {'bridge':True,'argv':['never-run']}, brand='Pi',
            initialize_route=lambda _: {'confirmed':route})
        return core, result

    def test_armed_notices_survive_unrelated_partial_confirmation(self):
        core, result = self.run_launch()
        self.assertFalse(result['setup_confirmed'])
        self.assertEqual(result['notices']['state'], 'armed')
        self.assertEqual(result['finish_notice']['state'], 'armed')
        self.assertIn('setup incomplete; finish notice armed', result['notice'])
        self.assertIn(' — next: ', result['notice'])
        self.assertEqual(sum(name == 'resource.spawn' for name, _ in core.calls), 1)

    def test_known_failed_notice_and_unknown_attempt_are_not_conflated(self):
        for failure, expected in (('no_grant','not_armed'), ('timeout','unknown')):
            _, result = self.run_launch(failure)
            self.assertIn('notices', result)
            self.assertEqual(result['finish_notice']['state'], expected)
            self.assertIn('next', result)
            self.assertEqual(len(result['notice'].splitlines()), 1)
            self.assertEqual(result['notice'].count('next:'), 1)
            if expected == 'not_armed': self.assertIn('no finish notice will reach you', result['notice'])
            else: self.assertIn('finish notice unconfirmed', result['notice'])

    def test_restart_witness_and_malformed_result_stay_unknown_not_false_absence(self):
        from agent_notices_setup import describe_notices
        for notice in ({'state':'witnessed'}, None):
            answer = describe_notices({'agent':'r2','notices':notice,'setup_confirmed':True})
            self.assertEqual(answer['finish_notice']['state'], 'unknown')
            self.assertIn('finish notice unconfirmed', answer['notice'])

    def test_successful_other_setup_with_no_notice_is_still_loud(self):
        _, result = self.run_launch('no_grant', route=True)
        self.assertTrue(result['setup_confirmed'])
        self.assertEqual(result['finish_notice']['state'], 'not_armed')
        self.assertIn('no finish notice will reach you', result['notice'])


if __name__ == '__main__': unittest.main()
