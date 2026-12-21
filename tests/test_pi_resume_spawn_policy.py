"""Final AUTO admission enforces every fresh policy projection, not only cap zero."""
import copy
import unittest
from unittest.mock import patch
import test_pi_resume_consumption as errors
from vqro_ext import VqroError


class SpawnPolicy(unittest.TestCase):
    def fixture(self):
        core,journal,frontend,token=errors.ResumeConsumption().fixture()
        value,revision=journal.read();prior=copy.deepcopy(value['claims'][token])
        prior.update(episode='prior-episode',native_episode='prior-native',state='completed')
        value['claims']['b'*32]=prior;journal.write(value,revision)
        core.entries['doc/settings/accounts-policy']['value']['auto_cutover_max_per_hour']=2
        return core,journal,frontend,token

    def test_lowering_positive_cap_to_exhausted_remaining_switches_refuses_spawn(self):
        core,journal,frontend,token=self.fixture();invoke=core.invoke
        def consume(name,args=None):
            result=invoke(name,args)
            if name=='accounts.claim.resume.consume':
                core.entries['doc/settings/accounts-policy']['value']['auto_cutover_max_per_hour']=1
            return result
        core.invoke=consume
        with patch('pi.launch') as launch,self.assertRaises(VqroError) as caught:
            frontend.resume({'_claim':token})
        launch.assert_not_called();self.assertTrue(caught.exception.data['replacement_not_launched'])
        self.assertEqual(journal.lookup(token)['max_switches'],0)
        self.assertEqual(journal.lookup(token)['resume_launch']['state'],'unknown')
        # Closing bookkeeping does NOT release a consumed physical source/slot.
        physical=next(iter(core.physical_entries.values()))['value']
        self.assertEqual(physical['state'],'attempted');self.assertIs(physical['launch_claimed'],True)

    def test_unchanged_positive_remaining_budget_still_launches_once(self):
        core,journal,frontend,token=self.fixture()
        with patch('pi.launch',return_value={'outcome':'observed','agent':'new','host':'new-host'}) as launch:
            frontend.resume({'_claim':token})
        launch.assert_called_once()

    def test_fresh_target_block_and_blocked_mode_are_not_read_then_ignored(self):
        for change in ({'known_blocked_targets':['b']},{'blocked_mode':'notify'}):
            with self.subTest(change=change):
                core,journal,frontend,token=self.fixture();invoke=core.invoke;consumed=False
                def project(name,args=None):
                    nonlocal consumed
                    result=invoke(name,args)
                    if name=='accounts.claim.resume.consume':consumed=True
                    if consumed and name=='accounts.claim.read':return dict(result,**change)
                    return result
                core.invoke=project
                with patch('pi.launch') as launch,self.assertRaises(VqroError):frontend.resume({'_claim':token})
                launch.assert_not_called()
