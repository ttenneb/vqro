"""Release-check lint: manifests declare provided capabilities and every cross-extension use."""
import contextlib
import io
import json
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import check_manifest_deps  # noqa: E402

TABS = '''
from vqro_ext import Extension
ext = Extension("tabs")
@ext.command("tabs.show", "Show")
def show(args): return {}
ext.publish("tab-data", {})
'''
AGENTS = '''
from vqro_ext import Extension
from helpers import open_it
ext = Extension("agents")
themes = ext.live.get("themes")
'''
HELPERS = '''
def open_it(ext): return ext.invoke("tabs.show", {})
def unused(ext): return ext.invoke("tabs.secret", {})
'''


def write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class ManifestDepsLint(unittest.TestCase):
    def run_lint(self, manifests):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "manifests"))
            for name, text in {"tabs.py": TABS, "agents.py": AGENTS, "helpers.py": HELPERS}.items():
                write(os.path.join(d, name), text)
            write(os.path.join(d, "defaults.json"), json.dumps(
                {"extensions": [{"name": n, "argv": ["python3", n + ".py"]} for n in manifests if n in ("tabs", "agents")]}))
            for name, m in manifests.items():
                write(os.path.join(d, "manifests", name + ".json"), json.dumps({"name": name, **m}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = check_manifest_deps.main(["--extensions", d])
            return rc, out.getvalue()

    def test_bundled_manifests_pass(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = check_manifest_deps.main(["--extensions", os.path.join(check_manifest_deps.ROOT, "extensions")])
        self.assertEqual(rc, 0, out.getvalue())

    def test_relay105_quick_manifest_step_checks_mapped_agents_queue_sources(self):
        root = Path(check_manifest_deps.ROOT)
        with patch.object(check_manifest_deps, 'EXT', str(root / 'extensions')):
            mapped = check_manifest_deps.checkout_inputs()
        self.assertEqual(mapped['agent_send_queue.py'], str(root / 'extensions/agent_send_queue.py'))
        self.assertEqual(mapped['agent_wording.py'], str(root / 'extensions/agent_wording.py'))
        manifest_path = root / 'extensions/manifests/agents.json'
        self.assertEqual(mapped['manifests/agents.json'], str(manifest_path))
        manifest = json.loads(manifest_path.read_text())
        self.assertIn('command/agents.table_page', manifest['provides'])
        self.assertIn('command/test.unit.show', check_manifest_deps.entries(manifest, 'works_with'))
        # This is the script/default invocation used by scripts/check.sh quick, not a synthetic manifest fixture.
        result = subprocess.run([sys.executable, '-B', 'scripts/check_manifest_deps.py'], cwd=root,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('every cross-extension use declared', result.stdout)

    def test_installer_receipts_are_explicit_shared_conventions(self):
        reads = "keys = ('doc/vqro/extension-install', 'doc/vqro/extension-release')\n"
        with patch.dict(globals(), {'AGENTS': reads}):
            rc, output = self.run_lint({'agents': {}})
        self.assertEqual(rc, 0, output)
        with patch.dict(globals(), {'AGENTS': reads + "unknown = 'doc/vqro/not-a-shared-convention'\n"}):
            rc, output = self.run_lint({'agents': {}})
        self.assertEqual(rc, 1)
        self.assertIn('doc/vqro/not-a-shared-convention', output)

    def assert_owner_scan(self, name, registered, published, references, *, strings=frozenset()):
        root = Path(check_manifest_deps.ROOT) / 'extensions'
        with patch.object(check_manifest_deps, 'EXT', str(root)):
            mapped = check_manifest_deps.checkout_inputs()
            files = check_manifest_deps.sources(name, ['python3', name + '.py'], mapped)
            self.assertEqual(files, [str(root / name / 'main.py')])
            self.assertEqual(mapped['manifests/' + name + '.json'], str(root / name / 'manifest.json'))
            scanned = check_manifest_deps.scan(files, mapped)
        self.assertEqual(scanned[2], registered)
        self.assertEqual(scanned[3], published)
        self.assertTrue(references <= scanned[5])
        self.assertTrue(strings <= scanned[0])

    def test_gestures_owner_scan_sees_binding_command_references(self):
        self.assert_owner_scan('gestures', set(), set(), {'client.menu', 'tabs.close', 'tabs.move', 'links.open'})

    def test_themes_owner_scan_sees_commands_and_palette_publication(self):
        self.assert_owner_scan('themes', {'themes.apply', 'themes.accent'}, {'themes'}, set())

    def test_keys_owner_scan_sees_profile_command_publication_and_references(self):
        # Profile helpers pass commands positionally; the lint recognizes these through its string set.
        self.assert_owner_scan('keys', {'keys.profile'}, {'keys'}, set(),
                               strings={'tabs.open', 'panes.split', 'workspaces.switch'})

    def test_checkout_map_scans_owner_code_metadata_and_helpers_not_shims(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            ext = root / 'extensions'
            (ext / 'icons').mkdir(parents=True)
            (ext / 'manifests').mkdir()
            (root / 'scripts').mkdir()
            (ext / 'defaults.json').write_text(json.dumps({'extensions': [
                {'name': 'icons', 'argv': ['python3', 'icons.py']},
                {'name': 'tabs', 'argv': ['python3', 'tabs.py']}]}))
            (ext / 'icons.py').write_text('raise AssertionError("shim must not execute or hide source")\n')
            owner = ext / 'icons/main.py'
            owner.write_text('from helpers import open_it\n'
                             '@ext.command("icons.apply", "Apply")\ndef apply(args): return open_it(ext)\n')
            (ext / 'icons/helper.py').write_text(HELPERS)
            (ext / 'tabs.py').write_text(TABS)
            metadata = {'name': 'icons', 'provides': ['command/icons.apply'], 'works_with': ['command/tabs.show']}
            (ext / 'icons/manifest.json').write_text(json.dumps(metadata))
            # Stale compatibility metadata must not become the authoritative scan input.
            (ext / 'manifests/icons.json').write_text(json.dumps({'name': 'icons'}))
            (ext / 'manifests/tabs.json').write_text(json.dumps(
                {'name': 'tabs', 'provides': ['command/tabs.show', 'data/tab-data']}))
            (root / 'scripts/extension-install-map.json').write_text(json.dumps({
                'version': 1, 'files': [
                    {'source': 'extensions/icons/main.py', 'destination': 'icons.py'},
                    {'source': 'extensions/icons/helper.py', 'destination': 'helpers.py'},
                    {'source': 'extensions/icons/manifest.json', 'destination': 'manifests/icons.json'},
                    {'source': 'extensions/tabs.py', 'destination': 'tabs.py'},
                    {'source': 'extensions/manifests/tabs.json', 'destination': 'manifests/tabs.json'}],
                'replace_directories': []}))

            def lint():
                output = io.StringIO()
                with patch.object(check_manifest_deps, 'ROOT', str(root)), contextlib.redirect_stdout(output):
                    rc = check_manifest_deps.main(['--extensions', str(ext)])
                return rc, output.getvalue()

            rc, output = lint()
            self.assertEqual(rc, 0, output)
            self.assertNotIn('tabs.secret', output)
            metadata['works_with'] = []
            (ext / 'icons/manifest.json').write_text(json.dumps(metadata))
            rc, output = lint()
            self.assertEqual(rc, 1)
            self.assertIn('icons: uses command/tabs.show', output)
            metadata['works_with'] = ['command/tabs.show']
            (ext / 'icons/manifest.json').write_text(json.dumps(metadata))
            with owner.open('a') as stream:
                stream.write('\next.command("icons.undeclared", "No")\n')
            rc, output = lint()
            self.assertEqual(rc, 1)
            self.assertIn('icons: registers command icons.undeclared', output)

    def test_non_checkout_root_does_not_use_repository_source_map(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(check_manifest_deps, 'EXT', temporary):
                self.assertEqual(check_manifest_deps.checkout_inputs(), {})

    def test_undeclared_uses_and_provides_fail(self):
        rc, out = self.run_lint({"tabs": {"provides": ["command/tabs.show", "command/tabs.gone"]},
                                 "agents": {}, "themes": {"provides": ["data/themes"]}})
        self.assertEqual(rc, 1)
        self.assertIn("agents: uses command/tabs.show (provided by tabs) without declaring", out)
        self.assertIn("agents: uses data/themes (provided by themes)", out)
        self.assertIn("tabs: provides command/tabs.gone but never registers it", out)
        self.assertIn("tabs: publishes tab-data but provides neither", out)
        self.assertNotIn("tabs.secret", out)  # only imported helper functions are scanned

    def test_declared_uses_pass(self):
        rc, out = self.run_lint({"tabs": {"provides": ["command/tabs.show", "data/tab-data"]},
                                 "agents": {"needs": [{"cap": "command/tabs.show", "suggest": "tabs"}],
                                            "works_with": ["data/themes"]},
                                 "themes": {"provides": ["data/themes@1"]}})
        self.assertEqual(rc, 0, out)

    def test_prefix_registered_command_families_are_checked(self):
        """`ext.command("agents." + name)` hides names from the scan: references inside the family still count."""
        family = '''
from vqro_ext import Extension
ext = Extension("agents")
for name in ("show", "stop"):
    ext.command("agents." + name, name)(lambda a: {})
row = {"text": "Stop", "command": "agents.stop"}
'''
        user = '''
from vqro_ext import Extension
ext = Extension("sidebar")
menu = [{"label": "Stop", "command": "agents.stop"}, {"label": "Doc", "text": "agents.md"}]
'''
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "manifests"))
            write(os.path.join(d, "agents.py"), family)
            write(os.path.join(d, "sidebar.py"), user)
            write(os.path.join(d, "defaults.json"), json.dumps({"extensions": [{"name": n, "argv": ["python3", n + ".py"]} for n in ("agents", "sidebar")]}))

            def lint(agents, sidebar):
                write(os.path.join(d, "manifests", "agents.json"), json.dumps({"name": "agents", **agents}))
                write(os.path.join(d, "manifests", "sidebar.json"), json.dumps({"name": "sidebar", **sidebar}))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    return check_manifest_deps.main(["--extensions", d]), out.getvalue()

            rc, out = lint({"provides": ["command/agents.show"]}, {})
            self.assertEqual(rc, 1)
            self.assertIn("agents: uses command agents.stop of agents's registered family, which agents's manifest does not provide", out)
            self.assertIn("sidebar: uses command agents.stop of agents's registered family", out)
            rc, out = lint({"provides": ["command/agents.show", "command/agents.stop"]}, {})
            self.assertIn("sidebar: uses command/agents.stop (provided by agents) without declaring it", out)
            rc, out = lint({"provides": ["command/agents.show", "command/agents.stop"]}, {"works_with": ["command/agents.stop"]})
            self.assertEqual(rc, 0, out)

    def test_new_view_kinds_need_a_fallback(self):
        source = '''
from vqro_ext import Extension
ext = Extension("canvas")
ext.contribute({"view/canvas.a": {"kind": "canvas.native"}, "view/canvas.b": {"kind": "canvas.native", "fallback": "canvas.rows"},
                "view/canvas.rows": {"kind": "panel", "items": []}})
'''
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "manifests"))
            write(os.path.join(d, "canvas.py"), source)
            write(os.path.join(d, "defaults.json"), json.dumps({"extensions": [{"name": "canvas", "argv": ["python3", "canvas.py"]}]}))
            write(os.path.join(d, "manifests", "canvas.json"), json.dumps({"name": "canvas", "provides": ["view/canvas.*"]}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = check_manifest_deps.main(["--extensions", d])
        self.assertEqual(rc, 1)
        self.assertIn("canvas: view/canvas.a has kind canvas.native, which base clients can't render, and no fallback view", out.getvalue())
        self.assertNotIn("canvas.b", out.getvalue())

    def test_only_generic_principal_documents_are_core_owned(self):
        for key, expected in (("doc/principals/owner", 0), ("doc/principals/delegations/a-b", 0),
                              ("doc/principals/other", 1), ("doc/agents/grants", 1)):
            with self.subTest(key=key), patch.dict(globals(), TABS=TABS+"\nkey = "+repr(key)+"\n"):
                rc, out = self.run_lint({"tabs": {"provides": ["command/tabs.show", "data/tab-data"]}})
            self.assertEqual(rc, expected, out)

    def test_invalid_capability_names_fail(self):
        rc, out = self.run_lint({"tabs": {"provides": ["tabs.show"]}, "agents": {}})
        self.assertEqual(rc, 1)
        self.assertIn("invalid capability in provides: 'tabs.show'", out)


if __name__ == "__main__":
    unittest.main()
