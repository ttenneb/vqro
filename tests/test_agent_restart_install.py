"""Install offers are pure reports: never run a core, runtime, or restart command."""
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from restart_offer import snapshot, offer


class Offer(unittest.TestCase):
    def test_bridge_or_plugin_change_offers_confirmation_only(self):
        with tempfile.TemporaryDirectory(prefix='vqro-restart-offer-') as temporary:
            root = Path(temporary)
            extensions, binaries = root / 'extensions', root / 'bin'
            (extensions / 'pi_accounts').mkdir(parents=True)
            binaries.mkdir()
            bridge = binaries / 'vqro-bridge-pi'
            plugin = extensions / 'pi_accounts/index.mjs'
            bridge.write_bytes(b'old fake bridge')
            plugin.write_bytes(b'old fake plugin')
            before = snapshot(extensions, binaries)
            self.assertFalse(offer(before, before)['offered'])
            bridge.write_bytes(b'new fake bridge')
            report = offer(before, snapshot(extensions, binaries))
            self.assertTrue(report['offered'])
            self.assertFalse(report['automatic'])
            self.assertEqual(report['command'], 'vqro run agents.restart_all')
            self.assertIn('confirmation', report['text'])
            plugin.write_bytes(b'new fake plugin')
            self.assertIn('extensions/pi_accounts/index.mjs', offer(before, snapshot(extensions, binaries))['changed'])

    def test_missing_baseline_is_qualified_not_false_no_change(self):
        report = offer(None, {'bridge/pi': 'new'})
        self.assertTrue(report['offered'])
        self.assertIn('unknown', report['reason'])

    def test_ui_only_change_is_not_reported_as_plugin_change(self):
        with tempfile.TemporaryDirectory(prefix='vqro-restart-offer-') as temporary:
            root = Path(temporary)
            (root / 'ext').mkdir()
            (root / 'bin').mkdir()
            ui = root / 'ext/agents.py'
            ui.write_text('old UI')
            before = snapshot(root / 'ext', root / 'bin')
            ui.write_text('new UI')
            self.assertFalse(offer(before, snapshot(root / 'ext', root / 'bin'))['offered'])


if __name__ == '__main__': unittest.main()
