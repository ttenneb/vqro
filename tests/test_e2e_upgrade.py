"""Cheap guards for the full-only real-install upgrade harness; no live processes."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import e2e_upgrade as upgrade


class UpgradeTests(unittest.TestCase):
    def test_environment_is_constructed_and_private_not_inherited(self):
        with patch.dict(os.environ, {'HERDR_PANE_ID': 'real-pane', 'HERDR_SOCKET_PATH': '/real/socket',
                                     'AWS_SECRET_ACCESS_KEY': 'never-copy', 'VQRO_SOCKET': '/real/vqro'}):
            env = upgrade.clean_environment(Path('/private'), Path('/target'),
                                            {'cargo': '/tools/cargo', 'hc': '/tools/hc', 'zig': '/tools/zig'})
        self.assertEqual(env['HOME'], '/private/home')
        self.assertEqual(env['VQRO_STATE_DIR'], '/private/state')
        self.assertEqual(env['VQRO_SOCKET'], '/private/p')
        self.assertEqual(env['HC_SOCKET'], '/private/h')
        self.assertEqual(json.loads(env['VQRO_HERDR']), ['/tools/hc', 'connect'])
        self.assertFalse(any(key.startswith(('HERDR_', 'AWS_')) for key in env))
        self.assertNotIn('VQRO_SOCKET_SOURCE', env)
        self.assertNotIn('VQRO_HOST_CONTEXT', env)

    def test_live_shaped_seed_preserves_ordinary_nested_tabs_and_sidebar_geometry(self):
        agents = [f'r{i}' for i in range(upgrade.FIXTURE['agents'])]
        terminals = ['term-a', 'term-b', 'term-c']
        layouts = [upgrade.workspace_layout(spec, agents, terminals) for spec in upgrade.FIXTURE['layouts']]
        self.assertGreaterEqual(len(agents), 12)
        self.assertGreaterEqual(len(layouts), 2)
        self.assertGreaterEqual(upgrade.FIXTURE['history_lines'], 100)
        self.assertEqual(layouts[0]['sizes'][0], {'cells': 38})
        text = json.dumps(layouts)
        self.assertNotIn('presentation', text)
        for rid in agents:
            self.assertIn('"agents-' + rid + '"', text)
        nested = layouts[0]['children'][1]['tabs'][1]['node']
        self.assertEqual(nested['split'], 'h')
        self.assertEqual(len(nested['children'][1]['tabs']), 12)

    def test_health_fails_crashes_stops_and_manifest_errors_but_not_intentional_off(self):
        class Fake:
            def call(self, method):
                return {'extensions': self.rows}
            def check(self, name, condition, detail):
                return condition
        fake = Fake()
        fake.rows = {'good': {'enabled': True, 'running': True, 'crashes_total': 0},
                     'off': {'enabled': False, 'running': False}}
        with patch.object(upgrade, 'wait', side_effect=lambda predicate, _: predicate() or (_ for _ in ()).throw(AssertionError())):
            self.assertTrue(upgrade.Upgrade.health(fake, 'test'))
            for field, value in [('crashes_total', 1), ('running', False), ('manifest_error', 'bad'), ('failure', 'bad')]:
                with self.subTest(field=field):
                    broken = copy.deepcopy(fake.rows)
                    fake.rows['good'][field] = value
                    self.assertFalse(upgrade.Upgrade.health(fake, 'test'))
                    fake.rows = broken

    def test_additive_profile_adoption_preserves_existing_user_preferences(self):
        original = {'view': {'tools': 'summary', 'thinking': 'hide'}}
        current = {**original, 'values': {'tools': 'summary', 'thinking': 'hide', 'history': 'show'}}
        self.assertTrue(upgrade.settings_preserved(current, original))
        current['values']['thinking'] = 'show'
        self.assertFalse(upgrade.settings_preserved(current, original))
        self.assertFalse(upgrade.settings_preserved({'view': {}}, original))

    def test_spawn_running_without_production_panels_is_not_startup_success(self):
        class Fake:
            agents = ['r1']
            live = {}
            def snapshot(self):
                return {'live': self.live}
            def call(self, method):
                return {'extensions': {'agents': {'enabled': True, 'running': True, 'crashes_total': 0}}}
            def check(self, name, condition, detail):
                return condition
        fake = Fake()
        with patch.object(upgrade, 'wait', side_effect=lambda predicate, _: predicate() or (_ for _ in ()).throw(AssertionError())):
            self.assertFalse(upgrade.Upgrade.health(fake, 'test'))
            fake.live = {'agents-r1': {'items': [{'type': 'composer'}]}}
            self.assertTrue(upgrade.Upgrade.health(fake, 'test'))

    def test_shared_target_discards_only_own_package_before_each_real_install(self):
        source = (upgrade.REPO / 'tests/e2e_upgrade.py').read_text()
        self.assertIn("['cargo', 'clean', '--release', '--package', 'vqro']", source)
        self.assertLess(source.index("['cargo', 'clean'"), source.index("str(checkout / 'scripts/dev-install.sh')"))
        self.assertIn('release package compiled from the requested checkout', source)

    def test_fake_pi_reports_retained_synthetic_history_without_model_or_config(self):
        with tempfile.TemporaryDirectory(prefix='upgrade-unit-') as temporary:
            root = Path(temporary)
            history = [{'role': 'assistant', 'content': [{'type': 'text', 'text': 'retained line\n' * 100}]}]
            path = root / 'history.json'
            path.write_text(json.dumps(history))
            result = subprocess.run([sys.executable, str(upgrade.REPO / 'tests/fixtures/fake_pi.py'),
                                     '--history-file', str(path)],
                                    input='{"id":"get","type":"get_messages"}\n', text=True, capture_output=True,
                                    env={'HOME': str(root), 'PATH': '/usr/bin:/bin'}, check=True, timeout=5)
            reply = json.loads(result.stdout)
            self.assertEqual(reply['data']['messages'], history)
            self.assertFalse((root / '.pi').exists())

    def test_registration_is_full_only_serial_and_preserves_base_across_supervisor(self):
        source = (upgrade.REPO / 'scripts/check.sh').read_text()
        registration = source.index('  step e2e-upgrade ')
        self.assertLess(source.index('if [ "$MODE" = full ]; then', source.index('step opentui-model')), registration)
        self.assertIn('e2e-agents-ui|e2e-upgrade) return 0', source)
        self.assertIn('VQRO_UPGRADE_BASE="${VQRO_UPGRADE_BASE:-}"', source)
        self.assertIn('"VQRO_UPGRADE_BASE"', (upgrade.REPO / 'scripts/check_lifetime.py').read_text())


if __name__ == '__main__':
    unittest.main()
