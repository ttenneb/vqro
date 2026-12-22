"""Installer file-selection emulation only; no PowerShell/install/native execution."""
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'extensions'))
from vqro_packages import package_files, copy_packages
from extension_layout import install_extensions


MOVED_OWNERS = ('icons', 'gestures', 'themes', 'keys')


class AccountInstallAssets(unittest.TestCase):
    def assert_owner_code(self, source, destination):
        for name in MOVED_OWNERS:
            self.assertFalse((destination / name).exists())
            self.assertEqual((destination / (name + '.py')).read_bytes(),
                             (source / name / 'main.py').read_bytes())

    def test_windows_preflight_and_copy_share_complete_native_account_inventory(self):
        script=(ROOT/'scripts/dev-install.ps1').read_text(encoding='utf-8')
        self.assertIn("'scripts/install_extensions.py'), '--platform', 'windows', '--check', $extensions",script)
        self.assertIn("'scripts/install_extensions.py'), '--platform', 'windows', $extensions",script)
        assets=[p.name for p in package_files(ROOT/'extensions','pi_accounts') if p.suffix!='.py']
        self.assertEqual(set(assets),{'index.mjs','provider.mjs','session.mjs','limit_messages.json'})
        mapping=json.loads((ROOT/'scripts/extension-install-map.json').read_text())['files']
        for name in assets:
            self.assertIn({'source':'extensions/pi_accounts/'+name,'destination':'pi_accounts/'+name,'copy':'metadata'},mapping)
        with tempfile.TemporaryDirectory(prefix='vq-account-install-') as temporary:
            layout=Path(temporary)/'extensions';layout.mkdir()
            home=Path(temporary)/'home';home.mkdir()
            install_extensions(ROOT / 'extensions', layout,
                               include=('*.py', 'pi_bridge/**', 'pi_accounts/**', 'tasking_tools/**'))
            for name in assets:self.assertTrue((layout/'pi_accounts'/name).is_file())
            result=subprocess.run([sys.executable,'-c','import accounts, pi'],cwd=layout,
                env={'HOME':str(home),'PATH':os.environ.get('PATH',''),'PYTHONPATH':str(layout),'PYTHONDONTWRITEBYTECODE':'1'},
                capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)

    def test_private_harness_copy_matches_installer_inventory_and_imports(self):
        with tempfile.TemporaryDirectory(prefix='vq-package-layout-') as temporary:
            layout=Path(temporary)/'extensions';layout.mkdir()
            copied=install_extensions(ROOT/'extensions',layout,
                                      include=('*.py', 'pi_bridge/**', 'pi_accounts/**', 'tasking_tools/**'))
            listed=subprocess.run([sys.executable,str(ROOT/'extensions/vqro_packages.py'),
                str(ROOT/'extensions')],capture_output=True,text=True,check=True,timeout=10)
            packages = {Path(p) for p in json.loads(listed.stdout)}
            self.assertTrue(packages <= set(copied))
            self.assert_owner_code(ROOT / 'extensions', layout)
            for relative in packages:
                self.assertEqual((layout/relative).read_bytes(),(ROOT/'extensions'/relative).read_bytes())
            home=Path(temporary)/'home';home.mkdir()
            result=subprocess.run([sys.executable,'-I','-c',
                'import sys;sys.path.insert(0,sys.argv[1]);import accounts, pi;from pi_accounts.limits import match_limit',str(layout)],
                cwd=home,env={'HOME':str(home),'PATH':os.environ.get('PATH',''),'PYTHONDONTWRITEBYTECODE':'1'},
                capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)

    def test_fixture_subsets_publish_exact_previous_input_sets(self):
        # Independent old input classes, not the production map or selectors.
        source = ROOT / 'extensions'
        python_files = {Path(path.name) for path in source.glob('*.py')}
        manifests = {path.relative_to(source) for path in (source / 'manifests').glob('*.json')}
        packages = set(package_files(source))
        code_packages = python_files | packages
        metadata_packages = code_packages | manifests
        classes = {
            'code-packages': code_packages,
            'metadata-packages': metadata_packages,
            'defaults-metadata-packages': metadata_packages | {Path('defaults.json')},
            'terminal-agents': metadata_packages | {Path('tier1/vqro-pull.ts')},
            'coordination': python_files | {Path('manifests/coord.json'), Path('manifests/agents.json')},
            'rex': {Path('optional/rex/rex.json')},
        }
        fixtures = {
            'code-packages': ('pi_provider_e2e.py', 'e2e_agent_stop.py', 'e2e_tui_scale.py',
                              'agent_popup_latency.py', 'agent_panel_bandwidth.py',
                              'e2e_sidebar_scale.py', 'e2e_workspace_tabs.py'),
            'metadata-packages': ('claude_launcher_e2e.py', 'codex_launcher_e2e.py', 'e2e_agent_origin.py',
                                  'e2e_tui_workspaces.py', 'e2e_tui_sidebar_tree.py'),
            'defaults-metadata-packages': ('e2e_tui_providers.py', 'e2e_tui_keys.py',
                                           'e2e_tui_paste_dropdown.py', 'e2e_tui_pane_basics.py'),
            'terminal-agents': ('tier1_e2e.py', 'tier1_smoke.py', 'tier1_restore_e2e.py'),
            'coordination': ('coord_harness.py',),
            'rex': ('e2e_rex.py',),
        }
        for kind, names in fixtures.items():
            for name in names:
                with self.subTest(fixture=name), tempfile.TemporaryDirectory() as temporary:
                    tree = ast.parse((ROOT / 'tests' / name).read_text())
                    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                             and isinstance(node.func, ast.Name) and node.func.id == 'install_extensions']
                    self.assertEqual(len(calls), 1)
                    keywords = {keyword.arg: ast.literal_eval(keyword.value) for keyword in calls[0].keywords}
                    self.assertIn('include', keywords, 'subset fixture must select explicit map rows')
                    destination = Path(temporary) / 'extensions'
                    install_extensions(source, destination, **keywords)
                    actual = {path.relative_to(destination) for path in destination.rglob('*') if path.is_file()}
                    self.assertEqual(actual, classes[kind])
                    if Path('icons.py') in actual:
                        self.assert_owner_code(source, destination)
        for include, expected in (
                (('*.py', 'defaults.json', 'pi_bridge/**'), python_files | {Path('defaults.json')} | set(package_files(source, 'pi_bridge'))),
                (('*.py', 'defaults.json', 'pi_accounts/**'), python_files | {Path('defaults.json')} | set(package_files(source, 'pi_accounts'))),
                (('*.py', 'defaults.json', 'manifests/*.json'), python_files | manifests | {Path('defaults.json')})):
            with self.subTest(include=include), tempfile.TemporaryDirectory() as temporary:
                destination = Path(temporary) / 'extensions'
                install_extensions(source, destination, include=include)
                self.assertEqual({path.relative_to(destination) for path in destination.rglob('*') if path.is_file()}, expected)
                self.assert_owner_code(source, destination)

    @unittest.skipUnless(os.name == 'posix' and shutil.which('bash'), 'Unix shell fixture requires Bash')
    def test_shell_fixture_copy_block_retains_exact_recursive_bridge_inputs(self):
        source = ROOT / 'extensions'
        expected = ({Path(path.name) for path in source.glob('*.py')}
                    | {Path('defaults.json')} | set(package_files(source, 'pi_bridge'))
                    | {Path('pi_bridge/README.md'), Path('pi_bridge/PROGRAM.md')})
        script = (ROOT / 'tests/e2e_tui_smoke.sh').read_text()
        start, end = '# BEGIN extension fixture copy\n', '# END extension fixture copy\n'
        self.assertEqual(script.count(start), 1)
        self.assertEqual(script.count(end), 1)
        stage = script.split(start, 1)[1].split(end, 1)[0]
        with tempfile.TemporaryDirectory(prefix='vq-shell-layout-') as temporary:
            root = Path(temporary)
            (root / 'ext').mkdir()
            result = subprocess.run(['bash', '-c', stage],
                env={'HOME': str(root), 'PATH': os.environ.get('PATH', os.defpath),
                     'REPO': str(ROOT), 'R': str(root)}, cwd=root,
                capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            actual = {path.relative_to(root / 'ext') for path in (root / 'ext').rglob('*') if path.is_file()}
            self.assertEqual(actual, expected)
            for name in ('README.md', 'PROGRAM.md'):
                self.assertEqual((root / 'ext/pi_bridge' / name).read_bytes(), (source / 'pi_bridge' / name).read_bytes())

    def test_fixture_layout_starts_owners_without_checkout_or_owner_folder(self):
        with tempfile.TemporaryDirectory(prefix='vq-owners-fixture-') as temporary:
            home = Path(temporary)
            destination = home / 'extensions'
            install_extensions(ROOT / 'extensions', destination)
            self.assert_owner_code(ROOT / 'extensions', destination)
            control = '''
import pathlib, runpy, socket, subprocess, sys
from unittest.mock import Mock, patch
root = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(root))
import vqro_ext
for name in sys.argv[2:]:
    fake = Mock()
    fake.command.side_effect = lambda *a, **kw: lambda f: f
    fake.on_event.side_effect = lambda f: f
    with patch.object(vqro_ext, 'Extension', return_value=fake) as constructor, \\
         patch.object(socket.socket, 'connect', side_effect=AssertionError('real core effect')), \\
         patch.object(subprocess, 'Popen', side_effect=AssertionError('real process effect')):
        module = runpy.run_path(str(root / (name + '.py')), run_name='__main__')
    constructor.assert_called_once_with(name, event_types=['entries'])
    fake.run.assert_called_once_with()
    fake.apply.assert_not_called()
    if name == 'gestures':
        assert len(fake.contribute.call_args.args[0]) == 5
    else:
        assert fake.publish.call_args.args[0] == name
    assert pathlib.Path(module['__file__']).resolve() == (root / (name + '.py')).resolve()
'''
            result = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', control, str(destination), *MOVED_OWNERS],
                cwd=home, env={'HOME': str(home), 'PATH': os.defpath},
                capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))

    def test_fixture_map_preserves_explicit_defaults_policy_when_requested(self):
        for existing in (None, b'{"version":1,"extensions":[]}\n'):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as temporary:
                destination = Path(temporary) / 'extensions'
                destination.mkdir()
                preset = destination / 'defaults.json'
                if existing is not None:
                    preset.write_bytes(existing)
                install_extensions(ROOT / 'extensions', destination, defaults=False)
                self.assertEqual(preset.read_bytes() if preset.exists() else None, existing)
                self.assert_owner_code(ROOT / 'extensions', destination)

    def test_incomplete_package_refuses_before_copying_any_file(self):
        with tempfile.TemporaryDirectory(prefix='vq-package-missing-') as temporary:
            root=Path(temporary)/'source';package=root/'pi_accounts';package.mkdir(parents=True)
            bridge=root/'pi_bridge';bridge.mkdir();(bridge/'__init__.py').write_text('')
            tools=root/'tasking_tools';tools.mkdir()
            for name in ('__init__.py','index.mjs','commands.json'):(tools/name).write_text('')
            for name in ('__init__.py','limits.py','index.mjs','provider.mjs','session.mjs'):(package/name).write_text('')
            destination=Path(temporary)/'destination'
            with self.assertRaisesRegex(ValueError,'limit_messages.json'):copy_packages(root,destination)
            self.assertFalse(destination.exists())

    def test_private_code_copy_harnesses_use_mapped_installer(self):
        names=('pi_provider_e2e.py','e2e_agent_stop.py','e2e_tui_providers.py',
            'e2e_sidebar_scale.py','agent_popup_latency.py','agent_panel_bandwidth.py',
            'e2e_workspace_tabs.py','codex_launcher_e2e.py','claude_launcher_e2e.py',
            'e2e_agent_origin.py','e2e_tui_scale.py','tier1_smoke.py','tier1_e2e.py',
            'e2e_tui_workspaces.py','e2e_tui_sidebar_tree.py','e2e_tui_keys.py',
            'e2e_tui_paste_dropdown.py','e2e_tui_pane_basics.py', 'tier1_restore_e2e.py',
            'e2e_same_setup.py', 'e2e_text_client.py', 'e2e_opentui.py', 'e2e_testing_unit.py',
            'e2e_testing_rpc.py', 'e2e_testing_policy.py', 'coord_harness.py', 'e2e_rex.py')
        for name in names:
            with self.subTest(harness=name):
                tree=ast.parse((ROOT/'tests'/name).read_text(encoding='utf-8'))
                self.assertTrue(any(isinstance(node,ast.ImportFrom) and node.module=='extension_layout'
                    and any(alias.name=='install_extensions' for alias in node.names) for node in ast.walk(tree)))
                self.assertTrue(any(isinstance(node,ast.Call) and isinstance(node.func,ast.Name)
                    and node.func.id=='install_extensions' for node in ast.walk(tree)))
                self.assertFalse(any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'glob' and node.args and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == '*.py' for node in ast.walk(tree)), 'flat Python copy can omit owner sources')
        shell = (ROOT / 'tests/e2e_tui_smoke.sh').read_text()
        self.assertIn('tests/extension_layout.py', shell)
        self.assertIn("--include '*.py' --include defaults.json --include 'pi_bridge/**'", shell)
        self.assertNotIn('extensions/*.py', shell)
        rust = (ROOT / 'tests/upgrade_defaults.rs').read_text()
        self.assertIn('tests/extension_layout.py', rust)
        self.assertIn('["--include", "*.py", "--include", "defaults.json", "--include", "pi_accounts/**"]', rust)
        self.assertIn('extension()!=Some(std::ffi::OsStr::new("py"))', rust)

    def test_windows_inventory_bootstrap_precedes_first_preflight_call(self):
        script=(ROOT/'scripts/dev-install.ps1').read_text(encoding='utf-8')
        first=script.index("'scripts/install_extensions.py'), '--platform', 'windows', '--check'")
        self.assertLess(script.index('$python = Find-Python'),first)
        self.assertLess(script.index('assert sys.version_info >= (3, 11)'),first)
        self.assertLess(first,script.index('$messages = & cargo build'))

    def test_unix_inventory_check_precedes_first_destination_write(self):
        script=(ROOT/'scripts/full_install.py').read_text(encoding='utf-8').split('def run(',1)[1]
        self.assertLess(script.index('r.package(root, staged, target)'), script.index('publish_binaries(r, target'))
        self.assertLess(script.index('r.private_load(target'), script.index('publish_binaries(r, target'))
        helper=(ROOT/'scripts/extension_release.py').read_text(encoding='utf-8')
        self.assertIn("packages.install(root, destination, platform='unix')",helper)

    def test_missing_asset_package_or_marker_refuses_before_copy(self):
        for marker in ('absent-package','absent-marker'):
            with self.subTest(source=marker),tempfile.TemporaryDirectory(prefix='vq-package-absent-') as temporary:
                root=Path(temporary)/'source';root.mkdir()
                if marker=='absent-marker':
                    package=root/'pi_accounts';package.mkdir()
                    for name in ('limits.py','index.mjs','provider.mjs','session.mjs','limit_messages.json'):(package/name).write_text('')
                destination=Path(temporary)/'destination'
                with self.assertRaisesRegex(ValueError,'pi_accounts'):copy_packages(root,destination)
                self.assertFalse(destination.exists())

    def test_missing_bridge_refuses_before_copy_or_installer_replacement(self):
        with tempfile.TemporaryDirectory(prefix='vq-bridge-absent-') as temporary:
            root=Path(temporary)/'source';package=root/'pi_accounts';package.mkdir(parents=True)
            for name in ('__init__.py','limits.py','index.mjs','provider.mjs','session.mjs','limit_messages.json'):(package/name).write_text('')
            destination=Path(temporary)/'destination'
            with self.assertRaisesRegex(ValueError,'pi_bridge'):copy_packages(root,destination)
            self.assertFalse(destination.exists())

    def test_unix_package_marker_and_nonpython_assets_are_installed(self):
        self.assertTrue((ROOT/'extensions/pi_accounts/__init__.py').is_file())
        mapping=json.loads((ROOT/'scripts/extension-install-map.json').read_text())
        selected={row['source']:row['destination'] for row in mapping['files'] if 'source' in row}
        for filename in ('__init__.py','limits.py','index.mjs','provider.mjs','session.mjs','limit_messages.json'):
            path='pi_accounts/'+filename
            self.assertEqual(selected['extensions/'+path],path)
        shell=(ROOT/'scripts/dev-install.sh').read_text(encoding='utf-8')
        self.assertIn('scripts/extension_release.py --full',shell)


if __name__=='__main__':unittest.main()
