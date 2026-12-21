"""Existing-facts settings presentation; fake core only, no native/auth probes."""
import json
import unittest
import test_agents as agent_tests
from vqro_ext import VqroError


def rows(items):
    for row in items:
        yield row
        yield from rows(row.get('children', []))


class ModelSettings(unittest.TestCase):
    def setUp(self):
        fixture = agent_tests.AgentsTests(); fixture.setUp(); fixture.declare_settings()
        self.core, self.agents = fixture.core, fixture.agents
        self.resource = self.core.resources['r2']
        self.entry = self.resource['data']['agent']['config'][0]

    def panel(self):
        return self.agents.settings_panel(self.resource)

    def model_selects(self, panel):
        return [row for row in rows(panel['items']) if row.get('command') == 'agents.configure'
                and row['args']['id'] == 'model']

    def test_positive_native_offer_says_can_select_with_original_guards(self):
        self.entry.update(choice_status='switchable_now')
        selects = self.model_selects(self.panel())
        self.assertEqual([o['label'] for o in selects[0]['options']], ['A — Can select', 'B — Can select'])
        self.assertEqual(selects[0]['args'], {'resource':'r2','id':'model','rev':3,'selected_resource':'r2'})
        self.agents.configure(dict(selects[0]['args'], value='p/b'))
        self.assertEqual(self.core.calls[-1][1]['args'], {'v':0,'id':'model','value':'p/b','rev':3})

    def test_codex_next_turn_is_not_restart_or_execution_telemetry(self):
        self.entry.update(applies_from='next_turn', description='Native accepted future-turn intent, not execution telemetry.')
        panel = self.panel()
        self.assertTrue(all(o['label'].endswith(' — Next turn') for s in self.model_selects(panel) for o in s['options']))
        self.assertNotIn('Needs restart', json.dumps(panel))
        self.assertTrue(any('execution telemetry' in r.get('text','') for r in rows(panel['items'])))

    def test_positive_binding_restriction_is_a_read_only_badge_not_a_choice(self):
        self.entry.update(choice_status='switchable_now', choices=[
            {'value':'p/a','label':'A','group':'Current'},
            {'value':'q/b','label':'B','group':'Other','status':'not_usable_with_account'}])
        panel = self.panel()
        self.assertFalse(any(o['value']=='q/b' for s in self.model_selects(panel) for o in s['options']))
        badge = next(r for r in rows(panel['items']) if r.get('text')=='B — Needs another account')
        self.assertNotIn('command', badge)
        self.assertEqual(badge['type'], 'text')
        self.assertTrue(any(o['value']=='p/a' for s in self.model_selects(panel) for o in s['options']))

    def test_current_incompatible_model_stays_explicitly_named_as_current(self):
        self.entry['choices'][0]['status']='not_usable_with_account'
        panel=self.panel()
        current=next(r for r in panel['items'] if 'current, not offered' in r.get('text',''))
        self.assertIn('A',current['text'])
        self.assertNotIn('command',current)
        self.assertFalse(any(o['value']=='p/a' for s in self.model_selects(panel) for o in s['options']))

    def test_direct_and_stale_incompatible_actions_send_nothing(self):
        old = self.model_selects(self.panel())[0]
        self.entry['choices'][1]['status'] = 'not_usable_with_account'
        for request in ({'resource':'r2','id':'model','value':'p/b'},dict(old['args'],value='p/b')):
            with self.subTest(request=request):
                with self.assertRaises(VqroError) as caught:
                    self.agents.configure(request)
                self.assertEqual(caught.exception.kind, 'unsupported')
        self.assertFalse(any(m=='resource.invoke' for m,_ in self.core.calls))

    def test_unknown_and_missing_status_are_access_unreported_not_other_account(self):
        for status in (None, 'future_status', 'requires_restart'):
            with self.subTest(status=status):
                self.entry.pop('choice_status', None)
                self.entry['choices'][0].pop('status', None)
                if status is not None:self.entry['choices'][0]['status']=status
                panel=self.panel();text=json.dumps(panel)
                self.assertIn('A — Access unreported', [o['label'] for s in self.model_selects(panel) for o in s['options']])
                self.assertNotIn('Needs another account', text)
                self.assertNotIn('Needs restart', text)
                self.assertTrue(self.model_selects(panel), 'native declared membership remains usable absent a negative fact')

    def test_restriction_overrides_next_turn(self):
        self.entry.update(applies_from='next_turn',choice_status='not_usable_with_account')
        panel=self.panel()
        self.assertFalse(self.model_selects(panel))
        self.assertEqual(sum(r.get('text','').endswith('Needs another account') for r in rows(panel['items'])),2)

    def test_model_details_are_collapsed_while_exact_omission_and_current_remain_visible(self):
        self.entry.update(choice_status='switchable_now', omitted_choices=9, value='old/current',value_label='Old current',
                          description='Native source detail; no inferred account entitlement.')
        panel=self.panel();visible=panel['items']
        self.assertTrue(any('9 models not shown' in r.get('text','') for r in visible))
        self.assertTrue(any('Old current' in r.get('text','') for r in visible))
        details=next(r for r in visible if r.get('text')=='Details')
        self.assertIs(details['expanded'],False)
        self.assertIn('Native source detail',json.dumps(details['children']))
        self.assertFalse(any('Native source detail' in r.get('text','') for r in visible))

    def test_explicit_empty_native_config_has_read_only_catalogue_unreported_settings(self):
        self.resource['data']['agent']={'v':0,'config':[],'commands':[]}
        self.core.providers['other']['software']={'name':'vqro-bridge-claude','version':'fixture'}
        self.assertTrue(self.agents.has_settings(self.resource))
        panel=self.panel()
        self.assertTrue(any(r.get('text')=='Model catalogue not reported' for r in panel['items']))
        self.assertFalse(self.model_selects(panel))
        self.assertFalse(any(m=='resource.invoke' for m,_ in self.core.calls))

    def accounts(self):
        a={'id':'a','label':'A account','runtime':'pi','kind':'subscription','provider':'anthropic','native_provider':'alias-a'}
        duplicate=dict(a,id='duplicate-a',label='Duplicate A')
        b=dict(a,id='b',label='B account',native_provider='alias-b')
        other=dict(a,id='other-issuer',provider='openai-codex',native_provider='alias-openai')
        self.core.entries['doc/settings/accounts']={'version':8,'value':{'accounts':[a,duplicate,b,other]}}
        self.resource['data']['agent']['account']={'id':'a','runtime':'pi','kind':'subscription','provider':'anthropic'}
        self.entry['choices'][1]['status']='not_usable_with_account'

    def test_registered_reference_summary_deduplicates_without_entitlement_or_probes(self):
        self.accounts();before=self.core.launch_count
        panel=self.panel();details=next(r for r in panel['items'] if r.get('text')=='Details')
        text=json.dumps(details)
        self.assertIn('2 configured credential references',text)
        self.assertIn('access unreported',text)
        self.assertNotIn('alias-a',text)
        self.assertNotIn('alias-b',text)
        self.assertNotIn('Duplicate A',text)
        self.assertEqual(self.core.launch_count,before)
        self.assertFalse(any(m=='resource.invoke' for m,_ in self.core.calls))
        self.assertTrue(any(m=='workspace.get' and p.get('key')=='doc/settings/accounts' for m,p in self.core.calls))

    def test_missing_credential_routes_are_not_counted_or_merged_as_alternatives(self):
        self.accounts()
        invalid={'id':'unknown-1','label':'Unknown','runtime':'pi','kind':'subscription','provider':'anthropic'}
        self.core.entries['doc/settings/accounts']['value']['accounts'].extend([invalid,dict(invalid,id='unknown-2')])
        panel=self.panel();text=json.dumps(panel)
        self.assertIn('2 configured credential references',text)
        self.assertNotIn('Unknown',text)
        self.assertIn('Needs another account',text)

    def test_invalid_registry_does_not_invent_account_access_or_hide_native_restriction(self):
        self.accounts();self.core.entries['doc/settings/accounts']['value']['accounts'][0]['kind']='future-kind'
        panel=self.panel();text=json.dumps(panel)
        self.assertIn('Needs another account',text)
        self.assertIn('Account references unreported',text)
        self.assertFalse(any(o['value']=='p/b' for s in self.model_selects(panel) for o in s['options']))

    def test_contradictory_native_account_metadata_stays_unreported(self):
        for field,value in (('runtime','claude'),('provider','openai-codex'),('kind','api_key'),('native_provider','contradictory-alias')):
            with self.subTest(field=field):
                self.accounts();self.resource['data']['agent']['account'][field]=value
                panel=self.panel();text=json.dumps(panel)
                self.assertIn('Account references unreported',text)
                self.assertNotIn('configured credential references',text)
                self.assertIn('Needs another account',text)

    def test_positive_restriction_does_not_depend_on_an_accounts_service(self):
        self.entry['choices'][1]['status']='not_usable_with_account'
        self.resource['data']['agent']['account']={'id':'not-in-registry'}
        text=json.dumps(self.panel())
        self.assertIn('Needs another account',text)
        self.assertIn('Account references unreported',text)

    def test_status_override_and_group_names_never_infer_restriction(self):
        self.entry.update(choice_status='not_usable_with_account')
        self.entry['choices'][0].update(status='switchable_now',group='Another account')
        panel=self.panel()
        option=next(o for s in self.model_selects(panel) for o in s['options'] if o['value']=='p/a')
        self.assertEqual(option['label'],'A — Can select')
        self.assertFalse(any(o['value']=='p/b' for s in self.model_selects(panel) for o in s['options']))

    def test_open_settings_reference_summary_updates_on_registry_change_without_probes(self):
        self.accounts();self.agents.settings({'resource':'r2'})
        self.assertIn('2 configured credential references',json.dumps(self.core.live['agents-settings-r2']))
        registry=self.core.entries['doc/settings/accounts']
        registry['value']['accounts']=[row for row in registry['value']['accounts'] if row['id']!='b']
        registry['version']+=1
        self.agents.event('entries',{'changes':[{'key':'doc/settings/accounts'}]})
        self.assertIn('1 configured credential reference;',json.dumps(self.core.live['agents-settings-r2']))
        self.assertFalse(any(m=='resource.invoke' for m,_ in self.core.calls))

    def test_settings_draw_creates_no_notices_transactions_or_native_operations(self):
        self.accounts();notices=list(self.core.notices);transactions=list(self.core.transactions)
        self.panel()
        self.assertEqual(self.core.notices,notices)
        self.assertEqual(self.core.transactions,transactions)
        self.assertFalse(any(m=='resource.invoke' for m,_ in self.core.calls))

    def test_other_settings_and_declared_unknown_status_still_have_native_guards(self):
        panel=self.panel()
        auto=next(r for r in panel['items'] if r.get('command')=='agents.configure' and r['args']['id']=='auto')
        self.assertEqual([o['value'] for o in auto['options']],[True,False])
        self.agents.configure(dict(auto['args'],value=False))
        self.assertEqual(self.core.calls[-1][1]['args']['value'],False)
