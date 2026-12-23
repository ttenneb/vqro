"""Pi launcher routing: literal profile evidence, native argv, no policy in core."""
import copy
import json
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_fixture import FakeCore
from vqro_ext import VqroError
import pi


def profile(name, provider=None, model='old', thinking='medium'):
    argv = ['pi1', '--mode', 'rpc', '--model', model, '--thinking', thinking]
    if provider is not None:
        argv += ['--provider', provider]
    return {'name': name, 'argv': argv}


def account(ident, provider='p', alias=None):
    return {'id': ident, 'label': ident.upper(), 'runtime': 'pi', 'kind': 'subscription',
            'provider': provider, 'native_provider': alias or 'vqro-account-' + ident}


class ModelRouting(unittest.TestCase):
    def fixture(self, profiles, accounts=(), mode='ask', script=True):
        core = FakeCore('pi'); app = pi.Pi(core)
        core.apply([{'op': 'set', 'key': pi.SETTINGS, 'value': {'runtimes': profiles}},
                    {'op': 'set', 'key': 'doc/settings/accounts', 'value': {'accounts': list(accounts)}},
                    {'op': 'set', 'key': 'doc/settings/accounts-policy', 'value': {'new_agents': mode}}], 'fixture')
        core._command_context.interaction = 'script' if script else 'interactive'
        return core, app

    def spawn(self, core):
        rows = [args for method, args in core.calls if method == 'resource.spawn']
        self.assertEqual(len(rows), 1)
        return rows[0]

    def refusal(self, core, app, args, kind='conflict'):
        before = copy.deepcopy((core.entries, core.live, core.transactions))
        with self.assertRaises(VqroError) as caught:
            app.new(args)
        error = caught.exception
        self.assertEqual(error.kind, kind)
        self.assertEqual(error.data['outcome'], 'rejected')
        self.assertEqual((core.entries, core.live, core.transactions), before)
        self.assertFalse(any(method == 'resource.spawn' for method, _ in core.calls))
        self.assertIn('next', error.data)
        return error

    def test_model_only_uses_specific_not_neutral_and_never_edits_settings(self):
        for profiles in ([profile('other', 'q'), profile('normal'), profile('chosen', 'p')],
                         [profile('chosen', 'p'), profile('normal'), profile('other', 'q')]):
            core, app = self.fixture(profiles)
            before = core.value(pi.SETTINGS)
            answer = app.new({'model': 'p/namespace/id', 'thinking': 'high'})
            self.assertEqual(answer['launch_selection'], {'runtime': 'chosen', 'source': 'provider', 'provider': 'p'})
            native = self.spawn(core)['argv']
            self.assertEqual(native[-6:], ['--provider', 'p', '--model', 'namespace/id', '--thinking', 'high'])
            self.assertEqual(answer['configuration']['requested'], {'model': 'p/namespace/id', 'thinking': 'high'})
            self.assertEqual(core.value(pi.SETTINGS), before)
            self.assertTrue(any(text.startswith(answer['agent'] + ' started') for text, _ in core.notices))
            self.assertFalse(any(method == 'resource.invoke' for method, _ in core.calls))

    def test_launch_notice_is_plain_and_selection_stays_structured(self):
        for name, confirmed, status in (('Pi (Opus 5.5)', True, 'started'),
                                        ('fake', False, 'started · setup unconfirmed')):
            with self.subTest(name=name, confirmed=confirmed):
                core, app = self.fixture([profile(name, 'p')])
                with mock.patch.object(app, 'initialize_request_route', return_value={'confirmed': confirmed}):
                    answer = app.new({'model': 'p/m'})
                self.assertEqual(answer['launch_selection'], {'runtime': name, 'source': 'provider', 'provider': 'p'})
                self.assertEqual(answer['setup_confirmed'], confirmed)
                self.assertIn((answer['agent'] + ' ' + status + ' · ' + name,
                               'ok' if confirmed else 'warn'), core.notices)

    def test_plain_display_context_is_appended_once_to_result_notices(self):
        from agent_launch_wait import Launches
        selection = {'runtime': 'fake', 'source': 'default'}
        record = {'launch_label': 'fake', 'launch_context': {'launch_selection': selection}}
        answer = Launches.describe(record, {'notice': 'Setup is still pending.'})
        self.assertEqual(answer['notice'], 'Setup is still pending. · fake')
        self.assertEqual(answer['launch_selection'], selection)
        self.assertEqual(Launches.describe(record, answer), answer)

    def test_model_only_uses_unique_neutral_including_default(self):
        for profiles in ([profile('normal')], [profile('other', 'q'), profile('normal')]):
            core, app = self.fixture(profiles)
            answer = app.new({'model': 'p/m'})
            self.assertEqual(answer['launch_selection'], {'runtime': 'normal', 'source': 'provider_neutral', 'provider': 'p'})
            argv = self.spawn(core)['argv']
            self.assertIn('medium', argv)  # omitted thinking preserves selected profile
            self.assertEqual(argv[-4:], ['--provider', 'p', '--model', 'm'])

    def test_two_specifics_refuse_even_with_neutral_and_preserve_next_request(self):
        core, app = self.fixture([profile('one', 'p'), profile('two', 'p'), profile('normal')])
        request = {'model': 'p/m', 'thinking': 'high', 'account': 'normal', 'cwd': './project',
                   'context': {'layout': 'main'}}
        error = self.refusal(core, app, request)
        self.assertIn('several runtimes', str(error))
        self.assertEqual([row['name'] for row in error.data['runtimes']], ['one', 'two'])
        alternative = json.loads(error.data['next']['argv'][-1])
        self.assertEqual({key: alternative[key] for key in ('model', 'thinking', 'account', 'cwd')},
                         {key: request[key] for key in ('model', 'thinking', 'account', 'cwd')})
        self.assertEqual(alternative['runtime'], 'one')

    def test_neutral_ambiguity_and_no_match_refuse_without_ui_or_rotation(self):
        for profiles, phrase in (([profile('one'), profile('two')], 'provider-neutral'),
                                 ([profile('wrong', 'q')], 'no configured runtime')):
            for script in (False, True):
                core, app = self.fixture(profiles, [account('a')], 'round_robin', script)
                error = self.refusal(core, app, {'model': 'p/m', 'context': {'layout': 'main'}})
                self.assertIn(phrase, str(error))
                if len(profiles) == 1:
                    self.assertEqual(error.data['next']['argv'], ['vqro', 'help', 'pi.configure'])

    def test_ambiguity_text_is_short_full_candidate_list_is_retained(self):
        profiles = [profile('runtime-' + str(index), 'p') for index in range(8)]
        core, app = self.fixture(profiles)
        error = self.refusal(core, app, {'model': 'p/m'})
        self.assertEqual(len(error.data['runtimes']), 8)
        self.assertIn('5 more', str(error))
        self.assertNotIn('runtime-7', str(error))

    def test_explicit_runtime_accepts_neutral_but_never_changes_pin(self):
        core, app = self.fixture([profile('chosen'), profile('specific', 'p')])
        answer = app.new({'runtime': 'chosen', 'model': 'p/m', 'account': 'normal'})
        self.assertEqual(answer['launch_selection']['source'], 'explicit')
        self.assertEqual(self.spawn(core)['argv'][-4:], ['--provider', 'p', '--model', 'm'])
        core, app = self.fixture([profile('wrong', 'q'), profile('right', 'p')])
        error = self.refusal(core, app, {'runtime': 'wrong', 'model': 'p/m'})
        self.assertIn('conflicts', str(error))
        self.assertEqual(json.loads(error.data['next']['argv'][-1])['model'], 'p/m')

    def test_equals_forms_are_literal_evidence_not_profile_label_or_default_model(self):
        chosen = {'name': 'not-a-model', 'argv': ['pi1', '--mode=rpc', '--provider=p', '--model=old']}
        core, app = self.fixture([profile('p/m', 'q', 'm'), chosen])
        answer = app.new({'model': 'p/m'})
        self.assertEqual(answer['launch_selection']['runtime'], 'not-a-model')
        self.assertEqual(self.spawn(core)['argv'][-4:], ['--provider', 'p', '--model', 'm'])

    def test_qualified_id_remainder_is_not_revalidated_as_an_unqualified_selector(self):
        for model_id in ('.model', '-model', '/namespace/id'):
            core, app = self.fixture([profile('normal')])
            app.new({'model': 'p/' + model_id})
            self.assertEqual(self.spawn(core)['argv'][-4:], ['--provider', 'p', '--model', model_id])

    def test_malformed_qualified_models_refuse_before_reading(self):
        core, app = self.fixture([profile('normal')])
        core.calls.clear()
        self.refusal(core, app, {'model': 'p/'}, 'invalid')
        self.assertFalse(core.calls)

    def test_broken_provider_options_never_become_neutral_candidates(self):
        for suffix in (['--provider'], ['--provider='], ['--provider', '--model', 'm'],
                       ['--provider', 'p', '--provider=q'], ['--', '--provider', 'p']):
            row = {'name': 'broken', 'argv': ['pi1', '--mode', 'rpc', *suffix]}
            core, app = self.fixture([row])
            self.refusal(core, app, {'model': 'p/m'}, 'invalid')

    def test_round_robin_filters_provider_before_admission_and_commits_once(self):
        core, app = self.fixture([profile('normal')], [account('foreign', 'q'), account('a'), account('b')], 'round_robin')
        answer = app.new({'model': 'p/m'})
        self.assertEqual(answer['launch_selection']['runtime'], 'normal')
        self.assertEqual(core.value('doc/accounts/round-robin/pi'), {'last': 'a'})
        env = self.spawn(core)['env']
        self.assertEqual(json.loads(env['VQRO_PI_ACCOUNT'])['id'], 'a')
        writes = [op for tx in core.transactions for op in tx if op['key'] == 'doc/accounts/round-robin/pi']
        self.assertEqual(len(writes), 1)

    def test_capacity_policy_ranks_only_compatible_candidates(self):
        from test_account_capacity import resource, NOW
        foreign, a, b = account('foreign', 'q'), account('a'), account('b')
        core, app = self.fixture([profile('normal')], [foreign, a, b], 'most_remaining_capacity')
        core.resources.update({row['id']: row for row in
                               (resource('meter-q', foreign, 0), resource('meter-a', a, 80), resource('meter-b', b, 40))})
        with mock.patch('accounts_policy.now_ms', return_value=NOW):
            app.new({'model': 'p/m'})
        self.assertEqual(json.loads(self.spawn(core)['env']['VQRO_PI_ACCOUNT'])['id'], 'b')
        self.assertIsNone(core.value('doc/accounts/round-robin/pi'))

    def test_blocked_reference_aliases_are_still_excluded_after_provider_filtering(self):
        from test_account_capacity import resource
        a, alias, b = account('a'), account('alias', alias='vqro-account-a'), account('b')
        core, app = self.fixture([profile('normal')], [account('foreign', 'q'), a, alias, b], 'round_robin')
        core.resources['blocked-alias'] = resource('blocked-alias', alias, blocked=True)
        app.new({'model': 'p/m'})
        self.assertEqual(json.loads(self.spawn(core)['env']['VQRO_PI_ACCOUNT'])['id'], 'b')

    def test_admitted_spawn_failure_consumes_choice_without_rollback_or_retry(self):
        core, app = self.fixture([profile('normal')], [account('a'), account('b')], 'round_robin')
        original = core.call
        def fail_spawn(method, args):
            if method == 'resource.spawn':
                core.calls.append((method, copy.deepcopy(args)))
                raise VqroError('native outcome unknown', 'disconnected')
            return original(method, args)
        with mock.patch.object(core, 'call', side_effect=fail_spawn), self.assertRaises(VqroError):
            app.new({'model': 'p/m'})
        self.assertEqual(core.value('doc/accounts/round-robin/pi'), {'last': 'a'})
        self.spawn(core)

    def test_oversized_composed_argv_refuses_before_rotation_write(self):
        row = {'name': 'normal', 'argv': ['pi1'] + ['--no-tools'] * 62}
        core, app = self.fixture([row], [account('a')], 'round_robin')
        before = copy.deepcopy((core.entries, core.live, core.transactions))
        with self.assertRaises(VqroError):
            app.new({'model': 'p/m'})
        self.assertEqual((core.entries, core.live, core.transactions), before)
        self.assertFalse(any(method == 'resource.spawn' for method, _ in core.calls))

    def test_no_compatible_account_does_not_silently_use_normal(self):
        for mode in ('ask', 'round_robin', 'most_remaining_capacity'):
            core, app = self.fixture([profile('normal')], [account('foreign', 'q')], mode)
            error = self.refusal(core, app, {'model': 'p/m'}, 'invalid')
            self.assertEqual(error.data['accounts'], [{'account': 'normal', 'label': 'Shared runtime login'}])
            alternative = json.loads(error.data['next']['argv'][-1])
            self.assertEqual(alternative['model'], 'p/m')
            self.assertEqual(alternative['account'], 'normal')

    def test_foreign_explicit_account_refuses_without_consuming_rotation(self):
        core, app = self.fixture([profile('normal')], [account('foreign', 'q')], 'round_robin')
        self.refusal(core, app, {'model': 'p/m', 'account': 'foreign'})

    def test_account_picker_filters_and_keeps_qualified_model_and_thinking(self):
        core, app = self.fixture([profile('normal')], [account('foreign', 'q'), account('a')], script=False)
        result = app.new({'model': 'p/m', 'thinking': 'high', 'cwd': './work'})
        rows = core.live[result['client']['popup']['view']]['items']
        choices = [row['args'] for row in rows if row.get('command')]
        self.assertEqual([row['account'] for row in choices], ['normal', 'a'])
        for row in choices:
            self.assertEqual((row['runtime'], row['model'], row['thinking'], row['cwd']), ('normal', 'p/m', 'high', './work'))
        self.assertFalse(any(method == 'resource.spawn' for method, _ in core.calls))

    def test_alias_model_syntax_is_corrected_not_used_to_infer_an_account(self):
        core, app = self.fixture([profile('normal')], [account('a')])
        error = self.refusal(core, app, {'model': 'vqro-account-a/m'})
        alternative = json.loads(error.data['next']['argv'][-1])
        self.assertEqual((alternative['model'], alternative['account']), ('p/m', 'a'))

    def test_stale_account_revision_still_refuses(self):
        core, app = self.fixture([profile('normal')], [account('a')], 'round_robin')
        self.refusal(core, app, {'model': 'p/m', '_account_revision': 999}, 'stale')

    def test_starting_and_late_finish_keep_captured_runtime_without_extra_spawn(self):
        core, app = self.fixture([profile('captured', 'p')])
        core.make_agent = False
        core.command_deadline = lambda default_ms: time.monotonic() + 1
        answer = app.new({'model': 'p/m'})
        self.assertEqual(answer['state'], 'starting')
        self.assertEqual(answer['launch_selection']['runtime'], 'captured')
        core.apply([{'op': 'set', 'key': pi.SETTINGS, 'value': {'runtimes': [profile('changed', 'q')]}}], 'changed')
        core.add_agent()
        core.command_deadline = lambda default_ms: time.monotonic() + 30
        result = core._agent_launches.finish({'host': answer['host']})
        self.assertEqual(result['launch_selection']['runtime'], 'captured')
        self.assertEqual(core._agent_launches.finish({'host': answer['host']})['launch_selection'], result['launch_selection'])
        self.spawn(core)

    def test_ended_start_keeps_selection_without_respawn(self):
        core, app = self.fixture([profile('chosen', 'p')])
        core.make_agent = False
        core.command_deadline = lambda default_ms: time.monotonic() + 1
        result = app.new({'model': 'p/m'})
        core.resources[result['host']]['state'] = 'finished'
        core.command_deadline = lambda default_ms: time.monotonic() + 30
        result = core._agent_launches.finish({'host': result['host']})
        self.assertEqual(result['state'], 'ended')
        self.assertEqual(result['launch_selection']['runtime'], 'chosen')
        self.spawn(core)

    def test_setup_cut_short_keeps_selection(self):
        core, app = self.fixture([profile('chosen', 'p')])
        with mock.patch.object(app, 'initialize_request_route', side_effect=VqroError('lost', 'unavailable')):
            result = app.new({'model': 'p/m'})
        self.assertEqual(result['state'], 'partial')
        self.assertEqual(result['launch_selection']['runtime'], 'chosen')
        self.spawn(core)

    def test_no_model_ui_picker_and_explicit_legacy_selectors_remain(self):
        core, app = self.fixture([profile('one'), profile('two')], script=False)
        result = app.new({'thinking': 'high', 'context': {'layout': 'main'}})
        self.assertEqual(result['client']['popup']['view'], 'pi-runtimes')
        self.assertEqual(core.live['pi-runtimes']['items'][1]['args']['thinking'], 'high')
        answer = app.new({'value': 'two', 'model': 'native-selector', 'account': 'normal'})
        self.assertEqual(answer['launch_selection']['runtime'], 'two')
        self.assertEqual(self.spawn(core)['argv'][-2:], ['--model', 'native-selector'])


if __name__ == '__main__':
    unittest.main()
