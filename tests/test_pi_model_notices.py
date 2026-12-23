"""A1 model routing and D required notice admission share one pre-effect boundary."""
import copy
import unittest
from unittest import mock

import test_pi_model_routing as routing
profile, account = routing.profile, routing.account
from test_required_parent_notices import prepared
from test_agent_notices_launch import Core
from vqro_ext import VqroError
import pi


class ModelNotices(unittest.TestCase):
    fixture = routing.ModelRouting.fixture
    refusal = routing.ModelRouting.refusal

    @staticmethod
    def prepare(core, state='ready'):
        original = core.invoke
        def invoke(name, args=None, **kwargs):
            if name == 'agent-notices.prepare':
                core.calls.append((name, copy.deepcopy(args)))
                return prepared() if state == 'ready' else {'state':state,'reason':'no protected parent'}
            return original(name,args,**kwargs)
        core.invoke = invoke

    def test_account_conflict_precedes_notice_lookup_and_all_effects(self):
        core, app = self.fixture([profile('chosen','p')], [account('foreign','q')], mode='round_robin')
        self.prepare(core,'unbound')
        self.refusal(core,app,{'model':'p/m','account':'foreign','notify_parent':True})
        self.assertFalse(any(name=='agent-notices.prepare' for name,_ in core.calls))

    def test_required_unbound_before_auto_cursor_write(self):
        core, app = self.fixture([profile('chosen','p')], [account('one','p')], mode='round_robin')
        self.prepare(core,'unbound')
        before = copy.deepcopy((core.entries,core.transactions,core.live))
        with self.assertRaises(VqroError): app.new({'model':'p/m','notify_parent':True})
        self.assertEqual((core.entries,core.transactions,core.live),before)
        self.assertTrue(any(name=='agent-notices.prepare' for name,_ in core.calls))
        self.assertFalse(any(name=='resource.spawn' for name,_ in core.calls))

    def test_recovery_argv_keeps_required_notice_intent(self):
        core, app = self.fixture([profile('one','p'),profile('two','p')])
        error = self.refusal(core,app,{'model':'p/m','notify_parent':True})
        import json
        self.assertTrue(json.loads(error.data['next']['argv'][-1])['notify_parent'])

    def launched(self):
        core = Core(); app = pi.Pi(core)
        core.caller_record = dict.fromkeys(('principal','actor','initiator'),'p:parent')
        core.apply([{'op':'set','key':pi.SETTINGS,'value':{'runtimes':[profile('chosen','p')]}}],'fixture')
        self.prepare(core)
        app.initialize_request_route = mock.Mock(return_value={'confirmed':False,'state':'unconfirmed'})
        return core,app

    def test_both_result_families_survive_partial_and_cached_finish(self):
        core,app = self.launched()
        answer = app.new({'model':'p/m','account':'normal','notify_parent':True})
        self.assertEqual(answer['launch_selection'],{'runtime':'chosen','source':'provider','provider':'p'})
        self.assertFalse(answer['setup_confirmed'])
        self.assertEqual(answer['finish_notice']['state'],'armed')
        self.assertTrue(answer['finish_notice']['required'])
        self.assertEqual(answer['state'],'partial')
        self.assertFalse(answer['request_route']['confirmed'])
        again = core._agent_launches.finish({'host':answer['host']})
        self.assertEqual(again['launch_selection'],answer['launch_selection'])
        self.assertEqual(again['finish_notice'],answer['finish_notice'])
        self.assertEqual(again['state'],'partial')
        self.assertFalse(again['setup_confirmed'])
        self.assertEqual(sum(name=='resource.spawn' for name,_ in core.calls),1)

    def test_observed_error_retains_both_fields_as_archived(self):
        core,app = self.launched()
        with mock.patch.object(core,'notify',side_effect=VqroError('late display failure','conflict')):
            with self.assertRaises(VqroError) as caught:
                app.new({'model':'p/m','account':'normal','notify_parent':True})
        answer = caught.exception.data['result']
        self.assertEqual(answer['launch_selection']['runtime'],'chosen')
        self.assertEqual(answer['finish_notice']['state'],'armed')
        self.assertEqual(answer,core._agent_launches.completed[answer['host']]['answer'])


if __name__ == '__main__': unittest.main()
