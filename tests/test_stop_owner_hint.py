"""Cooperative refusal wording only; callbacks are fake, no shell/native execution."""
import copy
from pathlib import Path
import unittest

import test_agents_stop_authority as base
import agents
from vqro_ext import VqroError


class StopOwnerHintTests(unittest.TestCase):
    setUp = base.StopAuthorityTests.setUp
    command = base.StopAuthorityTests.command
    native = base.StopAuthorityTests.native
    caller = base.StopAuthorityTests.caller

    def deny(self):
        before = copy.deepcopy(self.core.live)
        with self.assertRaises(VqroError) as caught:
            self.command('stop', resource='r2', how='auto', confirm=True)
        error = caught.exception
        self.assertEqual(error.kind, 'not_authorized')
        self.assertFalse(self.native())
        self.assertEqual(self.core.live, before)
        self.assertIsInstance(error.data, dict)
        self.assertEqual(error.data.get('kind'), 'not_authorized')
        self.assertEqual(error.data.get('outcome'), 'rejected')
        self.assertIsInstance(error.data.get('next', {}).get('text'), str)
        return error

    def test_documented_owner_line_is_the_actual_recovery_command(self):
        recipe = Path(__file__).resolve().parents[1] / 'docs/recipes/agent-identity-inbox.md'
        self.assertEqual(recipe.read_text().splitlines().count(agents._stop_owner_command('rN')), 1)

    def test_unbound_core_client_gets_lookup_command_without_raw_owner(self):
        self.core.entries['doc/principals/owner']['value'] = 'p:private-owner-not-for-error'
        self.core.caller_record = dict(principal='undeclared', actor='undeclared', initiator=None,
                                       author='client:boot:77')
        error = self.deny()
        command = error.data['next']['text']
        self.assertTrue(command.startswith('VQRO_PRINCIPAL="$(vqro call workspace.get '))
        self.assertIn('doc/principals/owner', command)
        self.assertIn('vqro run agents.stop', command)
        self.assertIn('"resource":"r2"', command)
        self.assertNotIn('p:private-owner-not-for-error', str(error) + command)
        self.assertNotIn('ask its owner or launcher', command)
        self.assertNotIn('VQRO_PRINCIPAL', str(error), 'headline is not a shell command')
        self.assertNotIn('(not_authorized)', command)

    def test_declared_agent_gets_ask_owner_not_identity_borrowing_command(self):
        self.caller('p:peer')
        self.core.caller_record['author'] = 'client:boot:88'
        self.core.resources['r3'] = copy.deepcopy(self.core.resources['r2'])
        self.core.resources['r3'].update(id='r3', principal='p:peer')
        self.core.resources['r3']['data']['agent']['principal'] = 'p:peer'
        error = self.deny()
        self.assertEqual(error.data['next']['text'], 'ask its owner or launcher to stop it')
        self.assertNotIn('VQRO_PRINCIPAL', str(error) + error.data['next']['text'])
        self.assertNotIn('workspace.get', str(error) + error.data['next']['text'])

    def test_missing_or_contradictory_callback_does_not_get_owner_command(self):
        for caller in ({}, {'principal': 'undeclared', 'actor': 'p:peer', 'initiator': None,
                           'author': 'client:boot:99'},
                       {'principal': 'undeclared', 'actor': 'undeclared', 'initiator': None,
                        'author': 'provider:boot:99'}):
            with self.subTest(caller=caller):
                self.core.caller_record = caller
                error = self.deny()
                self.assertEqual(error.data['next']['text'], 'ask its owner or launcher to stop it')
                self.assertNotIn('VQRO_PRINCIPAL', str(error) + error.data['next']['text'])

    def test_context_projection_alias_cannot_replace_the_sdk_author_field(self):
        # Extension.caller uses author; only agents.context renames it actual_author.
        self.core.caller_record = dict(principal='undeclared', actor='undeclared', initiator=None,
                                       author='provider:boot:99', actual_author='client:boot:99')
        error = self.deny()
        self.assertEqual(error.data['next']['text'], 'ask its owner or launcher to stop it')
        self.assertNotIn('VQRO_PRINCIPAL', str(error) + error.data['next']['text'])


if __name__ == '__main__':
    unittest.main()
