"""Turn completion is independent of known-empty native queue metadata."""
import copy
import unittest
import pi_tool_launch_notices_e2e as tool


class ParentCompletion(unittest.TestCase):
    @staticmethod
    def captured():
        # d855's retained tuple, with epoch/session identifiers normalized.
        baseline = {'state':'idle','queue':[],'epoch':'e','session':{'id':'s'},
                    'settled':{'seq':1,'session':'s','state':'idle','reason':'end_turn'}}
        last = {'state':'idle','queue':None,'epoch':'e','session':{'id':'s'},
                'settled':{'seq':2,'session':'s','state':'idle','reason':'end_turn'}}
        return baseline,last

    def test_d855_captured_tuple_fails_old_predicate_and_passes_completion(self):
        baseline,last = self.captured()
        self.assertFalse(last.get('state')=='idle' and last.get('queue')==[] and last.get('settled'))
        before = copy.deepcopy((baseline,last))
        self.assertTrue(tool.parent_completion(last,baseline))
        self.assertEqual((baseline,last),before)
        self.assertIsNone(last['queue'])  # unknown was NOT converted to empty

    def test_stale_replaced_or_unsettled_parent_cannot_complete(self):
        baseline,last = self.captured()
        mutations = [('state','running'),('epoch','new'),('session',{'id':'new'}),
                     ('settled',{'seq':1,'session':'s'}),('settled',{'seq':0,'session':'s'}),
                     ('settled',{'seq':True,'session':'s'}),('settled',{'seq':2,'session':'new'}),
                     ('settled',{}),('epoch',None)]
        for key,value in mutations:
            with self.subTest(key=key,value=value):
                row = dict(last,**{key:value})
                self.assertFalse(tool.parent_completion(row,baseline))

    def test_initial_baseline_requires_known_identity_and_native_settlement(self):
        baseline,_ = self.captured()
        self.assertTrue(tool.parent_completion(baseline))
        for key,value in (('epoch',None),('session',{}),('settled',{}),('state','running')):
            with self.subTest(key=key):
                self.assertFalse(tool.parent_completion(dict(baseline,**{key:value})))


if __name__=='__main__': unittest.main()
