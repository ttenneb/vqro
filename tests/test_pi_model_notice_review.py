"""Keep required intent and both observed facts across sibling recovery paths."""
import copy
import json
import time
import unittest
from unittest import mock

import test_pi_model_routing as routing
import test_pi_model_notices as combined
from vqro_ext import VqroError


class ReviewRegressions(unittest.TestCase):
    def test_legacy_model_next_retains_required_intent(self):
        core,app = routing.ModelRouting().fixture([routing.profile('a','p','old'),routing.profile('b','q','target')])
        with self.assertRaises(VqroError) as caught:
            app.new({'runtime':'a','model':'target','account':'normal','notify_parent':True})
        alternative = json.loads(caught.exception.data['next']['argv'][-1])
        self.assertIs(alternative['notify_parent'],True)
        self.assertEqual((alternative['runtime'],alternative['model']),('b','target'))
        self.assertFalse(any(name=='resource.spawn' for name,_ in core.calls))

    def test_runtime_required_next_retains_required_intent(self):
        core,app = routing.ModelRouting().fixture([routing.profile('a'),routing.profile('b')])
        with self.assertRaises(VqroError) as caught:
            app.new({'notify_parent':True,'account':'normal','thinking':'high'})
        alternative = json.loads(caught.exception.data['next']['argv'][-1])
        self.assertIs(alternative['notify_parent'],True)
        self.assertEqual(alternative['runtime'],'a')  # existing runtime recovery semantics are unchanged
        self.assertFalse(any(name=='resource.spawn' for name,_ in core.calls))

    def test_late_configuration_display_error_retains_observed_result(self):
        core,app = combined.ModelNotices().launched()
        app.initialize_request_route = mock.Mock(return_value={'confirmed':True})
        original = core.notify
        def fail(text,style=None):
            if text.startswith('Pi launch settings:'):
                raise VqroError('late configuration display failure','conflict')
            return original(text,style)
        with mock.patch.object(core,'notify',side_effect=fail):
            with self.assertRaises(VqroError) as caught:
                app.new({'model':'p/m','account':'normal','notify_parent':True})
        error = caught.exception
        self.assertEqual(error.kind,'conflict')
        self.assertEqual(error.data['result']['launch_selection']['runtime'],'chosen')
        self.assertEqual(error.data['result']['finish_notice']['state'],'armed')
        self.assertEqual(sum(name=='resource.spawn' for name,_ in core.calls),1)

    def test_cached_paused_text_survives_budget_read_failure_and_nonlive_host(self):
        for mode in ('budget','read_failure','ended'):
            with self.subTest(mode=mode):
                core,app = combined.ModelNotices().launched()
                app.initialize_request_route = mock.Mock(return_value={'confirmed':True})
                invoke = core.invoke
                def paused(name,args=None,**kwargs):
                    answer = invoke(name,args,**kwargs)
                    return dict(answer,delivery_gate={'state':'paused','scope':'agent:r3'}) if name=='agent-notices.setup' else answer
                core.invoke = paused
                answer = app.new({'model':'p/m','account':'normal','notify_parent':True})
                original = core.call
                def read(name,args):
                    if mode=='read_failure' and name=='resource.list': raise VqroError('host read unavailable','unavailable')
                    return original(name,args)
                if mode=='budget': core.command_deadline = lambda default_ms: time.monotonic()+0.01
                if mode=='ended': core.resources[answer['host']]['state']='finished'
                before = copy.deepcopy(core.transactions)
                with mock.patch.object(core,'call',side_effect=read):
                    again = core._agent_launches.finish({'host':answer['host']})
                self.assertEqual(again['launch_selection'],answer['launch_selection'])
                self.assertEqual(again['finish_notice'],answer['finish_notice'])
                self.assertIn('delivery is paused',again['notice'])
                self.assertIn('Launch-time notice:',again['notice'])
                self.assertEqual(core.transactions,before)
                self.assertEqual(sum(name=='resource.spawn' for name,_ in core.calls),1)


if __name__ == '__main__': unittest.main()
