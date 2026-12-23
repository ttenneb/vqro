"""A2 harness semantics only: no native processes, network, core or paid calls."""
import unittest
from unittest import mock
from pi_requested_finish_e2e import RequestedFinishProbe


class RequestedFinishControls(unittest.TestCase):
    def probe(self):
        probe = object.__new__(RequestedFinishProbe)
        events = []
        def interactive(name,args=None):
            events.append((name,args))
            if name=='coord.scope':
                self.assertEqual(args['action'],'inspect')  # no hidden pause/resume
                return {'gates':{'parent':{'open':False,'reason':'default_closed'}}}
            if name=='coord.inbox.window': return {'epoch':'window'}
            if name=='coord.inbox.send': return {'delivery':'ordinary'}
            if name=='coord.inbox.get': return {'state':'held','attempt':None}
            raise AssertionError(name)
        probe.interactive = interactive
        return probe,events

    def test_closed_gate_and_held_ordinary_control_without_resume(self):
        probe,events = self.probe()
        probe.prepare_parent_gate('parent')
        control = probe.prepare_delivery('parent','child')
        final = probe.finish_delivery('parent',control)
        self.assertIsNone(final['owner_resumed'])
        self.assertEqual(final['general_gate'],'paused')
        self.assertTrue(final['general_closed_after_native_turn'])
        self.assertEqual(final['ordinary_control'],{'state':'held','attempt':None})
        sent = next(args for name,args in events if name=='coord.inbox.send')
        self.assertEqual(sent['to'],'parent')
        self.assertIn('ORDINARY_INPUT_MUST_STAY_HELD',sent['content'][0]['text'])

    def test_ordinary_attempt_or_open_general_gate_cannot_pass(self):
        for bad in ({'state':'held','attempt':{'id':'unexpected'}},{'state':'accepted','attempt':None}):
            probe,_ = self.probe()
            original = probe.interactive
            probe.interactive = lambda name,args: bad if name=='coord.inbox.get' else original(name,args)
            with self.assertRaises(AssertionError):
                probe.finish_delivery('parent',{'scope':'agent:parent','ordinary':'ordinary'})
        probe,_ = self.probe()
        probe.interactive = mock.Mock(return_value={'gates':{'parent':{'open':True}}})
        with self.assertRaises(AssertionError): probe.prepare_parent_gate('parent')

    def test_typed_permission_warning_is_distinct_from_plain_completion(self):
        probe,_ = self.probe()
        def audit(cursor,outcome,method,*,ready,timeout):
            self.assertIsNone(ready('notify',{'text':'child started · child','style':'ok'}))
            return {},ready('notify',{'text':'Child child exists; finish notice armed; this child has typed-notice permission (general inbox paused)', 'style':'warn'})
        probe.audit_error = audit
        result = probe.launch_toasts({},'child',True)
        self.assertNotEqual(result['plain_completion']['text'],result['paused_warning']['text'])


if __name__=='__main__': unittest.main()
