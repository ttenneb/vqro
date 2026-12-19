"""Deterministic source guards for command discovery's global-core-lock boundary."""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def command_arm(method):
    source = (ROOT / 'src/server.rs').read_text()
    return source.split('"' + method + '" => {', 1)[1].split('\n        }', 1)[0]


class DiscoveryLockScope(unittest.TestCase):
    def test_dispatch_captures_facts_then_encodes_without_the_core_guard(self):
        arm = command_arm('command.list')
        self.assertIn('crate::commands::capture(core)', arm)
        self.assertIn('captured.reply(query)', arm)
        self.assertNotIn('core.lock()', arm)
        source = (ROOT / 'src/commands.rs').read_text()
        capture = source.split('pub fn capture(core:', 1)[1].split('\n}\n', 1)[0]
        self.assertIn('CommandInfo::capture', capture)
        self.assertNotIn('to_json', capture)
        self.assertNotIn('encoded_bytes', capture)
        self.assertNotIn('.reply(', capture)
        self.assertNotIn('.metadata.bytes()', capture)

    def test_registration_precomputes_charges_before_lock_and_only_uses_arithmetic_inside(self):
        arm = command_arm('command.register')
        before, inside = arm.split('let mut c = core.lock().unwrap();', 1)
        self.assertIn('CommandDefinition::new', before)
        self.assertNotIn('encoded_bytes', inside)
        self.assertNotIn('.metadata.bytes()', inside)
        self.assertIn('command_metadata_bytes', inside)
        self.assertIn('retained_bytes()', inside)


if __name__ == '__main__':
    unittest.main()
