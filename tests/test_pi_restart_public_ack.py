"""Unknown PUBLIC dispatch replies cannot be downgraded to no-effect rejection."""
import unittest
from unittest.mock import patch
import test_pi_resume_consumption as errors
from accounts_pi import PiCutover
from vqro_ext import VqroError


class PublicDispatchACK(unittest.TestCase):
    def fixture(self):
        core,journal,frontend,token=errors.ResumeConsumption().fixture()
        source=core.resources['r1'];source['available']=True;source.pop('exit')
        source['data']['agent']['lifecycle']='live'
        return core,journal,frontend,token

    def test_lost_public_dispatch_ack_stays_occupied_after_inner_success(self):
        core,journal,frontend,token=self.fixture();invoke,call,stops=core.invoke,core.call,[]
        def public(name,args=None):
            result=invoke(name,args)
            if name=='pi.resume.dispatch':raise VqroError('public dispatch reply lost after execution','indeterminate')
            return result
        def native(method,args=None):
            if method=='resource.invoke':stops.append(args);raise AssertionError('no native call')
            return call(method,args)
        core.invoke,core.call=public,native
        setup=errors.PiPrepare();setup.setUp()
        with patch('pi.launch') as launch,self.assertRaises(VqroError):
            PiCutover(core).restart(dict(setup.args(),_claim=token))
        launch.assert_not_called();self.assertEqual(stops,[])
        self.assertEqual(next(iter(core.physical_entries.values()))['value']['state'],'attempted')

    def test_even_managed_accounts_cannot_reject_a_dispatched_source(self):
        core,journal,frontend,token=self.fixture()
        frontend.claim_resume({'_claim':token});frontend.dispatch_resume({'_claim':token})
        with self.assertRaises(VqroError):frontend.reject_resume({'_claim':token})
        self.assertEqual(next(iter(core.physical_entries.values()))['value']['state'],'attempted')

    def test_foreign_caller_cannot_burn_an_acknowledged_dispatch_claim(self):
        core,journal,frontend,token=self.fixture();frontend.claim_resume({'_claim':token})
        core.caller_record={'actor':'owner','principal':'owner','initiator':'owner'}
        with self.assertRaises(VqroError):frontend.dispatch_resume({'_claim':token})
        self.assertEqual(next(iter(core.physical_entries.values()))['value']['state'],'claimed')

    def test_dispatch_preparation_is_fenced_before_any_blocking_validation(self):
        core,journal,frontend,token=self.fixture();frontend.claim_resume({'_claim':token})
        validate=frontend._resume_parameters
        def inspect(*args,**kwargs):
            self.assertEqual(next(iter(core.physical_entries.values()))['value']['state'],'claimed_for_dispatch')
            with self.assertRaises(VqroError):frontend.reject_resume({'_claim':token})
            return validate(*args,**kwargs)
        with patch.object(frontend,'_resume_parameters',side_effect=inspect):frontend.dispatch_resume({'_claim':token})
        self.assertEqual(next(iter(core.physical_entries.values()))['value']['state'],'attempted')
