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
            'state':'idle','queue':queue,'settled':{'seq':2,'session':'session'},'epoch':'epoch','session':{'id':'session'},
            'caps':{'agent.get_state':{}}}}}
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
        self.assertEqual(probe.log[-1]['queue_knowledge'],{'state':'known','empty':True})

    def test_failure_reads_once_but_cannot_turn_into_pass(self):
        probe,state = self.probe(None)
        def read(method,args):
            state['data']['agent']['queue'] = []
            state['data']['agent']['settled']['seq'] = 3
            return {'outcome':'observed','data':{'state':'idle','queue':[]}}
        probe.call.side_effect = read
        with self.assertRaisesRegex(AssertionError,'unchanged timeout'):
            probe.wait_parent_idle('parent','settled parent',baseline={'epoch':'epoch','session':{'id':'session'},'settled':{'seq':2}})
        probe.call.assert_called_once_with('resource.invoke',{'resource':'parent','op':'agent.get_state','args':{'v':0}})
        row = probe.log[-1]
        self.assertEqual(row['result'],'FAIL')
        self.assertIsNone(row['before_read']['queue'])
        self.assertEqual(row['after_read']['queue'],[])
        self.assertEqual(row['samples'],1)
        self.assertEqual(row['last']['settled']['seq'],2)
        self.assertEqual(row['after_read']['settled']['seq'],3)

    def test_diagnostic_read_error_does_not_replace_original_failure(self):
        probe,_ = self.probe(None)
        probe.call.side_effect = RuntimeError('diagnostic read failed')
        with self.assertRaisesRegex(AssertionError,'unchanged timeout'):
            probe.wait_parent_idle('parent','settled parent',baseline={'epoch':'epoch','session':{'id':'session'},'settled':{'seq':2}})
        self.assertEqual(probe.call.call_count,1)
        self.assertEqual(probe.log[-1]['result'],'FAIL')
        self.assertIn('diagnostic read failed',probe.log[-1]['read_error'])

    def test_unknown_queue_is_reported_without_claiming_empty(self):
        probe,_ = self.probe(None)
        result = probe.wait_parent_idle('parent','settled parent',baseline={'epoch':'epoch','session':{'id':'session'},'settled':{'seq':1}})
        probe.call.assert_not_called()
        self.assertIsNone(result['queue'])
        self.assertEqual(probe.log[-1]['queue_knowledge'],{'state':'unknown'})
        self.assertNotIn('empty',probe.log[-1]['queue_knowledge'])

    def test_undeclared_reader_is_not_attempted_or_bypassed(self):
        probe,state = self.probe(None)
        state['data']['agent']['caps'] = {}
        with self.assertRaisesRegex(AssertionError,'unchanged timeout'):
            probe.wait_parent_idle('parent','settled parent',baseline={'epoch':'epoch','session':{'id':'session'},'settled':{'seq':2}})
        probe.call.assert_not_called()
        self.assertIn('not declared',probe.log[-1]['native_read_skipped'])


if __name__=='__main__': unittest.main()
