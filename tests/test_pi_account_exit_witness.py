"""Gone endpoint resume uses only the existing attempt's authenticated live exit."""
import copy
import contextlib
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_pi_resume_bindings as bindings
from pi import Pi
from vqro_ext import VqroError


class AccountExit(unittest.TestCase):
    def fixture(self):
        fixture=bindings.ResumeBindings()
        core,journal,front,token=fixture.fixture()
        source=copy.deepcopy(core.resources['r1'])
        return fixture,core,journal,front,token,source

    def value(self,core):
        return next(iter(core.physical_entries.values()))['value']

    def event(self,core,front,row,*,kind='resource',authenticated=True):
        core._listening=SimpleNamespace(active=authenticated)
        try:front.restarts.event(kind,copy.deepcopy(row))
        finally:core._listening.active=False

    def test_live_exact_exit_survives_gone_and_admits_one_account_resume(self):
        fixture,core,journal,front,token,source=self.fixture()
        self.event(core,front,source)
        self.assertIn('native_exit_observation',self.value(core))
        core.resources.pop('r1')
        before=copy.deepcopy(core.physical_entries)
        observed=front.resume_exit({'_claim':token})
        self.assertTrue(observed['observed']);self.assertEqual(observed['exit'],source['exit'])
        self.assertEqual(core.physical_entries,before)
        def launch(_ext,_params,**kw):
            kw['before_spawn']();fixture.native(core,source)
            shown=kw['show_agent']('new')
            return dict(outcome='observed',agent='new',host='new-host',**kw['setup_fields'](),client=shown)
        with patch('pi.launch',side_effect=launch) as native:
            result=front.resume({'_claim':token})
            self.assertTrue(result['bound'],result);self.assertEqual(native.call_count,1)
            with self.assertRaises(VqroError):front.resume({'_claim':token})
            self.assertEqual(native.call_count,1)
        self.assertNotIn('r1',core.resources,'no fabricated ended resource may be injected')
        for view in ('selected','alias'):self.assertEqual(core.value('view/'+view)['resource'],'new')

    def test_absence_or_snapshot_only_or_unauthenticated_event_never_proves_exit(self):
        for kind,authenticated in ((None,False),('snapshot',True),('resource',False)):
            with self.subTest(kind=kind,authenticated=authenticated):
                fixture,core,journal,front,token,source=self.fixture()
                if kind:self.event(core,front,source,kind=kind,authenticated=authenticated)
                core.resources.pop('r1')
                self.assertNotIn('native_exit_observation',self.value(core))
                self.assertFalse(front.resume_exit({'_claim':token})['observed'])
                with patch('pi.launch') as native,self.assertRaises(VqroError):front.resume({'_claim':token})
                native.assert_not_called()

    def test_exit_readback_cannot_borrow_another_caller_or_inject_observation(self):
        fixture,core,journal,front,token,source=self.fixture()
        self.event(core,front,source);core.resources.pop('r1')
        before=copy.deepcopy(core.physical_entries)
        with self.assertRaises(VqroError):front.resume_exit({'_claim':token,'native_exit_observation':source})
        core.caller_record={'actor':'owner','principal':'owner','initiator':'owner'}
        with self.assertRaises(VqroError):front.resume_exit({'_claim':token})
        core.caller_record={'actor':'extension:accounts','principal':'foreign','initiator':'foreign'}
        with self.assertRaises(VqroError):front.resume_exit({'_claim':token})
        self.assertEqual(core.physical_entries,before)

    def test_wrong_identity_or_unsuccessful_exit_cannot_be_recorded(self):
        for field in ('id','incarnation','epoch','session','principal','code','success'):
            with self.subTest(field=field):
                fixture,core,journal,front,token,source=self.fixture()
                row=copy.deepcopy(source)
                if field in ('id','incarnation'):row[field]='another'
                elif field=='epoch':row['data']['agent']['epoch']='another'
                elif field=='session':row['data']['agent']['session']['id']='another'
                elif field=='principal':row['data']['agent']['tool_principal']='another'
                elif field=='code':row['exit']['code']=1
                else:row['exit']['success']=False
                self.event(core,front,row);core.resources.pop('r1')
                self.assertNotIn('native_exit_observation',self.value(core))
                self.assertFalse(front.resume_exit({'_claim':token})['observed'])

    def test_late_event_after_rejection_or_launch_consumption_cannot_record_exit(self):
        for change in ({'state':'rejected'},{'state':'claimed'},{'launch_claimed':True},{'core_epoch':'old-core'}):
            with self.subTest(change=change):
                fixture,core,journal,front,token,source=self.fixture()
                self.value(core).update(change)
                before=copy.deepcopy(core.physical_entries)
                self.event(core,front,source)
                self.assertEqual(core.physical_entries,before)
                self.assertNotIn('native_exit_observation',self.value(core))

    def test_lost_exit_journal_ack_is_read_back_without_another_write_or_native_effect(self):
        fixture,core,journal,front,token,source=self.fixture();call=core.call;writes=[]
        def lost(method,params=None):
            result=call(method,params)
            if method=='operational.apply' and params['ops'][0]['value'].get('native_exit_observation'):
                writes.append(copy.deepcopy(params));raise VqroError('exit journal reply lost','disconnected')
            return result
        core.call=lost
        self.event(core,front,source)
        core.call=call;core.resources.pop('r1')
        self.assertEqual(len(writes),1)
        before=copy.deepcopy(core.physical_entries)
        self.assertTrue(front.resume_exit({'_claim':token})['observed'])
        self.event(core,front,source)
        self.assertEqual(core.physical_entries,before)
        self.assertFalse(any(name=='resource.spawn' for name,_ in core.calls))

    def test_launcher_restore_reads_exit_but_does_not_restore_dispatch_ack_authority(self):
        fixture,core,journal,front,token,source=self.fixture()
        self.event(core,front,source);core.resources.pop('r1')
        replacement=Pi(core)
        self.assertEqual(replacement.resume_claims,{})
        self.assertTrue(replacement.resume_exit({'_claim':token})['observed'])
        with self.assertRaises(VqroError):replacement.dispatch_resume({'_claim':token})
        self.assertFalse(any(name=='resource.invoke' for name,_ in core.calls))


class RequiredAutoHarness(unittest.TestCase):
    def test_missing_required_binary_fails_without_launching_or_skipping(self):
        import pi_provider_e2e as harness
        with tempfile.TemporaryDirectory() as root,patch('pi_provider_e2e.subprocess.run') as run:
            argv=['pi_provider_e2e.py','--run','--account-auto-cutover','--vqro',str(Path(root)/'missing'),
                  '--hc',str(Path(root)/'missing-hc')]
            with patch.object(sys,'argv',argv),contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit) as failure:
                harness.main()
            self.assertNotIn(failure.exception.code,(0,77));run.assert_not_called()

    def test_unsupported_required_platform_is_a_failure_not_skip(self):
        import pi_provider_e2e as harness
        with patch.object(sys,'argv',['fixture','--account-auto-cutover']),patch.object(sys,'platform','win32'), \
                contextlib.redirect_stdout(io.StringIO()),self.assertRaises(SystemExit) as failure:
            harness.main()
        self.assertEqual(failure.exception.code,1)

    def test_auto_case_is_its_own_full_only_gate_step(self):
        text=(Path(__file__).resolve().parents[1]/'scripts/check.sh').read_text()
        step='step e2e-pi-account-auto '
        self.assertEqual(text.count(step),1)
        full=text.split('\nif [ "$MODE" = full ]; then\n',1)[1].split('\nfi\n',1)[0]
        self.assertIn(step,full);self.assertIn('--account-auto-cutover',full)


if __name__=='__main__':unittest.main()
