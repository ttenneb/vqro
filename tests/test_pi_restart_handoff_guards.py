"""Post-handoff policy/reference checks: independent review REDs plus cleanup inverses."""
import unittest
from unittest.mock import patch
import test_pi_resume_consumption as errors
import test_pi_restart_manual_account as manual
from accounts_pi import PiCutover
from vqro_ext import VqroError


class HandoffGuards(unittest.TestCase):
    def test_error_policy_revocation_around_physical_handoff_prevents_stop_and_releases_known_claim(self):
        for stage,before in [('pi.resume.claim',True),('pi.resume.claim',False),('pi.resume.dispatch',False)]:
            with self.subTest(stage=stage,before=before):
                core,journal,frontend,token=errors.ResumeConsumption().fixture()
                source=core.resources['r1'];source['available']=True;source.pop('exit')
                source['data']['agent']['lifecycle']='live'
                invoke,call,stops=core.invoke,core.call,[]
                def revoke():core.entries['doc/settings/accounts-policy']['value']['blocked']='notify'
                def public(name,args=None):
                    if name==stage and before:revoke()
                    answer=frontend.resume(args) if name=='pi.resume' else invoke(name,args)
                    if name==stage and not before:revoke()
                    return answer
                def native(method,args=None):
                    if method=='resource.invoke':
                        stops.append(args);raise VqroError('fake stop intercepted','unavailable')
                    return call(method,args)
                core.invoke,core.call=public,native
                setup=errors.PiPrepare();setup.setUp()
                with patch('pi.launch') as launch:
                    try:PiCutover(core).restart(dict(setup.args(),_claim=token))
                    except VqroError:pass
                    launch.assert_not_called()
                self.assertEqual(journal.lookup(token)['blocked_mode'],'notify')
                self.assertEqual(stops,[])
                expected='attempted' if stage=='pi.resume.dispatch' else 'rejected'
                self.assertTrue(all(row['value']['state']==expected for row in core.physical_entries.values()))

    def test_manual_catalogue_revocation_after_reserve_or_stop_admission_prevents_stop(self):
        for stage in ('reserve','stop_admitted'):
            with self.subTest(stage=stage):
                helper=manual.ManualAccount();case=helper.fixture();self.addCleanup(helper.doCleanups)
                prepared=helper.prepare(case);invoke=case.ext.invoke
                def changed(name,args):
                    answer=invoke(name,args)
                    if name=='coordination.notice.restart.'+stage:
                        case.ext.entries['doc/settings/accounts']['version']+=1
                    return answer
                case.ext.invoke=changed
                def successor(ext,params,**kwargs):
                    answer=case.launch(ext,params,**kwargs);n=ext.resources['new']['data']['agent']
                    n['account']={'id':'b','provider':'fake-provider','native_provider':'alias-b'}
                    n['session']['model']['native']['provider']='alias-b';return answer
                with patch('pi_restart.launch',side_effect=successor):
                    result=case.flow.restart({'ticket':prepared['ticket']})
                self.assertFalse(any(name=='resource.invoke' for name,_ in case.ext.calls),result)
                self.assertFalse(result.get('stop_requested'),result)
                self.assertTrue(all(row['value']['state']=='rejected' for row in case.operational.values()))
                self.assertEqual(result['notices']['state'],'cancelled')

    def test_pre_effect_rejection_is_not_a_public_owner_override(self):
        core,journal,frontend,token=errors.ResumeConsumption().fixture(automatic=False)
        source=core.resources['r1'];source.update(available=True);source.pop('exit')
        source['data']['agent']['lifecycle']='live'
        frontend.claim_resume({'_claim':token})
        managed=dict(core.caller_record)
        core.caller_record={'actor':'owner','principal':'owner','initiator':'owner'}
        with self.assertRaises(VqroError):frontend.reject_resume({'_claim':token})
        self.assertEqual(next(iter(core.physical_entries.values()))['value']['state'],'claimed')
        core.caller_record=managed
        self.assertTrue(frontend.reject_resume({'_claim':token})['rejected'])
        self.assertEqual(next(iter(core.physical_entries.values()))['value']['state'],'rejected')

    def test_unknown_dispatch_receipt_cannot_be_released_as_a_known_refusal(self):
        core,journal,frontend,token=errors.ResumeConsumption().fixture(automatic=False)
        source=core.resources['r1'];source.update(available=True);source.pop('exit')
        source['data']['agent']['lifecycle']='live'
        frontend.claim_resume({'_claim':token});call=core.call
        def lost(method,args=None):
            answer=call(method,args)
            if method=='operational.apply' and args.get('domain')=='pi-restart':
                raise VqroError('dispatch ACK lost','indeterminate')
            return answer
        core.call=lost
        with self.assertRaises(VqroError):frontend.dispatch_resume({'_claim':token})
        core.call=call
        with self.assertRaises(VqroError):frontend.reject_resume({'_claim':token})
        self.assertIn(next(iter(core.physical_entries.values()))['value']['state'],('claimed_for_dispatch','attempted'))

    def test_manual_catalogue_drift_while_old_exit_settles_prevents_spawn_not_release(self):
        helper=manual.ManualAccount();case=helper.fixture();self.addCleanup(helper.doCleanups)
        prepared=helper.prepare(case);call=case.ext.call
        def exit_then_change(method,args):
            answer=call(method,args)
            if method=='resource.invoke':case.ext.entries['doc/settings/accounts']['version']+=1
            return answer
        case.ext.call=exit_then_change
        with patch('pi_restart.launch',side_effect=case.launch) as launch:
            result=case.flow.restart({'ticket':prepared['ticket']})
        self.assertTrue(result['stopped'],result);launch.assert_not_called()
        self.assertTrue(all(row['value']['state']=='attempted' for row in case.operational.values()))

    def test_error_catalogue_drift_after_launch_slot_consumption_prevents_spawn(self):
        core,journal,frontend,token=errors.ResumeConsumption().fixture(automatic=False)
        invoke=core.invoke
        def consume_then_change(name,args=None):
            answer=invoke(name,args)
            if name=='accounts.claim.resume.consume':core.entries['doc/settings/accounts']['version']+=1
            return answer
        core.invoke=consume_then_change
        with patch('pi.launch') as launch:
            try:frontend.resume({'_claim':token})
            except VqroError:pass
            launch.assert_not_called()
        self.assertEqual(journal.read()[0]['claims'][token]['resume_launch']['state'],'claimed')

    def test_shared_launch_guard_runs_after_placement_before_the_single_spawn(self):
        import time
        from types import SimpleNamespace
        from agent_fixture import FakeCore
        from agent_launch import launch
        core=FakeCore('pi');order=[]
        driver=SimpleNamespace(reserve=lambda:'ticket',cancel_reservation=lambda _ticket:order.append('cancelled'))
        def placement(*_args):order.append('placement');return {}
        def guard():order.append('guard');raise VqroError('reference changed','stale')
        with patch('agent_launch.prepare_placement',side_effect=placement),patch('agent_launch_wait.install',return_value=driver),\
                patch('agent_launch_wait.command_deadline',return_value=time.monotonic()+30):
            with self.assertRaises(VqroError):
                launch(core,{},brand='Pi restart',initialize_route=lambda _rid:None,show_agent=lambda _rid:{},before_spawn=guard)
        self.assertEqual(order,['placement','guard','cancelled'])
        self.assertFalse(any(name=='resource.spawn' for name,_ in core.calls))

    def test_unchanged_manual_and_error_control_paths_still_work(self):
        helper=manual.ManualAccount()
        helper.test_account_b_is_frozen_in_owner_claim_and_exact_successor_record();self.addCleanup(helper.doCleanups)
        control=errors.ResumeConsumption()
        control.test_manual_callback_reaches_real_resume_then_replacement_without_input();self.addCleanup(control.doCleanups)
