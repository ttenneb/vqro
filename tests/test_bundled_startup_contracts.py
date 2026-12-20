"""Bundled manifest promises checked against private startup, never the live setup."""
import fnmatch
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', ROOT / 'extensions'))
sys.path.insert(0, str(EXT))
from vqro_testing import Sandbox

# Explicitly external: core mechanisms and frontend capabilities, not extension
# providers. Do not accept arbitrary ability/ui names: misspellings must fail.
EXTERNAL = {
    'ability/vqro.operational-domains', 'ability/vqro.principals',
    'ability/vqro.terminal-observation',
    'ui/vqro.markdown', 'ui/vqro.pin', 'ui/vqro.follow',
    'ui/vqro.composer', 'ui/logs.tail',
    'ui/vqro.adaptive_panel', 'ui/vqro.presentation_profile',
}


def manifests():
    return {value['name']: value for path in sorted((EXT / 'manifests').glob('*.json'))
            for value in [json.loads(path.read_text(encoding='utf-8'))]}


def key(capability):
    return capability.split('@', 1)[0]


class BundledStartupContracts(unittest.TestCase):
    def test_every_dependency_has_a_bundled_provider_or_explicit_external(self):
        bundled = manifests()
        provided = {key(cap) for manifest in bundled.values() for cap in manifest.get('provides', [])}
        missing = []
        for name, manifest in bundled.items():
            for field in ('needs', 'works_with'):
                for item in manifest.get(field, []):
                    cap = item if isinstance(item, str) else item['cap']
                    wanted = key(cap)
                    if wanted not in EXTERNAL and not any(
                            fnmatch.fnmatchcase(wanted, offered) or fnmatch.fnmatchcase(offered, wanted)
                            for offered in provided):
                        missing.append((name, field, cap))
        self.assertEqual(missing, [], 'unresolved capabilities are not implicitly external')

    @unittest.skipIf(sys.platform == 'win32', 'the existing private Integration sandbox is Unix-only')
    def test_every_nonfamily_view_exists_after_bundled_startup(self):
        binary = Path(os.environ.get('CARGO_TARGET_DIR', ROOT / 'target')) / 'debug' / 'vqro'
        if not binary.is_file():
            self.skipTest('build vqro before checking the real private startup contract')
        bundled = manifests()
        document = json.loads((EXT / 'defaults.json').read_text(encoding='utf-8'))
        defaults = document['extensions']
        declared = {row['name'] for row in defaults}
        # A canonical extension name (extension_names, e.g. coordination -> coord)
        # ships its own manifest but starts through its backing row; it is
        # declared exactly when that backing row is.
        families = {entry['id']: entry['backing']
                    for entry in document.get('extension_names', {}).get('entries', [])}
        declared |= {name for name, backing in families.items() if backing in declared}
        self.assertEqual(declared, set(bundled),
                         'every bundled manifest must have a startup declaration')
        # Exercise disabled policy extensions too. Existing Sandbox.audit keeps
        # providers OFF on --fake; no native provider/runtime is started.
        entries = {'extension/' + row['name']: {'value': dict(row, enabled=True)} for row in defaults}
        with tempfile.TemporaryDirectory(prefix='vbc-') as directory:
            sandbox = Sandbox(EXT, {'entries': entries}, binary=binary, root=Path(directory) / 's')
            try:
                sandbox.prepare().start()
                sandbox.wait_running(timeout=30)
                snapshot = sandbox.client.call('workspace.snapshot')
                missing = []
                for name, manifest in bundled.items():
                    for capability in manifest.get('provides', []):
                        view = key(capability)
                        if view.startswith('view/') and not view.endswith('*') and view not in snapshot['entries']:
                            missing.append((name, view))
                self.assertEqual(missing, [], 'live publication does not create declared workspace views')
            finally:
                sandbox.cleanup()


if __name__ == '__main__':
    unittest.main()
