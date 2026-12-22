"""Verified unplaced successor metadata shares the existing one-CAS proof fence."""
import copy
import unittest
from unittest.mock import patch
import test_pi_restart_visible_aliases as visible
from agent_restore import launch_record
from vqro_ext import VqroError


class CanonicalRecord(unittest.TestCase):
    def case(self, existing=None, placed_alias=False):
        fixture=visible.VisibleAliases();case,selected=fixture.case(selected_canonical=True)
        self.addCleanup(fixture.doCleanups)
        case.record['testing_enabled']=False
        case.ext.entries['layout/main']['value']={'tabs':[]}
        if placed_alias:
            case.ext.entries['view/alias']=copy.deepcopy(case.ext.entries['view/'+selected])
            case.ext.entries['doc/agent-restore/views/alias']=copy.deepcopy(case.ext.entries['doc/agent-restore/views/'+selected])
            case.ext.entries['layout/main']['value']={'view':'alias'}
        launch=case.launch
        def observed(ext,params,**kwargs):
            answer=launch(ext,params,**kwargs)
            ext.providers['new-provider']['capabilities']={'agent.command':{}}
            if existing:
                record=launch_record(ext,ext.resources['new'],'Pi',None if existing=='placeholder' else case.record)
                record.update(notice_parent=None)
                record.pop('notice_parent_error',None)
                if existing=='placeholder':record['adopted']=True
                else:record['resume_current_model']=True
                if callable(existing):existing(record)
                ext.entries['doc/agent-restore/views/agents-new']={'version':7,'value':record}
            return answer
        case.launch=observed
        return case,selected

    def execute(self, case, selected):
        return case.execute(case.flow.prepare({'resource':'r2','view':selected})['ticket'])

    def supported(self, case, result):
        self.assertTrue(result['bound'],result)
        saved=case.ext.value('doc/agent-restore/views/agents-new')
        self.assertIsNotNone(saved,'the ordinary canonical pane needs verified restore configuration')
        self.assertEqual(saved['configuration'],'pi');self.assertIs(saved['testing_enabled'],False)
        self.assertEqual(saved['resource'],'new');self.assertEqual(saved['host'],'new-host')
        self.assertIsNone(saved['account'])
        # Normal Agents.show owns the view/layout. Here only the saved record
        # may be created; a later explicit Open makes that ordinary view.
        self.assertNotIn('view/agents-new',case.ext.entries)
        case.ext.entries['view/agents-new']={'version':1,'value':{'owner':'agents','kind':'panel','resource':'new'}}
        next_restart=case.flow.prepare({'resource':'new','view':'agents-new'})
        self.assertIn('ticket',next_restart)
        case.flow.cancel({'ticket':next_restart['ticket']})

    def test_absent_canonical_record_preserves_configuration_and_next_restart(self):
        case,selected=self.case()
        self.supported(case,self.execute(case,selected))

    def test_identical_verified_canonical_record_is_guarded_and_supported(self):
        case,selected=self.case(existing='identical')
        self.supported(case,self.execute(case,selected))

    def test_exact_adopted_placeholder_is_filled_without_losing_annotations(self):
        case,selected=self.case(existing='placeholder')
        self.supported(case,self.execute(case,selected))
        self.assertTrue(case.ext.value('doc/agent-restore/views/agents-new').get('adopted'))

    def test_conflicting_or_positively_configured_record_refuses_whole_batch(self):
        changes=(lambda row:row.update(resource='someone-else'),
                 lambda row:row.update(configuration='human-other-runtime'),
                 lambda row:row.update(testing_enabled=True),
                 lambda row:row.update(account={'account':'different','ref':{},'revision':99}),
                 lambda row:row.update(principal='p:someone-else'))
        for change in changes:
            with self.subTest(change=change):
                case,selected=self.case(existing=change,placed_alias=True)
                apply=case.ext.apply;notes=[]
                def guarded(ops,note,**kwargs):
                    notes.append(note)
                    return apply(ops,note,**kwargs)
                case.ext.apply=guarded
                result=self.execute(case,selected)
                self.assertTrue(result['resumed']);self.assertFalse(result['bound'])
                self.assertFalse(result.get('binding_attempted',False))
                self.assertEqual(case.ext.value('view/alias')['resource'],'r2')
                self.assertEqual(case.ext.entries['doc/agent-restore/views/agents-new']['version'],7)
                self.assertFalse(any(note.startswith('pi: exact-session restart') for note in notes))

    def test_canonical_version_change_refuses_aliases_and_record_together(self):
        case,selected=self.case(existing='placeholder',placed_alias=True)
        apply=case.ext.apply
        def concurrent(ops,note,**kwargs):
            if note.startswith('pi: exact-session restart'):
                self.assertIn('doc/agent-restore/views/agents-new',{op['key'] for op in ops})
                row=case.ext.entries['doc/agent-restore/views/agents-new'];row['version']+=1
                row['value']['configuration']='changed-after-cut'
            return apply(ops,note,**kwargs)
        case.ext.apply=concurrent
        result=self.execute(case,selected)
        self.assertFalse(result['bound']);self.assertTrue(result.get('binding_attempted'))
        self.assertEqual(case.ext.value('view/alias')['resource'],'r2')
        self.assertEqual(case.ext.value('doc/agent-restore/views/agents-new')['configuration'],'changed-after-cut')

    def test_lost_reply_recovers_canonical_record_and_alias_without_any_second_write(self):
        import test_pi_restart_continuity as protected
        from pi_restart import PiRestarts
        case=protected.PiContinuityPipelineTests();case.setUp();self.addCleanup(case.doCleanups)
        case.record['testing_enabled']=False
        case.ext.entries['view/alias']=copy.deepcopy(case.ext.entries['view/pane'])
        case.ext.entries['doc/agent-restore/views/alias']=copy.deepcopy(case.ext.entries['doc/agent-restore/views/pane'])
        case.ext.entries['layout/main']['value']={'view':'alias'}
        apply=case.ext.apply;writes=[]
        def lost(ops,note,**kwargs):
            answer=apply(ops,note,**kwargs)
            if note.startswith('pi: exact-session restart'):
                writes.append(copy.deepcopy(ops));raise VqroError('reply lost','disconnected')
            return answer
        case.ext.apply=lost;case.flow.binding_readback=lambda *_args:False
        first=case.execute(case.prepare()['ticket'])
        self.assertFalse(first['bound']);self.assertEqual(len(writes),1)
        self.assertIn('doc/agent-restore/views/agents-r2',{op['key'] for op in writes[0]})
        self.assertIn('view/alias',{op['key'] for op in writes[0]})
        case.flow=PiRestarts(case.pi)
        with patch.object(case.ext,'apply',side_effect=AssertionError('recovery must not repeat any write')):
            result=case.flow.finish({'reservation':first['notices']['reservation']})
        self.assertTrue(result['bound'],result)
        self.assertEqual(case.ext.value('doc/agent-restore/views/agents-r2')['configuration'],'pi')
        self.assertIs(case.ext.value('doc/agent-restore/views/agents-r2')['testing_enabled'],False)
        self.assertEqual(sum(method=='fake.launch' for method,_ in case.ext.calls),1)

    def test_lost_claim_ack_with_empty_pane_cut_never_claims_or_replays_record_success(self):
        import test_pi_restart_continuity as protected
        from pi_restart import PiRestarts
        case=protected.PiContinuityPipelineTests();case.setUp();self.addCleanup(case.doCleanups)
        case.ext.entries['layout/main']['value']={'tabs':[]}
        call=case.ext.call
        def lost(method,args):
            answer=call(method,args)
            if method=='operational.apply' and args.get('domain')=='pi-restart' and args['ops'][0]['value'].get('binding_attempted'):
                raise VqroError('claim reply lost','disconnected')
            return answer
        case.ext.call=lost
        first=case.execute(case.prepare()['ticket'])
        self.assertFalse(first['bound']);self.assertTrue(first['binding_attempted'])
        self.assertNotIn('doc/agent-restore/views/agents-r2',case.ext.entries)
        case.ext.call=call;case.flow=PiRestarts(case.pi)
        with patch.object(case.ext,'apply',side_effect=AssertionError('uncertain record claim must never replay')):
            result=case.flow.finish({'reservation':first['notices']['reservation']})
        self.assertFalse(result['bound']);self.assertEqual(result['reconnection_details']['error'],'indeterminate')
        self.assertNotIn('doc/agent-restore/views/agents-r2',case.ext.entries)
        self.assertEqual(sum(method=='fake.launch' for method,_ in case.ext.calls),1)

    def delayed(self, *, adopted=False):
        import test_pi_restart_continuity as protected
        case=protected.PiContinuityPipelineTests();case.setUp();self.addCleanup(case.doCleanups)
        case.ext.entries['layout/main']['value']={'tabs':[]}
        case.record['testing_enabled']=False;case.delayed=True
        first=case.execute(case.prepare()['ticket'])
        self.assertEqual(first['state'],'pending',first)
        if adopted:
            placeholder=launch_record(case.ext,case.ext.resources['r2'],'Pi')
            placeholder.update(adopted=True,notice_parent=None)
            placeholder.pop('notice_parent_error',None)
            case.ext.entries['doc/agent-restore/views/agents-r2']={'version':7,'value':placeholder}
        return case,first

    def test_delayed_recovery_refuses_edited_configuration_source_before_any_fill(self):
        from pi_restart import PiRestarts
        for adopted in (False,True):
            with self.subTest(adopted=adopted):
                case,first=self.delayed(adopted=adopted)
                source=case.ext.entries['doc/agent-restore/views/pane']
                source['value'].update(configuration='human-edited-unverified',testing_enabled=True)
                source['version']+=1
                key='doc/agent-restore/views/agents-r2';before=copy.deepcopy(case.ext.entries.get(key))
                case.flow=PiRestarts(case.pi)
                with patch.object(case.ext,'apply',wraps=case.ext.apply) as writes:
                    result=case.flow.finish({'reservation':first['notices']['reservation']})
                self.assertFalse(result['bound'],result)
                self.assertEqual(writes.call_count,0)
                self.assertIs(result.get('configuration_carried'),False,result)
                self.assertTrue(result['reconnection_unconfirmed'],result)
                self.assertEqual(case.ext.entries.get(key),before)
                self.assertEqual(sum(method=='fake.launch' for method,_ in case.ext.calls),1)

    def test_delayed_recovery_unchanged_source_uses_verified_configuration(self):
        from pi_restart import PiRestarts
        from pi_restart_bindings import digest
        for adopted in (False,True):
            with self.subTest(adopted=adopted):
                case,first=self.delayed(adopted=adopted)
                journal=next(row['value'] for key,row in case.operational.items() if '/attempts/' in key)
                self.assertEqual(journal.get('canonical_source',{}).get('digest'),digest(case.record))
                case.flow=PiRestarts(case.pi)
                result=case.flow.finish({'reservation':first['notices']['reservation']})
                self.assertTrue(result['bound'],result);self.assertIs(result.get('configuration_carried'),True)
                saved=case.ext.value('doc/agent-restore/views/agents-r2')
                self.assertEqual(saved['configuration'],'pi');self.assertIs(saved['testing_enabled'],False)

    def test_delayed_recovery_missing_original_source_proof_cannot_fill(self):
        from pi_restart import PiRestarts
        case,first=self.delayed()
        for key,row in case.operational.items():
            if '/attempts/' in key:row['value'].pop('canonical_source',None)
        case.flow=PiRestarts(case.pi)
        with patch.object(case.ext,'apply',wraps=case.ext.apply) as writes:
            result=case.flow.finish({'reservation':first['notices']['reservation']})
        self.assertFalse(result['bound']);self.assertIs(result.get('configuration_carried'),False)
        self.assertEqual(writes.call_count,0)
        self.assertNotIn('doc/agent-restore/views/agents-r2',case.ext.entries)
        self.assertEqual(sum(method=='fake.launch' for method,_ in case.ext.calls),1)

    def test_source_change_between_guard_and_apply_refuses_whole_batch(self):
        case,selected=self.case(placed_alias=True)
        before={key:copy.deepcopy(case.ext.entries[key]) for key in ('view/alias','doc/agent-restore/views/alias')}
        source_key='doc/agent-restore/views/'+selected
        source_version=case.ext.entries[source_key]['version']
        apply=case.ext.apply;guards=[]
        def racing(ops,note,**kwargs):
            if note.startswith('pi: exact-session restart'):
                guards.extend(copy.deepcopy(kwargs.get('preconditions') or []))
                source=case.ext.entries[source_key]
                source['value'].update(configuration='human-edited-unverified',testing_enabled=True)
                source['version']+=1
            return apply(ops,note,**kwargs)
        case.ext.apply=racing
        result=self.execute(case,selected)
        self.assertFalse(result['bound'],result)
        self.assertIs(result.get('configuration_carried'),False)
        self.assertIn({'key':source_key,'expect':source_version},guards)
        self.assertEqual({key:case.ext.entries[key] for key in before},before)
        self.assertNotIn('doc/agent-restore/views/agents-new',case.ext.entries)

    def test_positive_named_account_and_testing_selection_are_copied(self):
        import test_pi_restart_manual_account as manual
        for adopted in (False,True):
            with self.subTest(adopted=adopted):
                helper=manual.ManualAccount();case=helper.fixture();self.addCleanup(helper.doCleanups)
                case.record['testing_enabled']=True
                case.ext.entries['layout/main']['value']={'tabs':[]}
                launch=case.launch
                def observed(ext,params,**kwargs):
                    answer=launch(ext,params,**kwargs)
                    if adopted:
                        placeholder=launch_record(ext,ext.resources['new'],'Pi')
                        placeholder.update(adopted=True,notice_parent=None)
                        placeholder.pop('notice_parent_error',None)
                        ext.entries['doc/agent-restore/views/agents-new']={'version':3,'value':placeholder}
                    return answer
                case.launch=observed
                result=case.execute(case.prepare()['ticket'])
                self.assertTrue(result['bound'],result)
                saved=case.ext.value('doc/agent-restore/views/agents-new')
                self.assertIsNotNone(saved)
                self.assertEqual(saved['account'],case.record['account']);self.assertIs(saved['testing_enabled'],True)
                self.assertFalse(saved['account_unknown']);self.assertEqual(saved['configuration'],'pi')


if __name__=='__main__':unittest.main()
