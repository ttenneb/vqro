"""Pi TUI command guidance is UI-only, not a new slash dispatcher or native login route."""
import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions'))
import agents
import test_agent_pane as pane

BUILTINS = {'settings', 'model', 'tree', 'thinking', 'scoped-models', 'export', 'import', 'share', 'bug',
            'copy', 'name', 'session', 'changelog', 'hotkeys', 'fork', 'clone', 'trust', 'login', 'logout',
            'new', 'compact', 'resume', 'reload', 'quit'}


class PiTerminalGuidance(unittest.TestCase):
    feed = pane.AgentPane.feed

    def setUp(self):
        pane.AgentPane.setUp(self)
        self.core.providers['items']['capabilities'].update({'agent.send': {}, 'agent.command': {}})
        self.resource = self.core.resources['r2']
        self.resource['data']['agent'] = {'v': 0, 'state': 'idle', 'lifecycle': 'live',
            'caps': {'rev': 3, 'agent.send': {'modes': {'start': {}, 'boundary': {}}}, 'agent.command': {}}}
        self.metadata('1.5.2')

    def metadata(self, version, name='Pi', commands=None, seq=None):
        startup = {'runtime': {'name': name, 'version': version}, 'commands': commands or []}
        if seq is None:
            self.feed(pane.snapshot({('startup', 'current'): startup}))
        else:
            self.feed(pane.line({'op': 'put', 'seq': seq, 'kind': 'startup', 'id': 'current', 'rev': seq + 1, 'value': startup}))

    def submit(self, text, **extra):
        row = next(row for row in self.agents.bottom_rows(self.resource) if row.get('type') == 'composer')
        self.core.calls.clear()
        return self.agents.compose(dict(row['args'], mode='auto', text=text, **extra))

    def notice(self):
        return next(row for row in self.agents.panel(self.resource)['items'] if row.get('id') == 'compose-refusal')

    def test_qualified_public_registry_and_all_local_or_refused_builtins_never_send_to_pi(self):
        self.assertEqual(set(agents.PI_TERMINAL_COMMANDS), BUILTINS)
        for version in ('0.87.0', '1.5.2'):
            self.metadata(version)
            for name in sorted(BUILTINS):
                with self.subTest(version=version, command=name):
                    if name == 'session':
                        before = set(self.agents.send_queue.records)
                        reply = self.submit('/session')
                        self.assertEqual(reply['client']['popup']['view'], 'agents-session-r2')
                        self.assertEqual(set(self.agents.send_queue.records), before)
                        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
                        continue
                    with self.assertRaises(pane.VqroError) as rejected:
                        self.submit('/' + name)
                    self.assertEqual(rejected.exception.kind, 'unsupported')
                    self.assertIn('/' + name + ' is a Pi terminal command', str(rejected.exception))
                    self.assertIn('Nothing was sent', str(rejected.exception))
                    self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
                    row = self.notice()
                    action = next(action for action in row['actions'] if action['command'] == 'accounts.show')
                    self.assertNotIn('args', action, 'do not choose an account or start a sign-in automatically')

    def test_login_explains_accounts_sign_in_and_does_not_retain_login_arguments(self):
        with self.assertRaises(pane.VqroError) as rejected:
            self.submit('/login PRIVATE-ARGUMENT')
        self.assertIn('Accounts', str(rejected.exception))
        self.assertIn('Sign in', str(rejected.exception))
        self.assertNotIn('PRIVATE-ARGUMENT', str(rejected.exception))
        self.assertNotIn('PRIVATE-ARGUMENT', json.dumps(self.notice()))
        self.assertNotIn('PRIVATE-ARGUMENT', json.dumps(self.agents.compose_refusals))
        self.assertFalse(any(method in ('resource.invoke', 'workspace.apply', 'workspace.transact') for method, _ in self.core.calls))

    def test_advertised_custom_command_with_builtin_name_keeps_existing_dispatch(self):
        self.metadata('1.5.2', commands=[{'name': 'login', 'kind': 'extension'}])
        self.submit('/login literal argument')
        sent = [params for method, params in self.core.calls if method == 'resource.invoke']
        self.assertEqual(sent[-1]['op'], 'agent.command')
        self.assertEqual(sent[-1]['args']['name'], 'login')
        self.assertEqual(sent[-1]['args']['args'], 'literal argument')
        self.assertFalse(any(row.get('id') == 'compose-refusal' for row in self.agents.panel(self.resource)['items']))

    def test_unknown_unqualified_and_non_pi_inputs_keep_literal_send_path(self):
        for runtime, version, text in (('Pi', '1.5.2', '/unlisted'), ('Pi', 'future', '/login'),
                                       ('Codex', '1.5.2', '/login'), ('Pi', None, '/login'),
                                       ('Pi', [], '/login'), ('Pi', {}, '/login'),
                                       ('Pi', '1.5.2', '/LOGIN'), ('Pi', '1.5.2', '/ login')):
            with self.subTest(runtime=runtime, version=version, text=text):
                self.metadata(version, name=runtime)
                self.submit(text)
                sent = [params for method, params in self.core.calls if method == 'resource.invoke']
                self.assertEqual(sent[-1]['op'], 'agent.send')
                self.assertEqual(sent[-1]['args']['content'][0]['text'], text)

    def test_public_send_api_is_still_literal_even_for_a_known_terminal_command(self):
        self.core.calls.clear()
        self.agents.send({'resource': 'r2', 'mode': 'start', 'text': '/login'})
        sent = [params for method, params in self.core.calls if method == 'resource.invoke']
        self.assertEqual(sent[-1]['op'], 'agent.send')
        self.assertEqual(sent[-1]['args']['content'][0]['text'], '/login')

    def test_refusal_notice_clears_on_next_valid_attempt_or_inventory_change(self):
        with self.assertRaises(pane.VqroError):
            self.submit('/login')
        self.assertIn('Pi terminal command', self.notice()['text'])
        self.metadata('1.5.2', commands=[{'name': 'login'}], seq=1)
        self.assertFalse(any(row.get('id') == 'compose-refusal' for row in self.agents.panel(self.resource)['items']))
        with self.assertRaises(pane.VqroError):
            self.submit('/logout')
        self.submit('ordinary text')
        self.assertFalse(any(row.get('id') == 'compose-refusal' for row in self.agents.panel(self.resource)['items']))

    def test_capability_change_or_resource_removal_invalidates_the_notice(self):
        with self.assertRaises(pane.VqroError):
            self.submit('/login')
        self.resource['data']['agent']['caps']['rev'] = 4
        self.assertFalse(any(row.get('id') == 'compose-refusal' for row in self.agents.panel(self.resource)['items']))
        with self.assertRaises(pane.VqroError):
            self.submit('/logout')
        self.agents.publish_gone('r2')
        self.assertNotIn('r2', self.agents.compose_refusals)

    def test_stale_composer_still_fails_before_guidance_or_effects(self):
        row = next(row for row in self.agents.bottom_rows(self.resource) if row.get('type') == 'composer')
        self.core.calls.clear()
        with self.assertRaises(pane.VqroError) as rejected:
            self.agents.compose(dict(row['args'], caps_rev=-1, mode='auto', text='/login'))
        self.assertEqual(rejected.exception.kind, 'stale')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        self.assertFalse(any(row.get('id') == 'compose-refusal' for row in self.agents.panel(self.resource)['items']))


if __name__ == '__main__':
    unittest.main()
