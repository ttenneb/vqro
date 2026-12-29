"""Private copy/launcher controls; no build, installed core, backend or native runtime."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
# Independent approved source moves, NOT read from the production installer map.
# Reconstruct the former flat inputs for the unchanged legacy shell oracle.
SOURCE_MOVES = {
    'icons.py': 'icons/main.py', 'manifests/icons.json': 'icons/manifest.json',
    'gestures.py': 'gestures/main.py', 'manifests/gestures.json': 'gestures/manifest.json',
    'themes.py': 'themes/main.py', 'manifests/themes.json': 'themes/manifest.json',
    'keys.py': 'keys/main.py', 'manifests/keys.json': 'keys/manifest.json',
}


def load_installer():
    spec = importlib.util.spec_from_file_location('extension_install_map', ROOT / 'scripts/install_extensions.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def legacy_files(platform):
    files = {p.relative_to(ROOT).as_posix(): p.relative_to(ROOT / 'extensions').as_posix()
             for pattern in ('*.py', 'manifests/*.json', 'clients/*.py')
             for p in (ROOT / 'extensions').glob(pattern)}
    for destination, source in SOURCE_MOVES.items():
        del files['extensions/' + destination]
        files['extensions/' + source] = destination
    for relative in ('defaults.json', 'clients/text.json', 'optional/rex/rex.json', 'optional/rex/README.md'):
        files['extensions/' + relative] = relative
    spec = importlib.util.spec_from_file_location('packages', ROOT / 'extensions/vqro_packages.py')
    packages = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(packages)
    for path in packages.package_files(ROOT / 'extensions'):
        files['extensions/' + path.as_posix()] = path.as_posix()
    files['integrations/pi/vqro-pull.ts'] = 'tier1/vqro-pull.ts'
    if platform == 'unix':
        files['integrations/pi/vqro-testing.ts'] = 'tier1/vqro-testing.ts'
        files['integrations/pi/skills/vqro-setup-testing/SKILL.md'] = 'tier1/skills/vqro-setup-testing/SKILL.md'
    return files


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def tree_with_modes(root):
    return {p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None,
            stat.S_IMODE(p.stat().st_mode)) for p in root.rglob('*')}


class ExtensionInstallMap(unittest.TestCase):
    def assert_checkout_compatibility(self, root):
        # Regenerate into a disposable tree, rather than trusting checked-in copies.
        # This runs in quick via unittest discovery, without changing the checkout.
        installer = load_installer()
        with tempfile.TemporaryDirectory() as temporary:
            generated = Path(temporary)
            for destination, source in SOURCE_MOVES.items():
                target = generated / destination
                target.parent.mkdir(parents=True, exist_ok=True)
                if source.endswith('/main.py'):
                    target.write_text(installer.launcher(source), encoding='utf-8', newline='\n')
                else:
                    shutil.copyfile(root / 'extensions' / source, target)
                actual = root / 'extensions' / destination
                self.assertTrue(actual.is_file(), 'missing generated checkout artifact: ' + destination)
                self.assertEqual(actual.read_bytes(), target.read_bytes(),
                    'generated checkout artifact drift: ' + destination + '; regenerate from ' + source)

    def test_checkout_compatibility_artifacts_are_regenerated_and_checked(self):
        self.assert_checkout_compatibility(ROOT)

    def test_checkout_compatibility_check_rejects_hand_edited_copies(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for relative in set(SOURCE_MOVES) | set(SOURCE_MOVES.values()):
                target = root / 'extensions' / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / 'extensions' / relative, target)
            self.assert_checkout_compatibility(root)
            for destination in SOURCE_MOVES:
                target = root / 'extensions' / destination
                original = target.read_bytes()
                target.write_bytes(original + b'\nhand-edited control\n')
                with self.subTest(destination=destination), self.assertRaisesRegex(AssertionError, 'artifact drift'):
                    self.assert_checkout_compatibility(root)
                target.write_bytes(original)

    def test_current_outputs_are_byte_identical_to_legacy_selection_on_both_platforms(self):
        installer = load_installer()
        for platform in ('unix', 'windows'):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                before, after = root / 'before', root / 'after'
                expected = legacy_files(platform)
                for source, destination in expected.items():
                    output = before / destination
                    output.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(ROOT / source, output)
                installer.install(ROOT, after, platform=platform)
                self.assertEqual(tree_with_modes(before), tree_with_modes(after))
                for destination, source in SOURCE_MOVES.items():
                    if source.endswith('/main.py'):
                        self.assertNotEqual((after / destination).read_bytes(),
                                            (ROOT / 'extensions' / destination).read_bytes())
                        self.assertFalse((after / Path(source).parent).exists())
                rows = installer.inventory(ROOT, platform=platform)
                self.assertEqual([(r['destination'], r['source']) for r in rows],
                                 sorted((destination, source) for source, destination in expected.items()))

    def test_installed_launchers_import_notice_repair_helpers_without_checkout(self):
        installer = load_installer()
        helpers = ('agent_notice_continuity.py', 'agent_notice_repair.py', 'pi_notice_repair.py')
        for platform in ('unix', 'windows'):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                installed = root / 'installed'
                installer.install(ROOT, installed, platform=platform)
                for helper in helpers:
                    self.assertTrue((installed / helper).is_file(), 'unmapped runtime helper: ' + helper)
                    self.assertEqual((installed / helper).read_bytes(), (ROOT / 'extensions' / helper).read_bytes())
                result = subprocess.run([sys.executable, '-I', '-B', '-c',
                    'import sys;sys.path.insert(0,sys.argv[1]);'
                    'import agent_notice_continuity,agent_notice_repair,pi_notice_repair;'
                    'import agent_launch,pi,codex,claude_code', str(installed)],
                    cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_mapped_installed_agents_imports_stop_authorizer_without_checkout_fallback(self):
        installer = load_installer()
        for platform in ('unix', 'windows'):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                installed = root / 'installed'
                installer.install(ROOT, installed, platform=platform)
                code = ('import pathlib,sys;root=pathlib.Path(sys.argv[1]);sys.path.insert(0,str(root));'
                        'import agents;assert pathlib.Path(agents.__file__).is_relative_to(root);'
                        'assert callable(agents._stop_authorize)')
                result = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(installed)],
                    cwd=root, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, 'real product-map installed Agents import: ' + result.stderr)

    @unittest.skipUnless(os.name == 'posix', 'legacy Unix cp/umask semantics; not a Windows ACL oracle')
    def test_legacy_shell_matches_package_producers_for_umasks_and_existing_outputs(self):
        # The full installer now validates/starts a real core and freezes snapshots.
        # Preserve the independent legacy byte/mode oracle for its shared package
        # producers BEFORE freezing. Full cutover has its own real-core controls.
        import sys
        sys.path.insert(0, str(ROOT / 'scripts'))
        import extension_release as release
        # Cargo and every product below are private stubs; no real build/core.
        with tempfile.TemporaryDirectory(prefix='vq-install-mode-') as temporary:
            arena = Path(temporary)
            checkout = arena / 'checkout'
            for directory in ('extensions', 'integrations', 'scripts', 'tests', 'docs/spec'):
                shutil.copytree(ROOT / directory, checkout / directory,
                    ignore=shutil.ignore_patterns('__pycache__', 'node_modules'))
            # Restore exactly the old flat inputs before running the unchanged
            # old installer. The new installer still selects the owner sources.
            for destination, source in SOURCE_MOVES.items():
                shutil.copy2(checkout / 'extensions' / source, checkout / 'extensions' / destination)
            tools = arena / 'tools'
            tools.mkdir()
            (tools / 'cargo').write_text('#!/bin/sh\nexit 0\n')
            (tools / 'cargo').chmod(0o755)
            target = arena / 'target/release'
            target.mkdir(parents=True)
            for name in ('vqro-herdr', 'vqro-tmux', 'vqro-rex', 'vqro-bridge-pi', 'vqro-bridge-codex',
                         'vqro-bridge-claude', 'vqro-claude-hook', 'vqro-session-report', 'vqro'):
                product = target / name
                product.write_text('#!/bin/sh\ncase "$1" in --version) echo fixture;; *) echo stopped;; esac\n')
                product.chmod(0o755)
            legacy = ROOT / 'tests/fixtures/install/dev-install-before-folders.sh'
            current = None  # Invoke the actual shared producers, not another shell model.
            for mask in (0o022, 0o077):
                for existing in (False, True):
                    with self.subTest(umask=oct(mask), existing=existing):
                        outputs = []
                        for label, script in (('before', legacy.read_bytes()), ('after', current)):
                            home = arena / f'{mask}-{existing}-{label}'
                            home.mkdir()
                            if existing:
                                destination = home / '.local/share/vqro/extensions'
                                for index, name in enumerate(legacy_files('unix').values()):
                                    path = destination / name
                                    path.parent.mkdir(parents=True, exist_ok=True)
                                    path.write_text('previous customized output')
                                    path.chmod(0o600 if index % 2 else 0o755)
                                (destination / 'unrelated').write_text('keep')
                            if script is not None:
                                (checkout / 'scripts/dev-install.sh').write_bytes(script)
                                completed = subprocess.run(['/bin/sh', str(checkout / 'scripts/dev-install.sh')],
                                    env={'HOME': str(home), 'PATH': str(tools) + os.pathsep + os.environ.get('PATH', os.defpath),
                                         'CARGO_TARGET_DIR': str(target.parent)},
                                    umask=mask, capture_output=True, text=True, timeout=60)
                                self.assertEqual(completed.returncode, 0, completed.stderr)
                            else:
                                old_mask = os.umask(mask)
                                try:
                                    release.package(checkout, home / '.local/share/vqro/extensions', target)
                                    binaries = home / '.local/bin'
                                    binaries.mkdir(parents=True)
                                    for product in target.iterdir():
                                        shutil.copyfile(product, binaries / product.name)
                                        (binaries / product.name).chmod(0o755)
                                finally:
                                    os.umask(old_mask)
                            outputs.append(tree_with_modes(home / '.local'))
                        # Compare every product file/dir, not only representative map rows.
                        differences = [name for name in outputs[0].keys() | outputs[1].keys()
                                       if outputs[0].get(name) != outputs[1].get(name)]
                        self.assertEqual(differences, [], differences[:10])

    def test_installing_checkout_shim_instead_of_owner_source_breaks_equivalence(self):
        installer = load_installer()
        rows, replacements = installer.plan(ROOT)
        for destination, source in SOURCE_MOVES.items():
            if not source.endswith('/main.py'):
                continue
            wrong = [dict(row, source='extensions/' + destination) if row['destination'] == destination else row
                     for row in rows]
            with self.subTest(destination=destination), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                installer.install(ROOT, root / 'correct')
                with mock.patch.object(installer, 'plan', return_value=(wrong, replacements)):
                    installer.install(ROOT, root / 'wrong')
                self.assertNotEqual(tree(root / 'correct'), tree(root / 'wrong'))
                self.assertEqual((root / 'wrong' / destination).read_bytes(),
                                 (ROOT / 'extensions' / destination).read_bytes())

    def test_selected_map_rows_do_not_require_or_publish_other_sources(self):
        installer = load_installer()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'checkout'
            (root / 'scripts').mkdir(parents=True)
            (root / 'owner').mkdir()
            (root / 'owner/main.py').write_text('selected implementation')
            (root / 'scripts/extension-install-map.json').write_text(json.dumps({
                'version': 1, 'files': [
                    {'source': 'owner/main.py', 'destination': 'old.py'},
                    {'source': 'unselected/missing.py', 'destination': 'unselected.py'}],
                'replace_directories': []}))
            destination = Path(temporary) / 'installed'
            installer.install(root, destination, files=['old.py'], check=True)
            self.assertFalse(destination.exists())
            installer.install(root, destination, files=['old.py'])
            self.assertEqual(tree(destination), {'old.py': b'selected implementation'})
            before = tree(destination)
            for files in (['unknown.py'], ['../escape'], 'old.py'):
                with self.subTest(files=files), self.assertRaises(ValueError):
                    installer.install(root, destination, files=files)
                self.assertEqual(tree(destination), before)
            with self.assertRaisesRegex(ValueError, 'missing install source'):
                installer.install(root, destination)
            self.assertEqual(tree(destination), before)
            with self.assertRaisesRegex(ValueError, 'overlaps source inputs'):
                installer.install(root, root / 'unselected', files=['old.py'])
            self.assertFalse((root / 'unselected').exists())

    def test_partial_directory_selection_does_not_replace_unselected_package_files(self):
        installer = load_installer()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'checkout'
            (root / 'scripts').mkdir(parents=True)
            (root / 'one.py').write_text('one')
            (root / 'two.py').write_text('two')
            (root / 'scripts/extension-install-map.json').write_text(json.dumps({
                'version': 1, 'files': [
                    {'source': 'one.py', 'destination': 'pkg/one.py'},
                    {'source': 'two.py', 'destination': 'pkg/two.py'}],
                'replace_directories': ['pkg']}))
            destination = Path(temporary) / 'installed'
            (destination / 'pkg').mkdir(parents=True)
            (destination / 'pkg/keep.py').write_text('unselected existing file')
            installer.install(root, destination, files=['pkg/one.py'])
            self.assertEqual(tree(destination), {'pkg/keep.py': b'unselected existing file', 'pkg/one.py': b'one'})
            installer.install(root, destination)
            self.assertEqual(tree(destination), {'pkg/one.py': b'one', 'pkg/two.py': b'two'})

    def test_selected_compatibility_entry_requires_its_selected_target(self):
        installer = load_installer()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'checkout'
            (root / 'scripts').mkdir(parents=True)
            (root / 'main.py').write_text('implementation')
            (root / 'scripts/extension-install-map.json').write_text(json.dumps({
                'version': 1, 'files': [
                    {'source': 'main.py', 'destination': 'owner/main.py'},
                    {'entry': 'owner/main.py', 'destination': 'old.py'}],
                'replace_directories': []}))
            destination = Path(temporary) / 'installed'
            with self.assertRaisesRegex(ValueError, 'same map selection'):
                installer.install(root, destination, files=['old.py'])
            self.assertFalse(destination.exists())
            installer.install(root, destination, files=['old.py', 'owner/main.py'])
            self.assertEqual(set(tree(destination)), {'old.py', 'owner/main.py'})

    def test_check_is_read_only_and_unknown_files_do_not_ship(self):
        installer = load_installer()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'source'
            (source / 'scripts').mkdir(parents=True)
            (source / 'extensions').mkdir()
            (source / 'extensions/known.py').write_text('known')
            (source / 'extensions/unknown.py').write_text('not shipped')
            (source / 'scripts/extension-install-map.json').write_text(json.dumps({
                'version': 1, 'files': [{'source': 'extensions/known.py', 'destination': 'known.py'}],
                'replace_directories': []}))
            destination = root / 'absent'
            installer.install(source, destination, check=True)
            self.assertFalse(destination.exists())
            installer.install(source, destination)
            self.assertEqual(tree(destination), {'known.py': b'known'})

    def test_copy_and_publication_failures_restore_complete_tree(self):
        installer = load_installer()
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / 'extensions'
            destination.mkdir()
            (destination / 'custom').write_text('keep unrelated')
            (destination / 'tabs.py').write_text('previous')
            before = tree(destination)
            with mock.patch.object(installer.shutil, 'copy2', side_effect=OSError('copy control')):
                with self.assertRaisesRegex(OSError, 'copy control'):
                    installer.install(ROOT, destination)
            self.assertEqual(tree(destination), before)
            rename = Path.rename
            def fail_publish(source, target):
                if source.name == 'staged':
                    raise OSError('publish control')
                return rename(source, target)
            with mock.patch.object(Path, 'rename', fail_publish):
                with self.assertRaisesRegex(OSError, 'publish control'):
                    installer.install(ROOT, destination)
            self.assertEqual(tree(destination), before)
            self.assertEqual(list(destination.parent.iterdir()), [destination])

    def test_invalid_mapping_paths_collisions_and_links_refuse_before_writes(self):
        installer = load_installer()
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'source'
            (source / 'scripts').mkdir(parents=True)
            (source / 'code.py').write_text('ok')
            for files in ([{'source': '../escape', 'destination': 'code.py'}],
                          [{'source': 'code.py', 'destination': '../escape'}],
                          [{'source': 'code.py', 'destination': 'A.py'},
                           {'source': 'code.py', 'destination': 'a.py'}]):
                (source / 'scripts/extension-install-map.json').write_text(json.dumps({
                    'version': 1, 'files': files, 'replace_directories': []}))
                destination = Path(temporary) / 'absent'
                with self.assertRaises(ValueError):
                    installer.install(source, destination)
                self.assertFalse(destination.exists())

    def test_launcher_flat_and_folder_imports_ignore_cwd_and_pythonpath(self):
        installer = load_installer()
        for entry in ('program.py', 'owner-name/main.py'):
            with self.subTest(entry=entry), tempfile.TemporaryDirectory(prefix='vq map é ') as temporary:
                root = Path(temporary)
                ext = root / 'extensions'
                ext.mkdir()
                for directory, module, value in (('sdk', 'sdk_probe', 'sdk'), ('shared', 'shared_probe', 'shared')):
                    (ext / directory).mkdir()
                    (ext / directory / (module + '.py')).write_text('VALUE = ' + repr(value))
                target = ext / entry
                target.parent.mkdir(parents=True, exist_ok=True)
                (target.parent / 'private_probe.py').write_text('VALUE = "private"')
                target.write_text('import sdk_probe, shared_probe, private_probe, sys, json\n'
                                  'print(json.dumps([sdk_probe.VALUE, shared_probe.VALUE, private_probe.VALUE, sys.argv[1:]]))\n')
                launcher = ext / 'legacy.py'
                launcher.write_text(installer.launcher(entry))
                hostile = root / 'hostile'
                hostile.mkdir()
                for name in ('sdk_probe', 'pathlib'):
                    (hostile / (name + '.py')).write_text('raise AssertionError("cwd/PYTHONPATH imported")')
                result = subprocess.run([sys.executable, '-I', '-S', '-B', str(launcher), 'space é', 'quote"', 'back\\slash'],
                    cwd=hostile, env={'HOME': str(root), 'PATH': os.defpath, 'PYTHONPATH': str(hostile)},
                    capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), ['sdk', 'shared', 'private', ['space é', 'quote"', 'back\\slash']])

    def test_launcher_isolated_invocation_blocks_startup_hooks(self):
        installer = load_installer()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'program.py').write_text('print("isolated target")\n')
            (root / 'legacy.py').write_text(installer.launcher('program.py'))
            hostile = root / 'hostile'
            hostile.mkdir()
            canary = root / 'startup-hook-ran'
            (hostile / 'sitecustomize.py').write_text(
                'from pathlib import Path\nPath(' + repr(str(canary)) + ').touch()\n')
            environment = {'HOME': str(root), 'PATH': os.defpath, 'PYTHONPATH': str(hostile)}
            # Negative control: in-script sys.path changes happen too late to
            # prevent startup hooks. Do not claim otherwise for old argv.
            result = subprocess.run([sys.executable, '-B', str(root / 'legacy.py')],
                env=environment, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(canary.exists())
            canary.unlink()
            result = subprocess.run([sys.executable, '-I', '-S', '-B', str(root / 'legacy.py')],
                env=environment, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), 'isolated target')
            self.assertFalse(canary.exists())

    def test_generated_map_launcher_executes_and_is_importable(self):
        installer = load_installer()
        with tempfile.TemporaryDirectory(prefix='vq map é ') as temporary:
            root = Path(temporary)
            (root / 'scripts').mkdir()
            (root / 'product.py').write_text('from dataclasses import dataclass\n@dataclass\nclass Result:\n value: str = "folder"\n')
            (root / 'scripts/extension-install-map.json').write_text(json.dumps({
                'version': 1, 'files': [
                    {'source': 'product.py', 'destination': 'owner-name/main.py'},
                    {'entry': 'owner-name/main.py', 'destination': 'legacy.py'}],
                'replace_directories': []}))
            destination = root / 'installed'
            installer.install(root, destination)
            self.assertEqual((destination / 'legacy.py').read_text(), installer.launcher('owner-name/main.py'))
            result = subprocess.run([sys.executable, '-B', '-I', '-c',
                'import sys;sys.path.insert(0,sys.argv[1]);import legacy;assert legacy.Result().value == "folder"',
                str(destination)], env={'HOME': str(root), 'PATH': os.defpath},
                capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_folder_launcher_keeps_managed_stdin_lifetime(self):
        installer = load_installer()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'owner-name').mkdir()
            (root / 'sdk').mkdir()
            for name in ('vqro_ext.py', 'vqro_transport.py', 'vqro_extension_names.py'):
                shutil.copy2(ROOT / 'extensions' / name, root / 'sdk' / name)
            (root / 'owner-name/main.py').write_text(
                'print("ready", flush=True)\nimport vqro_ext, time\ntime.sleep(30)\n')
            (root / 'legacy.py').write_text(installer.launcher('owner-name/main.py'))
            process = subprocess.Popen([sys.executable, '-I', '-S', '-B', str(root / 'legacy.py')],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env={'HOME': str(root), 'PATH': os.defpath, 'VQRO_EXTENSION_LIFETIME': 'stdin'})
            try:
                # Closing the lifetime channel must terminate the same interpreter,
                # not an orphan target or a bootstrap that replays/reconnects.
                stdout, stderr = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 0, stderr)
                self.assertIn(b'ready', stdout)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()

    def test_wrong_destination_types_and_links_refuse_in_check_mode(self):
        from test_install_extension_tests import symlink_or_skip
        installer = load_installer()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / 'extensions'
            destination.mkdir()
            (destination / 'tabs.py').mkdir()
            with self.assertRaisesRegex(ValueError, 'output is not a file'):
                installer.install(ROOT, destination, check=True)
            (destination / 'tabs.py').rmdir()
            outside = root / 'outside'
            outside.mkdir()
            symlink_or_skip(self, destination / 'sdk', outside, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'linked install path'):
                installer.install(ROOT, destination, check=True)
            self.assertEqual(list(outside.iterdir()), [])

    def test_failed_rollback_retains_previous_complete_tree(self):
        installer = load_installer()
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / 'extensions'
            destination.mkdir()
            (destination / 'custom').write_text('previous complete tree')
            rename = Path.rename
            def fail_publish_and_restore(source, target):
                if source.name in ('staged', 'previous'):
                    raise OSError('rollback control')
                return rename(source, target)
            with mock.patch.object(Path, 'rename', fail_publish_and_restore):
                with self.assertRaisesRegex(OSError, 'rollback control'):
                    installer.install(ROOT, destination)
            backup, = destination.parent.glob('.extension-install-*/previous/custom')
            self.assertEqual(backup.read_text(), 'previous complete tree')

    def test_installers_use_map_and_no_source_globs(self):
        for filename in ('dev-install.sh', 'dev-install.ps1'):
            script = (ROOT / 'scripts' / filename).read_text()
            if filename.endswith('.sh'):
                self.assertIn('extension_release.py --full', script)
                helper = (ROOT / 'scripts/extension_release.py').read_text()
                self.assertIn('import install_extensions as packages', helper)
                self.assertIn("packages.install(root, destination, platform='unix')", helper)
            else:
                self.assertIn('install_extensions.py', script)
            self.assertNotIn('cp extensions/*.py', script)
            self.assertNotIn("-Filter '*.py'", script)


if __name__ == '__main__':
    unittest.main()
