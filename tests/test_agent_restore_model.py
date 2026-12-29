"""Last observed native model is record intent, never profile/title authority."""
import copy
import unittest
from unittest import mock
import test_agent_restore as fixture
import test_agent_restore_reopen as reopen_fixture
import test_pi_restore as resume_fixture
from agent_restore import PREFIX,record_launch
from pi_restore import restore
from vqro_ext import VqroError

A={'id':'model-a','label':'Native A','effort':'low','native':{'provider':'local','api':'offline'}}
B={'id':'model-b','label':'Native B','effort':'high','native':{'provider':'local','api':'offline'}}


def observed():
    case=fixture.Tests(); case.setUp()
    case.agent.update(available=True,principal='p:original',title='User title')
    case.agent['data']['agent'].update(lifecycle='live',state='idle')
    case.agent['data']['agent']['session']['model']=copy.deepcopy(A)
    record_launch(case.ext,case.agent,'agents-r2','Pi',{'configuration':'cheap profile A'})
    case.ext.writes.clear()
    return case


class ObservedModel(unittest.TestCase):
    def test_both_trigger_and_fresh_writer_record_same_session_model_fields_once(self):
        for direct in (False,True):
            for field,value in (('id','model-b'),('effort','high'),('label','Native B'),
                                ('provider','other-local'),('api','other-offline')):
                with self.subTest(direct=direct,field=field):
                    case=observed(); before=copy.deepcopy(case.ext.value(PREFIX+'agents-r2'))
                    model=case.agent['data']['agent']['session']['model']
                    (model['native'] if field in ('provider','api') else model)[field]=value
                    for _ in range(2):
                        if direct: case.policy.observe_agent_record('agents-r2',case.agent,False,case.ext.epoch)
                        else: case.policy.reconcile()
                    saved=case.ext.value(PREFIX+'agents-r2')
                    self.assertEqual(saved['model'],model)
                    self.assertEqual(saved['session']['model'],model)
                    self.assertEqual(len(case.ext.writes),1)
                    for key in ('title','configuration','principal','account','provider','cwd'):
                        self.assertEqual(saved[key],before[key])

    def test_complete_observation_uses_existing_current_model_intent(self):
        case=observed(); case.agent['data']['agent']['session']['model']=copy.deepcopy(B)
        case.policy.reconcile()
        self.assertIs(case.ext.value(PREFIX+'agents-r2').get('resume_current_model'),True)

    def test_partial_new_model_does_not_borrow_previous_thinking_or_provider(self):
        case=observed(); case.agent['data']['agent']['session']['model']={'id':'model-b'}
        case.policy.reconcile(); saved=case.ext.value(PREFIX+'agents-r2')
        self.assertEqual(saved['model'],{'id':'model-b'})
        self.assertEqual(saved['session']['model'],saved['model'])

    def test_omitted_model_keeps_last_observation_without_churn(self):
        case=observed(); case.agent['data']['agent']['session'].pop('model')
        case.policy.reconcile(); self.assertFalse(case.ext.writes)
        self.assertEqual(case.ext.value(PREFIX+'agents-r2')['model'],A)

    def test_unknown_unavailable_frozen_and_desired_only_changes_cannot_write(self):
        for condition in ('unavailable','retrying','frozen','desired'):
            with self.subTest(condition=condition):
                case=observed()
                if condition!='desired': case.agent['data']['agent']['session']['model']=copy.deepcopy(B)
                else: case.agent['data']['agent']['config']=[{'id':'model','value':'desired-b'}]
                if condition=='unavailable': case.agent['available']=False
                if condition=='retrying': case.agent['data']['agent']['availability']={'state':'blocked','reason':'_retrying'}
                case.policy.observe_agent_record('agents-r2',case.agent,condition=='frozen',case.ext.epoch)
                self.assertFalse(case.ext.writes)

    def test_projection_drops_unknown_or_oversized_model_fields(self):
        case=observed()
        native=copy.deepcopy(B)
        native.update(headers={'authorization':'private-fixture-only'},label='x'*513)
        native['native']['raw_auth']='private-fixture-only'
        case.agent['data']['agent']['session']['model']=native
        case.policy.reconcile()
        expected=copy.deepcopy(B); expected.pop('label')
        saved=case.ext.value(PREFIX+'agents-r2')
        self.assertEqual(saved['model'],expected)
        self.assertEqual(saved['session']['model'],expected)
        self.assertNotIn('private-fixture-only',str(saved))

    def test_epoch_and_resource_mismatch_cannot_update_model(self):
        for condition in ('epoch','resource'):
            case=observed(); case.agent['data']['agent']['session']['model']=copy.deepcopy(B)
            epoch=case.ext.epoch
            if condition=='epoch': case.ext.epoch='replacement-core'
            else: case.agent['id']='different-agent'
            case.policy.observe_agent_record('agents-r2',case.agent,False,epoch)
            self.assertFalse(case.ext.writes)

    def test_new_session_without_model_never_carries_previous_model_forward(self):
        case=observed()
        case.agent['data']['agent']['session']={'id':'new-session','native':{'file':'/native/new'}}
        case.policy.reconcile(); saved=case.ext.value(PREFIX+'agents-r2')
        self.assertIsNone(saved['model']); self.assertNotIn('model',saved['session'])

    def test_cas_retry_recomputes_new_native_model_and_preserves_newer_title(self):
        case=observed(); case.agent['data']['agent']['session']['model']=copy.deepcopy(B)
        apply=case.ext.apply; conflicted=[]
        def conflict(ops,note,**kwargs):
            if not conflicted:
                conflicted.append(True)
                entry=case.ext.entries[PREFIX+'agents-r2']; entry['version']+=1
                entry['value']['title']='Newer user title'
                case.agent['data']['agent']['session']['model']={'id':'model-c','effort':'medium'}
                raise VqroError('newer writer','conflict')
            return apply(ops,note,**kwargs)
        case.ext.apply=conflict
        case.policy.observe_agent_record('agents-r2',case.agent,False,case.ext.epoch)
        self.assertTrue(conflicted)
        saved=case.ext.value(PREFIX+'agents-r2')
        self.assertEqual(saved['model'],{'id':'model-c','effort':'medium'})
        self.assertEqual(saved['session']['model'],saved['model'])
        self.assertEqual(saved['title'],'Newer user title')
        self.assertEqual(len(case.ext.writes),1)


class RecordedModelPresentation(unittest.TestCase):
    def test_picker_confirmation_and_card_separate_model_thinking_profile_and_title(self):
        case=reopen_fixture.ReopenTests(); case.setUp()
        case.record.update(model=copy.deepcopy(B),title='User title',configuration='cheap profile A')
        case.record['session']['model']=copy.deepcopy(B)
        case.ext.entries[case.key]['value']=copy.deepcopy(case.record)
        case.ext.entries['doc/settings/pi']['value']['runtimes'][0]['name']='cheap profile A'
        case.policy.reopen({}); picker=case.ext.published[-1][1]
        case.prepare(); confirmation=case.ext.published[-1][1]
        card=case.policy.card(case.view,case.record,'native endpoint ended')
        case.policy.details({'view': case.view}); details = case.ext.published[-1][1]
        self.assertTrue(any(a.get('text') == 'Details' for row in card['items'] for a in row.get('actions', [])))
        self.assertIn('Saved', str(card))
        for panel in (picker,confirmation,details):
            text=str(panel)
            for fact in ('Last recorded model','model-b','Last recorded thinking','high','Launch profile','cheap profile A'):
                self.assertIn(fact,text)
        rows=[row for row in picker['items'] if row.get('command')=='agent-restore.reopen']
        self.assertIn('model-b',rows[0]['text']); self.assertIn('User title',rows[0]['text'])
        self.assertEqual(case.ext.entries[case.key]['value']['title'],'User title')

    def test_two_record_picker_facts_belong_to_each_choice_and_safety_text_wraps(self):
        case=reopen_fixture.ReopenTests(); case.setUp()
        other=copy.deepcopy(case.record)
        other.update(resource='other',model=copy.deepcopy(B),title='Other user title')
        other['session']['model']=copy.deepcopy(B)
        case.ext.entries[PREFIX+'other-pane']={'version':3,'value':other}
        case.policy.reopen({}); picker=case.ext.published[-1][1]
        choices=[row for row in picker['items'] if row.get('command')=='agent-restore.reopen']
        self.assertEqual(len(choices),2)
        for row in choices:
            self.assertTrue(row['expanded']); self.assertTrue(row['wrap'])
            self.assertTrue(row['children'])
            self.assertTrue(all(child.get('wrap') is True for child in row['children']))
            if row['args']['view']=='other-pane': self.assertIn('model-b',str(row['children']))
            else: self.assertNotIn('model-b',str(row['children']))
        case.prepare(); confirmation=case.ext.published[-1][1]
        self.assertTrue(all(row.get('wrap') is True for row in confirmation['items'] if row.get('type')=='text'))
        card=case.policy.card(case.view,case.record,'native endpoint closed')
        self.assertFalse(any(row.get('expanded') for row in card['items']))
        case.policy.details({'view': case.view}); details = case.ext.published[-1][1]
        self.assertTrue(all(row.get('wrap') is True for row in details['items'] if row.get('type') == 'text'))
        self.assertIn('Showing saved details; recovery is paused.',str(details))
        self.assertNotIn('native endpoint closed',str([row for row in card['items'] if row.get('type')=='text']))

    def test_missing_legacy_model_is_explicitly_not_observed(self):
        case=reopen_fixture.ReopenTests(); case.setUp(); case.record.pop('model',None)
        case.record['session'].pop('model',None)
        card=case.policy.card(case.view,case.record,'closed')
        self.assertIn('model unknown?', str(card))
        case.ext.entries[case.key]['value'] = copy.deepcopy(case.record)
        case.policy.details({'view': case.view}); details = case.ext.published[-1][1]
        self.assertIn('Last recorded model: not observed',str(details))
        self.assertIn('Last recorded thinking: not observed',str(details))


class ActualResumeModel(unittest.TestCase):
    def test_unknown_saved_fields_are_not_invented_or_display_labels_used_as_identity(self):
        for saved in ({'id':'model'}, {'id':'model','effort':'high','label':'Old native display'}):
            case=resume_fixture.Restore(); case.setUp()
            case.record['model']=copy.deepcopy(saved); case.record['resume_current_model']=True
            with mock.patch('pi_restore.launch',return_value={'agent':'new','host':'terminal'}) as launch:
                answer=restore(case.pi,{'view':'pane','record':case.record})
                self.assertEqual(answer['outcome'],'resumed',answer)
                self.assertEqual(launch.call_count,1)
            self.assertEqual(case.record['model'],saved)

    def test_known_model_field_mismatch_or_missing_readback_is_unconfirmed_and_consumed(self):
        for field in ('id','effort','provider','api','missing'):
            with self.subTest(field=field):
                case=resume_fixture.Restore(); case.setUp()
                case.record['model']=copy.deepcopy(B)
                actual=copy.deepcopy(B)
                if field=='missing': actual={}
                elif field in ('provider','api'): actual['native'][field]='wrong'
                else: actual[field]='wrong'
                call=case.call
                def reply(method,args):
                    result=call(method,args)
                    if method=='resource.list' and args.get('id')=='new':
                        result['resources'][0]['data']['agent']['session']['model']=copy.deepcopy(actual)
                    return result
                case.ext.vqro.call=reply
                with mock.patch('pi_restore.launch',return_value={'agent':'new','host':'terminal'}) as launch:
                    result=restore(case.pi,{'view':'pane','record':case.record})
                    self.assertEqual(result['outcome'],'could_not_resume')
                    self.assertEqual(result['resource'],'new'); self.assertEqual(result['host'],'terminal')
                    self.assertIn('model',result['reason'].lower())
                    again=restore(case.pi,{'view':'pane','record':case.record})
                    self.assertEqual(again['outcome'],'could_not_resume'); self.assertEqual(launch.call_count,1)
                self.assertFalse(any(method=='resource.invoke' for method,_ in case.calls))


if __name__=='__main__': unittest.main()
