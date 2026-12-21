"""Effective account references survive protected launcher-loss Finish."""
import json
import unittest
from types import SimpleNamespace
import test_pi_restart_continuity as continuity
import test_pi_restart_current as current
from pi_restart import PiRestarts
from pi_restore import resume_parameters
from vqro_ext import VqroError

class CurrentAccountRecovery(unittest.TestCase):
    def setUp(self):
        self.f=continuity.PiContinuityPipelineTests();self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        current.CurrentRestart.account_switch(SimpleNamespace(f=self.f))

    def test_effective_binding_survives_launcher_loss_and_future_restore(self):
        f=self.f;f.delayed=True
        first=f.execute(f.prepare()['ticket'])
        self.assertEqual(first['state'],'pending')
        f.flow=PiRestarts(f.pi)
        finished=f.flow.finish({'reservation':first['notices']['reservation']})
        self.assertEqual(finished['state'],'restarted')
        saved=f.ext.value('doc/agent-restore/views/pane')
        self.assertEqual(saved['account']['account'],'b')
        params=resume_parameters(f.ext,saved)
        self.assertEqual(json.loads(params['env']['VQRO_PI_ACCOUNT'])['id'],'b')
        self.assertEqual(params['argv'][params['argv'].index('--provider')+1],'provider-b')
        self.assertEqual(sum(name=='fake.launch' for name,_ in f.ext.calls),1)

    def test_future_current_value_hint_cannot_bypass_credential_revision_check(self):
        f=self.f
        done=f.execute(f.prepare()['ticket'])
        self.assertEqual(done['state'],'restarted')
        saved=f.ext.value('doc/agent-restore/views/pane')
        f.ext.entries['doc/settings/accounts']['version']+=1
        with self.assertRaises(VqroError):resume_parameters(f.ext,saved)

    def test_attempt_persists_only_binding_references_not_extra_private_fields(self):
        f=self.f;plan=f.prepare()
        f.flow.tickets[plan['ticket']]['record']['account']['extra_private']='fixture-private-bytes'
        f.execute(plan['ticket'])
        attempt=next(row['value'] for key,row in f.operational.items() if '/attempts/' in key)
        self.assertEqual(attempt['effective_account']['account'],'b')
        self.assertEqual(attempt['effective_account']['ref'],{'native_provider':'alias-b'})
        self.assertNotIn('fixture-private-bytes',json.dumps(attempt))

if __name__=='__main__':unittest.main()
