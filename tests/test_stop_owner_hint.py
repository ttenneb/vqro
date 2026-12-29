"""Cooperative refusal wording only; callbacks are fake, no shell/native execution."""
import copy
import unittest

import test_agents_stop_authority as base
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
        self.assertEqual(caught.exception.kind, 'not_authorized')
        self.assertFalse(self.native())
        self.assertEqual(self.core.live, before)
        return str(caught.exception)

    def test_unbound_core_client_gets_lookup_command_without_raw_owner(self):
        self.core.entries['doc/principals/owner']['value'] = 'p:private-owner-not-for-error'
        self.core.caller_record = dict(principal='undeclared', actor='undeclared', initiator=None,
                                       author='client:boot:77')
        message = self.deny()
        self.assertIn('next: VQRO_PRINCIPAL="$(vqro call workspace.get ', message)
        self.assertIn('doc/principals/owner', message)
        self.assertIn('vqro run agents.stop', message)
        self.assertIn('"resource":"r2"', message)
        self.assertNotIn('p:private-owner-not-for-error', message)
        self.assertNotIn('ask its owner or launcher', message)

    def test_declared_agent_gets_ask_owner_not_identity_borrowing_command(self):
        self.caller('p:peer')
        self.core.caller_record['author'] = 'client:boot:88'
        self.core.resources['r3'] = copy.deepcopy(self.core.resources['r2'])
        self.core.resources['r3'].update(id='r3', principal='p:peer')
        self.core.resources['r3']['data']['agent']['principal'] = 'p:peer'
        message = self.deny()
        self.assertIn('next: ask its owner or launcher to stop it', message)
        self.assertNotIn('VQRO_PRINCIPAL', message)
        self.assertNotIn('workspace.get', message)

    def test_missing_or_contradictory_callback_does_not_get_owner_command(self):
        for caller in ({}, {'principal': 'undeclared', 'actor': 'p:peer', 'initiator': None,
                           'author': 'client:boot:99'},
                       {'principal': 'undeclared', 'actor': 'undeclared', 'initiator': None,
                        'author': 'provider:boot:99'}):
            with self.subTest(caller=caller):
                self.core.caller_record = caller
                message = self.deny()
                self.assertIn('next: ask its owner or launcher to stop it', message)
                self.assertNotIn('VQRO_PRINCIPAL', message)

    def test_context_projection_alias_cannot_replace_the_sdk_author_field(self):
        # Extension.caller uses author; only agents.context renames it actual_author.
        self.core.caller_record = dict(principal='undeclared', actor='undeclared', initiator=None,
                                       author='provider:boot:99', actual_author='client:boot:99')
        message = self.deny()
        self.assertIn('next: ask its owner or launcher to stop it', message)
        self.assertNotIn('VQRO_PRINCIPAL', message)


if __name__ == '__main__':
    unittest.main()
