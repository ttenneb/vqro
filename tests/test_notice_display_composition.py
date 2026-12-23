"""Display-only composition: plain completion and independent delivery warning."""
import unittest
import test_pi_model_notices as combined


class NoticeDisplay(unittest.TestCase):
    def test_plain_completion_does_not_hide_paused_delivery_warning(self):
        core,app = combined.ModelNotices().launched()
        invoke = core.invoke
        def paused(name,args=None,**kwargs):
            answer = invoke(name,args,**kwargs)
            return dict(answer,delivery_gate={'state':'paused','scope':'agent:r3'}) if name=='agent-notices.setup' else answer
        core.invoke = paused
        answer = app.new({'model':'p/m','account':'normal','notify_parent':True})
        self.assertIn((answer['agent']+' started · setup unconfirmed · chosen','warn'),core.notices)
        warnings = [text for text,style in core.notices if style=='warn' and 'delivery is paused' in text]
        self.assertTrue(warnings)
        self.assertFalse(any('[runtime ' in text for text,_ in core.notices))
        self.assertEqual(answer['launch_selection']['runtime'],'chosen')
        self.assertEqual(answer['finish_notice']['delivery_gate']['state'],'paused')


if __name__=='__main__': unittest.main()
