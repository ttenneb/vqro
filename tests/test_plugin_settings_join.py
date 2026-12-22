"""Operational controller+REAL Assets/capture/Store/snapshot join, no native execution.

Only the version runner and core transport are fixtures; every native file is private.
Synthetic layout labels are not feature/native qualification.
"""
import copy
from pathlib import Path
import unittest
from unittest import mock
import test_package_preview_glue as source
from agent_fixture import FakeCore
from agent_integrations import Integrations
from agent_integrations_assets import Assets
from agent_integrations_store import REGISTRY


class OperationalJoin(unittest.TestCase):
    def setUp(self):
        self.fixture = source.PackagePreview(); self.fixture.setUp(); self.addCleanup(self.fixture.doCleanups)
        f = self.fixture
        self.core = FakeCore('agent-integrations'); self.core.info = {'state_dir': str(f.store.root.parent)}
        self.core.entries[REGISTRY] = {'version': 1, 'value': {'v': 2, 'profiles': [copy.deepcopy(f.value)]}}
        # Exercise the DEFAULT real Assets factory, not FakePackageAssets.
        self.app = Integrations(self.core, home=f.root, environment={'PATH': ''}, store=f.store)
        self.assertIs(type(self.app.assets), Assets)
        self.app.assets.root = f.source
        self.app.assets.catalogue = f.catalogue
        self.app.assets.version_runner = f.assets.version_runner  # the ONLY fake native command

    def token(self): return self.core.live['agent-integrations.preview']['items'][-1]['args']['preview']

    def test_real_preview_apply_update_remove_and_final_whole_snapshot(self):
        self.app.preview({'id': 'p'})
        self.assertFalse(self.app.selected('p')[0]['enabled'])
        token = self.token(); self.app.plans[token].pop('verify_installed')
        self.app.install({'preview': token})
        current = self.app.selected('p')[0]
        self.assertTrue(current['enabled'])
        snapshot = self.app.assets.installed(current, self.app.store)
        self.assertTrue(snapshot['bytes_verified']); self.assertEqual(snapshot['kind'], 'installed-package')
        self.assertEqual(len(snapshot['assets']), 10)  # exact9 immutable modules +native index
        self.assertIn('session.mjs', {Path(asset['path']).name for asset in snapshot['assets']})
        self.app.features({'id': 'p', 'feature': 'state', 'enabled': False})
        self.app.install({'preview': self.token()})
        updated = self.app.selected('p')[0]
        self.assertFalse(updated['features']['state']); self.assertGreater(updated['revision'], current['revision'])
        self.assertTrue(self.app.assets.installed(updated, self.app.store)['bytes_verified'])
        self.app.remove({'id': 'p'})
        self.assertFalse(self.app.selected('p')[0]['enabled'])
        self.assertFalse((Path(updated['config_dir']) / 'extensions/vqro/index.ts').exists())
        self.assertTrue(all(Path(asset['path']).exists() for asset in snapshot['assets'] if asset['path'] != snapshot['entry']['path']))
        self.assertEqual(len(self.fixture.calls), 2)

    def test_real_final_snapshot_refuses_shadow_before_enable(self):
        self.app.preview({'id': 'p'}); token = self.token()
        self.app.plans[token]['verify_installed'] = False  # schema still mandates the REAL verifier
        installed = self.app.assets.installed

        def shadow(value, store, **kwargs):
            path = Path(value['config_dir']) / 'extensions/vqro/package.json'
            path.write_text('{"pi":{"extensions":["shadow.ts"]}}')
            return installed(value, store, **kwargs)
        with mock.patch.object(self.app.assets, 'installed', side_effect=shadow):
            with self.assertRaises(ValueError): self.app.install({'preview': token})
        self.assertFalse(self.app.selected('p')[0]['enabled'])
        self.assertTrue((Path(self.fixture.value['config_dir']) / 'extensions/vqro/package.json').exists())
        self.assertTrue(all(not op['value']['profiles'][0]['enabled'] for tx in self.core.transactions for op in tx if op.get('key') == REGISTRY))


if __name__ == '__main__': unittest.main()
