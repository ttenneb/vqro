"""Failure diagnostics must never repair or pass the original idle assertion."""
import copy
import unittest
from unittest import mock
import pi_tool_launch_notices_e2e as tool


class ParentIdleDiagnostics(unittest.TestCase):
    def probe(self, queue):
        probe = object.__new__(tool.ToolNoticeProbe)
        probe.log = []
        state = {'id':'parent','available':True,'state':'live','data':{'agent':{
            'state':'idle','queue':queue,'settled':{'seq':2},'epoch':'epoch','session':{'id':'session'}}}}
        probe.resource = lambda _: copy.deepcopy(state)
        def wait(predicate,label,timeout=15):
            self.assertEqual(timeout,15)
            value = predicate()
            if not value: raise AssertionError('unchanged timeout')
            return value
        probe.wait = wait
        probe.call = mock.Mock()
        return probe,state

    def test_pass_records_tuple_without_native_read(self):
        probe,_ = self.probe([])
        probe.wait_parent_idle('parent','settled parent')
        probe.call.assert_not_called()
        self.assertEqual(probe.log[-1]['result'],'PASS')
        self.assertEqual(probe.log[-1]['last']['queue'],[])

    def test_failure_reads_once_but_cannot_turn_into_pass(self):
        probe,state = self.probe(None)
        def read(method,args):
            state['data']['agent']['queue'] = []
            return {'outcome':'observed','data':{'state':'idle','queue':[]}}
        probe.call.side_effect = read
        with self.assertRaisesRegex(AssertionError,'unchanged timeout'):
            probe.wait_parent_idle('parent','settled parent')
        probe.call.assert_called_once_with('resource.invoke',{'resource':'parent','op':'agent.get_state','args':{'v':0}})
        row = probe.log[-1]
        self.assertEqual(row['result'],'FAIL')
        self.assertIsNone(row['before_read']['queue'])
        self.assertEqual(row['after_read']['queue'],[])
        self.assertEqual(row['samples'],1)

    def test_diagnostic_read_error_does_not_replace_original_failure(self):
        probe,_ = self.probe(None)
        probe.call.side_effect = RuntimeError('diagnostic read failed')
        with self.assertRaisesRegex(AssertionError,'unchanged timeout'):
            probe.wait_parent_idle('parent','settled parent')
        self.assertEqual(probe.call.call_count,1)
        self.assertEqual(probe.log[-1]['result'],'FAIL')
        self.assertIn('diagnostic read failed',probe.log[-1]['read_error'])


if __name__=='__main__': unittest.main()
