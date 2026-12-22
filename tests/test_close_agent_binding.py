"""Close targets come from public agent bindings; no native effects or sockets."""
import copy
import unittest
from test_resource_views import load
from agents import Agents
from vqro_ext import VqroError


class CloseAgentBinding(unittest.TestCase):
    def fixture(self, kind, alias=False):
        module,core=load(kind)
        core.resources['r2']['status']['state']='working'
        name=core.name;core.name='agents';agents=Agents(core)
        core.resources['r9']=dict(copy.deepcopy(core.resources['r2']),id='r9',status={'state':'working'})
        core.resources['r10']=dict(copy.deepcopy(core.resources['r9']),id='r10')
        agents.event('resource',{'id':'r9'});agents.event('resource',{'id':'r10'})
        view='retained-alias' if alias else 'agents-r2'
        if alias:core.apply([{'op':'set','key':'view/'+view,'value':{'owner':'agents','kind':'panel'}}],'fixture')
        core.handlers['agents.bind']({'view':view,'resource':'r9'})
        core.name=name
        core.apply([{'op':'set','key':'view/term-r1','value':{'kind':'terminal','resource':'r1'}}], 'fixture')
        if kind=='panes':
            root={'split':'h','children':[{'view':view},{'view':'term-r1'}]}
        else:
            root={'tabs':[{'title':'agent','node':{'view':view}},{'title':'shell','node':{'view':'term-r1'}}]}
        core.apply([{'op':'set','key':'layout/main','value':root}], 'fixture')
        context={'layout':'main','layout_version':core.version('layout/main'),'view':view,'path':[0],'tab_path':[],'tab_index':0}
        close=module['close' if kind=='panes' else 'close_tab']
        core.calls.clear()
        return core,view,context,close

    def test_public_rebound_canonical_and_alias_close_stop_current_agent_only(self):
        for kind in ('panes','tabs'):
            for alias in (False,True):
                with self.subTest(kind=kind,alias=alias):
                    core,view,context,close=self.fixture(kind,alias)
                    result=close({'context':context})
                    popup=core.live[result['client']['popup']['view']]
                    action=next(row for row in popup['items'] if row.get('args',{}).get('stop'))
                    self.assertEqual(action['args']['_close_targets'],{'bindings':{view:'r9'},'resources':['r9']})
                    close(dict(action['args'],context=context))
                    self.assertEqual([args['resource'] for name,args in core.calls if name=='agents.stop'],['r9'])
                    self.assertFalse(any(name=='resource.kill' for name,_ in core.calls))

    def test_unbound_canonical_name_is_not_a_resource_binding(self):
        from vqro_views import view_resource
        _module,core=load('panes')
        core.entries.pop('view/agents-r2',None)
        self.assertIsNone(view_resource(core,'agents-r2'))

    def test_native_fallback_requires_explicit_published_view_association(self):
        from vqro_views import view_resource
        _module,core=load('panes')
        core.apply([{'op':'set','key':'view/native-fallback','value':{'kind':'panel','bridge':{'ref':'agent'}}}],'fixture')
        core.resources['r2']['data']['views']=['native-fallback']
        self.assertEqual(view_resource(core,'native-fallback'),'r2')
        core.resources['r2']['data']['views']=[]
        self.assertIsNone(view_resource(core,'native-fallback'))

    def test_terminal_rebinding_and_same_resource_set_swaps_refuse_before_stopping(self):
        from test_close_kill import ClosePane,CloseTab
        for kind,fixture_type in (('panes',ClosePane),('tabs',CloseTab)):
            with self.subTest(kind=kind):
                fixture=fixture_type();fixture.setUp();core=fixture.core
                result=fixture.close(1,'term-r3') if kind=='panes' else fixture.close()
                popup=core.live[result['client']['popup']['view']]
                action=next(row for row in popup['items'] if row.get('args',{}).get('stop'))
                # Tab swap preserves the endpoint SET, but changes what each view showed.
                ops=[{'op':'set','key':'view/term-r3','value':{'kind':'terminal','resource':'r1'}}]
                if kind=='tabs':ops.append({'op':'set','key':'view/term-r1','value':{'kind':'terminal','resource':'r3'}})
                core.apply(ops,'rebind terminal fixture');core.calls.clear()
                with self.assertRaisesRegex(VqroError,'changed'):
                    if kind=='panes':fixture.close(1,'term-r3',**action['args'])
                    else:fixture.close(**action['args'])
                self.assertFalse(any(name in ('agents.stop','resource.kill','resource.spawn') for name,_ in core.calls))

    def test_public_bind_just_before_apply_cannot_delete_or_hide_replacement(self):
        for kind in ('panes','tabs'):
            for retained in (False,True):
                with self.subTest(kind=kind,retained=retained):
                    core,view,context,close=self.fixture(kind)
                    if retained:
                        core.apply([{'op':'set','key':'layout/other','value':{'view':view}}],'retained fixture')
                        chosen={'context':context}  # no stop: another pane still shows it
                    else:
                        result=close({'context':context});popup=core.live[result['client']['popup']['view']]
                        action=next(row for row in popup['items'] if row.get('args',{}).get('stop'))
                        chosen=dict(action['args'],context=context)
                    apply=core.apply
                    expected_version=core.version('view/'+view)
                    def rebind_before_apply(ops,note):
                        if note==kind+': close' and not rebind_before_apply.done:
                            view_ops=[op for op in ops if op['key']=='view/'+view]
                            self.assertEqual(len(view_ops),1)
                            self.assertEqual(view_ops[0]['expect'],expected_version)
                            self.assertEqual(view_ops[0]['op'],'set' if retained else 'delete')
                            rebind_before_apply.done=True
                            core.handlers['agents.bind']({'view':view,'resource':'r10'})
                        return apply(ops,note)
                    rebind_before_apply.done=False;core.apply=rebind_before_apply;core.calls.clear()
                    with self.assertRaises(VqroError):close(chosen)
                    self.assertTrue(rebind_before_apply.done)
                    self.assertEqual(core.value('view/'+view)['resource'],'r10')
                    self.assertIn(view,str(core.value('layout/main')))
                    self.assertNotIn('r10',[args['resource'] for name,args in core.calls if name=='agents.stop'])

    def test_idle_direct_close_also_preserves_replacement_if_stop_rebinds(self):
        for kind in ('panes','tabs'):
            with self.subTest(kind=kind):
                core,view,context,close=self.fixture(kind)
                core.resources['r9']['status']['state']='idle'
                chosen = {'context':context}
                if kind == 'tabs':
                    popup = core.live[close(chosen)['client']['popup']['view']]
                    chosen = next(row['args'] for row in popup['items'] if row.get('args',{}).get('stop'))
                invoke=core.invoke
                def rebind_after_stop(name,args=None):
                    result=invoke(name,args)
                    if name=='agents.stop':core.handlers['agents.bind']({'view':view,'resource':'r10'})
                    return result
                core.invoke=rebind_after_stop;core.calls.clear()
                with self.assertRaisesRegex(VqroError,'stop was already requested'):
                    close(chosen)  # idle tabs now disclose stop impact and require explicit consent
                self.assertEqual([args['resource'] for name,args in core.calls if name=='agents.stop'],['r9'])
                self.assertIn(view,str(core.value('layout/main')))
                self.assertEqual(core.value('view/'+view)['resource'],'r10')

    def test_rebind_during_stop_preserves_replacement_and_reports_effect_honestly(self):
        for kind in ('panes','tabs'):
            with self.subTest(kind=kind):
                core,view,context,close=self.fixture(kind)
                result=close({'context':context});popup=core.live[result['client']['popup']['view']]
                action=next(row for row in popup['items'] if row.get('args',{}).get('stop'))
                invoke=core.invoke
                def rebind_after_stop(name,args=None):
                    result=invoke(name,args)
                    if name=='agents.stop':core.handlers['agents.bind']({'view':view,'resource':'r10'})
                    return result
                core.invoke=rebind_after_stop;core.calls.clear()
                with self.assertRaisesRegex(VqroError,'stop was already requested'):
                    close(dict(action['args'],context=context))
                self.assertEqual([args['resource'] for name,args in core.calls if name=='agents.stop'],['r9'])
                self.assertIn(view,str(core.value('layout/main')))

    def test_rebind_between_close_dialog_and_stop_or_keep_refuses_without_effect(self):
        for kind in ('panes','tabs'):
            for choice in ('stop','keep'):
                with self.subTest(kind=kind,choice=choice):
                    core,view,context,close=self.fixture(kind)
                    result=close({'context':context});popup=core.live[result['client']['popup']['view']]
                    action=next(row for row in popup['items'] if row.get('args',{}).get(choice))
                    core.handlers['agents.bind']({'view':view,'resource':'r10'})
                    core.calls.clear()
                    with self.assertRaisesRegex(VqroError,'changed|rebound'):
                        close(dict(action['args'],context=context))
                    self.assertFalse(any(name in ('agents.stop','resource.kill','resource.spawn') for name,_ in core.calls))
                    self.assertIn(view,str(core.value('layout/main')))
