"""Rehearse only the installer copy step, never builds or the user's install."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("install_extension_tests", ROOT / "scripts/install_extension_tests.py")
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)
from extension_layout import install_extensions as fixture_install


def symlink_or_skip(test_case, link, target, *, target_is_directory=False):
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as error:
        if sys.platform == "win32" and getattr(error, "winerror", None) == 1314:
            test_case.skipTest("Windows symlink fixture requires Developer Mode or symlink privilege")
        raise


class InstallExtensionTests(unittest.TestCase):
    def test_symlink_fixture_skips_only_missing_windows_privilege(self):
        link = mock.Mock()
        privilege = OSError("fixture privilege missing")
        privilege.winerror = 1314
        with mock.patch.object(sys, "platform", "win32"):
            link.symlink_to.side_effect = privilege
            with self.assertRaises(unittest.SkipTest):
                symlink_or_skip(self, link, "fixture")
            link.symlink_to.side_effect = PermissionError("unexpected destination failure")
            with self.assertRaisesRegex(PermissionError, "unexpected destination failure"):
                symlink_or_skip(self, link, "fixture")

    def test_mapping_names_and_sources(self):
        mapping = installer.test_files(ROOT)
        self.assertTrue(mapping)
        declarations = {entry["name"] for entry in json.loads((ROOT / "extensions/defaults.json").read_text())["extensions"]}
        for name, files in mapping.items():
            self.assertIn(name, declarations)
            for file in files:
                self.assertTrue((ROOT / file).is_file(), file)

    def test_herdr_extension_has_an_installed_native_suite(self):
        self.assertIn('herdr', installer.test_files(ROOT))

    def test_agent_restore_runs_installed_code_and_tests_through_unit(self):
        self.assertEqual(installer.test_files(ROOT)['agent-restore'], [
            'tests/test_agent_restore.py', 'tests/test_agent_restore_publication.py',
            'tests/test_agent_restore_regressions.py', 'tests/test_agent_restore_review.py',
            'tests/test_agent_restore_reopen.py',
            'tests/test_agent_restore_handback.py', 'tests/test_restore_stale_live_hold.py', 'tests/agent_fixture.py'])
        with tempfile.TemporaryDirectory(prefix='vqro-agent-restore-unit-') as temporary:
            home = Path(temporary)
            destination = home / 'extensions'
            fixture_install(ROOT / 'extensions', destination)
            installer.install_tests(ROOT, destination)
            state = home / 'state'
            state.mkdir()
            declaration = next(entry for entry in json.loads((destination / 'defaults.json').read_text())['extensions']
                               if entry['name'] == 'agent-restore')
            (state / 'workspace.json').write_text(json.dumps({'entries': {
                'extension/agent-restore': {'version': 1, 'value': declaration}}}))
            command = [sys.executable, '-B', str(destination / 'testing_unit.py'), '--offline', '--json',
                       '--extensions-dir', str(destination), '--state-dir', str(state)]
            environment = {'HOME': str(home), 'PATH': os.environ.get('PATH', os.defpath)}

            def run_unit():
                completed = subprocess.run(command, env=environment, cwd=home,
                                           capture_output=True, text=True, timeout=30)
                result = json.loads(completed.stdout)
                return next(row for row in result['rows'] if row['id'] == 'tests/agent-restore')

            passed = run_unit()
            self.assertEqual(passed['status'], 'pass', passed)
            self.assertNotIn('Ran 0 tests', passed['evidence'])
            # Deliberately poison only the private installed product; repository fallback must not pass.
            product = destination / 'agent_restore.py'
            original = product.read_text()
            product.write_text("raise RuntimeError('installed restore source control')\n" + original)
            failed = run_unit()
            self.assertEqual(failed['status'], 'fail', failed)
            self.assertIn('installed restore source control', failed['evidence'])
            product.write_text(original)
            # A failing installed-only test proves Unit discovers the installed suite too.
            (destination / 'tests/agent-restore/test_control.py').write_text(
                "import unittest\nclass Control(unittest.TestCase):\n"
                " def test_control(self): self.fail('installed restore test control')\n")
            failed = run_unit()
            self.assertEqual(failed['status'], 'fail', failed)
            self.assertIn('installed restore test control', failed['evidence'])

    def assert_installed_mocked_unit_suite(self, name, modules, minimum_count, *, timeout=30, source_tree=False):
        """Exercise mapped installed bytes (or an explicit source copy), refusing effects."""
        self.assertIn(name, installer.test_files(ROOT))
        with tempfile.TemporaryDirectory(prefix='vqro-mocked-unit-') as temporary:
            home = Path(temporary)
            destination = home / 'extensions'
            if source_tree:
                shutil.copytree(ROOT / 'extensions', destination,
                                ignore=shutil.ignore_patterns('__pycache__', 'node_modules'))
            else:
                fixture_install(ROOT / 'extensions', destination)
                self.assertFalse((destination / 'icons').exists())
                self.assertEqual((destination / 'icons.py').read_bytes(),
                                 (ROOT / 'extensions/icons/main.py').read_bytes())
            installer.install_tests(ROOT, destination)
            control = '''
import os, pathlib, socket, subprocess, sys, unittest
from unittest.mock import patch
root = pathlib.Path(os.environ['VQRO_TEST_EXTENSIONS_DIR']).resolve()
name, modules, minimum = sys.argv[1], sys.argv[2].split(','), int(sys.argv[3])
sys.path[:0] = [str(root), str(root / 'tests' / name)]
with patch.object(subprocess, 'Popen', side_effect=AssertionError('real process effect')), \\
     patch.object(socket.socket, 'connect', side_effect=AssertionError('real core/network effect')), \\
     patch.object(os, 'startfile', create=True, side_effect=AssertionError('real opener effect')):
    suite = unittest.defaultTestLoader.discover(str(root / 'tests' / name))
    count = suite.countTestCases()
    result = unittest.TextTestRunner().run(suite)
    assert count >= minimum, count
    for module in filter(None, modules):
        assert pathlib.Path(sys.modules[module].__file__).resolve().is_relative_to(root), module
    sys.exit(not result.wasSuccessful())
'''
            environment = {'HOME': str(home), 'PATH': os.environ.get('PATH', os.defpath),
                           'VQRO_TEST_EXTENSIONS_DIR': str(destination)}
            checked = subprocess.run([sys.executable, '-B', '-c', control, name,
                                      ','.join(modules), str(minimum_count)], cwd=home,
                                     env=environment, capture_output=True, text=True, timeout=timeout)
            self.assertEqual(checked.returncode, 0, (checked.stdout, checked.stderr))
            self.assertNotIn('skipped=', checked.stderr)
            state = home / 'state'
            state.mkdir()
            declaration = next(entry for entry in json.loads((destination / 'defaults.json').read_text())['extensions']
                               if entry['name'] == name)
            (state / 'workspace.json').write_text(json.dumps({'entries': {
                'extension/' + name: {'version': 1, 'value': declaration}}}))
            command = [sys.executable, '-B', str(destination / 'testing_unit.py'), '--offline', '--json',
                       '--extensions-dir', str(destination), '--state-dir', str(state)]

            def run_unit():
                completed = subprocess.run(command, env=environment, cwd=home,
                                           capture_output=True, text=True, timeout=timeout)
                result = json.loads(completed.stdout)
                return next(row for row in result['rows'] if row['id'] == 'tests/' + name)

            passed = run_unit()
            self.assertEqual(passed['status'], 'pass', passed)
            self.assertNotIn('Ran 0 tests', passed['evidence'])
            # Fail only installed product bytes, then only an installed test.
            owner = destination / name / 'main.py'
            product = owner if source_tree and owner.is_file() else destination / ((modules[0] if modules else name) + '.py')
            original = product.read_text()
            product.write_text("raise RuntimeError('installed product control')\n" + original)
            failed = run_unit()
            self.assertEqual(failed['status'], 'fail', failed)
            self.assertIn('installed product control', failed['evidence'])
            product.write_text(original)
            (destination / 'tests' / name / 'test_control.py').write_text(
                "import unittest\nclass Control(unittest.TestCase):\n"
                " def test_control(self): self.fail('installed test control')\n")
            failed = run_unit()
            self.assertEqual(failed['status'], 'fail', failed)
            self.assertIn('installed test control', failed['evidence'])

    def test_icons_installed_suite_is_mocked_and_discovered_by_unit(self):
        self.assert_installed_mocked_unit_suite('icons', ['icons'], 12)

    def test_icons_moved_source_suite_is_mocked_and_discovered_by_unit(self):
        self.assert_installed_mocked_unit_suite('icons', ['icons'], 12, source_tree=True)

    def test_gestures_installed_suite_is_mocked_and_discovered_by_unit(self):
        self.assert_installed_mocked_unit_suite('gestures', ['gestures'], 7)

    def test_gestures_moved_source_suite_is_mocked_and_discovered_by_unit(self):
        self.assert_installed_mocked_unit_suite('gestures', ['gestures'], 7, source_tree=True)

    def test_themes_installed_suite_is_mocked_and_discovered_by_unit(self):
        # This suite uses runpy, with exact __file__ provenance asserted by its own loader test.
        self.assert_installed_mocked_unit_suite('themes', [], 10)

    def test_themes_moved_source_suite_is_mocked_and_discovered_by_unit(self):
        self.assert_installed_mocked_unit_suite('themes', [], 10, source_tree=True)

    def test_keys_installed_suite_is_mocked_and_discovered_by_unit(self):
        self.assert_installed_mocked_unit_suite('keys', ['keys', 'vqro_display'], 15)

    def test_keys_moved_source_suite_is_mocked_and_discovered_by_unit(self):
        self.assert_installed_mocked_unit_suite('keys', ['keys', 'vqro_display'], 15, source_tree=True)

    def test_logs_installed_suite_is_mocked_and_discovered_by_unit(self):
        self.assert_installed_mocked_unit_suite('logs', ['logs'], 17)

    @unittest.skipUnless(os.name == 'posix', 'integration installer is POSIX-only')
    def test_agent_integrations_installed_suite_is_mocked_and_discovered_by_unit(self):
        self.assert_installed_mocked_unit_suite(
            'agent-integrations', ['agent_integrations', 'agent_integrations_store',
                                   'agent_integrations_assets', 'agent_integrations_json'], 40)

    def test_coordination_installed_suite_uses_backing_name_and_mocked_unit(self):
        # Unit iterates extension/<backing>, not the canonical display-name catalogue.
        self.assert_installed_mocked_unit_suite(
            'coord', ['coordination', 'coordination_engine', 'coordination_policy',
                      'coordination_store', 'coordination_receipts', 'coordination_requests'], 120, timeout=120)

    def test_session_observer_installed_suite_is_mocked_and_discovered_by_unit(self):
        self.assert_installed_mocked_unit_suite(
            'session-observer', ['session_observer', 'session_observer_policy'], 50)

    def test_codex_installed_suite_is_mocked_and_discovered_by_unit(self):
        self.assert_installed_mocked_unit_suite('codex', ['codex', 'codex_restore', 'codex_cutover'], 80)

    def test_links_installed_suite_is_mocked_and_discovered_by_unit(self):
        self.assert_installed_mocked_unit_suite('links', ['links'], 21)

    def test_accounts_installed_suite_is_offline_and_reads_installed_modules(self):
        self.assertIn('accounts', installer.test_files(ROOT))
        with tempfile.TemporaryDirectory(prefix='vqro-accounts-suite-') as temporary:
            home = Path(temporary)
            destination = home / 'extensions'
            fixture_install(ROOT / 'extensions', destination)
            installer.install_tests(ROOT, destination)
            # Only installed files are on the child import path; no repository fixtures.
            # Any forgotten real effect fails rather than touching a native runtime/keychain/core.
            control = '''
import ctypes, os, pathlib, socket, subprocess, sys, unittest
from unittest.mock import patch
root = pathlib.Path(os.environ['VQRO_TEST_EXTENSIONS_DIR']).resolve()
sys.path[:0] = [str(root), str(root / 'tests/accounts')]
with patch.object(subprocess, 'Popen', side_effect=AssertionError('real process effect')), \\
     patch.object(socket.socket, 'connect', side_effect=AssertionError('real core/network effect')), \\
     patch.object(os, 'execvpe', side_effect=AssertionError('real exec effect')), \\
     patch.object(ctypes, 'WinDLL', create=True, side_effect=AssertionError('real credential DLL')):
    suite = unittest.defaultTestLoader.discover(str(root / 'tests/accounts'))
    count = suite.countTestCases()
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    assert count > 200, count
    for name in ('accounts', 'accounts_claude', 'accounts_pi', 'accounts_cutover',
                 'accounts_dispatch', 'accounts_policy', 'accounts_form',
                 'accounts_codex_logins', 'accounts_keychain', 'accounts_keychain_helper',
                 'account_credentials'):
        assert pathlib.Path(sys.modules[name].__file__).resolve().is_relative_to(root), name
    sys.exit(not result.wasSuccessful())
'''
            result = subprocess.run([sys.executable, '-B', '-c', control], cwd=home,
                env={'HOME': str(home), 'PATH': os.environ.get('PATH', os.defpath),
                     'VQRO_TEST_EXTENSIONS_DIR': str(destination)},
                capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            self.assertNotIn('skipped=', result.stderr)

    def test_testing_extensions_have_installed_offline_suites(self):
        mapping = installer.test_files(ROOT)
        for name in ('test-unit', 'test-integration', 'test-perf'):
            self.assertIn(name, mapping, name + ' extension has no installed suite')
        with tempfile.TemporaryDirectory(prefix='vqro-testing-suites-') as temporary:
            home = Path(temporary)
            destination = home/'extensions'
            fixture_install(ROOT / 'extensions', destination,
                            include=('*.py', 'manifests/*.json', 'defaults.json'))
            installer.install_tests(ROOT, destination)
            for name in ('test-unit', 'test-integration', 'test-perf'):
                result = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover',
                    '-s', str(destination/'tests'/name), '-p', 'test_*.py'], cwd=home,
                    env={'HOME': str(home), 'PATH': os.environ.get('PATH', os.defpath),
                         'VQRO_TEST_EXTENSIONS_DIR': str(destination)}, capture_output=True, text=True, timeout=45)
                self.assertEqual(result.returncode, 0, (name, result.stdout, result.stderr))
                self.assertNotIn('Ran 0 tests', result.stderr)

    def test_reinstall_drops_removed_tests_but_preserves_unmapped_suites(self):
        with tempfile.TemporaryDirectory(prefix="vqro-test-copy-") as temporary:
            destination = Path(temporary) / "extensions"
            installer.install_tests(ROOT, destination)
            stale = destination / "tests/agents/test_removed.py"
            stale.write_text("raise AssertionError('stale test')\n")
            custom = destination / "tests/custom/test_custom.py"
            custom.parent.mkdir()
            custom.write_text("# third-party suite\n")
            installer.install_tests(ROOT, destination)
            self.assertFalse(stale.exists())
            self.assertTrue(custom.exists())
            self.assertEqual(json.loads((destination / "tests.json").read_text()),
                             json.loads((ROOT / "extensions/tests.json").read_text()))
            for name, files in installer.test_files(ROOT).items():
                self.assertEqual({file.name for file in (destination / "tests" / name).iterdir()},
                                 {Path(file).name for file in files})

    def test_preflight_writes_nothing_and_runs_before_first_install_copy(self):
        with tempfile.TemporaryDirectory(prefix="vqro-test-check-") as temporary:
            home = Path(temporary)
            destination = home / "missing/extensions"
            checked = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/install_extension_tests.py"),
                                      "--check", str(destination)], cwd=home,
                                     env={"HOME": str(home), "PATH": os.environ.get("PATH", os.defpath)},
                                     capture_output=True, text=True, timeout=10)
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertEqual(list(home.iterdir()), [])
        script = (ROOT / 'scripts/full_install.py').read_text(encoding='utf-8').split('def run(', 1)[1]
        # All package/test preflights now happen in a private complete closure,
        # before even the first live binary is replaced.
        self.assertLess(script.index('r.package(root, staged, target)'),
                        script.index('publish_binaries(r, target'))
        helper = (ROOT / 'scripts/extension_release.py').read_text(encoding='utf-8')
        self.assertIn('suites.install_tests(root, destination)', helper)

    def test_bad_mapping_preflight_preserves_existing_suite(self):
        with tempfile.TemporaryDirectory(prefix="vqro-test-invalid-") as temporary:
            destination = Path(temporary) / "extensions"
            installer.install_tests(ROOT, destination)
            original = (destination / "tests/agents/test_agents.py").read_bytes()
            source = Path(temporary) / "source"
            (source / "extensions").mkdir(parents=True)
            (source / "extensions/defaults.json").write_text(json.dumps({"extensions": [{"name": "agents"}]}))
            (source / "extensions/tests.json").write_text(json.dumps({"suites": {"agents": ["tests/test_missing.py"]}}))
            with self.assertRaisesRegex(ValueError, "not a test source"):
                installer.install_tests(source, destination, check=True)
            self.assertEqual((destination / "tests/agents/test_agents.py").read_bytes(), original)

    def test_symlinked_parent_and_leaf_refused_without_changes(self):
        for leaf in (False, True):
            with self.subTest(leaf=leaf), tempfile.TemporaryDirectory(prefix="vqro-test-symlink-") as temporary:
                home = Path(temporary)
                destination = home / "extensions"
                outside = home / "outside"
                outside.mkdir()
                canary = outside / "test_canary.py"
                canary.write_text("must survive unchanged\n")
                destination.mkdir()
                if leaf:
                    (destination / "tests").mkdir()
                    (destination / "tests/agents").mkdir()
                    (destination / "tests/agents/keep.py").write_text("previous suite\n")
                    link = destination / "tests/tier1"
                else:
                    link = destination / "tests"
                symlink_or_skip(self, link, outside, target_is_directory=True)
                for check in (True, False):
                    completed = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/install_extension_tests.py"),
                                                *(["--check"] if check else []), str(destination)],
                                               cwd=home, env={"HOME": str(home), "PATH": os.environ.get("PATH", os.defpath)},
                                               capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(completed.returncode, 0)
                    self.assertIn("unsafe test destination", completed.stderr)
                    self.assertTrue(link.is_symlink())
                    self.assertEqual(canary.read_text(), "must survive unchanged\n")
                    self.assertEqual(list(outside.iterdir()), [canary])
                    self.assertFalse((destination / "tests.json").exists())
                    if leaf:
                        self.assertEqual((destination / "tests/agents/keep.py").read_text(), "previous suite\n")

    def test_invalid_mapping_output_preserves_every_target(self):
        for kind in ("directory", "symlink", "dangling-symlink"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory(prefix="vqro-test-output-") as temporary:
                home = Path(temporary)
                destination = home / "extensions"
                mapping = installer.test_files(ROOT)
                for name in mapping:
                    suite = destination / "tests" / name
                    suite.mkdir(parents=True)
                    (suite / "sentinel").write_bytes(b"unchanged suite: " + name.encode())
                metadata = destination / "tests.json"
                outside = home / "outside.json"
                if kind == "directory":
                    metadata.mkdir()
                    (metadata / "sentinel").write_bytes(b"unchanged metadata directory")
                else:
                    if kind == "symlink":
                        outside.write_bytes(b"unchanged outside file")
                    symlink_or_skip(self, metadata, outside)
                before = {str(path.relative_to(destination)): path.read_bytes()
                          for path in destination.rglob("*") if path.is_file() and not path.is_symlink()}
                before_paths = {str(path.relative_to(destination)) for path in destination.rglob("*")}
                for check in (True, False):
                    completed = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/install_extension_tests.py"),
                                                *(["--check"] if check else []), str(destination)],
                                               cwd=home, env={"HOME": str(home), "PATH": os.environ.get("PATH", os.defpath)},
                                               capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(completed.returncode, 0)
                    self.assertIn("mapping", completed.stderr)
                    self.assertEqual({str(path.relative_to(destination)) for path in destination.rglob("*")}, before_paths)
                    self.assertEqual({str(path.relative_to(destination)): path.read_bytes()
                                      for path in destination.rglob("*") if path.is_file() and not path.is_symlink()}, before)
                    if kind != "directory":
                        self.assertTrue(metadata.is_symlink())
                        self.assertEqual(metadata.readlink(), outside)
                        self.assertEqual(outside.exists(), kind == "symlink")
                        if outside.exists():
                            self.assertEqual(outside.read_bytes(), b"unchanged outside file")

    def test_copy_failure_keeps_previous_complete_suite(self):
        with tempfile.TemporaryDirectory(prefix="vqro-test-copy-failure-") as temporary:
            destination = Path(temporary) / "extensions"
            installer.install_tests(ROOT, destination)
            suite = destination / "tests/agents"
            before = {path.name: path.read_bytes() for path in suite.iterdir()}
            copyfile = installer.shutil.copyfile
            count = 0

            def fail_second_copy(source, target):
                nonlocal count
                # Inject into the asserted suite, not whichever mapping happens to be first.
                if Path(target).parent.parent.name.startswith('.agents-'):
                    count += 1
                    if count == 2:
                        raise OSError("injected copy failure")
                return copyfile(source, target)

            with mock.patch.object(installer.shutil, "copyfile", side_effect=fail_second_copy):
                with self.assertRaisesRegex(OSError, "injected copy failure"):
                    installer.install_tests(ROOT, destination)
            self.assertEqual({path.name: path.read_bytes() for path in suite.iterdir()}, before)
            self.assertFalse(any(path.name.startswith(".") for path in suite.parent.iterdir()))

    def test_publication_failure_restores_previous_suite(self):
        with tempfile.TemporaryDirectory(prefix="vqro-test-rename-failure-") as temporary:
            destination = Path(temporary) / "extensions"
            installer.install_tests(ROOT, destination)
            suite = destination / "tests/agents"
            before = {path.name: path.read_bytes() for path in suite.iterdir()}
            rename = Path.rename

            def fail_publication(source, target):
                if source.name == "suite" and target == suite:
                    raise OSError("injected rename failure")
                return rename(source, target)

            with mock.patch.object(Path, "rename", fail_publication):
                with self.assertRaisesRegex(OSError, "injected rename failure"):
                    installer.install_tests(ROOT, destination)
            self.assertEqual({path.name: path.read_bytes() for path in suite.iterdir()}, before)

    def test_failed_rollback_retains_backup_even_if_destination_exists(self):
        with tempfile.TemporaryDirectory(prefix="vqro-test-rollback-failure-") as temporary:
            destination = Path(temporary) / "extensions"
            installer.install_tests(ROOT, destination)
            suite = destination / "tests/agents"
            before = {path.name: path.read_bytes() for path in suite.iterdir()}
            rename = Path.rename

            def fail_publication_and_rollback(source, target):
                if source.name == "suite" and target == suite:
                    target.mkdir()
                    (target / "interloper").write_text("simulated competing destination")
                    raise OSError("injected publication failure")
                if source.name == "previous" and target == suite:
                    raise OSError("injected rollback failure")
                return rename(source, target)

            with mock.patch.object(Path, "rename", fail_publication_and_rollback):
                with self.assertRaisesRegex(OSError, "injected rollback failure"):
                    installer.install_tests(ROOT, destination)
            backups = list(suite.parent.glob(".agents-*/previous"))
            self.assertEqual(len(backups), 1)
            self.assertEqual({path.name: path.read_bytes() for path in backups[0].iterdir()}, before)

    def test_private_installed_offline_cli_and_broken_test_control(self):
        with tempfile.TemporaryDirectory(prefix="vqro-test-install-") as temporary:
            home = Path(temporary)
            destination = home / ".local/share/vqro/extensions"
            fixture_install(ROOT / 'extensions', destination)
            env = {"HOME": str(home), "PATH": os.environ.get("PATH", os.defpath), "PYTHONIOENCODING": "utf-8"}
            copied = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/install_extension_tests.py"), str(destination)],
                                    env=env, cwd=home, capture_output=True, text=True, encoding="utf-8", timeout=10)
            self.assertEqual(copied.returncode, 0, copied.stderr)
            mapping = installer.test_files(ROOT)
            # Python mappings only: native suites require the declared binary in a separate
            # installed-native control, never a guessed binary or a connection to a live core.
            declarations = json.loads((destination / "defaults.json").read_text())["extensions"]
            state = home / "state"
            state.mkdir()
            snapshot = {"entries": {"extension/" + entry["name"]: {"version": 1, "value": dict(entry, enabled=True)}
                                    for entry in declarations if entry["name"] in mapping
                                    and (entry.get("argv") or [""])[0] == "python3"}}
            (state / "workspace.json").write_text(json.dumps(snapshot))
            command = [sys.executable, "-B", str(destination / "testing_unit.py"), "--offline", "--json",
                       "--extensions-dir", str(destination), "--state-dir", str(state)]

            def run_cli():
                completed = subprocess.run(command, env=env, cwd=home, capture_output=True, text=True, encoding="utf-8", timeout=120)
                result = json.loads(completed.stdout)
                return completed, result, {row["subject"]: row for row in result["rows"] if row["id"].startswith("tests/")}

            completed, result, rows = run_cli()
            self.assertEqual(set(rows), {key.removeprefix('extension/') for key in snapshot['entries']})
            for name, row in rows.items():
                self.assertEqual(row["status"], "pass", f"{name}: {row['evidence']}")
            self.assertNotIn(completed.returncode, (1, 2), result)
            broken = destination / "tests/agents/test_broken.py"
            broken.write_text("import unittest\nclass Broken(unittest.TestCase):\n def test_control(self): self.fail('deliberately broken copied test')\n")
            broken_account = destination / "tests/accounts/test_broken.py"
            broken_account.write_text("import unittest\nclass Broken(unittest.TestCase):\n def test_control(self): self.fail('deliberately broken installed accounts test')\n")
            completed, result, rows = run_cli()
            self.assertEqual(completed.returncode, 1, result)
            self.assertEqual(rows["agents"]["status"], "fail")
            self.assertIn("deliberately broken copied test", rows["agents"]["evidence"])
            self.assertEqual(rows["accounts"]["status"], "fail")
            self.assertIn("deliberately broken installed accounts test", rows["accounts"]["evidence"])


if __name__ == "__main__":
    unittest.main()
