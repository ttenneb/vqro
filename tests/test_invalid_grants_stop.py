"""Current production Agents Stop handler over fake RPC only; never a live stop."""
import copy
import unittest
import test_agents_stop_authority as fixture
from coordination_policy import GRANTS
from vqro_ext import VqroError


class InvalidRowStopTests(unittest.TestCase):
    setUp = fixture.StopAuthorityTests.setUp
    command = fixture.StopAuthorityTests.command
    caller = fixture.StopAuthorityTests.caller
    grant = fixture.StopAuthorityTests.grant
    native = fixture.StopAuthorityTests.native

    def test_valid_stop_grant_survives_an_unrelated_invalid_row(self):
        self.caller()
        self.grant()
        self.core.entries[GRANTS + 'unrelated-bad'] = {'version': 1, 'value': {
            'who': 'p:elsewhere', 'on': '*', 'can': ['future.right']}}
        before = copy.deepcopy(self.core.entries)
        result = self.command('stop', resource='r2', how='auto', confirm=True)
        self.assertEqual(result['outcome'], 'accepted')
        self.assertEqual(len(self.native()), 1)
        self.assertEqual(self.core.entries, before)

    def test_mixed_unknown_stop_row_never_grants_partial_stop(self):
        self.caller()
        self.core.entries[GRANTS + 'mixed'] = {'version': 1, 'value': {
            'who': 'p:other', 'on': 'agent:r2', 'can': ['stop', 'future.right']}}
        before = copy.deepcopy(self.core.live)
        with self.assertRaises(VqroError) as caught:
            self.command('stop', resource='r2', how='auto', confirm=True)
        self.assertEqual(caught.exception.kind, 'not_authorized')
        self.assertEqual(caught.exception.data['outcome'], 'rejected')
        self.assertFalse(self.native())
        self.assertEqual(self.core.live, before)


if __name__ == '__main__':
    unittest.main()
