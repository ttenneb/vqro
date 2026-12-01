"""Inherited pane-close layout schedules, through public fake bind/close/apply only."""
import unittest
import test_close_agent_binding as binding
from vqro_ext import VqroError, views_in


class PaneCloseLayoutRaces(unittest.TestCase):
    def fixture(self, last_tab=False):
        core,view,context,close=binding.CloseAgentBinding().fixture('panes')
        core.resources['r9']['status']['state']='idle'
        core.shells=['r20','r21','r22']
        root={'tabs':[{'title':'only','node':{'view':view}}]} if last_tab else {'view':view}
        core.apply([{'op':'set','key':'layout/main','value':root},
                    {'op':'set','key':'view/other-pane','value':{'kind':'panel','owner':'agents','resource':'r10'}}], 'fixture')
        context.update(path=[0] if last_tab else [],layout_version=core.version('layout/main'))
        core.calls.clear()
        return core,view,context,close

    def test_after_stop_layout_copy_cannot_commit_at_a_later_cache_version(self):
        core,view,context,close=self.fixture()
        value,apply,invoke=core.value,core.apply,core.invoke
        stopped=False
        def stop(name,args=None):
            nonlocal stopped
            result=invoke(name,args)
            if name=='agents.stop':stopped=True
            return result
        def insert_after_copy(key,default=None):
            body=value(key,default)
            if key=='layout/main' and stopped and not insert_after_copy.done:
                insert_after_copy.done=True
                # Public transaction preserves the original pane and adds an existing endpoint.
                apply([{'op':'set','key':key,'expect':core.version(key),'value':{
                    'split':'h','children':[{'view':view},{'view':'other-pane'}]}}], 'human: add pane')
            return body
        insert_after_copy.done=False;core.value=insert_after_copy;core.invoke=stop
        try:close({'context':context})
        except VqroError:pass  # a moved path may refuse instead of recomputing the close
        self.assertTrue(insert_after_copy.done)
        self.assertIn('other-pane',views_in(value('layout/main')))
        self.assertEqual([args['resource'] for name,args in core.calls if name=='agents.stop'],['r9'])
        self.assertEqual(core.resources['r10']['state'],'live')

