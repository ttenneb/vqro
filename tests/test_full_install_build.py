"""Real offline Cargo regression for older checkouts sharing a release target."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

if os.name != 'posix':
    raise unittest.SkipTest('the full installer is Unix-only')

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import extension_release as release
import full_install

CARGO = shutil.which('cargo') or str(Path.home() / '.cargo/bin/cargo')


class FullInstallBuildTests(unittest.TestCase):
    def test_clean_failure_refuses_before_build(self):
        root = Path('/private/source')
        failure = subprocess.CalledProcessError(1, ['cargo', 'clean'])
        metadata = json.dumps({'target_directory': '/private/target', 'workspace_members': []})
        with patch.object(full_install.subprocess, 'check_output', return_value=metadata), \
             patch.object(full_install.subprocess, 'run', side_effect=failure) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                full_install.build_release(root, ('app',))
        run.assert_called_once_with(['cargo', 'clean', '--release', '--workspace', '--target-dir', '/private/target'],
                                    cwd=root, check=True)

    def test_full_install_uses_fresh_build_before_reading_or_publishing_artifacts(self):
        stop = RuntimeError('stop at build')
        with tempfile.TemporaryDirectory(prefix='install-order-') as temporary:
            root = Path(temporary)
            installed = root / 'extensions'
            with patch.object(full_install, 'source_identity', return_value=('candidate', True)), \
                 patch.object(full_install.restart_offer, 'snapshot', return_value={}), \
                 patch.object(full_install, 'build_release', side_effect=stop) as build, \
                 patch.object(full_install, 'publish_binaries') as publish:
                with self.assertRaisesRegex(RuntimeError, 'stop at build'):
                    full_install.run(release, root, installed, root / 'bin', root / 'p')
            build.assert_called_once_with(root, release.BINS)
            publish.assert_not_called()

    @unittest.skipUnless(Path(CARGO).is_file(), 'Cargo required for the actual timestamp regression')
    def test_older_candidate_installs_candidate_bytes_and_keeps_dependency_artifacts(self):
        real_home = Path.home()
        with tempfile.TemporaryDirectory(prefix='install-cargo-') as temporary:
            root = Path(temporary)
            for name in ('home', 'old/app/src', 'old/helper/src', 'candidate/app/src',
                         'candidate/helper/src', 'dependency/src', 'backup'):
                (root / name).mkdir(parents=True)
            (root / 'dependency/Cargo.toml').write_text(
                '[package]\nname="cached-dependency"\nversion="0.1.0"\nedition="2024"\n[workspace]\n')
            (root / 'dependency/src/lib.rs').write_text('pub const VALUE: &str = "cached dependency";\n')
            for name, marker in (('old', 'BASE'), ('candidate', 'CANDIDATE')):
                checkout = root / name
                (checkout / 'Cargo.toml').write_text(
                    '[workspace]\nmembers=["app","helper"]\ndefault-members=["app"]\nresolver="3"\n')
                (checkout / 'app/Cargo.toml').write_text(
                    '[package]\nname="fresh-install-app"\nversion="0.1.0"\nedition="2024"\n'
                    '[dependencies]\nowned-helper={path="../helper"}\ncached-dependency={path="../../dependency"}\n')
                (checkout / 'helper/Cargo.toml').write_text(
                    '[package]\nname="owned-helper"\nversion="0.1.0"\nedition="2024"\n')
                (checkout / 'app/src/main.rs').write_text(
                    f'fn main() {{ println!("{marker} {{}} {{}}", owned_helper::VALUE, cached_dependency::VALUE); }}\n')
                (checkout / 'helper/src/lib.rs').write_text(f'pub const VALUE: &str = "{marker} helper";\n')
            env = {'HOME': str(root / 'home'), 'PATH': str(Path(CARGO).parent) + ':/usr/bin:/bin',
                   'CARGO_HOME': os.environ.get('CARGO_HOME', str(real_home / '.cargo')),
                   'RUSTUP_HOME': os.environ.get('RUSTUP_HOME', str(real_home / '.rustup')),
                   'CARGO_NET_OFFLINE': 'true', 'CARGO_TARGET_DIR': str(root / 'target')}
            old, candidate = root / 'old', root / 'candidate'
            with patch.dict(os.environ, env, clear=True):
                subprocess.run([CARGO, 'generate-lockfile', '--offline'], cwd=old, check=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
                shutil.copyfile(old / 'Cargo.lock', candidate / 'Cargo.lock')
                subprocess.run([CARGO, 'build', '--release'], cwd=old, check=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
                executable = root / 'target/release/fresh-install-app'
                self.assertEqual(subprocess.check_output([str(executable)], text=True).strip(),
                                 'BASE BASE helper cached dependency')
                dependency = list((root / 'target/release/deps').glob('libcached_dependency-*.rlib'))
                self.assertEqual(len(dependency), 1)
                cached = {path: (path.stat().st_mtime_ns, path.read_bytes()) for path in dependency}
                # Candidate source and manifests predate the last build in the shared target.
                # Production must not trust the previous checkout's timestamp fingerprints.
                older = executable.stat().st_mtime - 60
                for path in candidate.rglob('*'):
                    if path.is_file():
                        os.utime(path, (older, older))
                artifacts = full_install.build_release(candidate, ('fresh-install-app',))
                self.assertEqual({path: (path.stat().st_mtime_ns, path.read_bytes()) for path in dependency}, cached,
                                 'workspace cleanup must retain external dependency artifacts')
                # Exercise the real atomic publishing helper, not just the build output.
                with patch.object(release, 'BINS', ('fresh-install-app',)):
                    effects = {'binary_paths_changed': []}
                    full_install.publish_binaries(release, artifacts, root / 'installed', root / 'backup', effects)
                self.assertEqual(subprocess.check_output([str(root / 'installed/fresh-install-app')], text=True).strip(),
                                 'CANDIDATE CANDIDATE helper cached dependency')
                self.assertEqual(len(effects['binary_paths_changed']), 1)

    def test_ambiguous_stale_or_mismatched_cargo_artifacts_refuse(self):
        with tempfile.TemporaryDirectory(prefix='install-artifact-') as temporary:
            root = Path(temporary)
            target = root / 'target'
            (target / 'release').mkdir(parents=True)
            app = target / 'release/app'
            app.touch()
            outside = root / 'outside/app'
            outside.parent.mkdir()
            outside.touch()
            wrong_name = target / 'release/renamed'
            wrong_name.touch()
            other = target / 'host/release/other'
            other.parent.mkdir(parents=True)
            other.touch()
            metadata = json.dumps({'target_directory': str(target), 'workspace_members': ['owned']})
            good = {'reason': 'compiler-artifact', 'package_id': 'owned', 'fresh': False,
                    'target': {'name': 'app', 'kind': ['bin']}, 'profile': {'test': False}, 'executable': str(app)}
            library = {**good, 'target': {'name': 'app', 'kind': ['lib']}, 'executable': None}
            with patch.object(full_install.subprocess, 'check_output', return_value=metadata), \
                 patch.object(full_install.subprocess, 'run', side_effect=[
                     subprocess.CompletedProcess([], 0),
                     subprocess.CompletedProcess([], 0, stdout='\n'.join(map(json.dumps, [library, good])))]):
                self.assertEqual(full_install.build_release(root, ('app',)), app.parent)
            cases = [('missing', [], ('app',)), ('duplicate', [good, good], ('app',))]
            for name, values in [('stale', {'fresh': True}), ('foreign-package', {'package_id': 'dependency'}),
                                 ('outside', {'executable': str(outside)}), ('wrong-name', {'executable': str(wrong_name)})]:
                cases.append((name, [{**good, **values}], ('app',)))
            second = copy.deepcopy(good)
            second.update(target={'name': 'other', 'kind': ['bin']}, executable=str(other))
            cases.append(('multiple-targets', [good, second], ('app', 'other')))
            for name, rows, names in cases:
                with self.subTest(name=name), \
                     patch.object(full_install.subprocess, 'check_output', return_value=metadata), \
                     patch.object(full_install.subprocess, 'run', side_effect=[
                         subprocess.CompletedProcess([], 0),
                         subprocess.CompletedProcess([], 0, stdout='\n'.join(map(json.dumps, rows)))]):
                    with self.assertRaises(ValueError):
                        full_install.build_release(root, names)

    @unittest.skipUnless(Path(CARGO).is_file(), 'Cargo required for configured-target regression')
    def test_run_publishes_configured_target_not_old_default_even_with_host_triple(self):
        real_home = Path.home()
        for mode in ('config', 'config-host-triple', 'relative-env'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(prefix='install-target-') as temporary:
                root = Path(temporary)
                source = root / 'source'
                (source / 'src').mkdir(parents=True)
                (source / '.cargo').mkdir()
                (root / 'home').mkdir()
                (root / 'backup').mkdir()
                (source / 'Cargo.toml').write_text(
                    '[package]\nname="fresh-install-app"\nversion="0.1.0"\nedition="2024"\n')
                main = source / 'src/main.rs'
                main.write_text('fn main() { println!("OLD"); }\n')
                env = {'HOME': str(root / 'home'), 'PATH': str(Path(CARGO).parent) + ':/usr/bin:/bin',
                       'CARGO_HOME': os.environ.get('CARGO_HOME', str(real_home / '.cargo')),
                       'RUSTUP_HOME': os.environ.get('RUSTUP_HOME', str(real_home / '.rustup')),
                       'CARGO_NET_OFFLINE': 'true'}
                with patch.dict(os.environ, env, clear=True):
                    subprocess.run([CARGO, 'build', '--release', '--target-dir', str(source / 'target')],
                                   cwd=source, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
                    old = source / 'target/release/fresh-install-app'
                    self.assertEqual(subprocess.check_output([str(old)], text=True).strip(), 'OLD')
                    host = next(line.removeprefix('host: ') for line in subprocess.check_output(
                        ['rustc', '-vV'], text=True).splitlines() if line.startswith('host: '))
                    config = '[build]\ntarget-dir="../configured"\n'
                    if mode == 'config-host-triple':
                        config += f'target="{host}"\n'
                    (source / '.cargo/config.toml').write_text(config)
                    main.write_text('fn main() { println!("NEW"); }\n')
                    if mode == 'relative-env':
                        os.environ['CARGO_TARGET_DIR'] = 'relative-output'
                    else:
                        self.assertNotIn('CARGO_TARGET_DIR', os.environ)
                    selected = []
                    def stop_at_selected_target(target):
                        selected.append(target)
                        raise RuntimeError('selected actual build output')
                    with patch.object(full_install, 'source_identity', return_value=('candidate', True)), \
                         patch.object(full_install.restart_offer, 'snapshot', return_value={}), \
                         patch.object(release, 'BINS', ('fresh-install-app',)), \
                         patch.object(release, 'binary_hashes', side_effect=stop_at_selected_target):
                        with self.assertRaisesRegex(RuntimeError, 'selected actual build output'):
                            full_install.run(release, source, root / 'extensions', root / 'installed', root / 'p')
                    expected = source / 'relative-output' if mode == 'relative-env' else root / 'configured'
                    if mode == 'config-host-triple':
                        expected /= host
                    self.assertEqual(selected, [expected / 'release'])
                    with patch.object(release, 'BINS', ('fresh-install-app',)):
                        effects = {'binary_paths_changed': []}
                        full_install.publish_binaries(release, selected[0], root / 'installed', root / 'backup', effects)
                    self.assertEqual(subprocess.check_output([str(root / 'installed/fresh-install-app')], text=True).strip(), 'NEW')
                    self.assertEqual(subprocess.check_output([str(old)], text=True).strip(), 'OLD',
                                     'the unused default target must not be read or cleaned')


if __name__ == '__main__':
    unittest.main()
