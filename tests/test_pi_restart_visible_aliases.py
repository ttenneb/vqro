"""Installed #202 reproduction: actual Agents declaration/pruning around native END.

Native execution is fake; Agents.declarations/refresh and Pi restart are real.
The independent real-core/native RED is retained in the baseline650 report.
"""
import copy
import threading
import unittest
import test_pi_restart as fixture
from agents import Agents
from vqro_ext import VqroError


class VisibleAliases(unittest.TestCase):
    def case(self, *, selected_canonical=False, canonical_placed=False):
        case=fixture.Restart();case.setUp();self.addCleanup(case.doCleanups)
        case.ext.resources['r2']=case.ext.resources.pop('old');case.source['id']='r2'
        case.record['resource']='r2'
        selected='agents-r2' if selected_canonical else 'agents-r996'
        panel=case.ext.entries.pop('view/pane');panel['value'].update(resource='r2',agent_binding=True)
        record=case.ext.entries.pop('doc/agent-restore/views/pane')
        case.ext.entries['view/'+selected]=panel
        case.ext.entries['doc/agent-restore/views/'+selected]=record
        if selected!='agents-r2':
            case.ext.entries['doc/agent-restore/views/agents-r2']=copy.deepcopy(record)
        tabs=[{'title':'Shown saved pane','node':{'view':selected}}]
        if canonical_placed and selected!='agents-r2':tabs.append({'title':'Canonical','node':{'view':'agents-r2'}})
        case.ext.entries['layout/main']['value']={'tabs':tabs,'active':0}
        # Exercise the real automatic canonical declaration and real orphan prune.
        # Other panel content/native capabilities are irrelevant to this identity cut.
        policy=Agents.__new__(Agents);policy.ext=case.ext;policy.lock=threading.RLock();policy.signature=None
        policy.current_signature=lambda:tuple(sorted(case.ext.resources))
        policy.declaration_fallback=lambda _key,value:value
        policy.supported=lambda *_args:False;policy.can_stop=lambda *_args:False;policy.has_settings=lambda *_args:False
        policy.publish=case.ext.publish
        case.ext.name='agents';case.ext.contributed=True
        case.ext.contribute(policy.declarations())
        self.assertIn('view/agents-r2',case.ext.entries)
        call=case.ext.call
        def stop_then_refresh(method,args):
            answer=call(method,args)
            if (method=='resource.invoke' and args.get('op')=='agent.command'
                    and args.get('args',{}).get('name')=='vqro-restart-quiesce'):
                case.flow.event('resource',copy.deepcopy(case.source))
                case.ext.resources.pop('r2')
                policy.refresh(prune_views=True)
            return answer
        case.ext.call=stop_then_refresh
        return case,selected

    def test_placed_selected_alias_survives_hidden_auto_canonical_pruned_after_end(self):
        case,selected=self.case()
        saved={key:copy.deepcopy(row) for key,row in case.ext.entries.items() if key.startswith('doc/agent-restore/views/')}
        ticket=case.flow.prepare({'resource':'r2','view':selected})['ticket']
        result=case.execute(ticket)
        self.assertTrue(result['bound'],result)
        self.assertEqual(case.ext.value('view/'+selected)['resource'],'new')
        self.assertNotIn('view/agents-r2',case.ext.entries)
        # The hidden saved record was never a presentation to rewrite.
        self.assertEqual(case.ext.entries['doc/agent-restore/views/agents-r2'],saved['doc/agent-restore/views/agents-r2'])
        self.assertEqual(result['remaining_views'],[])

    def test_hidden_canonical_pruned_before_stop_is_not_a_doomed_restart(self):
        case,selected=self.case()
        ticket=case.flow.prepare({'resource':'r2','view':selected})['ticket']
        case.ext.entries.pop('view/agents-r2')
        result=case.execute(ticket)
        self.assertTrue(result['bound'],result)

    def test_changed_placed_alias_refuses_before_native_stop(self):
        case,selected=self.case(canonical_placed=True)
        ticket=case.flow.prepare({'resource':'r2','view':selected})['ticket']
        case.ext.entries['view/agents-r2']['version']+=1
        with self.assertRaises(VqroError):case.execute(ticket)
        self.assertFalse(any(method=='resource.invoke' for method,_ in case.ext.calls))
        self.assertEqual(case.native['lifecycle'],'live')

    def test_placed_alias_changed_at_final_handoff_refuses_before_native_stop(self):
        case,selected=self.case(canonical_placed=True)
        ticket=case.flow.prepare({'resource':'r2','view':selected})['ticket']
        invoke=case.ext.invoke
        def handoff(name,args):
            answer=invoke(name,args)
            if name=='coordination.notice.restart.stop_admitted':
                case.ext.entries['view/agents-r2']['version']+=1
            return answer
        case.ext.invoke=handoff
        result=case.execute(ticket)
        self.assertFalse(result['stopped'],result)
        self.assertFalse(result.get('stop_requested',False),result)
        self.assertFalse(any(method in ('resource.invoke','fake.launch') for method,_ in case.ext.calls))
        self.assertEqual(case.native['lifecycle'],'live')

    def test_vanished_placed_alias_refuses_before_native_stop(self):
        case,selected=self.case(canonical_placed=True)
        ticket=case.flow.prepare({'resource':'r2','view':selected})['ticket']
        case.ext.entries.pop('view/agents-r2')
        case.ext.entries['layout/main']['value']['tabs'].pop()
        case.ext.entries['layout/main']['version']+=1
        with self.assertRaises(VqroError):case.execute(ticket)
        self.assertFalse(any(method=='resource.invoke' for method,_ in case.ext.calls))
        self.assertEqual(case.native['lifecycle'],'live')

    def test_placed_canonical_and_selected_alias_both_rebind(self):
        case,selected=self.case(canonical_placed=True)
        ticket=case.flow.prepare({'resource':'r2','view':selected})['ticket']
        result=case.execute(ticket)
        self.assertTrue(result['bound'],result)
        self.assertEqual(case.ext.value('view/agents-r2')['resource'],'new')
        self.assertEqual(case.ext.value('view/'+selected)['resource'],'new')

    def test_placed_canonical_selected_directly_rebinds(self):
        case,selected=self.case(selected_canonical=True)
        result=case.execute(case.flow.prepare({'resource':'r2','view':selected})['ticket'])
        self.assertTrue(result['bound'],result)
        self.assertEqual(case.ext.value('view/agents-r2')['resource'],'new')


if __name__=='__main__':unittest.main()
