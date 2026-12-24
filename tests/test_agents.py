import copy
import copy
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest import mock

EXT = Path(os.environ.get("VQRO_TEST_EXTENSIONS_DIR", Path(__file__).resolve().parents[1] / "extensions"))
sys.path.insert(0, str(EXT))
from agents import Agents, EFFECTS
from vqro_ext import Extension, VqroError
from agent_fixture import FakeCore


class AgentsTests(unittest.TestCase):
    def setUp(self):
        self.core = FakeCore()
        self.agents = Agents(self.core)

    def test_pending_restart_keeps_the_original_pane_recoverable_instead_of_gone(self):
        self.core.entries['view/agents-gone'] = {'version': 1, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': 'gone'}}
        self.agents.restarts.jobs['job'] = {'agents': [{'resource': 'gone', 'finish_host': 'observed-host'}]}
        self.agents.publish_gone('gone')
        panel = str(self.core.live['agents-gone'])
        self.assertIn('Restart not confirmed', panel)
        self.assertIn('Finish restart', panel)
        self.assertIn('Full diagnostics', panel)
        self.assertNotIn('close this tab', panel.lower())

    def test_missing_agent_target_differs_from_a_stale_target(self):
        for args, kind, text in (({}, 'invalid', 'missing resource or context.resource'),
                                 ({'resource': 'gone'}, 'conflict', 'no longer available')):
            with self.assertRaises(VqroError) as error:
                self.agents.agent(args)
            self.assertEqual(error.exception.kind, kind)
            self.assertIn(text, str(error.exception))

    def test_trial_registration_examples_execute(self):
        self.declare_settings()
        for name in ('agents.show', 'agents.configure'):
            args = json.loads(self.core.titles[name].split(' Example: ', 1)[1])
            if name == 'agents.configure':
                self.assertEqual(args, {'resource': 'r2', 'id': 'model', 'value': 'p/b'})
            self.core.handlers[name](args)
        native = [p for m, p in self.core.calls if m == 'resource.invoke']
        self.assertTrue(any(p['op'] == 'agent.configure' for p in native))

    def test_missing_setting_fields_are_named(self):
        self.declare_settings()
        for args, field in (({'resource': 'r2'}, 'id'), ({'resource': 'r2', 'id': 'model'}, 'value')):
            with self.assertRaises(VqroError) as error:
                self.command('configure', **args)
            self.assertEqual(error.exception.kind, 'invalid')
            self.assertIn('missing ' + field, str(error.exception))

    def test_message_commands_hint_but_context_and_popup_commands_do_not(self):
        for op in ("prompt", "steer", "follow_up"):
            self.assertEqual(self.core.inputs["agents." + op], "Message")
        for op in ("send", "answer", "abort", "config", "list"):
            self.assertIsNone(self.core.inputs["agents." + op], op)

    def command(self, name, **args):
        return self.core.handlers["agents."+name](args)

    def native(self):
        return [(m, p) for m, p in self.core.calls if m.startswith("resource.")]

    def rebound_controls_fixture(self, target='agents-r1'):
        self.core.add_agent()
        self.core.resources['r2']['status']['state']='working'
        self.core.resources['r1']=copy.deepcopy(self.core.resources['r2'])
        self.core.resources['r1']['id']='r1'
        self.agents.event('resource', {'id':'r1'})
        self.agents.event('resource', {'id':'r2'})
        stale=copy.deepcopy(self.core.value('menu/agents.r1.abort'))
        if target!='agents-r1':
            self.core.apply([{'op':'set','key':'view/'+target,'value':{'owner':'agents','kind':'panel'}}], 'alias fixture')
        self.command('bind', view=target, resource='r2')
        current=self.core.value('view/'+target)['resource']
        context={'view':target,'resource':current,'resource_kind':'agent','live':True,
                 **{'menu.'+key:value for key,value in self.agents.pane_menu_flags(self.core.resources[current]).items()}}
        return stale,context

    def test_rebound_pane_and_alias_actual_menu_filter_dispatch_only_current_resource(self):
        for target in ('agents-r1','retained-agent-alias'):
            with self.subTest(target=target):
                self.setUp()
                _stale,context=self.rebound_controls_fixture(target)
                # Same equality filter the client applies to declared menu context.
                applicable=[entry['value'] for key,entry in self.core.entries.items() if key.startswith('menu/agents.')
                            and entry['value'].get('command')=='agents.abort'
                            and all(context.get(key)==value for key,value in entry['value'].get('when',{}).items())]
                self.assertEqual(len(applicable),1)
                menu=applicable[0]
                self.core.calls.clear()
                self.core.handlers[menu['command']](dict(menu['args'],context=context))
                effects=[params for method,params in self.core.calls if method=='resource.invoke']
                self.assertEqual([effect['resource'] for effect in effects],['r2'])

    def test_agents_popup_rows_keep_selected_resource_not_origin_pane(self):
        self.check_popup_row_target('agents-r2')

    def test_list_settings_choice_keeps_selected_agent_when_popup_matches_origin(self):
        self.declare_settings()
        self.core.resources['r2']['data']['agent']['config'].append({'id': 'account', 'label': 'Account', 'type': 'select',
            'value': 'a', 'rev': 1, 'choices': [{'value': 'a'}, {'value': 'b'}]})
        for rid in ('r8', 'r9'):
            self.core.resources[rid] = copy.deepcopy(self.core.resources['r2'])
            self.core.resources[rid]['id'] = rid
            self.agents.event('resource', {'id': rid})
        target = 'agents-settings-r8'
        self.command('bind', view=target, resource='r9')
        origin = {'view': target, 'resource': 'r9', 'resource_kind': 'agent'}
        popup = self.command('list', context=origin)['client']['popup']['view']
        row = next(row for row in self.core.live[popup]['items'] if row.get('args', {}).get('resource') == 'r8')
        settings = next(action for action in row['menu'] if action['command'] == 'agents.config')
        opened = self.core.handlers[settings['command']](dict(settings['args'], context=dict(origin, panel_view=popup)))
        self.assertEqual(opened['client']['popup']['view'], target)
        choices = [row for row in self.core.live[target]['items'] if row.get('command') == 'agents.configure']
        self.core.calls.clear()
        for choice in choices:
            self.core.handlers[choice['command']](dict(choice['args'], value=choice['options'][-1]['value'],
                                                      context=dict(origin, panel_view=target)))
        command = next(row for row in self.core.live[target]['items'] if row.get('command') == 'agents.command')
        self.core.handlers[command['command']](dict(command['args'], text='private fake only',
                                                  context=dict(origin, panel_view=target)))
        self.assertEqual(len(choices), 3)  # model, boolean configuration, native account selector
        self.assertEqual([params['resource'] for method, params in self.native() if method == 'resource.invoke'], ['r8'] * 4)

    def test_selection_marker_does_not_rewrite_user_values_or_shared_input(self):
        from agents import selected_panel
        literal = {'command': 'agents.stop', 'args': {'resource': 'not-a-dialog-action'}}
        content = {'items': [{'command': 'agents.configure', 'args': {'resource': 'r8', 'value': literal},
                             'options': [{'label': 'Literal', 'value': literal}],
                             'menu': [{'command': 'agents.stop', 'args': {'resource': 'r9'}}]}]}
        marked = selected_panel(content)
        self.assertEqual(marked['items'][0]['args']['selected_resource'], 'r8')
        self.assertEqual(marked['items'][0]['menu'][0]['args']['selected_resource'], 'r9')
        self.assertEqual(marked['items'][0]['args']['value'], literal)
        self.assertEqual(marked['items'][0]['options'][0]['value'], literal)
        self.assertNotIn('selected_resource', content['items'][0]['args'])

    def test_agents_popup_from_bound_agents_list_keeps_selected_row(self):
        self.check_popup_row_target('agents-list')

    def check_popup_row_target(self, origin_view):
        self.stoppable()
        self.declare_settings()
        self.core.resources['r8'] = copy.deepcopy(self.core.resources['r2'])
        self.core.resources['r8']['id'] = 'r8'
        self.agents.event('resource', {'id': 'r2'})
        self.agents.event('resource', {'id': 'r8'})
        if origin_view == 'agents-list':
            self.command('bind', view=origin_view, resource='r2')
        origin = {'view': origin_view, 'resource': 'r2', 'resource_kind': 'agent'}
        popup = self.command('list', context=origin)['client']['popup']['view']
        row = next(item for item in self.core.live[popup]['items'] if item.get('args', {}).get('resource') == 'r8')
        context = dict(origin, panel=popup, panel_view=popup)
        selected = []
        original = self.agents.agent
        def resolve(*args, **kwargs):
            resource = original(*args, **kwargs)
            selected.append(resource['id'])
            return resource
        with mock.patch.object(self.agents, 'agent', side_effect=resolve):
            for action in row['menu']:
                if action['command'] in ('agents.show', 'agents.config', 'agents.stop'):
                    self.core.handlers[action['command']](dict(action['args'], context=context))
        self.assertGreaterEqual(len(selected), 3)
        self.assertEqual(set(selected), {'r8'})

    def test_activation_resolves_persisted_current_binding_before_stale_args_and_context(self):
        stale,context=self.rebound_controls_fixture()
        context['resource']='r1'  # even a captured context is not the current binding authority
        current=copy.deepcopy(self.core.entries['view/agents-r1'])
        self.core.entries['view/agents-r1']['value']['resource']='r1'  # lagging local cache
        call=self.core.call
        def persisted(method,args):
            if method=='workspace.get' and args.get('key')=='view/agents-r1':return current
            return call(method,args)
        self.core.vqro=type('Persisted',(),{'call':staticmethod(persisted),'budget':staticmethod(self.core.budget)})()
        self.core.calls.clear()
        self.core.handlers[stale['command']](dict(stale['args'],context=context))
        self.assertEqual([params['resource'] for method,params in self.core.calls if method=='resource.invoke'],['r2'])

    def test_missing_or_paused_current_binding_never_falls_back_to_old_target(self):
        stale,context=self.rebound_controls_fixture()
        for value in (None, {'owner':'agents','kind':'panel','agent_binding':True},
                      {'owner':'agents','kind':'panel','resource':'r2','publication_paused':True}):
            with self.subTest(value=value):
                self.core.entries.pop('view/agents-r1',None)
                if value is not None:self.core.entries['view/agents-r1']={'value':value,'version':100}
                self.core.calls.clear()
                with self.assertRaises(VqroError):
                    self.core.handlers[stale['command']](dict(stale['args'],context=context))
                self.assertFalse(any(method=='resource.invoke' for method,_ in self.core.calls))

    def test_bind_existing_view_follows_agent_without_new_tab(self):
        self.core.add_agent()
        self.agents.event('resource', {'id': 'r2'})
        self.core.apply([{'op': 'set', 'key': 'view/custom-agent', 'value': {
            'kind': 'panel', 'owner': 'agents', 'title': 'Previous agent'}}], 'fixture')
        result = self.command('bind', view='custom-agent', resource='r2')
        self.assertTrue(result['bound'])
        self.assertEqual(self.core.value('view/custom-agent')['resource'], 'r2')
        self.assertTrue(self.core.value('view/custom-agent')['agent_binding'])
        self.assertEqual(self.core.live['custom-agent'], self.core.live['agents-r2'])
        self.assertFalse(any(method in ('resource.spawn', 'command.invoke') and
                             params.get('name') == 'tabs.show' for method, params in self.core.calls))
        Agents(self.core)
        self.assertEqual(self.core.value('view/custom-agent')['resource'], 'r2')

    def test_canonical_binding_and_suspension_survive_retained_old_resource(self):
        self.core.add_agent()
        self.agents.event('resource', {'id': 'r2'})
        self.core.resources['r2'].update(state='finished', exit={'reason': 'stopped_by_restart'})
        self.core.resources['r3'] = dict(self.core.resources['r2'], id='r3', state='live', exit=None)
        self.command('bind', view='agents-r2', resource='r3')
        self.agents.refresh(prune_views=True)
        self.assertEqual(self.core.value('view/agents-r2')['resource'], 'r3')
        self.assertTrue(self.core.value('view/agents-r2')['agent_binding'])
        replacement = Agents(self.core)
        self.assertEqual(self.core.value('view/agents-r2')['resource'], 'r3')
        replacement.bind({'view': 'agents-r2', 'resource': None})
        replacement.refresh(prune_views=True)
        self.assertTrue(self.core.value('view/agents-r2')['publication_paused'])
        Agents(self.core)
        self.assertTrue(self.core.value('view/agents-r2')['publication_paused'])
        # Suspension on the original canonical declaration (without an alias)
        # survives regeneration too.
        self.command('bind', view='agents-r3', resource=None)
        self.agents.refresh(prune_views=True)
        self.assertTrue(self.core.value('view/agents-r3')['publication_paused'])
        Agents(self.core)
        self.assertTrue(self.core.value('view/agents-r3')['publication_paused'])

    def test_paused_binding_reconstructs_truthful_fallback_after_restart(self):
        self.core.add_agent()
        self.agents.event('resource', {'id': 'r2'})
        self.core.resources['r3'] = dict(self.core.resources['r2'], id='r3')
        self.command('bind', view='agents-r2', resource='r3')
        self.command('bind', view='agents-r2', resource=None)
        self.core.live.clear()  # core restart loses derived content, not persisted bindings
        replacement = Agents(self.core)
        declaration = self.core.value('view/agents-r2')
        self.assertEqual(declaration['resource'], 'r3')
        self.assertTrue(declaration['publication_paused'])
        self.assertEqual(declaration['items'], [{'type': 'text', 'text':
            'This agent pane is paused.'}])
        self.assertNotIn('agents-r2', self.core.live)
        replacement.bind({'view': 'agents-r2', 'resource': 'r3'})
        self.assertFalse(self.core.value('view/agents-r2')['publication_paused'])
        self.assertEqual(self.core.live['agents-r2'], self.core.live['agents-r3'])

    def test_paused_fallback_refresh_reuses_existing_recovery_action(self):
        self.core.add_agent()
        self.agents.event('resource', {'id': 'r2'})
        self.command('bind', view='agents-r2', resource=None)
        key = 'menu/fixture.resume'
        action = {'where': 'pane', 'when': {'view': 'agents-r2'}, 'label': 'Unpause',
                  'command': 'agent-restore.unpause', 'args': {'view': 'agents-r2'}}
        self.core.apply([{'op': 'set', 'key': key, 'value': action}], 'fixture')
        self.agents.event('entries', {'changes': [{'key': key}]})
        declaration = self.core.value('view/agents-r2')
        self.assertEqual(declaration['items'][-1], {'text': 'Unpause',
            'command': 'agent-restore.unpause', 'args': {'view': 'agents-r2'}})
        # The real core refuses any panel item without a string `text` (the 92e72e15 crash).
        self.assertTrue(all(isinstance(item.get('text'), str) for item in declaration['items']))
        self.assertTrue(declaration['publication_paused'])
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        writes = len(self.core.transactions)
        self.agents.event('entries', {'changes': []})
        self.assertEqual(len(self.core.transactions), writes)
        self.core.apply([{'op': 'delete', 'key': key}], 'fixture')
        self.agents.event('entries', {'changes': [{'key': key}]})
        self.assertEqual(self.core.value('view/agents-r2')['items'],
                         [{'type': 'text', 'text': 'This agent pane is paused.'}])

    def test_loading_fallback_does_not_assert_extension_health(self):
        self.core.add_agent()
        self.agents.event('resource', {'id': 'r2'})
        declaration = self.core.value('view/agents-r2')
        self.assertEqual(declaration['items'], [{'type': 'text', 'text':
            'Loading this agent…'}])

    def test_retained_old_endpoint_cannot_publish_over_rebound_canonical(self):
        self.core.add_agent()
        self.agents.event('resource', {'id': 'r2'})
        self.core.resources['r2'].update(state='finished', exit={'reason': 'stopped_by_restart'})
        self.core.resources['r3'] = dict(self.core.resources['r2'], id='r3', state='live', exit=None)
        self.command('bind', view='agents-r2', resource='r3')
        expected = copy.deepcopy(self.core.live['agents-r2'])
        self.core.apply([{'op': 'set', 'key': 'view/old-alias', 'value': {
            'kind': 'panel', 'owner': 'agents'}}], 'fixture')
        self.command('bind', view='old-alias', resource='r2')
        self.agents.published.pop('r2', None)
        self.agents.publish_panel(self.core.resources['r2'])
        self.assertEqual(self.core.live['agents-r2'], expected)
        self.assertEqual(self.core.live['old-alias'], self.agents.panel(self.core.resources['r2']))
        replacement = Agents(self.core)
        expected = copy.deepcopy(self.core.live['agents-r2'])
        replacement.published.pop('r2', None)
        replacement.publish_panel(self.core.resources['r2'])
        replacement.publish_gone('r2')
        self.assertEqual(self.core.live['agents-r2'], expected)

    def test_restore_record_alone_does_not_hide_gone_panel(self):
        self.core.add_agent()
        self.agents.event('resource', {'id': 'r2'})
        self.core.apply([{'op': 'set', 'key': 'doc/agent-restore/views/agents-r2',
                         'value': {'resource': 'r2', 'runtime': 'pi'}},
                        {'op': 'set', 'key': 'layout/main',
                         'value': {'tabs': [{'node': {'view': 'agents-r2'}}]}}], 'fixture')
        del self.core.resources['r2']
        self.agents.event('resource.removed', {'id': 'r2'})
        self.assertIn('no longer connected', self.core.live['agents-r2']['items'][0]['text'])
        self.command('bind', view='agents-r2', resource=None)
        marker = {'items': [{'text': 'Other publisher card'}]}
        self.core.live['agents-r2'] = marker
        self.agents.publish_gone('r2')
        self.assertEqual(self.core.live['agents-r2'], marker)

    def test_bound_notice_items_are_per_view_bounded_and_survive_refresh(self):
        self.core.add_agent()
        self.agents.event('resource', {'id': 'r2'})
        self.core.apply([{'op': 'set', 'key': 'view/noticed', 'value': {
            'kind': 'panel', 'owner': 'agents'}}], 'fixture')
        notices = [{'type': 'chips', 'pin': 'bottom', 'text': 'One agent only',
                    'chips': [{'text': 'Unpause', 'command': 'example.unpause'}]}]
        self.command('bind', view='noticed', resource='r2', notice_items=notices)
        self.assertEqual(self.core.live['noticed']['items'][-1], notices[0])
        self.assertNotEqual(self.core.live['agents-r2']['items'][-1], notices[0])
        replacement = Agents(self.core)
        self.assertEqual(self.core.live['noticed']['items'][-1], notices[0])
        with self.assertRaises(VqroError):
            replacement.bind({'view': 'noticed', 'resource': 'r2', 'notice_items': [{}] * 5})
        replacement.bind({'view': 'noticed', 'resource': 'r2', 'notice_items': []})
        self.assertEqual(self.core.live['noticed'], self.core.live['agents-r2'])

    def test_bind_expected_version_does_not_unbind_a_newer_public_binding(self):
        self.core.add_agent()
        self.agents.event('resource', {'id': 'r2'})
        self.core.resources['r3'] = dict(self.core.resources['r2'], id='r3')
        stale = self.core.version('view/agents-r2')
        current = self.command('bind', view='agents-r2', resource='r3', expect=stale)
        self.assertGreater(current['version'], stale)
        before = copy.deepcopy(self.core.value('view/agents-r2'))
        with self.assertRaisesRegex(VqroError, 'binding changed'):
            self.command('bind', view='agents-r2', resource=None, expect=stale)
        self.assertEqual(self.core.value('view/agents-r2'), before)

    def test_bind_cas_race_is_not_silently_retried(self):
        self.core.add_agent()
        self.agents.event('resource', {'id': 'r2'})
        self.core.resources['r3'] = dict(self.core.resources['r2'], id='r3')
        stale = self.core.version('view/agents-r2')
        original = self.core.apply
        attempted = []
        def apply(ops, note):
            attempted.append(ops)
            self.core.apply = original
            try:
                self.command('bind', view='agents-r2', resource='r3')
            finally:
                self.core.apply = apply
            for op in ops:
                if op.get('expect') != self.core.version(op['key']):
                    raise VqroError('Compare-and-set conflict', 'conflict')
            return original(ops, note)
        self.core.apply = apply
        with self.assertRaisesRegex(VqroError, 'Compare-and-set conflict'):
            self.command('bind', view='agents-r2', resource=None, expect=stale)
        self.assertEqual(len(attempted), 1)
        self.assertEqual(self.core.value('view/agents-r2')['resource'], 'r3')
        self.assertFalse(self.core.value('view/agents-r2')['publication_paused'])

    def test_bind_refuses_other_extensions_view(self):
        self.core.add_agent()
        self.core.apply([{'op': 'set', 'key': 'view/other', 'value': {
            'kind': 'panel', 'owner': 'other'}}], 'fixture')
        with self.assertRaises(VqroError):
            self.command('bind', view='other', resource='r2')

    def test_orphan_owned_panels_are_pruned_only_after_layout_references_disappear(self):
        self.core.add_agent()
        self.agents.event("resource", {"id": "r2"})
        self.core.apply([{"op": "set", "key": "layout/main", "value": {"tabs": [{"node": {"view": "agents-r2"}}]}}], "fixture")
        del self.core.resources["r2"]
        self.agents.event("resource.removed", {"id": "r2"})
        self.assertIsNotNone(self.core.value("view/agents-r2"))
        self.assertFalse(any(key.startswith("menu/agents.r2.") for key in self.core.entries))
        self.core.apply([{"op": "delete", "key": "layout/main"}], "fixture")
        self.agents.event("entries", {})
        self.assertIsNone(self.core.value("view/agents-r2"))
        self.core.apply([{"op": "set", "key": "view/agents-r99", "value": {"kind": "panel", "owner": "user"}}], "fixture")
        self.agents.event("entries", {})
        self.assertEqual(self.core.value("view/agents-r99")["owner"], "user")

    def test_cleanup_ignores_scalar_and_array_workspace_documents(self):
        self.core.apply([{"op": "set", "key": "doc/theme", "value": "fixture"},
                         {"op": "set", "key": "doc/list", "value": [1, 2]}], "fixture")
        self.agents.event("entries", {})
        Agents(self.core)
        self.assertEqual(self.core.value("doc/theme"), "fixture")
        self.assertEqual(self.core.value("doc/list"), [1, 2])

    def test_neutral_extension_has_no_launcher_or_runtime_settings(self):
        self.assertNotIn("agents.new", self.core.handlers)
        self.assertNotIn("agents.settings", self.core.handlers)
        self.assertNotIn("binding/agents.new", self.core.entries)
        self.assertEqual(self.native(), [])
        source = (EXT / "agents.py").read_text(encoding="utf-8")
        self.assertNotIn("pi_bridge", source)
        self.assertNotIn("pi1", source)
        self.assertNotIn("resource.spawn", source)

    def test_runtime_neutral_failure_and_retry_facts_remain_visible(self):
        self.core.add_agent()
        self.core.resources["r2"]["status"] = {"state": "error"}
        self.core.resources["r2"]["data"].update(failure={"message": "Other runtime failed"},
            retry={"active": False, "attempt": 3, "max_attempts": 3, "success": False})
        self.agents.event("resource", {"id": "r2"})
        rows = self.core.live["agents-r2"]["items"]
        self.assertTrue(any(row.get("style") == "error" and "Other runtime failed" in row.get("text", "") for row in rows))
        self.assertTrue(any("3/3" in row.get("text", "") for row in rows))

    def test_other_runtime_panel_and_only_declared_capabilities(self):
        self.core.add_agent()
        self.core.providers["other"]["capabilities"] = {"agent.abort": {}}
        self.core.resources["r2"]["data"] = {"custom": "native other runtime"}
        self.agents.event("resource", {"id": "r2"})
        self.assertEqual(self.core.value("menu/agents.r2.abort")["when"],
                         {"resource": "r2", "resource_kind": "agent", "menu.agent_working": True})
        self.assertIsNone(self.core.value("menu/agents.r2.prompt"))
        self.assertIsNone(self.core.value("menu/agents.r2.answer"))
        result = self.command("show", resource="r2")
        self.assertEqual(result["view"], "agents-r2")
        self.assertIn("native other runtime", json.dumps(self.core.live["agents-r2"]))
        with self.assertRaises(VqroError) as failure:
            self.command("prompt", resource="r2", text="must not send")
        self.assertEqual(failure.exception.kind, "unsupported")
        self.assertEqual(self.native(), [])
        self.command("abort", resource="r2")
        self.assertEqual(self.native()[-1][1]["op"], "agent.abort")

    def test_provider_capability_change_prunes_actions_without_resource_change(self):
        self.core.add_agent()
        self.agents.event("resource", {})
        self.core.providers["other"]["capabilities"] = {"agent.abort": {}}
        self.agents.event("provider", {"name": "other"})
        self.assertIsNone(self.core.value("menu/agents.r2.prompt"))
        self.assertEqual(self.core.value("menu/agents.r2.abort")["when"]["menu.agent_working"], True)

    def test_missing_provider_declarations_offer_no_native_actions(self):
        self.core.add_agent()
        self.core.providers.clear()
        self.agents.event("resource", {})
        self.assertTrue(all(self.core.value("menu/agents.r2."+op) is None for op in EFFECTS))
        self.assertIsNotNone(self.core.value("view/agents-r2"))

    def test_optional_provider_output_is_readonly_and_bounded(self):
        self.core.add_agent()
        self.core.live["agent-r2"] = {"items": [{"text": "other native transcript", "command": "not.allowed"}]}
        self.agents.event("resource", {})
        panel = self.core.live["agents-r2"]
        self.assertNotIn("other native transcript", json.dumps(panel), "native output must not be copied")
        reference = next(row for row in panel["items"] if row.get("type") == "view")
        self.assertEqual(reference["view"], "agent-r2")
        self.assertTrue(reference["readonly"])
        self.assertIn("embedded_views", panel["requires"])
        before = json.dumps(panel)
        self.core.live["agent-r2"] = {"items": [{"text": "x"*1024} for _ in range(100)]}
        self.agents.event("view.content", {"view": "agent-r2"})
        self.assertEqual(json.dumps(self.core.live["agents-r2"]), before, "transcript changes must not republish a mirror")
        self.assertLessEqual(len(json.dumps(self.core.live["agents-r2"]).encode()), 32768)

    def test_all_native_effects_and_truthful_notifications(self):
        self.core.add_agent()
        self.agents.event('resource', {'id':'r2'})  # an actual pane has a persisted binding
        self.core.calls.clear()
        for op in ("prompt", "steer", "follow_up"):
            result = self.command(op, context={"view": "agents-r2"}, text="explicit text")
            self.assertEqual(result["outcome"], "accepted")
            self.assertIn("acceptance is not settlement", self.core.notices[-1][0])
        for op in ("abort", "clear_queue"):
            self.command(op, resource="r2")
        self.assertEqual([p["op"] for _, p in self.native()], ["agent."+op for op in ("prompt", "steer", "follow_up", "abort", "clear_queue")])
        self.assertEqual(self.native()[-2][1]["args"], {})

    def test_invalid_context_empty_prompt_and_unavailable_agent_send_nothing(self):
        for args in ({}, {"context": {"view": "settings"}}, {"resource": "r2", "text": ""}):
            with self.assertRaises(VqroError):
                self.command("prompt", **args)
        self.core.add_agent()
        self.core.resources["r2"]["available"] = False
        with self.assertRaises(VqroError):
            self.command("abort", resource="r2")
        self.assertEqual(self.native(), [])

    def test_uncertain_effect_is_not_retried(self):
        self.core.add_agent()
        self.core.fail_effect = "indeterminate"
        with self.assertRaises(VqroError):
            self.command("prompt", resource="r2", text="one attempt")
        self.assertEqual(len(self.native()), 1)
        self.assertIn("no automatic retry", self.core.notices[-1][0])

    def test_request_picker_answers_all_native_kinds_and_cancellation(self):
        self.core.add_agent()
        for kind, answer in [("confirm", {"value": False}), ("select", {"value": "B"}),
                             ("input", {"text": ""}), ("editor", {"text": "line1\nline2"})]:
            self.core.resources["r2"]["data"]["requests"] = [{"id": "q", "kind": kind,
                "prompt": "Question\x1b]evil\x07", "data": {"message": "Full body", "options": ["A", "B"]}}]
            popup = self.command("answer", resource="r2")
            self.assertEqual(popup["client"]["popup"]["view"], "agents-requests-r2")
            self.assertNotIn("\x1b", self.core.live["agents-requests-r2"]["items"][0]["text"])
            result = self.command("answer", resource="r2", request="q", **answer)
            self.assertEqual(result["outcome"], "dispatched")
            self.assertIn("no runtime acknowledgement", self.core.notices[-1][0])
            native = self.native()[-1][1]["args"]
            self.assertEqual(native.get("confirmed", native.get("value")), answer.get("value", answer.get("text")))
        self.command("answer", resource="r2", request="q", cancelled=True)
        self.assertTrue(self.native()[-1][1]["args"]["cancelled"])

    def test_stale_or_invalid_answer_is_rejected_without_native_send(self):
        self.core.add_agent()
        self.core.resources["r2"]["data"]["requests"] = [{"id": "q", "kind": "confirm", "prompt": "?", "data": {}}]
        for args in ({"request": "old", "value": True}, {"request": "q", "value": "true"}):
            with self.assertRaises(VqroError):
                self.command("answer", resource="r2", **args)
        self.assertEqual(self.native(), [])

    def test_resource_updates_publish_only_changed_agent_panels(self):
        self.core.add_agent()
        self.core.resources["r1"] = {"id": "r1", "kind": "terminal", "state": "live", "name": "Bridge"}
        self.core.resources["r4"] = dict(self.core.resources["r2"], id="r4", host="r3")
        self.agents.event("resource", {})
        with mock.patch.object(self.core, "publish", wraps=self.core.publish) as published:
            self.core.resources["r2"]["status"] = {"state": "working"}
            self.agents.event("resource", {"id": "r2"})
            self.assertEqual([call.args[0] for call in published.call_args_list], ["agents-r2"])
            published.reset_mock()
            for _ in range(20):
                self.agents.event("resource", {"id": "r1"})
            self.assertFalse(published.called, "unchanged terminal status cannot republish every agent")

    def test_resource_status_updates_do_not_churn_contributions(self):
        self.core.add_agent()
        self.agents.event("resource", {"id": "r2"})
        count = len(self.core.transactions)
        for _ in range(10):
            self.agents.event("resource", {"id": "r2"})
        self.assertEqual(len(self.core.transactions), count)
        self.core.resources.clear()
        self.agents.event("resource.removed", {"id": "r2"})
        self.assertIsNone(self.core.value("menu/agents.r2.prompt"))

    def test_activation_removes_moved_launcher_contributions_not_foreign_entries(self):
        core = FakeCore()
        core.entries = {"binding/agents.new": {"version": 1, "value": {"owner": "agents", "key": "a"}},
                        "menu/pi.new": {"version": 1, "value": {"owner": "pi", "command": "pi.new"}}}
        core.add_agent()
        Agents(core)
        self.assertIsNone(core.value("binding/agents.new"))
        self.assertEqual(core.value("menu/pi.new")["owner"], "pi")
        self.assertIsNone(core.value("menu/agents.r2.prompt"), "typing shortcuts no longer appear on right-click")

    def test_activation_keeps_referenced_panels_before_inventory_returns(self):
        core = FakeCore()
        core.entries["view/agents-r2"] = {"version": 1, "value": {"owner": "agents", "kind": "panel", "items": []}}
        core.entries["layout/main"] = {"version": 1, "value": {"view": "agents-r2"}}
        controller = Agents(core)
        self.assertIsNotNone(core.value("view/agents-r2"))
        self.assertIn("no longer connected", json.dumps(core.live["agents-r2"]))
        controller.event("resource.removed", {"id": "r2"})
        self.assertIsNotNone(core.value("view/agents-r2"))

    def test_bridge_terminal_is_an_explicit_action_and_unavailable_agents_can_be_inspected(self):
        self.core.add_agent()
        self.core.resources["r1"] = {"id": "r1", "kind": "terminal", "name": "Other bridge", "state": "live"}
        self.core.resources["r2"]["available"] = False
        self.command("show", resource="r2")
        panel = self.core.live["agents-r2"]
        bridge = next(row for row in panel["items"] if row.get("text") == "Bridge terminal")
        self.assertEqual((bridge["command"], bridge["args"]), ("tabs.show", {"resource": "r1"}))
        self.assertIn("unavailable", json.dumps(panel))
        with self.assertRaises(VqroError):
            self.command("prompt", resource="r2", text="not sent")

    def test_prefix_p_prompts_the_focused_agent_pane_only(self):
        binding = self.core.value("binding/agents.prompt")
        self.assertEqual((binding["key"], binding["command"], binding["when"]), ("p", "agents.prompt", {"resource_kind": "agent"}))
        self.assertTrue(binding["input"], "asks for the text first")
        self.core.add_agent()
        self.agents.event("resource", {"id": "r2"})
        self.assertEqual(self.core.value("view/agents-r2")["resource"], "r2", "the pane names its agent, so resource_kind is agent")
        # What the client sends for the binding: the pane context plus the typed text.
        self.command("prompt", context={"view": "agents-r2", "resource": "r2", "resource_kind": "agent"}, text="exactly this")
        self.assertEqual(self.native()[-1][1], {"resource": "r2", "op": "agent.prompt", "args": {"message": "exactly this"}})

    def declare_settings(self):
        self.core.add_agent()
        self.core.providers["other"]["capabilities"].update({"agent.command": {}, "agent.configure": {}})
        self.core.resources["r2"]["data"]["agent"] = {"v": 0,
            "config": [{"id": "model", "label": "Model", "category": "model", "type": "select", "value": "p/a", "rev": 3,
                        "choices": [{"value": "p/a", "label": "A"}, {"value": "p/b", "label": "B"}]},
                       {"id": "auto", "label": "Auto", "type": "boolean", "value": True, "rev": 1}],
            "commands": [{"name": "compact", "description": "Compact it", "input": {"hint": "Instructions"}}, {"name": "new_session"}]}
        self.agents.event("resource", {"id": "r2"})

    def test_agent_settings_popup_configure_and_command_use_only_declared_rows(self):
        self.declare_settings()
        menu = self.core.value("menu/agents.r2.settings")
        self.assertEqual((menu["command"], menu["when"]), ("agents.config", {"resource": "r2", "resource_kind": "agent", "live": True}))
        self.assertEqual(self.core.live["agents-r2"]["items"][0]["command"], "agents.config", "panel row opens it too")
        self.command("list")
        row = self.core.live["agents-list"]["items"][0]
        self.assertIn({"label": "Agent settings…", "command": "agents.config", "args": {"resource": "r2", "selected_resource": "r2"}}, row["menu"])
        popup = self.command("config", context={"view": "agents-r2"})
        panel = self.core.live[popup["client"]["popup"]["view"]]
        model = next(r for r in panel["items"] if r.get("type") == "select" and r["text"] == "Model")
        self.assertEqual((model["value"], [o["value"] for o in model["options"]]), ("p/a", ["p/a", "p/b"]))
        self.assertEqual(model["args"], {"resource": "r2", "id": "model", "rev": 3, "selected_resource": "r2"}, "a stale popup choice is rejected, not applied")
        compact = next(r for r in panel["items"] if r.get("text") == "/compact")
        self.assertEqual((compact["command"], compact["input"]), ("agents.command", "Instructions"))

        self.command("configure", **model["args"], value="p/b")
        self.command("configure", resource="r2", id="auto", value=False)
        run = self.core.handlers["agents.command"]
        run({"resource": "r2", "name": "compact", "text": "keep tests"})
        run({"resource": "r2", "name": "new_session", "text": "ignored: no input declared"})
        self.assertEqual([p["args"] for _, p in self.native()], [
            {"v": 0, "id": "model", "value": "p/b", "rev": 3}, {"v": 0, "id": "auto", "value": False},
            {"v": 0, "name": "compact", "args": "keep tests"}, {"v": 0, "name": "new_session"}])
        self.assertIn("has not confirmed", self.core.notices[-3][0], "accepted is not reported as applied")

        for args in ({"id": "model", "value": "p/zzz"}, {"id": "temperature", "value": 1}, {"id": "auto", "value": "yes"}):
            with self.assertRaises(VqroError):
                self.command("configure", resource="r2", **args)
        with self.assertRaises(VqroError):
            run({"resource": "r2", "name": "rm"})
        self.assertEqual(len(self.native()), 4, "undeclared requests send nothing")

    def test_model_choices_group_by_declared_provider_and_report_native_availability(self):
        self.declare_settings()
        entry = self.core.resources['r2']['data']['agent']['config'][0]
        entry.update(choice_status='switchable_now', description='Switchable now. Missing models may need Accounts → Sign in… or Restart agent….',
                     choices=[{'value': 'p/a', 'label': 'A', 'group': 'Anthropic'},
                              {'value': 'q/luna', 'label': 'Luna', 'group': 'OpenAI'},
                              {'value': 'p/b', 'label': 'B', 'group': 'Anthropic'}])
        popup = self.command('config', resource='r2')
        rows = self.core.live[popup['client']['popup']['view']]['items']
        models = [r for r in rows if r.get('command') == 'agents.configure' and r['args']['id'] == 'model']
        self.assertEqual([r['text'] for r in models], ['Model · Anthropic', 'Model · OpenAI'])
        self.assertEqual([[o['value'] for o in r['options']] for r in models], [['p/a', 'p/b'], ['q/luna']])
        self.assertTrue(all(o['label'].endswith(' — Can select') for r in models for o in r['options']))
        self.assertTrue(all(r['args']['resource'] == 'r2' and r['args']['rev'] == 3 for r in models))
        details = next(row for row in rows if row.get('text') == 'Details')
        self.assertFalse(details['expanded'])
        self.assertIn('Accounts', str(details['children']))
        self.assertIn('Restart agent…', str(details['children']))
        self.command('configure', **models[-1]['args'], value='q/luna')
        self.assertEqual(self.native()[-1][1]['args']['value'], 'q/luna')

    def test_named_account_choices_warn_instead_of_claiming_switchable_now(self):
        self.declare_settings()
        entry = self.core.resources['r2']['data']['agent']['config'][0]
        entry.update(choice_status='switchable_now', description='Use New Pi agent… with another runtime.',
                     choices=[{'value': 'p/a', 'label': 'A', 'group': 'Named account'},
                              {'value': 'other/luna', 'label': 'Luna', 'group': 'Other', 'status': 'not_usable_with_account'}])
        popup = self.command('config', resource='r2')
        rows = self.core.live[popup['client']['popup']['view']]['items']
        self.assertFalse(any(o['value'] == 'other/luna' for row in rows for o in row.get('options', [])))
        blocked = next(row for row in rows if row.get('text') == 'Luna — Needs another account')
        self.assertNotIn('command', blocked)
        details = next(row for row in rows if row.get('text') == 'Details')
        self.assertFalse(details['expanded'])
        self.assertIn('New Pi agent…', str(details['children']))

    def test_current_unoffered_model_is_named_but_never_selectable(self):
        self.declare_settings()
        entry = self.core.resources['r2']['data']['agent']['config'][0]
        entry.update(value='old/only-current', value_label='Old provider · Original model', choice_status='switchable_now',
                     choices=[{'value': 'p/new', 'label': 'New', 'group': 'Provider'}])
        popup = self.command('config', resource='r2')
        rows = self.core.live[popup['client']['popup']['view']]['items']
        current = next(row for row in rows if row.get('type') == 'text' and 'Original model' in row.get('text', ''))
        self.assertIn('current', current['text'])
        self.assertIn('not offered', current['text'])
        self.assertNotIn('command', current)
        self.assertFalse(any(o['value'] == 'old/only-current' for row in rows for o in row.get('options', [])))

    def test_prefix_shift_p_opens_agent_settings_on_agent_panes(self):
        binding = self.core.value("binding/agents.config")
        self.assertEqual((binding["key"], binding["command"], binding["when"]), ("P", "agents.config", {"resource_kind": "agent"}))
        self.declare_settings()
        # What the client sends for the binding on an agent pane: the pane context.
        popup = self.core.handlers["agents.config"]({"context": {"view": "agents-r2", "resource": "r2", "resource_kind": "agent"}})
        self.assertEqual(popup["client"]["popup"]["view"], "agents-settings-r2")

    def test_agents_without_declarations_show_no_settings(self):
        self.core.add_agent()
        self.agents.event("resource", {"id": "r2"})
        self.assertIsNone(self.core.value("menu/agents.r2.settings"))
        self.assertNotIn("agents.config", json.dumps(self.core.live["agents-r2"]))
        with self.assertRaises(VqroError):
            self.command("config", resource="r2")
        # Declared rows without the provider capability are not offered either.
        self.core.resources["r2"]["data"]["agent"] = {"v": 0, "commands": [{"name": "x"}]}
        self.agents.event("resource", {"id": "r2"})
        self.assertIsNone(self.core.value("menu/agents.r2.settings"))

    def test_a_stale_copy_never_overwrites_the_embedded_native_view(self):
        # e2e-agents-ui flake: agents.show published the panel from its older snapshot (no views yet)
        # after the event path had published the embedded view; nothing republished it afterwards.
        self.core.add_agent()
        self.core.resources["r2"]["data"]["views"] = []  # the bridge's first facts: no view declared yet
        stale = copy.deepcopy(self.core.resources["r2"])
        self.core.resources["r2"]["data"]["views"] = ["agent-r2"]
        self.core.live["agent-r2"] = {"items": [{"text": "Ready for a prompt"}]}
        self.agents.publish_panel(self.core.resources["r2"])
        self.agents.publish_panel(stale)
        rows = self.core.live["agents-r2"]["items"]
        self.assertTrue(any(row.get("type") == "view" and row.get("view") == "agent-r2" for row in rows), rows)

    def test_activation_names_the_agent_of_kept_panels(self):
        core = FakeCore()
        core.entries["view/agents-r2"] = {"version": 1, "value": {"owner": "agents", "kind": "panel", "items": []}}
        core.entries["layout/main"] = {"version": 1, "value": {"view": "agents-r2"}}
        Agents(core)
        self.assertEqual(core.value("view/agents-r2")["resource"], "r2")

    def stoppable(self):
        self.core.add_agent()
        self.core.resources["r1"] = {"id": "r1", "kind": "terminal", "name": "Other bridge", "state": "live",
                                     "argv": ["python3", "launch.py"], "provider": "herdr"}
        self.core.providers["herdr"] = {"name": "herdr", "capabilities": {"terminal.kill": {}}}
        self.agents.event("resource", {"id": "r2"})

    def test_every_popup_view_exists_before_the_click_and_opening_it_writes_nothing(self):
        """The e2e-agents-ui flake (vqro-lead's gate on 27c477e): the requests popup's view used to be written by the
        click itself, and a client that read the reply before that entry's event dropped the popup ("popup: no view")."""
        self.core.add_agent()
        self.core.resources["r2"]["data"]["requests"] = [{"id": "q1", "kind": "confirm", "prompt": "Run it?", "data": {}}]
        self.agents.event("resource", {"id": "r2"})
        for popup in ("stop", "requests", "settings", "send"):
            self.assertIsNotNone(self.core.value(f"view/agents-{popup}-r2"), popup)
        before = len(self.core.transactions)
        reply = self.command("answer", resource="r2")
        self.assertEqual(reply["client"]["popup"]["view"], "agents-requests-r2")
        self.assertEqual(len(self.core.transactions), before, "opening the popup writes no workspace state")

    def test_stop_asks_first_then_kills_only_the_host_terminal_and_reports_the_outcome(self):
        self.stoppable()
        self.assertEqual(self.core.value("menu/agents.r2.stop")["when"], {"resource": "r2", "resource_kind": "agent", "live": True})
        self.assertIsNotNone(self.core.value("view/agents-stop-r2"), "popup declared with the agent, not on click")
        before = len(self.core.transactions)
        popup = self.command("stop", context={"view": "agents-r2"})
        self.assertEqual(popup["client"]["popup"]["view"], "agents-stop-r2")
        self.assertEqual(self.native(), [], "nothing killed before confirmation")
        self.assertEqual(len(self.core.transactions), before, "asking writes no workspace state")
        content = json.dumps(self.core.live["agents-stop-r2"])
        self.assertIn("terminal r1", content)
        self.assertIn("runtime process", content)
        confirm = next(row for row in self.core.live["agents-stop-r2"]["items"] if row.get("command") == "agents.stop")
        result = self.command("stop", **confirm["args"])
        self.assertEqual(self.native(), [("resource.kill", {"resource": "r1"})])
        self.assertEqual(result["client"], {"close": True})
        self.assertIn("kill accepted", self.core.notices[-1][0])

    def test_auto_stop_kills_host_without_popup_when_graceful_is_undeclared(self):
        self.stoppable()
        self.core.resources["r2"]["data"]["agent"] = {"caps": {"host": {"endpoints": "one"}}}
        provider = self.core.resources["r2"]["provider"]
        self.core.providers[provider].update(role="runtime", host="r1")
        result = self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertEqual(result["outcome"], "accepted")
        self.assertEqual(self.native(), [("resource.kill", {"resource": "r1"})])
        self.assertNotIn("agents-stop-r2", self.core.live)

    def test_stop_refuses_a_changed_or_ended_host_and_explains_hostless_agents(self):
        self.stoppable()
        with self.assertRaises(VqroError) as caught:
            self.command("stop", resource="r2", how="host_kill", host="r9", serves=["r2"], confirm=True)
        self.assertEqual(caught.exception.kind, "conflict")
        self.core.resources["r1"]["state"] = "finished"
        with self.assertRaises(VqroError) as caught:
            self.command("stop", resource="r2", how="host_kill", host="r1", serves=["r2"], confirm=True)
        self.assertIn("already ended", str(caught.exception))
        del self.core.resources["r2"]["host"]
        with self.assertRaises(VqroError) as caught:
            self.command("stop", resource="r2")
        self.assertEqual(caught.exception.kind, "unsupported")
        self.assertIn("can't be stopped from vqro", str(caught.exception))
        self.assertIn("(", self.core.notices[-1][0])
        self.assertEqual(self.native(), [])

    def test_agents_list_rows_offer_stop_and_forget_only_when_unavailable(self):
        self.stoppable()
        self.command("list")
        row = next(row for row in self.core.live["agents-list"]["items"] if row.get("args", {}).get("resource") == "r2")
        self.assertIn({"label": "Stop agent…", "command": "agents.stop", "args": {"resource": "r2", "selected_resource": "r2"}}, row["menu"])
        self.assertNotIn("agents.forget", json.dumps(row["menu"]))
        self.core.resources["r2"]["available"] = False
        self.command("list")
        row = next(row for row in self.core.live["agents-list"]["items"] if row.get("args", {}).get("resource") == "r2")
        self.assertIn({"label": "Forget agent", "command": "agents.forget", "args": {"resource": "r2", "selected_resource": "r2"}}, row["menu"])
        self.assertEqual(row["badges"], [{"text": "unknown", "style": "warn"}])
        del self.core.resources["r2"]["host"]  # no bridge terminal: Stop is not offered, Forget still is
        self.command("list")
        row = next(row for row in self.core.live["agents-list"]["items"] if row.get("args", {}).get("resource") == "r2")
        self.assertEqual([item["label"] for item in row["menu"]], ["Show", "Forget agent"])

    def test_disconnected_agents_say_unknown_since_or_that_their_bridge_is_dead(self):
        self.stoppable()
        self.core.resources["r2"]["available"] = False
        self.core.providers["other"].update(connected=False, since=1_800_000_000_000)
        self.agents.event("provider", {"name": "other"})
        text = self.core.live["agents-r2"]["items"][0]["text"]
        self.assertIn("state unknown since ", text)
        self.assertIn("its bridge (terminal r1, still running) disconnected", text)
        self.assertIn("keeps it until it reconnects", text)
        self.assertEqual(self.core.value("menu/agents.r2.forget")["command"], "agents.forget")
        self.core.resources["r1"]["state"] = "finished"
        self.agents.event("resource", {"id": "r1"})
        self.assertIn("can't reconnect", self.core.live["agents-r2"]["items"][0]["text"])

    def test_forget_is_explicit_and_only_for_unavailable_agents(self):
        self.stoppable()
        with self.assertRaises(VqroError) as caught:
            self.command("forget", resource="r2")
        self.assertIn("is connected", str(caught.exception))
        self.assertEqual(self.native(), [])
        self.core.resources["r2"]["available"] = False
        result = self.command("forget", context={"view": "agents-r2"})
        self.assertEqual(self.native(), [("resource.forget_cached", {"resource": "r2"})])
        self.assertEqual(result["client"], {"close": True})
        self.assertIn("nothing was sent", self.core.notices[-1][0])

    def test_palette_template_targets_focused_agent(self):
        self.core.add_agent()
        self.core.resources["r4"] = dict(self.core.resources["r2"], id="r4")
        self.agents.event("resource", {})
        self.assertIsNone(self.core.value("menu/agents.r2.prompt"))
        template = self.core.value("binding/agents.prompt")
        self.command("prompt", **dict(template.get("args", {}), context={"view": "agents-r4"}, text="focused"))
        self.assertEqual(self.native()[-1][1]["resource"], "r4")


class AgentV0Tests(unittest.TestCase):
    """A runtime declaring agent standard v0 ops is driven with them; legacy runtimes keep legacy ops."""

    def setUp(self):
        self.core = FakeCore()
        self.core.providers["v0"] = {"name": "v0", "capabilities": {
            "agent": {"v": 0}, "agent.send": {"modes": {"start": {}, "settle": {}, "admit": {}}},
            "agent.interrupt": {}, "agent.queue": {}, "agent.respond": {}, "agent.stop": {}}}
        self.agents = Agents(self.core)
        self.core.add_agent()
        self.core.resources["r2"].update({"provider": "v0", "host": None, "data": {"agent": {
            "v": 0, "state": "idle", "lifecycle": "live", "epoch": "e7", "caps": {
                "rev": 3, "agent.send": {"modes": {"start": {"busy": "reject"}, "settle": {"point": "would_stop"},
                                                     "admit": {}}},
                "agent.queue": {"actions": ["list", "clear"]}, "agent.stop": {"covers": ["foreground", "queued"]},
                "agent.interrupt": {}, "agent.respond": {"methods": ["confirm", "permission", "text", "form"]}},
            "requests": [{"request": "q1", "revision": 2, "method": "confirm", "title": "Run it?",
                          "params": {"message": "rm -rf build/ and rebuild"}},
                         {"request": "q2", "revision": 1, "method": "permission", "title": "Push?", "params": {},
                          "choices": [{"id": "allow_once", "label": "Allow"}, {"id": "reject_once", "label": "Reject"}]},
                         {"request": "q3", "revision": 1, "method": "form", "title": "Details", "incomplete": ["params"]},
                         {"request": "q4", "revision": 1, "method": "text", "title": "Old", "status": "answered"}]}}})
        self.agents.event("resource", {"id": "r2"})

    def command(self, name, **args):
        return self.core.handlers["agents."+name](args)

    def native(self):
        return [(m, p) for m, p in self.core.calls if m.startswith("resource.")]

    def test_registered_agent_send_example_selects_one_declared_native_mode(self):
        args = copy.deepcopy(self.core.command_metadata['agents.send']['examples'][0]['args'])
        self.assertEqual(args['mode'], 'auto')
        self.core.handlers['agents.send'](args)
        sent = [p for m, p in self.native() if m == 'resource.invoke']
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['op'], 'agent.send')
        self.assertEqual(sent[0]['args']['mode'], 'start')
        self.assertIn(sent[0]['args']['mode'], self.agents.modes(self.core.resources[args['resource']]))
        self.assertEqual(sent[0]['args']['content'], [{'type': 'text', 'text': 'Hello'}])

    def test_registered_literal_send_example_uses_the_declared_mode(self):
        args = copy.deepcopy(self.core.command_metadata['agents.send']['examples'][1]['args'])
        self.assertEqual(args['mode'], 'settle')
        self.assertIn(args['mode'], self.agents.modes(self.core.resources[args['resource']]),
                      'the conditional Pi example is used only for a declared recipient mode')
        self.core.handlers['agents.send'](args)
        sent = [p for m, p in self.native() if m == 'resource.invoke']
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['op'], 'agent.send')
        self.assertEqual(sent[0]['args']['content'], [{'type': 'text', 'text': 'Hello'}])
        self.assertEqual(sent[0]['args']['mode'], args['mode'], 'explicit example mode is never silently rewritten')

    def test_idle_prompt_sends_start_with_typed_content_and_steer_is_absent_when_undeclared(self):
        self.command("prompt", context={"view": "agents-r2"}, text="go")
        (method, params), = self.native()
        self.assertEqual((method, params["op"]), ("resource.invoke", "agent.send"))
        args = params["args"]
        self.assertEqual((args["v"], args["caps_rev"], args["mode"]), (0, 3, "start"))
        self.assertEqual(args["content"], [{"type": "text", "text": "go"}], "always an array of typed blocks")
        self.assertTrue(args["delivery"].startswith("d:"))
        self.assertEqual(args["origin"], {"kind": "owner"}, "the core-bound owner principal is not proof of a human")
        self.assertIsNone(self.core.value("menu/agents.r2.steer"), "boundary is not declared")
        self.assertIsNone(self.core.value("menu/agents.r2.send"), "typing remains in the pane, keys and command list")
        self.command("follow_up", resource="r2", text="later")
        self.assertEqual(self.native()[-1][1]["args"]["mode"], "settle")

    def test_busy_prompt_offers_only_declared_modes_and_sends_nothing_until_chosen(self):
        self.core.resources["r2"]["data"]["agent"]["state"] = "running"
        popup = self.command("prompt", context={"view": "agents-r2"}, text="careful")
        self.assertEqual(popup["client"]["popup"]["view"], "agents-send-r2")
        self.assertEqual(self.native(), [], "no silent fallback to another mode")
        rows = [row for row in self.core.live["agents-send-r2"]["items"] if row.get("command") == "agents.send"]
        self.assertEqual([row["args"]["mode"] for row in rows], ["start", "settle", "admit"])
        self.assertEqual(rows[2]["description"], "The agent decides when to read it.")
        self.command("send", **rows[1]["args"])
        sent = self.native()[-1][1]["args"]
        self.assertEqual((sent["mode"], sent["content"]), ("settle", [{"type": "text", "text": "careful"}]))
        with self.assertRaises(VqroError) as caught:
            self.command("send", resource="r2", mode="boundary", text="x")
        self.assertEqual(caught.exception.kind, "unsupported")
        self.assertEqual(len(self.native()), 1)

    def test_native_queue_menus_pin_popup_target_but_follow_inline_binding(self):
        for rid in ('r8', 'r9'):
            self.core.resources[rid] = copy.deepcopy(self.core.resources['r2'])
            self.core.resources[rid]['id'] = rid
            self.core.resources[rid]['data']['agent']['queue'] = [{'mode': 'settle', 'preview': rid}]
            self.agents.event('resource', {'id': rid})
        self.command('bind', view='agents-list', resource='r8')
        items = self.agents.gear_panel(self.core.resources['r8'])['items']
        delivery = next(row for row in items if row.get('id') == 'delivery-details')
        self.assertFalse(delivery['expanded'])
        self.assertFalse(any(row.get('id') == 'queue' for row in items))
        queue = next(row for row in delivery['children'] if row.get('id') == 'queue')
        action = queue['menu'][0]
        context = {'view': 'agents-list', 'panel': 'agents-list', 'panel_view': 'agents-list',
                   'resource': 'r8', 'resource_kind': 'agent'}
        self.command('bind', view='agents-list', resource='r9')
        self.core.calls.clear()
        self.core.handlers[action['command']](dict(action['args'], context=context))
        self.assertEqual(action['args']['selected_resource'], 'r8')
        self.assertEqual([params['resource'] for method, params in self.native() if method == 'resource.invoke'], ['r8'])
        summary = next(row for row in self.agents.bottom_rows(self.core.resources['r8']) if row.get('id') == 'send-native-queue')
        inline = summary['menu'][0]
        self.assertNotIn('selected_resource', inline['args'])
        self.core.calls.clear()
        self.core.handlers[inline['command']](dict(inline['args'], context=context))
        self.assertEqual([params['resource'] for method, params in self.native() if method == 'resource.invoke'], ['r9'])

    def test_interrupt_and_queue_clear_use_v0_ops(self):
        self.command("abort", resource="r2")
        self.command("clear_queue", resource="r2")
        self.assertEqual([(p["op"], p["args"]) for _, p in self.native()],
                         [("agent.interrupt", {"v": 0, "caps_rev": 3}),
                          ("agent.queue", {"v": 0, "caps_rev": 3, "action": "clear", "epoch": "e7"})])

    def test_respond_carries_epoch_and_revision_and_incomplete_requests_only_cancel(self):
        self.command("answer", resource="r2")
        items = self.core.live["agents-requests-r2"]["items"]
        self.assertTrue(any("can't be approved" in row.get("text", "") for row in items))
        shown = {(row["args"]["request"], bool(row["args"].get("cancelled"))): row["args"] for row in items if row.get("command")}
        self.assertEqual(shown[("q1", False)], {"resource": "r2", "request": "q1", "epoch": "e7", "revision": 2, "selected_resource": "r2"})
        self.command("answer", **shown[("q1", False)], value=True)
        self.command("answer", **shown[("q2", False)], value="allow_once")
        self.command("answer", **shown[("q3", True)])
        with self.assertRaises(VqroError) as caught:
            self.command("answer", resource="r2", request="q1", value=True)
        self.assertEqual(caught.exception.kind, "invalid", "missing epoch/revision is malformed, not evidence of a stale selection")
        self.assertEqual([p["args"] for _, p in self.native()], [
            {"v": 0, "request": "q1", "response": {"value": True}, "revision": 2, "epoch": "e7"},
            {"v": 0, "request": "q2", "response": {"choice": "allow_once"}, "revision": 1, "epoch": "e7"},
            {"v": 0, "request": "q3", "response": {"action": "cancel"}, "revision": 1, "epoch": "e7"}])
        self.assertNotIn("Old", json.dumps(items), "only pending requests are offered")
        for bad in ({"request": "q4", "text": "late"}, {"request": "q3", "value": True}, {"request": "q2", "value": "always"}, {"request": "gone", "value": True}):
            with self.assertRaises(VqroError):
                self.command("answer", resource="r2", epoch="e7", revision=1, **bad)
        self.assertEqual(len(self.native()), 3)

    def test_stop_confirmation_never_retargets_after_origin_pane_rebind(self):
        for marker in (True, False):
            with self.subTest(popup_marker=marker):
                self.setUp()
                self.core.resources['r8'] = copy.deepcopy(self.core.resources['r2'])
                self.core.resources['r8']['id'] = 'r8'  # same revision/coverage, different identity
                self.agents.event('resource', {'id': 'r8'})
                origin = {'view': 'agents-r2', 'resource': 'r2', 'resource_kind': 'agent'}
                popup = self.command('stop', resource='r2', context=origin)['client']['popup']['view']
                button = next(row for row in self.core.live[popup]['items'] if row.get('command') == 'agents.stop')
                self.command('bind', view='agents-r2', resource='r8')
                context = dict(origin, **({'panel_view': popup, 'panel': popup} if marker else {}))
                self.core.calls.clear()
                if marker:
                    self.command('stop', **dict(button['args'], context=context))
                    self.assertEqual([params['resource'] for method, params in self.native() if method == 'resource.invoke'], ['r2'])
                else:
                    unmarked = dict(button['args'])
                    unmarked.pop('selected_resource', None)
                    with self.assertRaisesRegex(VqroError, 'identity'):
                        self.command('stop', **dict(unmarked, context=context))
                    self.assertFalse(self.native())

    def test_resource_pinned_dialog_choices_keep_target_with_same_named_bound_origin(self):
        for dialog in ('send', 'requests', 'stop'):
            with self.subTest(dialog=dialog):
                self.setUp()
                for rid in ('r8', 'r9'):
                    self.core.resources[rid] = copy.deepcopy(self.core.resources['r2'])
                    self.core.resources[rid]['id'] = rid
                    self.agents.event('resource', {'id': rid})
                target = {'send': 'agents-send-r8', 'requests': 'agents-requests-r8', 'stop': 'agents-stop-r8'}[dialog]
                self.command('bind', view=target, resource='r9')
                if dialog == 'send':
                    self.agents.choose_mode(self.core.resources['r8'], 'private fake only')
                    command, extra = 'agents.send', {}
                elif dialog == 'requests':
                    self.command('answer', resource='r8', selected_resource='r8')
                    command, extra = 'agents.answer', {'value': True}
                else:
                    self.command('stop', resource='r8', selected_resource='r8')
                    command, extra = 'agents.stop', {}
                def rows(items):
                    for row in items:
                        yield row
                        yield from rows(row.get('children', []))
                button = next(row for row in rows(self.core.live[target]['items']) if row.get('command') == command)
                context = {'view': target, 'panel_view': target, 'resource': 'r9', 'resource_kind': 'agent'}
                self.core.calls.clear()
                self.core.handlers[command](dict(button['args'], context=context, **extra))
                self.assertEqual([params['resource'] for method, params in self.native() if method == 'resource.invoke'], ['r8'])

    def test_graceful_stop_is_offered_without_a_host_and_asks_first(self):
        popup = self.command("stop", resource="r2")
        self.assertEqual(self.native(), [])
        rows = [row for row in self.core.live[popup["client"]["popup"]["view"]]["items"] if row.get("command")]
        self.assertEqual([row["args"].get("how") for row in rows], ["graceful"], "no host terminal: no kill offered")
        self.assertIn("foreground, queued", json.dumps(self.core.live["agents-stop-r2"]))
        self.command("stop", **rows[0]["args"])
        self.assertEqual(self.native(), [("resource.invoke", {"resource": "r2", "op": "agent.stop",
                                                           "args": {"v": 0, "caps_rev": 3, "covers": ["foreground", "queued"]}})])
        self.assertIn("ended only when the runtime reports", self.core.notices[-1][0])

    def test_auto_stop_uses_current_graceful_declaration_without_popup(self):
        result = self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertEqual(result["outcome"], "accepted")
        self.assertEqual(self.native(), [("resource.invoke", {"resource": "r2", "op": "agent.stop",
                         "args": {"v": 0, "caps_rev": 3, "covers": ["foreground", "queued"]}})])
        self.assertNotIn("agents-stop-r2", self.core.live)

    def test_auto_stop_requires_confirmation_and_never_opens_popup(self):
        with self.assertRaises(VqroError) as caught:
            self.command("stop", resource="r2", how="auto")
        self.assertIn("not stopped:", str(caught.exception))
        self.assertEqual(self.native(), [])
        self.assertNotIn("agents-stop-r2", self.core.live)

    def test_auto_stop_graceful_failure_never_kills_or_replays(self):
        self.core.fail_effect = "unsupported"
        with self.assertRaises(VqroError) as caught:
            self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertIn("stop not confirmed:", str(caught.exception))
        self.assertEqual(len(self.native()), 1)
        self.assertEqual(self.native()[0][1]["op"], "agent.stop")
        self.assertNotIn("agents-stop-r2", self.core.live)

    def test_auto_stop_effect_rejection_and_transport_loss_are_distinct(self):
        call = self.core.call
        cases = [(VqroError("refused", "unavailable", data={"outcome": "rejected"}), "not stopped:"),
                 (VqroError("lost", "unavailable", data={"outcome": "indeterminate"}), "stop not confirmed:"),
                 (EOFError("connection closed"), "stop not confirmed:")]
        for error, prefix in cases:
            def fail(method, params):
                if method == "resource.invoke":
                    raise error
                return call(method, params)
            self.core.call = fail
            with self.assertRaises(VqroError) as caught:
                self.command("stop", resource="r2", how="auto", confirm=True)
            self.assertTrue(str(caught.exception).startswith(prefix), str(caught.exception))
        self.core.call = call

    def test_auto_stop_preserves_uncertain_result_and_wire_evidence(self):
        call = self.core.call
        result = {"outcome": "unknown", "effect": "e77", "backend": {"native": "lost"}}
        def uncertain(method, params):
            return result if method == "resource.invoke" else call(method, params)
        self.core.call = uncertain
        with self.assertRaises(VqroError) as caught:
            self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertEqual(caught.exception.data["effect"], "e77")
        self.assertEqual(caught.exception.data["backend"], result["backend"])
        wire = {"code": -32000, "data": {"effect": "e88", "outcome": "indeterminate"}}
        def failed(method, params):
            if method == "resource.invoke":
                raise VqroError("lost", "unavailable", data=wire["data"], wire_error=wire)
            return call(method, params)
        self.core.call = failed
        with self.assertRaises(VqroError) as caught:
            self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertEqual(caught.exception.data["effect"], "e88")
        self.assertEqual(caught.exception.wire_error, wire)

    def test_stop_notification_failure_does_not_change_accepted_effect(self):
        def failed(*args, **kwargs):
            raise VqroError("notification unavailable", "overloaded")
        self.agents.ext.notify = failed
        result = self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertEqual(result["outcome"], "accepted")
        self.assertEqual(result["effect"], "e1")
        self.assertEqual(len(self.native()), 1)

    def test_auto_stop_unknown_is_not_reported_as_not_stopped(self):
        self.core.fail_effect = "unknown"
        with self.assertRaises(VqroError) as caught:
            self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertIn("stop not confirmed:", str(caught.exception))
        self.assertNotIn("not stopped:", str(caught.exception))
        self.assertEqual(len(self.native()), 1)

    def test_auto_stop_without_graceful_or_host_reports_not_stopped(self):
        del self.core.resources["r2"]["data"]["agent"]["caps"]["agent.stop"]
        with self.assertRaises(VqroError) as caught:
            self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertIn("not stopped:", str(caught.exception))
        self.assertEqual(self.native(), [])
        self.assertNotIn("agents-stop-r2", self.core.live)

    def test_failed_turn_has_distinct_frame_and_list_state_without_error_text_inference(self):
        resource = self.core.resources['r2']
        facts = resource['data']['agent']
        facts['requests'] = []
        facts['completion'] = {'id': 'run-error', 'reason': 'error',
                               'error': {'message': '429 rate limit quota auth overload'},
                               'native': {'stopReason': 'error'}}
        self.command('list')
        self.assertEqual(self.core.live['agents-list']['items'][0]['description'], 'turn failed')
        frame = self.agents.frame(resource)
        self.assertEqual(frame['title_right'], '● turn failed')
        self.assertEqual(frame['title_right_style'], 'error')
        self.assertNotIn('rate limited', frame['title_right'])
        self.assertEqual(self.native(), [], 'rendering an error must never retry the turn')
        # Activity and lifecycle outrank the last completion; none of this changes admission state.
        for state, lifecycle, completion, expected in (
                ('running', 'live', facts['completion'], 'running'),
                ('idle', 'live', {'reason': 'end_turn', 'error': {'message': '429'}}, 'idle'),
                ('idle', 'live', {'reason': 'cancelled'}, 'idle'),
                ('idle', 'ended', facts['completion'], 'ended')):
            facts.update(state=state, lifecycle=lifecycle, completion=completion)
            self.agents.publish_list()
            self.assertEqual(self.core.live['agents-list']['items'][0]['description'], expected)
            self.assertEqual(self.agents.frame(resource)['title_right'], '● ' + expected)

    def test_list_status_uses_v0_lifecycle_and_state(self):
        self.command("list")
        row = self.core.live["agents-list"]["items"][0]
        self.assertEqual(row["description"], "idle")
        self.core.resources["r2"]["data"]["agent"]["lifecycle"] = "stopping"
        self.agents.event("resource", {"id": "r2"})
        self.assertEqual(self.core.live["agents-list"]["items"][0]["description"], "stopping")


class AgentV0ConsentTests(unittest.TestCase):
    """Consent is to what was shown (K3a review probes, spike-panel-2): a popup row never rebinds to newer facts,
    and nothing is inferred beyond the agent's own evidence. FakeCore records intent only; nothing native runs."""

    setUp, command, native = AgentV0Tests.setUp, AgentV0Tests.command, AgentV0Tests.native

    def facts(self):
        return self.core.resources["r2"]["data"]["agent"]

    def refused(self, kind, name, **args):
        with self.assertRaises(VqroError) as caught:
            self.command(name, **args)
        self.assertEqual(caught.exception.kind, kind)
        self.assertEqual(self.native(), [], "nothing sent")

    def row(self, view, **match):
        return copy.deepcopy(next(row for row in self.core.live[view]["items"] if row.get("command")
                                  and all(row["args"].get(k) == v for k, v in match.items())))

    def test_an_old_answer_is_not_rebound_to_a_revised_request(self):
        self.command("answer", resource="r2")
        row = self.row("agents-requests-r2", request="q1", cancelled=None)
        self.facts()["requests"][0].update(revision=3, title="Destroy a different resource?")
        self.refused("stale", "answer", **row["args"], value=True)
        self.assertIn("Destroy", json.dumps(self.core.live["agents-requests-r2"]), "the open popup shows the new question")

    def test_an_old_answer_is_not_rebound_to_a_new_epoch(self):
        self.command("answer", resource="r2")
        row = self.row("agents-requests-r2", request="q1", cancelled=None)
        self.facts()["epoch"] = "e8"
        self.refused("stale", "answer", **row["args"], value=True)
        cancel = self.row("agents-requests-r2", request="q2", cancelled=True)
        self.assertEqual(cancel["args"]["epoch"], "e8")

    def test_a_confirmed_graceful_stop_never_widens_its_coverage(self):
        self.command("stop", resource="r2")
        row = self.row("agents-stop-r2", how="graceful")
        self.facts()["caps"]["rev"] = 4
        self.facts()["caps"]["agent.stop"]["covers"].append("children")
        self.refused("stale", "stop", **row["args"])
        self.assertIn("children", json.dumps(self.core.live["agents-stop-r2"]), "re-shown with the new coverage")

    def test_a_mode_choice_keeps_the_caps_revision_it_was_shown(self):
        self.facts()["state"] = "running"
        self.command("prompt", resource="r2", text="go")
        row = self.row("agents-send-r2", mode="settle")
        self.assertEqual(row["args"]["caps_rev"], 3)
        self.facts()["caps"]["rev"] = 4
        self.facts()["caps"]["agent.send"]["modes"]["settle"]["point"] = "settled"
        self.refused("stale", "send", **row["args"])

    def host(self, owns=True):
        self.core.providers["term"] = {"capabilities": {"terminal.kill": {}}}
        self.core.resources["r1"] = {"id": "r1", "provider": "term", "kind": "terminal", "state": "live",
                                     "available": True, "argv": ["server"]}
        self.core.resources["r2"]["host"] = "r1"
        self.facts()["host"] = {"id": "h1", "provider": "term", "instance": "x", "incarnation": "i1", "kind": "terminal",
                                "resource": "r1", "owns_lifecycle": owns}

    def test_host_kill_is_reconfirmed_when_the_host_serves_a_new_agent(self):
        self.host()
        self.command("stop", resource="r2")
        row = self.row("agents-stop-r2", how="host_kill")
        self.assertEqual(row["args"]["serves"], ["r2"])
        self.core.resources["r3"] = dict(self.core.resources["r2"], id="r3", name="Not shown when consented")
        self.refused("conflict", "stop", **row["args"])
        self.assertIn("r3", json.dumps(self.core.live["agents-stop-r2"]), "the new agent is disclosed before any kill")

    def test_auto_stop_unavailable_without_rejection_evidence_is_indeterminate(self):
        self.core.fail_effect = "unavailable"
        with self.assertRaises(VqroError) as caught:
            self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertIn("stop not confirmed:", str(caught.exception))

    def test_capacity_requires_authenticated_exact_launcher_host_binding(self):
        self.host()
        del self.facts()["caps"]["agent.stop"]
        self.facts()["caps"]["host"] = {"endpoints": "one"}
        for role, host in ((None, None), ("backend", "r1"), ("runtime", None),
                           ("runtime", "r99"), ("runtime", "r1-replacement")):
            self.core.providers["v0"].update(role=role, host=host)
            with self.assertRaises(VqroError) as caught:
                self.command("stop", resource="r2", how="auto", confirm=True)
            self.assertIn("not stopped: host may serve other agents", str(caught.exception))
        self.assertEqual(self.native(), [])
        self.core.providers["v0"].update(role="runtime", host="r1")
        # Runtime child/server identity is deliberately not the terminal incarnation binding.
        self.facts()["host"]["incarnation"] = "native-child-not-terminal"
        self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertEqual(self.native(), [("resource.kill", {"resource": "r1"})])

    def test_auto_stop_malformed_capacity_refuses_normally(self):
        self.host()
        del self.facts()["caps"]["agent.stop"]
        self.facts()["caps"]["host"] = "one"
        with self.assertRaises(VqroError) as caught:
            self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertIn("not stopped:", str(caught.exception))
        self.assertEqual(self.native(), [])

    def test_auto_stop_membership_change_never_opens_popup(self):
        self.host()
        del self.facts()["caps"]["agent.stop"]
        self.facts()["caps"]["host"] = {"endpoints": "one"}
        self.core.providers["v0"].update(role="runtime", host="r1")
        served = self.agents.served
        reads = []
        def interleaved(hid):
            reads.append(hid)
            if len(reads) == 3:
                self.core.resources["r3"] = dict(self.core.resources["r2"], id="r3")
            return served(hid)
        self.agents.served = interleaved
        with self.assertRaises(VqroError):
            self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertEqual(len(reads), 3)
        self.assertEqual(self.native(), [])
        self.assertNotIn("agents-stop-r2", self.core.live)

    def test_auto_stop_requires_published_single_endpoint_host(self):
        self.host()
        del self.facts()["caps"]["agent.stop"]
        for host_caps in ({}, {"endpoints": "many"}):
            self.facts()["caps"]["host"] = host_caps
            with self.assertRaises(VqroError) as caught:
                self.command("stop", resource="r2", how="auto", confirm=True)
            self.assertIn("not stopped: host may serve other agents or lacks a launcher-owned binding; use Stop agent…", str(caught.exception))
        self.assertEqual(self.native(), [])

    def test_auto_stop_refuses_to_kill_a_shared_host(self):
        self.host()
        self.facts()["caps"]["host"] = {"endpoints": "one"}
        self.core.providers["v0"].update(role="runtime", host="r1")
        del self.facts()["caps"]["agent.stop"]
        self.core.resources["r3"] = dict(self.core.resources["r2"], id="r3", name="Other agent")
        with self.assertRaises(VqroError) as caught:
            self.command("stop", resource="r2", how="auto", confirm=True)
        self.assertIn("not stopped: its terminal also runs Other agent", str(caught.exception))
        self.assertEqual(self.native(), [])
        self.assertNotIn("agents-stop-r2", self.core.live)

    def test_an_unknown_stop_action_never_falls_through_to_a_kill(self):
        self.host()
        self.refused("invalid", "stop", resource="r2", how="future_graceful", host="r1", serves=["r2"], confirm=True)
        self.refused("invalid", "stop", resource="r2", host="r1", serves=["r2"], confirm=True)

    def test_a_non_owning_host_kill_does_not_promise_the_runtime_ends(self):
        self.host(owns=False)
        self.command("stop", resource="r2")
        text = json.dumps(self.core.live["agents-stop-r2"])
        self.assertNotIn("ends the agent's runtime process", text)
        self.assertIn("may continue", text)
        self.command("stop", **self.row("agents-stop-r2", how="host_kill")["args"])
        self.assertIn("unknown until its runtime reports", self.core.notices[-1][0])

    def test_missing_or_cut_state_is_not_idle_even_if_the_coarse_status_is_done(self):
        del self.facts()["state"]
        self.facts()["incomplete"] = ["state"]
        self.core.resources["r2"]["status"] = {"state": "done"}
        result = self.command("prompt", resource="r2", text="go")
        self.assertEqual((result["client"]["popup"]["view"], self.native()), ("agents-send-r2", []))

    def test_a_stopping_agent_is_not_idle(self):
        self.facts()["lifecycle"] = "stopping"
        result = self.command("prompt", resource="r2", text="go")
        self.assertEqual((result["client"]["popup"]["view"], self.native()), ("agents-send-r2", []))

    def test_the_provider_bound_does_not_enable_an_op_this_agent_lacks(self):
        del self.facts()["caps"]["agent.interrupt"]
        self.agents.event("resource", {"id": "r2"})
        self.assertIsNone(self.core.value("menu/agents.r2.abort"))
        self.refused("unsupported", "abort", resource="r2")


class AgentV0RequestDetailTests(unittest.TestCase):
    """A request's native details are the question: shown before any approval, or no approval (A1)."""
    setUp, command, native = AgentV0Tests.setUp, AgentV0Tests.command, AgentV0Tests.native

    def panel(self):
        self.command("answer", resource="r2")
        return self.core.live["agents-requests-r2"]["items"]

    def test_a_confirmation_shows_its_message_before_yes(self):
        items = self.panel()
        texts = [row.get("text") for row in items]
        message, yes = texts.index("rm -rf build/ and rebuild"), texts.index("Answer: Run it?")
        self.assertLess(texts.index("Run it?"), message, "the title, then the native message")
        self.assertLess(message, yes, "the native message comes before the row that approves")
        self.assertEqual(items[yes]["options"][0], {"label": "Yes", "value": True})

    def test_without_details_only_cancel_is_offered_and_approval_is_refused(self):
        del self.core.resources["r2"]["data"]["agent"]["requests"][0]["params"]
        items = self.panel()
        self.assertFalse(any(row.get("options") for row in items if row.get("args", {}).get("request") == "q1"))
        self.assertTrue(any("details not available" in row.get("text", "") for row in items))
        with self.assertRaises(VqroError):
            self.command("answer", resource="r2", request="q1", epoch="e7", revision=2, value=True)
        self.command("answer", resource="r2", request="q1", epoch="e7", revision=2, cancelled=True)
        self.assertEqual(self.native()[-1][1]["args"]["response"], {"action": "cancel"})

    def test_text_requests_carry_prefill_and_multiline_and_choices_show_their_effect(self):
        self.core.resources["r2"]["data"]["agent"]["requests"] = [
            {"request": "q5", "revision": 1, "method": "text", "title": "Commit message",
             "params": {"prefill": "fix: lint", "multiline": True, "placeholder": "Message"}},
            {"request": "q6", "revision": 1, "method": "permission", "title": "Push?", "params": {"command": "git push"},
             "choices": [{"id": "a", "label": "Allow", "effect": "allow_always"}]}]
        items = self.panel()
        text = next(row for row in items if row.get("input"))
        self.assertEqual((text["input"], text["prefill"], text["multiline"]), ("Message", "fix: lint", True))
        self.assertIn("command: git push", [row.get("text") for row in items])
        push = next(row for row in items if row.get("options"))
        self.assertEqual(push["options"], [{"label": "1. Allow always: Allow", "value": "a"}])
        self.assertIn("Choice 1 (allow always, id a): Allow", [row.get("text") for row in items])

    def check_whole_question(self, params):
        """K3a P1 (spike-panel-2): a legal summary whose presentation grows (escaped controls, JSON) is never
        clipped while Yes is offered: every byte of the question is shown, across rows, or only Cancel is."""
        q = self.core.resources["r2"]["data"]["agent"]["requests"][0]
        q["params"] = params
        self.core.resources["r2"]["data"]["agent"]["requests"] = [q]
        self.assertLessEqual(len(json.dumps(q, ensure_ascii=False, separators=(",", ":")).encode()), 2048)
        items = self.panel()
        shown = "".join(row.get("text", "") for row in items if row.get("type") == "text")
        approvable = any(row.get("options") for row in items)
        self.assertTrue(approvable)
        self.assertIn("DELETE /sensitive-workspace !", shown)
        self.assertTrue(all(len(row.get("text", "").encode()) <= 512 for row in items if row.get("type") == "text"))
        self.assertIn("wrap", self.core.live["agents-requests-r2"]["requires"], "a client that can't wrap can't show it")
        return shown

    def test_escaped_controls_never_push_the_question_out_of_view(self):
        shown = self.check_whole_question({"message": "DELETE /sensitive-workspace !" + "\x85" * 800})
        self.assertTrue(shown.endswith("\\x85" * 10), "every escaped byte is shown, none dropped")

    def test_json_params_are_shown_whole(self):
        shown = self.check_whole_question({"tool": {"command": "DELETE /sensitive-workspace !", "arguments": [0] * 700}})
        self.assertIn(",0]}", shown)

    def test_a_question_too_long_to_show_whole_is_cancel_only(self):
        q = self.core.resources["r2"]["data"]["agent"]["requests"][0]
        q["params"] = {"message": "\x01" * 5000}
        items = self.panel()
        self.assertFalse(any(row.get("options") for row in items if row.get("args", {}).get("request") == "q1"))
        self.assertTrue(any("too long to show" in row.get("text", "") for row in items))
        with self.assertRaises(VqroError):
            self.command("answer", resource="r2", request="q1", epoch="e7", revision=2, value=True)

    def k3a_permission(self, choices, params=None):
        q = self.core.resources["r2"]["data"]["agent"]["requests"][0]
        q.update(method="permission", params=params or {"message": "Authorize this operation?"}, choices=choices)
        self.core.resources["r2"]["data"]["agent"]["requests"] = [q]
        return self.panel()

    def test_long_permission_labels_never_hide_which_choice_is_which(self):
        """K3a delta (spike-panel-2): head-cut labels must not make allow_once and allow_always look the same."""
        long = "Allow " + "this operation " * 16
        items = self.k3a_permission([{"id": "a", "label": long, "effect": "allow_once"},
                                     {"id": "b", "label": long, "effect": "allow_always"}])
        options = next(row for row in items if row.get("options"))["options"]
        self.assertTrue(options[0]["label"].startswith("1. Allow once: ") and options[1]["label"].startswith("2. Allow always: "))
        texts = [row.get("text", "") for row in items]
        self.assertTrue(any(t.startswith("Choice 2 (allow always, id b): Allow this") for t in texts), "each choice whole")
        self.command("answer", resource="r2", request="q1", epoch="e7", revision=2, value="b")
        self.assertEqual(self.native()[-1][1]["args"]["response"], {"choice": "b"})

    def test_choices_count_in_the_same_disclosure_budget(self):
        items = self.k3a_permission([{"id": "b", "label": "X" * 17000 + "SENSITIVE_SUFFIX", "effect": "allow_always"}])
        self.assertFalse(any(row.get("options") for row in items))
        with self.assertRaises(VqroError):
            self.command("answer", resource="r2", request="q1", epoch="e7", revision=2, value="b")

    def test_many_complete_requests_stay_within_the_live_value_cap(self):
        """K3a N7 (spike-panel-2): 30 legal requests (< 64 KiB facts) must not expand past the core's 1 MiB cap."""
        q = self.core.resources["r2"]["data"]["agent"]["requests"][0]
        self.core.resources["r2"]["data"]["agent"]["requests"] = [
            dict(q, request=f"q{n}", params={"message": "Question" + "\n" * 900}) for n in range(30)]
        items = self.panel()
        size = len(json.dumps(self.core.live["agents-requests-r2"], ensure_ascii=False).encode())
        self.assertLessEqual(size, 1024 * 1024)
        cancels = [row["args"] for row in items if row.get("args", {}).get("cancelled")]
        self.assertEqual(len(cancels), 30, "every request can still be cancelled")
        self.assertTrue(all(c["epoch"] == "e7" and c["revision"] == 2 for c in cancels), "cancels keep their fences")
        approvable = [row["args"]["request"] for row in items if row.get("options")]
        self.assertTrue(approvable and approvable == [f"q{n}" for n in range(len(approvable))], "the first ones whole, in order")
        self.assertTrue(any("more requests don't fit here" in row.get("text", "") for row in items))

    def test_an_explicit_null_param_is_shown(self):
        q = self.core.resources["r2"]["data"]["agent"]["requests"][0]
        q["params"] = {"message": "Authorize access?", "expiry": None}
        self.assertIn("expiry: null", [row.get("text") for row in self.panel()])

    def test_a_cut_or_missing_lifecycle_is_not_idle(self):
        facts = self.core.resources["r2"]["data"]["agent"]
        del facts["lifecycle"]
        facts["incomplete"] = ["lifecycle"]
        result = self.command("prompt", resource="r2", text="go")
        self.assertEqual((result["client"]["popup"]["view"], self.native()), ("agents-send-r2", []))
        facts["incomplete"] = []
        result = self.command("prompt", resource="r2", text="go")
        self.assertEqual((result["client"]["popup"]["view"], self.native()), ("agents-send-r2", []))


class Tier1StatusTests(unittest.TestCase):
    def setUp(self):
        self.core = FakeCore()
        self.agents = Agents(self.core)
        self.core.resources["r1"] = {"id": "r1", "kind": "terminal", "state": "live", "argv": ["claude"]}
        self.report = self.core.handlers["agents.status"]

    def test_reports_publish_osc_shaped_status_last_writer_by_seq(self):
        self.assertEqual(self.report({"terminal": "r1", "app": "claude", "state": "running", "seq": 10})["applied"], True)
        entry = self.core.live["agents.terminal_status"]["data"]["r1"]
        self.assertEqual((entry["state"], entry["status"]), ("running", {"state": "working", "app": "claude"}))
        self.assertEqual(self.report({"terminal": "r1", "app": "claude", "state": "idle", "seq": 10})["reason"], "stale")
        self.report({"terminal": "r1", "app": "claude", "state": "sparkling", "seq": 11})
        self.assertEqual(self.core.live["agents.terminal_status"]["data"]["r1"]["state"], "unknown", "no state without evidence")
        self.assertEqual([m for m, _ in self.core.calls if m.startswith("resource.")], [], "advisory: nothing native")

    def test_view_facts_are_validated_kept_and_replaced(self):
        facts = {"session": {"cwd": "/work", "model": {"id": "claude-haiku-5-5", "effort": "high"}},
                 "usage": {"context": {"used": 1200, "window": 200000}, "tokens": {"input": 10, "output": 5},
                           "cost": {"amount": 0.01, "currency": "USD", "basis": "reported"}, "at_ms": 5},
                 "future": {"ignored": True}}
        self.report({"terminal": "r1", "app": "claude", "state": "running", "seq": 1, "facts": facts})
        entry = self.core.live["agents.terminal_status"]["data"]["r1"]
        self.assertEqual(entry["facts"]["session"]["model"]["id"], "claude-haiku-5-5")
        self.assertNotIn("future", entry["facts"], "unknown keys are dropped, not published")
        self.report({"terminal": "r1", "app": "claude", "state": "idle", "seq": 2})
        self.assertEqual(self.core.live["agents.terminal_status"]["data"]["r1"]["facts"]["session"]["cwd"], "/work",
                         "a report without facts keeps the last ones")
        self.report({"terminal": "r1", "app": "claude", "state": "idle", "seq": 3, "facts": {"session": {"cwd": "/other"}}})
        entry = self.core.live["agents.terminal_status"]["data"]["r1"]
        self.assertEqual(entry["facts"], {"session": {"cwd": "/other"}}, "facts are replaced, never merged")
        self.assertEqual(entry["seq"], 3, "a facts-only change is published")
        self.report({"terminal": "r1", "app": "pi", "state": "running", "seq": 4})
        self.assertNotIn("facts", self.core.live["agents.terminal_status"]["data"]["r1"],
                         "a different app never shows the previous app's facts")

    def test_bad_view_facts_are_refused_and_record_nothing(self):
        for bad in ({"session": {"cwd": ""}}, {"session": {"model": {"label": "no id"}}},
                    {"usage": {"context": {"used": 5}}}, {"usage": {"tokens": {"input": -1, "output": 0}}},
                    {"usage": {"cost": {"amount": 1, "currency": "USD", "basis": "guessed"}}},
                    {"usage": {"cost": {"amount": float("nan"), "currency": "USD", "basis": "reported"}}},
                    {"session": {"cwd": "/" + "x" * 600}}, "not an object",
                    {"session": {"model": {"id": "m", "label": "y" * 250}, "cwd": "/" + "\u00e9" * 400},
                     "usage": {"cost": {"amount": 1, "currency": "USD", "basis": "reported", "plan": "p" * 64}}}):
            with self.subTest(bad=str(bad)[:60]), self.assertRaises(VqroError):
                self.report({"terminal": "r1", "app": "claude", "state": "idle", "seq": 1, "facts": bad})
        self.assertNotIn("r1", self.agents.tier1)

    def test_only_the_terminals_launcher_tagged_principal_or_the_owner_may_report(self):
        """C2: resource.principal is the core-recorded launcher tag; nobody else may report that terminal's status."""
        self.core.resources["r1"]["principal"] = "p:hook"
        report = {"terminal": "r1", "app": "claude", "state": "running", "seq": 1}
        self.core.caller_record = {"principal": "p:hook"}
        self.assertTrue(self.report(report)["applied"])
        for who in ("p:other", "undeclared", None):
            self.core.caller_record = {"principal": who}
            with self.assertRaises(VqroError) as caught:
                self.report(dict(report, seq=2))
            self.assertEqual(caught.exception.kind, "not_authorized")
        self.core.caller_record = {"principal": "owner"}
        self.assertTrue(self.report(dict(report, seq=3))["applied"], "the workspace owner may")
        self.core.resources["r1"]["principal"] = "undeclared"  # no known tag: only the owner
        self.core.caller_record = {"principal": "undeclared"}
        with self.assertRaises(VqroError):
            self.report(dict(report, seq=4))
        self.core.resources["r1"].pop("principal")  # an old core (null): only the owner
        with self.assertRaises(VqroError):
            self.report(dict(report, seq=5))
        self.assertEqual(self.agents.tier1["r1"]["seq"], 3)

    def test_an_unset_or_invalid_owner_row_authorises_nobody_by_name(self):
        """Review P2-1: never re-guess "owner" when the owner row is unset or not an assertable principal."""
        self.core.resources["r1"]["principal"] = "p:hook"
        self.core.caller_record = {"principal": "owner"}
        for row in (None, "", "undeclared", "has space", "host:r1", "extension:agents"):
            if row is None:
                self.core.entries.pop("doc/principals/owner", None)
            else:
                self.core.entries["doc/principals/owner"] = {"value": row, "version": 2}
            self.assertIsNone(self.core.owner(), row)
            with self.assertRaises(VqroError):
                self.report({"terminal": "r1", "app": "claude", "state": "idle", "seq": 1})
        # Parity with the core's principal guard: Cc controls and Cf format characters (bidi, zero-width) are refused,
        # and reserved names compare ASCII case-insensitively; ordinary names stay case-sensitive.
        for row in ("own\u200der", "own\u202eer", "own\x07er", "Undeclared", "OWNER-UNSET", "System", "HOST:r1", "Extension:x"):
            self.core.entries["doc/principals/owner"] = {"value": row, "version": 3}
            self.assertIsNone(self.core.owner(), repr(row))
        for row in ("Alice", "owner", "systemd", "hosting", "é-owner"):
            self.core.entries["doc/principals/owner"] = {"value": row, "version": 4}
            self.assertEqual(self.core.owner(), row)

    def test_bad_reports_are_refused_to_the_caller_without_notices(self):
        for bad in ({"terminal": "r9", "app": "c", "state": "idle", "seq": 1}, {"terminal": "r1", "app": "", "seq": 1},
                    {"terminal": "r1", "app": "c", "state": "idle", "seq": -1}, {"terminal": "r1", "app": "c", "seq": "1"}):
            with self.assertRaises(VqroError):
                self.report(bad)
        self.assertEqual(self.core.notices, [])
        self.assertNotIn("agents.terminal_status", self.core.live)

    def test_a_late_publication_never_overwrites_a_newer_one(self):
        """K3a delta N1: reports run concurrently; the visible table always ends at the newest state."""
        entered, release, original, errors = threading.Event(), threading.Event(), self.core.publish, []

        def publish(view, content):
            if view == "agents.terminal_status" and content["data"]["r1"]["seq"] == 1:
                entered.set()
                self.assertTrue(release.wait(5))
            return original(view, content)
        self.core.publish = publish

        def older():
            try:
                self.report({"terminal": "r1", "app": "hook", "state": "running", "seq": 1})
            except BaseException as error:
                errors.append(error)
        thread = threading.Thread(target=older)
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            self.report({"terminal": "r1", "app": "hook", "state": "idle", "seq": 2})
        finally:
            release.set()
            thread.join(5)
        self.assertEqual(errors, [])
        self.assertEqual(self.core.live["agents.terminal_status"]["data"]["r1"]["state"], "idle")
        self.report({"terminal": "r1", "app": "hook", "state": "idle", "seq": 3})
        self.assertEqual(self.core.live["agents.terminal_status"]["data"]["r1"]["state"], "idle")

    def test_a_failed_publication_is_retried_by_the_next_report_even_if_unchanged(self):
        """K3a P2 (spike-panel-2): one failed publication never leaves the table unpublished."""
        original = self.core.publish

        def fail(view, content):
            raise VqroError("injected", "overloaded")
        self.core.publish = fail
        with self.assertRaises(VqroError):
            self.report({"terminal": "r1", "app": "hook", "state": "idle", "seq": 1})
        self.core.publish = original
        self.report({"terminal": "r1", "app": "hook", "state": "idle", "seq": 2})
        self.assertEqual(self.core.live["agents.terminal_status"]["data"]["r1"]["seq"], 2)

    def test_a_same_seq_retry_after_a_failed_publication_flushes_the_table(self):
        original = self.core.publish

        def fail(view, content):
            raise VqroError("injected", "overloaded")
        self.core.publish = fail
        report = {"terminal": "r1", "app": "hook", "state": "idle", "seq": 1}
        with self.assertRaises(VqroError):
            self.report(report)
        self.core.publish = original
        self.assertEqual(self.report(report)["reason"], "stale", "not recorded twice")
        self.assertEqual(self.core.live["agents.terminal_status"]["data"]["r1"]["seq"], 1)

    def test_the_published_table_stays_under_the_live_value_cap(self):
        """K3a delta N2: admission counts encoded bytes, so a full table still publishes (1 MiB core cap)."""
        from agents import TIER1_BYTES
        app = "\U0001F600" * 64
        for n in range(1, 5000):
            rid = f"r{n}"
            self.core.resources[rid] = {"id": rid, "kind": "terminal", "state": "live", "argv": ["sh"]}
            try:
                self.report({"terminal": rid, "app": app, "state": "requires_action", "seq": 2_000_000_000_000})
            except VqroError as error:
                self.assertEqual(error.kind, "overloaded")
                break
        else:
            self.fail("admission never refused")
        self.assertGreater(n, 1000, "refused by a bound, not early")
        size = len(json.dumps(self.core.live["agents.terminal_status"], ensure_ascii=False, separators=(",", ":")).encode())
        self.assertLessEqual(size, 1024 * 1024)
        self.assertNotIn(rid, self.agents.tier1, "a refused report leaves nothing behind")
        self.assertLessEqual(sum(self.agents.tier1_size.values()), TIER1_BYTES)

    def test_the_declared_count_of_worst_case_entries_fits_the_cap(self):
        from agents import TIER1_MAX, TIER1_SEQ_MAX
        app, rid = "\U0001F600" * 64, "r" + "9" * 63
        entry = {"app": app, "state": "requires_action", "seq": TIER1_SEQ_MAX, "at_ms": 10 ** 13 - 1,
                 "status": {"state": "blocked", "app": app}}
        table = {"data": {rid[:-4] + f"{n:04d}": entry for n in range(TIER1_MAX)}}
        self.assertLessEqual(len(json.dumps(table, ensure_ascii=False, separators=(",", ":")).encode()), 1024 * 1024)
        for bad in ({"seq": TIER1_SEQ_MAX + 1}, {"app": "a\x1b[31m"}, {"terminal": "r" * 65}):
            with self.assertRaises(VqroError):
                self.report({"terminal": "r1", "app": "hook", "state": "idle", "seq": 1, **bad})

    def test_an_ended_or_removed_terminal_drops_its_report(self):
        self.report({"terminal": "r1", "app": "claude", "state": "idle", "seq": 1})
        del self.core.resources["r1"]
        self.agents.event("resource.removed", {"id": "r1"})
        self.assertEqual(self.core.live["agents.terminal_status"]["data"], {})


class ProviderCache(unittest.TestCase):
    def test_snapshot_events_and_snapshot_without_providers(self):
        ext = Extension.__new__(Extension)
        ext.cache_lock = threading.RLock()
        ext._load({"entries": {}, "resources": [], "live": {}, "providers": {"a": {"capabilities": {"agent.abort": {}}}}, "seq": 0, "epoch": "e"})
        self.assertIn("agent.abort", ext.providers["a"]["capabilities"])
        ext._notification("event", {"epoch": "e", "seq": 1, "type": "provider", "data": {"name": "a", "state": {"name": "a", "capabilities": {}}}})
        self.assertEqual(ext.providers["a"]["capabilities"], {})
        ext._load({"entries": {}, "resources": [], "seq": 2, "epoch": "e"})
        self.assertEqual(ext.providers, {})


if __name__ == "__main__":
    unittest.main()
