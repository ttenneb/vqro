"""Development-only checks of repository fixtures and Rust bridge source.

The offline installed accounts suite retains behavioural fake-core controls;
these two checks additionally need files that are not installed as unit assets.
"""
from pathlib import Path
import unittest


class AccountsSourceContracts(unittest.TestCase):
    def test_tier1_uses_same_account_and_keeps_configured_fact_in_declaration(self):
        import test_tier1 as fixture
        from accounts import Accounts
        f = fixture.Tier1Tests()
        f.setUp()
        try:
            # Named Claude is separately tested as an explicit refusal.
            f.configure(pi=['pi1'])
            Accounts(f.core).add({'id': 'work', 'label': 'Work', 'runtime': 'pi', 'kind': 'subscription',
                                  'provider': 'anthropic', 'native_provider': 'vqro_work'})
            self.assertIn('popup', f.launch('pi')['client'])
            self.assertEqual(f.spawns(), [])
            f.launch('pi', account='work')
            self.assertNotIn('PI_CODING_AGENT_DIR', f.spawns()[0]['env'])
            self.assertEqual(f.core.value('doc/agents/terminals/r1')['account']['id'], 'work')
        finally:
            f.tearDown()

    def test_public_command_fake_contract_tracks_the_actual_bridge_closed_allowlist(self):
        root = Path(__file__).resolve().parents[1] / 'src/bin/vqro-bridge-pi'
        command = (root / 'main.rs').read_text(encoding='utf-8').split('async fn command(', 1)[1].split('\nasync fn ', 1)[0]
        self.assertIn('["v","caps_rev","epoch","guard","cause","correlation","name","args"]', command)
        self.assertIn('Some(Value::String(text)) if text.len()<=16*1024',
                      (root / 'commands.rs').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
