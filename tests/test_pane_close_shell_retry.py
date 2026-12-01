"""Known fallback spawn is retained across a public layout-only CAS conflict."""
import copy
import unittest
import test_pane_close_layout_races as layout
from vqro_ext import views_in


class PaneCloseShellRetry(unittest.TestCase):
    def test_last_tab_pane_cas_retry_reuses_one_known_successful_shell(self):
        core,view,context,close=layout.PaneCloseLayoutRaces().fixture(last_tab=True)
        apply=core.apply
        def rename_before_apply(ops,note):
            if note=='panes: close' and not rename_before_apply.done:
                rename_before_apply.done=True
                current=copy.deepcopy(core.value('layout/main'))
                current['tabs'][0]['title']='renamed while closing'
                apply([{'op':'set','key':'layout/main','expect':core.version('layout/main'),'value':current}], 'human: rename tab')
            return apply(ops,note)
        rename_before_apply.done=False;core.apply=rename_before_apply
        close({'context':context})
        self.assertTrue(rename_before_apply.done)
        self.assertEqual(sum(name=='resource.spawn' for name,_ in core.calls),1)
        self.assertEqual(views_in(core.value('layout/main')),['term-r20'])
        self.assertEqual([args['resource'] for name,args in core.calls if name=='agents.stop'],['r9'])
