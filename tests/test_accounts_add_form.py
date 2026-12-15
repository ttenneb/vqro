"""Guided account registration edits metadata only; native reference discovery stays in its existing flow."""
import copy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))
sys.path[:0] = [str(EXT), str(Path(__file__).resolve().parent)]
from account_credentials import SETTINGS, snapshot, selection_problem
from accounts import Accounts
from agent_fixture import FakeCore
from vqro_ext import VqroError
import test_codex_saved_logins as saved


class AddAccountForm(unittest.TestCase):
    def setUp(self):
        self.core = FakeCore('accounts')
        self.core.providers['credential-host'] = {'role': 'backend', 'state': 'connected', 'name': 'Execution host'}
        self.app = Accounts(self.core)

    def open(self):
        self.app.add({})
        return self.panel()

    def panel(self):
        return self.core.live['accounts-add']

    def field(self, stage):
        return next(row for row in self.panel()['items'] if row.get('args', {}).get('_form') == stage)

    def change(self, stage, *, value=None, text=None):
        row = self.field(stage)
        args = dict(row['args'])
        args.update({'text': text} if text is not None else {'value': value})
        return self.core.handlers[row['command']](args)

    def pi_preview(self, label='Pi B', provider='anthropic'):
        self.open()
        self.change('runtime', value='pi')
        self.change('provider', value=provider)
        self.change('label', text=label)
        return copy.deepcopy(self.field('save')['args'])

    def test_default_add_is_guided_and_json_is_explicitly_advanced(self):
        self.app.show({})
        rows = self.core.live['accounts']['items']
        add = next(row for row in rows if row.get('text') == 'Add account…')
        self.assertEqual(add['command'], 'accounts.add')
        self.assertNotIn('input', add)
        advanced = next(row for row in rows if 'Advanced' in row.get('text', '') and row.get('command') == 'accounts.add')
        self.assertIn('JSON', advanced['input'])
        answer = self.open()
        self.assertIn('view/accounts-add', self.core.entries)
        runtime = self.field('runtime')
        self.assertEqual({option['value'] for option in runtime['options']}, {'pi', 'claude', 'codex'})
        self.assertNotIn('input', runtime)
        self.assertEqual(runtime['type'], 'select')
        self.assertTrue(any('Advanced' in row.get('text', '') for row in answer['items']))

    def test_pi_picker_label_preview_and_one_existing_cas_writer(self):
        self.core.calls.clear()
        with patch.object(Path, 'open', side_effect=AssertionError('no credential files')):
            args = self.pi_preview()
            before = len(self.core.transactions)
            self.app.add(args)
        rows, _ = snapshot(self.core)
        self.assertEqual(len(self.core.transactions), before + 1)
        self.assertEqual(rows, [{'id': 'pi-b', 'label': 'Pi B', 'runtime': 'pi', 'provider': 'anthropic',
                                 'kind': 'subscription', 'native_provider': 'vqro-pi-b'}])
        self.assertIsNone(selection_problem(rows[0]))
        self.assertFalse(any(method in ('resource.spawn', 'resource.invoke', 'terminal.input') for method, _ in self.core.calls))

    def test_provider_is_picked_from_approved_runtime_choices_never_free_text(self):
        self.open(); self.change('runtime', value='pi')
        provider = self.field('provider')
        self.assertNotIn('input', provider)
        self.assertEqual(provider['type'], 'select')
        self.assertEqual({row['value'] for row in provider['options']}, {'anthropic', 'openai-codex'})
        before = copy.deepcopy(snapshot(self.core))
        with self.assertRaises(VqroError):
            self.app.add(dict(provider['args'], value='unlisted-provider'))
        self.assertEqual(snapshot(self.core), before)

    def test_slug_and_native_alias_collisions_unicode_and_reserved_ids(self):
        from accounts_form import propose_account
        rows = [{'id': 'pi-b', 'native_provider': 'vqro-old'},
                {'id': 'other', 'native_provider': 'vqro-pi-b-2'}]
        original = copy.deepcopy(rows)
        row = propose_account(rows, 'pi', 'anthropic', 'Pi B')
        self.assertEqual((row['id'], row['native_provider']), ('pi-b-3', 'vqro-pi-b-3'))
        self.assertEqual(rows, original)
        for label, expected in (('Café Work', 'cafe-work'), ('中文', 'account'), ('normal', 'normal-2')):
            with self.subTest(label=label):
                row = propose_account([], 'pi', 'anthropic', label)
                self.assertEqual(row['id'], expected)
                self.assertIsNone(selection_problem(row))
        row = propose_account([], 'pi', 'anthropic', 'x' * 128)
        self.assertLessEqual(len(row['id']), 64)
        self.assertLessEqual(len(row['native_provider']), 64)
        for label in ('', 'bad\nlabel', 'x' * 129, None):
            with self.subTest(label=label), self.assertRaises(VqroError):
                propose_account([], 'pi', 'anthropic', label)

    def test_stale_or_tampered_preview_never_silently_renames_or_writes(self):
        args = self.pi_preview('Work')
        self.app.add({'id': 'other', 'label': 'Other', 'runtime': 'pi', 'provider': 'anthropic',
                      'kind': 'subscription', 'native_provider': 'vqro-other'})
        before = copy.deepcopy(snapshot(self.core))
        with self.assertRaises(VqroError) as stale:
            self.app.add(args)
        self.assertEqual(stale.exception.kind, 'stale')
        self.assertEqual(snapshot(self.core), before)
        args = self.pi_preview('New')
        with self.assertRaises(VqroError):
            self.app.add(dict(args, _preview_hash='0' * 64))
        self.assertEqual(snapshot(self.core), before)

    def test_provider_change_after_preview_requires_another_preview(self):
        args = self.pi_preview('Bound provider', 'anthropic')
        args['provider'] = 'openai-codex'
        before = len(self.core.transactions)
        with self.assertRaisesRegex(VqroError, 'changed since preview; preview again'):
            self.app.add(args)
        self.assertEqual(len(self.core.transactions), before)
        self.assertEqual(snapshot(self.core)[0], [])

    def test_preview_hash_covers_the_whole_normalized_record(self):
        from accounts_form import preview_hash, propose_account
        pi = propose_account([], 'pi', 'anthropic', 'Pi B')
        claude = propose_account([], 'claude', 'anthropic', 'Claude B', host='credential-host', secret_ref='a' * 32)
        for account in (pi, claude):
            self.assertEqual(preview_hash(account), preview_hash(dict(reversed(list(account.items())))))
            for field in account:
                changed = dict(account, **{field: account[field] + '-different'})
                with self.subTest(runtime=account['runtime'], field=field):
                    self.assertNotEqual(preview_hash(account), preview_hash(changed))
        args = self.pi_preview('Hash body')
        expected = propose_account([], 'pi', 'anthropic', 'Hash body')
        self.assertEqual(args['_preview_hash'], preview_hash(expected))

    def test_backend_change_with_old_reference_after_preview_requires_another_preview(self):
        self.core.providers['other-host'] = {'role': 'backend', 'state': 'connected'}
        self.open(); self.change('runtime', value='claude'); self.change('label', text='Bound backend')
        self.change('host', value='credential-host'); self.change('reference', text='a' * 32)
        args = copy.deepcopy(self.field('save')['args'])
        args['host'] = 'other-host'  # bypassing the ordinary backend-stage reference clearing
        before = len(self.core.transactions)
        with self.assertRaisesRegex(VqroError, 'changed since preview; preview again'):
            self.app.add(args)
        self.assertEqual(len(self.core.transactions), before)
        self.assertEqual(snapshot(self.core)[0], [])

    def test_claude_collects_only_existing_backend_and_opaque_reference(self):
        self.open(); self.change('runtime', value='claude')
        self.change('label', text='Claude B')
        hosts = self.field('host')
        self.assertEqual([option['value'] for option in hosts['options']], ['credential-host'])
        self.change('host', value='credential-host')
        self.change('reference', text='a' * 32)
        args = copy.deepcopy(self.field('save')['args'])
        self.core.calls.clear()
        with patch.object(Path, 'open', side_effect=AssertionError('no keychain/token reads')):
            self.app.add(args)
        row = snapshot(self.core)[0][0]
        self.assertEqual(row, {'id': 'claude-b', 'label': 'Claude B', 'runtime': 'claude', 'provider': 'anthropic',
                               'kind': 'subscription', 'host': 'credential-host', 'secret_ref': 'a' * 32})
        self.assertIsNone(selection_problem(row))
        self.assertFalse(any(method in ('resource.spawn', 'resource.invoke', 'terminal.input') for method, _ in self.core.calls))

    def test_changing_backend_clears_reference_and_disconnected_host_cannot_save(self):
        self.core.providers['other-host'] = {'role': 'backend', 'state': 'connected'}
        self.open(); self.change('runtime', value='claude'); self.change('label', text='Claude')
        self.change('host', value='credential-host'); self.change('reference', text='b' * 32)
        self.change('host', value='other-host')
        self.assertFalse(any(row.get('args', {}).get('_form') == 'save' for row in self.panel()['items']))
        self.assertNotIn('b' * 32, json.dumps(self.panel()))
        self.change('reference', text='c' * 32)
        args = copy.deepcopy(self.field('save')['args'])
        self.core.providers['other-host']['state'] = 'disconnected'
        with self.assertRaises(VqroError): self.app.add(args)
        self.assertEqual(snapshot(self.core)[0], [])

    def test_form_rejects_tokens_bad_labels_and_overridden_billing_kind_with_plain_errors(self):
        self.open(); self.change('runtime', value='pi')
        for args in ({'_form': 'open', 'token': 'PRIVATE_SENTINEL'},
                     dict(self.field('label')['args'], text='PRIVATE_SENTINEL\n'),
                     {'_form': 'save', 'runtime': 'pi', 'kind': 'api_key'}):
            with self.subTest(args=args), self.assertRaises(VqroError) as raised:
                self.app.add(args)
            self.assertNotIn('PRIVATE_SENTINEL', str(raised.exception))
            self.assertEqual(snapshot(self.core)[0], [])
        self.open(); self.change('runtime', value='claude'); self.change('host', value='credential-host')
        with self.assertRaises(VqroError) as raised:
            self.change('reference', text='PRIVATE_SENTINEL')
        self.assertNotIn('PRIVATE_SENTINEL', str(raised.exception))
        self.assertEqual(snapshot(self.core)[0], [])

    def test_runtime_changes_clear_backend_reference_and_no_backend_has_help_not_empty_picker(self):
        self.open(); self.change('runtime', value='claude'); self.change('label', text='Shared label')
        self.change('host', value='credential-host'); self.change('reference', text='a' * 32)
        self.change('runtime', value='pi')
        self.assertNotIn('a' * 32, json.dumps(self.panel()))
        self.assertNotIn('credential-host', json.dumps(self.panel()))
        self.assertIn('Shared label', json.dumps(self.panel()))
        self.core.providers.clear()
        self.change('runtime', value='claude')
        self.assertIn('No connected execution backend', json.dumps(self.panel()))
        self.assertFalse(any(row.get('args', {}).get('_form') == 'host' for row in self.panel()['items']))
        self.assertEqual(snapshot(self.core)[0], [])

    def test_empty_choices_give_native_sign_in_guidance_and_advanced_api_is_unchanged(self):
        self.open(); self.change('runtime', value='codex')
        action = next(row for row in self.panel()['items'] if row.get('command') == 'accounts.codex.logins')
        self.assertTrue(action['args']['_guided'])
        self.core.handlers[action['command']](action['args'])
        shown = json.dumps(self.core.live['accounts-codex-logins'])
        self.assertIn('Sign in', shown)
        self.assertIn('accounts.show', shown)
        self.assertEqual(snapshot(self.core)[0], [])
        row = {'id': 'advanced', 'label': 'Advanced', 'runtime': 'pi', 'provider': 'custom-provider',
               'kind': 'subscription', 'native_provider': 'custom-alias'}
        self.app.add({'text': json.dumps(row)})
        self.assertEqual(snapshot(self.core)[0], [row])


class GuidedCodex(unittest.TestCase):
    def choice(self, core, app):
        app.add({}); app.add({'_form': 'runtime', 'value': 'codex'})
        entry = next(row for row in core.live['accounts-add']['items'] if row.get('command') == 'accounts.codex.logins')
        core.handlers[entry['command']](entry['args'])
        host = next(row for row in core.live[saved.VIEW]['items'] if row.get('command') == 'accounts.codex.logins.list')
        core.handlers[host['command']](host['args'])
        return copy.deepcopy(next(row for row in core.live[saved.VIEW]['items'] if row.get('command') == 'accounts.codex.logins.add'))

    def test_existing_protected_picker_keeps_real_reference_but_generates_slug_id(self):
        core = saved.NativeCore(); app = Accounts(core)
        pick = self.choice(core, app)
        self.assertTrue(pick['args']['_guided'])
        before = len(core.transactions)
        core.handlers[pick['command']](dict(pick['args'], text='Codex Work'))
        row = snapshot(core)[0][0]
        self.assertEqual(len(core.transactions), before + 1)
        self.assertEqual(row['id'], 'codex-work')
        self.assertEqual(row['provider'], 'openai')
        self.assertEqual(row['kind'], 'subscription')
        self.assertEqual(row['login_ref'], {'sessionId': 'saved-a', 'accountId': 'workspace-a'})
        self.assertFalse(any(method in ('resource.spawn', 'terminal.input') for method, _ in core.calls))
        self.assertTrue(all(params['args']['name'] == '_account.list' for method, params in core.calls if method == 'resource.invoke'))

    def test_guided_codex_still_refuses_native_or_registry_or_host_drift(self):
        for change in ('removed', 'epoch', 'registry'):
            with self.subTest(change=change):
                core = saved.NativeCore(); app = Accounts(core); pick = self.choice(core, app)
                if change == 'removed': core.logins.clear()
                elif change == 'epoch': core.resources['codex-a']['data']['agent']['epoch'] = 'replacement'
                else: core.apply([{'op': 'set', 'key': SETTINGS, 'value': {'accounts': []}}], 'external change')
                before = len(core.transactions)
                with self.assertRaises(VqroError):
                    core.handlers[pick['command']](dict(pick['args'], text='Work'))
                self.assertEqual(len(core.transactions), before)
                self.assertEqual(snapshot(core)[0], [])

    def test_no_native_logins_explains_sign_in_without_launching_it(self):
        core = saved.NativeCore(); app = Accounts(core); core.logins.clear()
        app.saved_logins.open({'_guided': True})
        host = next(row for row in core.live[saved.VIEW]['items'] if row.get('command') == 'accounts.codex.logins.list')
        core.handlers[host['command']](host['args'])
        panel = core.live[saved.VIEW]
        self.assertIn('Sign in', json.dumps(panel))
        self.assertFalse(any(row.get('command') == 'accounts.codex.logins.add' for row in panel['items']))
        self.assertTrue(any(row.get('command') == 'accounts.show' for row in panel['items']))
        self.assertFalse(any(method in ('resource.spawn', 'terminal.input') for method, _ in core.calls))
        self.assertEqual(snapshot(core)[0], [])


if __name__ == '__main__': unittest.main()
