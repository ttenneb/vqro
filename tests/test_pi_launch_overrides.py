"""Literal Pi launch overrides; runtime/configuration evidence is never inferred from argv."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_fixture import FakeCore
from vqro_ext import VqroError
from agent_launch import pi_launch_settings, pi_launch_argv, pi_launch_observation
import pi


class PiOverrideTests(unittest.TestCase):
    def test_model_and_thinking_are_independent_literal_flags(self):
        argv = ['approved wrapper', '--mode', 'rpc', '--model', 'old', '--thinking=medium', '--extension', '/fixed plugin']
        original = list(argv)
        self.assertEqual(pi_launch_argv(argv, pi_launch_settings({'model':'anthropic/sonnet'})),
            ['approved wrapper','--mode','rpc','--thinking=medium','--extension','/fixed plugin','--model','anthropic/sonnet'])
        self.assertEqual(pi_launch_argv(argv, pi_launch_settings({'thinking':'high'})),
            ['approved wrapper','--mode','rpc','--model','old','--extension','/fixed plugin','--thinking','high'])
        self.assertEqual(pi_launch_argv(argv, {}), argv)
        self.assertEqual(argv, original)

    def test_invalid_values_fail_plainly_before_spawn(self):
        for args in ({'model':''},{'model':'x'*257},{'model':'--help'},{'model':'a b'},
                     {'model':'a;$(touch file)'},{'model':'a\nb'},{'model':'a\0b'},
                     {'model':'a:high'},{'model':True},{'thinking':'HIGH'},{'thinking':'high\n'},
                     {'thinking':None},{'thinking':['high']}):
            with self.subTest(args=args), self.assertRaises(VqroError) as error:
                pi_launch_settings(args)
            self.assertEqual(error.exception.kind, 'invalid')
        for level in ('off','minimal','low','medium','high','xhigh','max'):
            self.assertEqual(pi_launch_settings({'thinking':level}), {'thinking':level})

    def test_overrides_do_not_cross_end_of_options_or_malformed_flags(self):
        for argv in (['pi','--','prompt'], ['pi','--model'], ['pi','--thinking','--mode','rpc']):
            with self.subTest(argv=argv), self.assertRaises(VqroError):
                pi_launch_argv(argv, {'model':'sonnet','thinking':'high'})
        with self.assertRaises(VqroError):
            pi_launch_argv(['pi'] + ['x']*63, {'model':'sonnet'})

    def test_fresh_observation_reports_actual_not_requested(self):
        core = FakeCore()
        core.resources['r2'] = {'id':'r2','kind':'agent','available':True,'data':{'agent':{'epoch':'e1','session':{
            'id':'s1','model':{'id':'resolved-id','native':{'provider':'anthropic'},'effort':'medium'}}}}}
        result = pi_launch_observation(core, 'r2', {'model':'sonnet','thinking':'high'})
        self.assertEqual(result['requested'], {'model':'sonnet','thinking':'high'})
        self.assertEqual(result['observed'], {'model':'resolved-id','provider':'anthropic','thinking':'medium'})
        self.assertEqual(result['comparison'], {'model':'differs','thinking':'differs'})
        self.assertEqual(result['state'], 'differs')
        self.assertEqual(result['session'], 's1')
        self.assertEqual(core.calls, [('resource.list', {'id':'r2'})])

    def test_missing_or_disconnected_observation_is_unconfirmed_no_effect_retry(self):
        core = FakeCore()
        result = pi_launch_observation(core, 'r2', {'thinking':'high'})
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(result['observed'], {})
        self.assertEqual(result['comparison'], {'thinking':'unknown'})
        with mock.patch.object(core, 'call', side_effect=VqroError('read unavailable','disconnected')) as call:
            result = pi_launch_observation(core, 'r2', {'model':'sonnet'})
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(call.call_count, 1)
        self.assertEqual(core.notices, [])

    def test_partial_observation_and_qualified_model_match_are_evidenced(self):
        core = FakeCore()
        core.resources['r2'] = {'id':'r2','available':True,'data':{'agent':{'session':{
            'id':'s1','model':{'id':'sonnet','native':{'provider':'anthropic'}}}}}}
        result = pi_launch_observation(core, 'r2', {'model':'anthropic/sonnet','thinking':'high'})
        self.assertEqual(result['state'], 'partial')
        self.assertEqual(result['comparison'], {'model':'matches','thinking':'unknown'})
        del core.resources['r2']['data']['agent']['session']['model']['native']
        result = pi_launch_observation(core, 'r2', {'model':'anthropic/sonnet'})
        self.assertEqual(result['comparison']['model'], 'unknown')

    def test_pi_new_discovery_explains_script_selection_and_settled_notices(self):
        core = FakeCore(); pi.Pi(core)
        help_text = core.command_metadata['pi.new']['description']
        for text in ('script interaction', 'layout context never enables a chooser', 'pinned provider', 'end your turn',
                     'docs/recipes/automatic-parent-notices.md', 'do not poll'):
            self.assertIn(text, help_text)

    def test_invalid_pi_new_values_do_not_read_or_spawn(self):
        obj = pi.Pi.__new__(pi.Pi); obj.ext = FakeCore()
        for args in ({'model':'bad;value'}, {'thinking':'HIGH'}):
            with self.assertRaises(VqroError): obj.new(args)
        self.assertEqual(obj.ext.calls, [])

    def test_pi_new_flags_popup_retention_and_restore_use_observed_model(self):
        core = FakeCore()
        app = pi.Pi(core)
        core.apply([{'op':'set','key':pi.SETTINGS,'value':{'runtimes':[
            {'name':'one','argv':['pi1','--mode','rpc','--thinking','low']},
            {'name':'two','argv':['pi1','--mode','rpc','--model','old','--thinking','medium']} ]}}], 'fixture')
        settings = copy.deepcopy(core.value(pi.SETTINGS))
        # Bare legacy selectors keep the ordinary no-runtime UI chooser.
        request = {'model':'sonnet','thinking':'high','account':'normal'}
        app.new(dict(request, context={'layout':'main'}))
        chosen = core.live['pi-runtimes']['items'][1]['args']
        self.assertEqual(chosen['model'], request['model'])
        self.assertEqual(chosen['thinking'], request['thinking'])
        original = core.add_agent
        def add_agent():
            original()
            core.resources['r2']['data']['agent'] = {'epoch':'e1','state':'idle','session':{
                'id':'s1','model':{'id':'resolved-id','effort':'high','native':{'provider':'anthropic'}}}}
        with mock.patch.object(core, 'add_agent', side_effect=add_agent), \
             mock.patch('pi_testing.rpc_testing_args', return_value=[]), \
             mock.patch('pi_testing.testing_environment', return_value={}):
            result = app.new(chosen)
        spawn, = [args for method,args in core.calls if method == 'resource.spawn']
        self.assertEqual(spawn['argv'][-7:], ['pi1','--mode','rpc','--model','sonnet','--thinking','high'])
        self.assertEqual(result['configuration']['observed']['thinking'], 'high')
        self.assertEqual(core.value(pi.SETTINGS), settings)
        self.assertEqual(core.value('doc/agent-restore/views/agents-r2')['model']['id'], 'resolved-id')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in core.calls))

    def test_script_runtime_selection_errors_with_configured_models_without_spawn(self):
        core = FakeCore(); app = pi.Pi(core)
        core.apply([{'op':'set','key':pi.SETTINGS,'value':{'runtimes':[
            {'name':'opus','argv':['pi1','--provider','anthropic','--model','opus']},
            {'name':'cheap test','argv':['pi1','--provider=openai-codex','--model=gpt-6-luna']},
            {'name':'native defaults','argv':['pi1']} ]}}], 'fixture')
        core._command_context.interaction = 'script'
        for context in (None, {}, {'layout':''}, {'layout':True}, {'layout':7}, {'layout':'main'}):
            args = {'model':'gpt-6-luna'}
            if context is not None: args['context'] = context
            with self.assertRaises(VqroError) as error:
                app.new(args)
            self.assertEqual(error.exception.kind, 'invalid')
            self.assertEqual(str(error.exception), 'pi.new: runtime required; nothing launched.')
            self.assertEqual(error.exception.data['outcome'], 'rejected')
            self.assertEqual(json.loads(error.exception.data['next']['text']), dict(args, runtime='opus'))
            self.assertEqual(error.exception.data['runtimes'], [
                {'name':'opus','provider':'anthropic','model':'opus'},
                {'name':'cheap test','provider':'openai-codex','model':'gpt-6-luna'},
                {'name':'native defaults'}])
        self.assertFalse(any(method == 'resource.spawn' for method, _ in core.calls))
        self.assertNotIn('pi-runtimes', core.live)

    def test_cross_provider_models_refuse_before_spawn_and_name_offering_runtime(self):
        for model in ('openai-codex/gpt-6-luna', 'gpt-6-luna'):
            core = FakeCore(); app = pi.Pi(core)
            core.apply([{'op':'set','key':pi.SETTINGS,'value':{'runtimes':[
                {'name':'opus','argv':['pi1','--provider','anthropic','--model','opus']},
                {'name':'cheap test','argv':['pi1','--provider=openai-codex','--model=gpt-6-luna']} ]}}], 'fixture')
            with self.assertRaises(VqroError) as error:
                app.new({'runtime':'opus','model':model,'account':'normal'})
            self.assertEqual(error.exception.kind, 'conflict')
            message = str(error.exception)
            self.assertEqual(len(message.splitlines()), 1)
            alternative = json.loads(error.exception.data['next']['argv'][-1])
            self.assertEqual(alternative, {'runtime':'cheap test','model':model,'account':'normal'})
            if '/' in model:
                self.assertIn('conflicts with runtime "opus"', message)
            else:
                self.assertEqual(message.count('next:'), 1)
                self.assertIn('is configured for runtime "cheap test"', message)
                self.assertEqual(error.exception.data['provider'], 'anthropic')
            self.assertIn({'name':'cheap test','provider':'openai-codex','model':'gpt-6-luna'},
                          error.exception.data['runtimes'])
            self.assertFalse(any(method == 'resource.spawn' for method, _ in core.calls))

    def test_matching_provider_and_unknown_unqualified_models_keep_literal_behavior(self):
        for model in ('anthropic/sonnet', 'unknown-native-selector'):
            core = FakeCore(); app = pi.Pi(core)
            core.apply([{'op':'set','key':pi.SETTINGS,'value':{'runtimes':[
                {'name':'opus','argv':['pi1','--provider=anthropic','--model','opus']} ]}}], 'fixture')
            app.new({'runtime':'opus','model':model,'account':'normal'})
            spawn, = [args for method, args in core.calls if method == 'resource.spawn']
            if '/' in model:
                self.assertEqual(spawn['argv'][-4:], ['--provider', 'anthropic', '--model', 'sonnet'])
            else:
                self.assertIn('--provider=anthropic', spawn['argv'])
                self.assertEqual(spawn['argv'][-2:], ['--model', model])

    def test_account_provider_is_checked_after_binding(self):
        core, app = self.account_fixture(pinned=False)
        with self.assertRaises(VqroError) as error:
            app.new({'runtime':'opus','account':'a','model':'openai-codex/gpt-6-luna'})
        self.assertEqual(error.exception.kind, 'conflict')
        self.assertEqual(str(error.exception), 'pi.new: model provider conflicts with selected account; nothing launched.')
        self.assertFalse(any(method == 'resource.spawn' for method, _ in core.calls))

    def account_fixture(self, mode='ask', pinned=True):
        core = FakeCore(); app = pi.Pi(core)
        core.apply([{'op':'set','key':pi.SETTINGS,'value':{'runtimes':[
            {'name':'opus','argv':['pi1','--mode','rpc'] + (['--provider','anthropic','--model','opus'] if pinned else [])},
            {'name':'other','argv':['pi1','--provider','openai-codex','--model','gpt-other']}]}},
            {'op':'set','key':'doc/settings/accounts','value':{'accounts':[
                {'id':'a','label':'A','runtime':'pi','kind':'subscription','provider':'anthropic','native_provider':'vqro-account-a'}]}},
            {'op':'set','key':'doc/settings/accounts-policy','value':{'new_agents':mode}}], 'fixture')
        return core, app

    def test_script_explicit_runtime_account_choice_errors_without_publication_or_writes(self):
        core, app = self.account_fixture()
        core._command_context.interaction = 'script'
        before = copy.deepcopy((core.entries, core.live, core.transactions))
        with self.assertRaises(VqroError) as error:
            app.new({'runtime':'opus'})
        self.assertEqual(error.exception.kind, 'invalid')
        message = str(error.exception)
        self.assertEqual(len(message.splitlines()), 1)
        self.assertEqual(message, 'pi.new: account required; nothing launched.')
        self.assertEqual(error.exception.data['outcome'], 'rejected')
        self.assertEqual(json.loads(error.exception.data['next']['text']), {'runtime':'opus','account':'normal'})
        self.assertEqual([row['account'] for row in error.exception.data['accounts']], ['normal','a'])
        self.assertEqual((core.entries, core.live, core.transactions), before)
        self.assertFalse(any(method == 'resource.spawn' for method, _ in core.calls))

    def test_interactive_explicit_runtime_keeps_account_chooser_and_context(self):
        core, app = self.account_fixture()
        answer = app.new({'runtime':'opus','context':{'layout':'main'}})
        items = core.live[answer['client']['popup']['view']]['items']
        self.assertTrue(items)
        for item in items:
            if item.get('command'):
                self.assertEqual(item['args']['context'], {'layout':'main'})
                self.assertEqual(item['args']['runtime'], 'opus')

    def test_runtime_provider_conflicts_precede_account_chooser_and_rotation(self):
        for mode in ('ask','round_robin'):
            core, app = self.account_fixture(mode)
            before = copy.deepcopy((core.entries, core.live, core.transactions))
            with self.assertRaises(VqroError) as error:
                app.new({'runtime':'opus','model':'openai-codex/gpt-other'})
            self.assertEqual(error.exception.kind, 'conflict')
            self.assertEqual((core.entries, core.live, core.transactions), before)
            self.assertFalse(any(method == 'resource.spawn' for method, _ in core.calls))

    def test_account_bound_provider_conflict_precedes_rotation_commit(self):
        core, app = self.account_fixture('round_robin', pinned=False)
        core._command_context.interaction = 'script'
        before = copy.deepcopy((core.entries, core.live, core.transactions))
        with self.assertRaises(VqroError) as error:
            app.new({'runtime':'opus','model':'openai-codex/gpt-other'})
        self.assertEqual(error.exception.kind, 'invalid')  # incompatible accounts are not AUTO candidates
        self.assertEqual((core.entries, core.live, core.transactions), before)
        self.assertFalse(any(method == 'resource.spawn' for method, _ in core.calls))

    def test_valid_round_robin_selection_is_still_committed_once(self):
        core, app = self.account_fixture('round_robin')
        before = len(core.transactions)
        app.new({'runtime':'opus'})
        self.assertEqual(core.value('doc/accounts/round-robin/pi'), {'last':'a'})
        writes = [op for tx in core.transactions[before:] for op in tx if op['key']=='doc/accounts/round-robin/pi']
        self.assertEqual(len(writes), 1)
        self.assertEqual(sum(method == 'resource.spawn' for method, _ in core.calls), 1)

    def test_provider_neutral_runtime_binds_the_explicit_qualified_provider(self):
        core = FakeCore(); app = pi.Pi(core)
        app.new({'model':'openai-codex/gpt-6-luna','account':'normal'})
        spawn, = [args for method, args in core.calls if method == 'resource.spawn']
        self.assertEqual(spawn['argv'][-4:], ['--provider', 'openai-codex', '--model', 'gpt-6-luna'])

    def test_account_popup_preserves_independent_settings(self):
        from account_credentials import choose
        core = FakeCore()
        core.apply([{'op':'set','key':'doc/settings/accounts','value':{'accounts':[
            {'id':'a','label':'A','runtime':'pi','kind':'subscription','provider':'anthropic'}]}}], 'fixture')
        choose(core, {'model':'sonnet','thinking':'high'}, 'pi', 'pi.new')
        for item in core.live['accounts-choice-pi-new']['items']:
            if 'command' in item:
                self.assertEqual(item['args']['model'], 'sonnet')
                self.assertEqual(item['args']['thinking'], 'high')

    def test_non_pi_launch_overrides_are_not_supported_yet(self):
        import codex, claude_code
        for cls, method in ((codex.Codex, '_new'),(claude_code.ClaudeCode, 'new')):
            for args in ({'model':'some-model'},{'thinking':'high'}):
                with self.subTest(cls=cls, args=args), self.assertRaisesRegex(VqroError, 'not supported yet'):
                    obj = cls.__new__(cls); obj.ext = FakeCore()
                    getattr(obj, method)(args)
                self.assertFalse(any(m == 'resource.spawn' for m, _ in obj.ext.calls))


if __name__ == '__main__': unittest.main()
