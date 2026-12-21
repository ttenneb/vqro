"""Extension placement against public in-memory workspace primitives; no processes or sockets."""
import copy
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_workspace_tabs import Core, load
from vqro_ext import VqroError
from vqro_placement import prepare, place, forwarded


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.core = Core()
        self.core.apply([
            {'op':'set','key':'view/old','value':{'kind':'panel'}},
            {'op':'set','key':'view/side','value':{'kind':'panel'}},
            {'op':'set','key':'layout/main','value':{'split':'h','children':[
                {'view':'side'}, {'tabs':[{'title':'old','node':{'view':'old'}}], 'active':0}]}},
            {'op':'set','key':'workspace/active','value':{'layout':'main'}}], 'fixture')
        self.args = {'placement':{'where':'tab','layout':'main','path':[1],'expect':1}}

    def test_stack_placement_preserves_order_metadata_and_no_focus(self):
        stack = {'presentation':'stack','id':'helpers','title':'Helpers','tabs':[
            {'id':'old-entry','title':'old','expanded':False,'node':{'view':'old'},'custom':'keep'}], 'active':0}
        self.core.apply([{'op':'set','key':'layout/main','value':stack}], 'stack')
        args = prepare(self.core, {'placement':{'where':'stack','layout':'main','path':[],
                                               'stack_id':'helpers','expect':2}})
        result = place(self.core, 'new', 'new', {'kind':'panel'}, args,
                       tab_metadata={'tabs_auto_title':'new-resource'})
        current = self.core.value('layout/main')
        self.assertEqual(current['tabs'][0], stack['tabs'][0])
        self.assertEqual(current['tabs'][1]['node'], {'view':'new'})
        self.assertEqual(current['tabs'][1]['size'], {'cells':14})
        self.assertEqual(current['tabs'][1]['tabs_auto_title'], 'new-resource')
        self.assertEqual(current['active'], 0)
        self.assertNotIn('focus', result.get('client', {}))
        with self.assertRaises(VqroError):
            prepare(self.core, {'placement':{'where':'tab','layout':'main','path':[],'expect':3}})

    def test_tab_targets_nested_group(self):
        args = prepare(self.core, self.args)
        result = place(self.core, 'new', 'new', {'kind':'panel'}, args)
        root = self.core.value('layout/main')
        self.assertEqual(root['children'][0], {'view':'side'})
        self.assertEqual(root['children'][1]['tabs'][-1]['node'], {'view':'new'})
        self.assertEqual(result['view'], 'new')
        self.assertEqual(result['client']['focus'], {'view':'new', 'occurrence': {'entries': [], 'view': 'new'}})

    def test_split_and_replace_preserve_other_references(self):
        for where in ('right','below','replace'):
            with self.subTest(where=where):
                self.setUp()
                args = prepare(self.core, {'placement':{'where':where}, 'context':{
                    'layout':'main','path':[1,0], 'layout_version':1,'view':'old'}})
                place(self.core, 'new', 'new', {'kind':'panel'}, args)
                node = self.core.value('layout/main')['children'][1]['tabs'][0]['node']
                if where == 'replace': self.assertEqual(node, {'view':'new'})
                else:
                    self.assertEqual(node['split'], 'h' if where == 'right' else 'v')
                    self.assertEqual(node['children'], [{'view':'old'},{'view':'new'}])
                self.assertIsNotNone(self.core.value('view/old'))

    def test_replace_reports_hidden_running_program_without_stopping_it(self):
        self.core.apply([{'op':'set','key':'view/old','value':{'kind':'terminal','resource':'old-resource'}}], 'fixture')
        args = prepare(self.core, {'placement':{'where':'replace','layout':'main','path':[1,0],'expect':1}})
        original = self.core.call
        def call(method, params=None):
            if method == 'resource.list':
                self.core.calls.append((method, params))
                return {'resources':[{'id':'old-resource','kind':'terminal','state':'live','available':True}]}
            return original(method, params)
        with mock.patch.object(self.core, 'call', side_effect=call), mock.patch.object(self.core, 'notify') as notice:
            result = place(self.core, 'new', 'new', {'kind':'panel'}, args)
        self.assertEqual(result['replaced']['resource'], 'old-resource')
        self.assertEqual(result['replaced']['execution'], 'running')
        self.assertFalse(result['replaced']['stopped'])
        text = "the replaced pane's program is still running; reach it from the resource picker"
        self.assertEqual(result['replaced']['notice'], text)
        notice.assert_called_once_with(text, 'warn')
        self.assertEqual(self.core.value('view/old')['resource'], 'old-resource')
        self.assertFalse(any(method in ('resource.kill','resource.invoke') for method, _ in self.core.calls))

    def test_replace_execution_unknown_is_not_reported_as_stopped(self):
        self.core.apply([{'op':'set','key':'view/old','value':{
            'kind':'panel','owner':'agents','resource':'old-agent'}}], 'fixture')
        args = prepare(self.core, {'placement':{'where':'replace','layout':'main','path':[1,0],'expect':1}})
        with mock.patch.object(self.core, 'call', side_effect=VqroError('read failed','disconnected')), \
             mock.patch.object(self.core, 'notify') as notice:
            result = place(self.core, 'new', 'new', {'kind':'panel'}, args)
        self.assertEqual(result['replaced']['execution'], 'unknown')
        self.assertFalse(result['replaced']['stopped'])
        self.assertIn('may still be running', notice.call_args.args[0])

    def test_failed_replace_does_not_claim_a_pane_was_hidden(self):
        self.core.apply([{'op':'set','key':'view/old','value':{'kind':'terminal','resource':'old-resource'}}], 'fixture')
        args = prepare(self.core, {'placement':{'where':'replace','layout':'main','path':[1,0],'expect':1}})
        with mock.patch.object(self.core, 'apply', side_effect=VqroError('churn','conflict')), \
             mock.patch.object(self.core, 'notify') as notice, self.assertRaises(VqroError):
            place(self.core, 'new', 'new', {'kind':'panel'}, args)
        notice.assert_not_called()

    def test_stale_or_invalid_selection_rejected_before_spawn(self):
        for placement in ({'where':'tab','layout':'main','path':[1],'expect':0},
                          {'where':'right','layout':'main','path':[99]},
                          {'where':'tab','layout':'missing'}, {'where':'garbage'},
                          {'where':'tab','path':[True]}, {'where':'replace','path':[1]}):
            with self.subTest(placement=placement), self.assertRaises(VqroError):
                prepare(self.core, {'placement':placement})
        self.assertFalse(any(m == 'resource.spawn' for m, _ in self.core.calls))

    def test_placement_conflict_does_not_rebase_absolute_path(self):
        args = prepare(self.core, self.args)
        self.core.apply([{'op':'set','key':'layout/main','value':self.core.value('layout/main')}], 'churn')
        with self.assertRaises(VqroError) as error:
            place(self.core, 'new', 'new', {'kind':'panel'}, args)
        self.assertEqual(error.exception.kind, 'conflict')
        self.assertIsNone(self.core.value('view/new'))

    def test_popup_is_panel_only_and_does_not_move_layout(self):
        args = prepare(self.core, {'placement':{'where':'popup'}})
        before = copy.deepcopy(self.core.entries['layout/main'])
        result = place(self.core, 'agent', 'agent', {'kind':'panel'}, args)
        self.assertEqual(result['client'], {'popup':{'view':'agent'}})
        self.assertEqual(self.core.entries['layout/main'], before)
        with self.assertRaises(VqroError) as error:
            prepare(self.core, {'placement':{'where':'popup'}}, terminal=True)
        self.assertEqual(error.exception.kind, 'unsupported')

    def test_choice_forwarding_preserves_frozen_placement_and_context(self):
        args = prepare(self.core, dict(self.args, context={'layout':'main'}, cwd='/project', account='normal', fresh=True))
        saved = forwarded(args)
        self.assertEqual(saved['placement'], args['placement'])
        self.assertEqual(saved['context'], args['context'])
        saved['placement']['path'].append(9)
        self.assertEqual(args['placement']['path'], [1])

    def test_if_unplaced_refuses_a_concurrent_other_layout_write_without_retry(self):
        self.core.apply([{'op':'set','key':'view/new','value':{'kind':'panel'}},
                         {'op':'set','key':'layout/other','value':{'tabs':[]}}], 'fixture')
        module=load(self.core,'tabs')['tabs']; apply=self.core.apply
        before=copy.deepcopy(self.core.entries['layout/main']); raced=[]
        def race(ops,note,**kwargs):
            if not raced:
                raced.append(True)
                apply([{'op':'set','key':'layout/other','value':{'tabs':[{'title':'human','node':{'view':'new'}}]}}], 'human placement')
            return apply(ops,note,**kwargs)
        with mock.patch.object(self.core,'apply',side_effect=race),self.assertRaises(VqroError):
            module['show_unplaced']({'view':'new'})
        self.assertEqual(self.core.entries['layout/main'],before)
        self.assertEqual(self.core.value('layout/other')['tabs'][0]['node'],{'view':'new'})
        self.assertEqual(raced,[True])

    def test_if_unplaced_reports_an_existing_view_in_any_layout_without_writing(self):
        module=load(self.core,'tabs')['tabs']; before=copy.deepcopy(self.core.entries)
        result=module['show_unplaced']({'view':'old'})
        self.assertEqual(result['placement'],'already placed')
        self.assertEqual(self.core.entries,before)

    def test_tabs_open_and_panes_split_use_one_placement_writer(self):
        modules = load(self.core, 'tabs', 'panes')
        result = modules['tabs']['open_tab'](self.args)
        self.assertEqual(len(self.core.value('layout/main')['children'][1]['tabs']), 2)
        self.assertEqual(sum(m == 'resource.spawn' for m, _ in self.core.calls), 1)
        self.assertIn('view', result)

    def test_terminal_launch_rejects_popup_and_stale_fence_before_spawn(self):
        modules = load(self.core, 'tabs', 'panes')
        for command in ('open_tab', 'split'):
            handler = modules['tabs' if command == 'open_tab' else 'panes'][command]
            for args in ({'placement':{'where':'popup'}},
                         {'placement':{'where':'tab','layout':'main','path':[1],'expect':0}}):
                with self.subTest(command=command, args=args), self.assertRaises(VqroError):
                    handler(args)
        from tier1 import Tier1
        launcher = Tier1.__new__(Tier1); launcher.ext = self.core
        with self.assertRaisesRegex(VqroError, 'a terminal cannot open as a popup'):
            launcher.launch('pi', {'placement':{'where':'popup'}})
        self.assertFalse(any(m == 'resource.spawn' for m, _ in self.core.calls))

    def test_post_spawn_placement_failure_reports_existing_resource_once(self):
        modules = load(self.core, 'tabs')
        original = self.core.call
        def call(method, params=None):
            result = original(method, params)
            if method == 'resource.spawn':
                self.core.apply([{'op':'set','key':'layout/main','value':self.core.value('layout/main')}], 'churn')
            return result
        with mock.patch.object(self.core, 'call', side_effect=call):
            result = modules['tabs']['open_tab'](self.args)
        self.assertEqual(result['resource'], 'r1')
        self.assertEqual(result['placement']['state'], 'failed')
        self.assertEqual(sum(m == 'resource.spawn' for m, _ in self.core.calls), 1)


class HeadlessParentPlacementTests(unittest.TestCase):
    def core(self, *, unplaced_view=False, other_layout=False):
        from agent_fixture import FakeCore
        core = FakeCore('pi')
        original_call = core.call
        def call(method, params):
            if method == 'command.list' and params.get('name') == 'collections.observe':
                return {'commands': [{'name': 'collections.observe', 'available': True}]}
            return original_call(method, params)
        core.call = call  # These headless-parent cases run with the Helpers service available.
        core.caller_record = dict.fromkeys(('actor','principal','initiator'), 'p:parent')
        core.caller_record['author'] = 'client:parent'
        core.resources['parent'] = {'id':'parent','kind':'agent','principal':'p:parent',
            'state':'live','available':True,'host':'parent-host','provider':'other','instance':'i',
            'incarnation':'parent-inc','backend_ref':'parent','data':{'agent':{'epoch':'parent-epoch',
            'session':{'id':'parent-session'}}}}
        core.resources['parent-host'] = {'id':'parent-host','kind':'terminal','principal':'p:parent',
            'state':'live','available':True,'bridge':True,'provider':'host','instance':'i'}
        ops = []
        if unplaced_view:
            ops.append({'op':'set','key':'view/parent','value':{'kind':'panel','owner':'agents','resource':'parent'}})
        if other_layout:
            ops.extend([{'op':'set','key':'view/other','value':{'kind':'panel'}},
                        {'op':'set','key':'layout/main','value':{'view':'other'}}])
        if ops:
            core.apply(ops, 'unplaced-parent fixture')
        return core

    def test_zero_actual_parent_occurrences_keep_normal_default_placement(self):
        from collections_state import prepare_launch
        for unplaced_view, other_layout in ((False,False),(True,False),(True,True)):
            with self.subTest(unplaced_view=unplaced_view, other_layout=other_layout):
                core = self.core(unplaced_view=unplaced_view, other_layout=other_layout)
                prepared = prepare_launch(core, {})
                self.assertNotIn('_helpers', prepared)
                self.assertIn('parent has no visible pane; not added to Helpers', prepared['_helpers_note'])
                self.assertFalse(any(method == 'resource.spawn' for method, _ in core.calls))

    def test_headless_default_launch_spawns_once_uses_ordinary_view_and_reports_note(self):
        from agent_launch import launch
        for unplaced_view in (False, True):
            with self.subTest(unplaced_view=unplaced_view):
                core = self.core(unplaced_view=unplaced_view)
                result = launch(core, {'bridge':True,'argv':['never-executed']}, brand='Pi', initialize_route=lambda _: None)
                self.assertTrue(result['ready'])
                self.assertEqual(sum(method == 'resource.spawn' for method, _ in core.calls), 1)
                self.assertTrue(any(method == 'agents.show' for method, _ in core.calls))
                self.assertFalse(any(method == 'collections.observe' for method, _ in core.calls))
                self.assertEqual(result['organization']['state'], 'normal placement')
                self.assertEqual(result['organization']['reason'], 'parent has no visible pane; not added to Helpers')
                self.assertTrue(any('Normal placement: parent has no visible pane; not added to Helpers' in text
                                    for text, _ in core.notices))

    def test_stale_context_is_not_mistaken_for_an_unplaced_parent(self):
        from collections_state import prepare_launch
        core = self.core(unplaced_view=True, other_layout=True)
        for context in ({'layout':'missing'}, {'layout':'main','path':[0]},
                        {'layout':'main','view':'parent'}, {'layout':'main','view':''},
                        {'layout':'main','path':None},
                        {'layout':'main','occurrence':{'entries':[],'view':'parent'}},
                        {'layout':'main','layout_version':0}):
            with self.subTest(context=context), self.assertRaises(VqroError):
                prepare_launch(core, {'context':context})
        core.apply([{'op':'set','key':'layout/main','value':{'view':'parent'}}], 'parent is actually placed')
        with self.assertRaises(VqroError):
            prepare_launch(core, {'context':{'layout':'main','path':[99]}})


class LauncherPlacementTests(unittest.TestCase):
    def fixture(self):
        from agent_fixture import FakeCore
        core = FakeCore()
        core.apply([{'op':'set','key':'layout/main','value':{'tabs':[{'title':'old','node':{'view':'old'}}]}}], 'fixture')
        return core

    def test_every_runtime_popup_retains_one_frozen_choice(self):
        import pi, codex, claude_code
        for module, cls, method in ((pi, pi.Pi, 'new'), (codex, codex.Codex, '_new'),
                                    (claude_code, claude_code.ClaudeCode, 'new')):
            with self.subTest(module=module.__name__):
                core = self.fixture()
                core.apply([{'op':'set','key':module.SETTINGS,'value':{'runtimes':[
                    {'name':'one','argv':['native']},{'name':'two','argv':['native']} ]}}], 'settings')
                obj = cls.__new__(cls); obj.ext = core
                args = {'placement':{'where':'tab','layout':'main','path':[],'expect':1},
                        'context':{'layout':'main'},'cwd':'/project','fresh':True}
                getattr(obj, method)(args)
                choice = next(item for panel in core.live.values() for item in panel['items'] if item.get('args',{}).get('runtime') == 'two')['args']
                self.assertEqual(choice['placement'], args['placement'])
                self.assertEqual(choice['context'], args['context'])
                with mock.patch.object(module, 'require_fresh'), mock.patch.object(module, 'choose_account', return_value=(None, {'client':{'popup':{'view':'account'}}})) as account:
                    getattr(obj, method)(choice)
                self.assertEqual(account.call_args.args[1]['placement'], args['placement'])
                self.assertFalse(any(m == 'resource.spawn' for m, _ in core.calls))

    def test_account_popup_retains_choice(self):
        from account_credentials import choose
        core = self.fixture()
        core.apply([{'op':'set','key':'doc/settings/accounts','value':{'accounts':[
            {'id':'a','label':'A','runtime':'pi','kind':'subscription','provider':'anthropic'},
            {'id':'b','label':'B','runtime':'pi','kind':'subscription','provider':'anthropic'}]}}], 'accounts')
        args = {'placement':{'where':'tab','layout':'main','path':[],'expect':1},'context':{'layout':'main'}}
        _, popup = choose(core, args, 'pi', 'pi.new')
        self.assertIsNotNone(popup)
        self.assertEqual(core.value('view/' + popup['client']['popup']['view'])['kind'], 'panel')
        for row in core.live['accounts-choice-pi-new']['items']:
            if row.get('command'):
                self.assertEqual(row['args']['placement'], args['placement'])
                self.assertEqual(row['args']['context'], args['context'])

    def test_agent_conflict_after_spawn_does_not_replay_or_fallback(self):
        from agent_launch import launch
        core = self.fixture()
        args = {'placement':{'where':'tab','layout':'main','path':[],'expect':1}}
        original = core.invoke
        def invoke(name, args=None):
            if name == 'agents.show':
                core.calls.append((name, args))
                raise VqroError('layout changed', 'conflict')
            return original(name, args)
        with mock.patch.object(core, 'invoke', side_effect=invoke), mock.patch('agent_restore.record_launch'):
            result = launch(core, {'argv':['native']}, brand='Pi', initialize_route=lambda _: None, placement_args=args)
        self.assertEqual(result['agent'], 'r2')
        self.assertEqual(result['placement'], {'state':'failed','error':'conflict'})
        self.assertEqual(sum(m == 'resource.spawn' for m, _ in core.calls), 1)
        self.assertFalse(any(m == 'tabs.show' for m, _ in core.calls))
        self.assertIn('do not replay', core.notices[0][0])

    def test_agent_launch_result_carries_replace_execution_notice(self):
        from agent_launch import launch
        core = self.fixture()
        replaced = {'view':'old','resource':'old-resource','execution':'running','stopped':False,
                    'notice':"the replaced pane's program is still running; reach it from the resource picker"}
        original = core.invoke
        def invoke(name, args=None):
            return {'replaced':replaced} if name == 'agents.show' else original(name, args)
        with mock.patch.object(core, 'invoke', side_effect=invoke), mock.patch('agent_restore.record_launch'):
            result = launch(core, {'argv':['native']}, brand='Pi', initialize_route=lambda _: None)
        self.assertEqual(result['replaced'], replaced)
        self.assertEqual(sum(m == 'resource.spawn' for m, _ in core.calls), 1)

    def test_helpers_launch_lands_after_recording_and_never_falls_back_or_replays(self):
        from agent_launch import launch
        core = self.fixture()
        parent = {'principal':'p:parent','identity':{'resource':'parent'}}
        captured = {'_helpers':{'owner':parent,'layout':'main','expect':1,'path':[0],'stack_id':None}}
        original = core.invoke
        order = []
        def invoke(name, args=None):
            if name == 'collections.observe':
                order.append('observe')
                self.assertEqual(args['_helpers'], captured['_helpers'])
                self.assertEqual(args['resource'], 'r2')
                raise VqroError('layout changed', 'conflict')
            return original(name, args)
        with mock.patch('collections_state.prepare_launch', return_value=captured), \
             mock.patch.object(core, 'invoke', side_effect=invoke), \
             mock.patch('agent_restore.record_launch', side_effect=lambda *a, **k: order.append('record')):
            result = launch(core, {'argv':['native']}, brand='Pi', initialize_route=lambda _: None)
        self.assertEqual(order, ['record','observe'])
        self.assertEqual(result['membership']['state'], 'failed')
        self.assertEqual(sum(m == 'resource.spawn' for m, _ in core.calls), 1)
        self.assertFalse(any(m in ('agents.show','tabs.show') for m, _ in core.calls))
        self.assertEqual(result['membership']['recovery']['command'], 'agents.show')

    def test_restore_custom_presenter_does_not_reapply_launch_choice(self):
        from agent_launch import launch
        core = self.fixture()
        before = copy.deepcopy(core.entries['layout/main'])
        with mock.patch('agent_restore.record_launch') as record:
            result = launch(core, {'argv':['native']}, brand='Pi restore', initialize_route=lambda _: None,
                            show_agent=lambda _: {}, show_terminal=lambda _: {})
        self.assertEqual(result['agent'], 'r2')
        self.assertEqual(core.entries['layout/main'], before)
        record.assert_not_called()
        self.assertFalse(any(m in ('tabs.show','agents.show') for m, _ in core.calls))


if __name__ == '__main__': unittest.main()
