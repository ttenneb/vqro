"""Closed restore bundles and backend-context checks; no models, logins or real servers."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_tier1 as fixture
import tier1
import tier1_run
import tier1_assets
from tier1_assets import stage_bundle
from vqro_ext import VqroError


class StagedRestore(unittest.TestCase):
    def setUp(self):
        self.f = fixture.Tier1Tests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.addCleanup(self.f.tearDown)

    def test_only_exact_terminal_fresh_positive_proof_can_stage_or_dispatch(self):
        for proof in ('no', 'unknown', None):
            with self.subTest(proof=proof):
                self.f.file_proof = proof
                with self.assertRaises(VqroError) as caught:
                    self.f.restore(self.f.record())
                self.assertEqual(caught.exception.kind, tier1.PRE_SPAWN_REFUSED)
                self.assertEqual(self.f.proof_calls[-1], 'old')
                self.assertFalse(self.f.spawns())
                self.assertFalse((self.f.state / 'tier1/bundles').exists())
                self.assertEqual(self.f.ext.restore_attempted, set())

    def test_newer_windows_unknown_or_wrong_backend_context_refuses_despite_earlier_yes(self):
        original = dict(self.f.core.resources['old'])
        for changes in ({'machine': {'os_family': 'windows'}}, {'files_shared': {'state': 'unknown'}},
                        {'available': False}, {'provider': 'different'}, {'provider_generation': 2}):
            with self.subTest(changes=changes):
                self.f.core.resources['old'] = dict(original, **changes)
                with self.assertRaises(VqroError) as caught:
                    self.f.restore(self.f.record())
                self.assertEqual(caught.exception.kind, tier1.PRE_SPAWN_REFUSED)
                self.assertFalse(self.f.spawns())
                self.assertEqual(self.f.ext.restore_attempted, set())

    def test_posix_restore_closure_is_confined_and_backend_checks_all_bytes(self):
        for runtime in ('pi', 'claude'):
            with self.subTest(runtime=runtime):
                self.f.core.entries.pop('doc/agents/terminals/r1', None)  # fixture reuses r1, unlike real spawn
                self.f.configure(**{runtime: [runtime]}, hook=str(self.f.hook))
                with patch.object(self.f.ext, 'confirm_restore', return_value={'outcome': 'resumed'}):
                    self.f.restore(self.f.record(runtime, **({'testing_enabled': True} if runtime == 'pi' else {})))
                spawn = self.f.spawns()[-1]
                manifest = Path(spawn['env']['VQRO_TIER1_MANIFEST'])
                bundle = manifest.parent
                self.assertTrue(bundle.is_relative_to(self.f.state))
                self.assertEqual(spawn['argv'][1], str(bundle / 'tier1_run.py'))
                observed = tier1_run.verify_bundle(manifest, spawn['env']['VQRO_TIER1_MANIFEST_SHA256'],
                                                  spawn['env']['VQRO_TIER1_LAUNCH'])
                self.assertEqual(observed['launch'], spawn['env']['VQRO_TIER1_LAUNCH'])
                declaration = self.f.core.entries['doc/agents/terminals/r1']['value']
                self.assertEqual(declaration['restore_bundle'], {'v': 1, 'resource': 'r1', 'launch': observed['launch'],
                                                                 'manifest_sha256': observed['bundle_sha256']})
                self.assertNotIn('artifacts', declaration, 'cleanup intent is not native execution evidence')
                names = {row['path'] for row in json.loads(manifest.read_text())['files']}
                self.assertTrue({'tier1_run.py', 'vqro_transport.py'} <= names)
                if runtime == 'claude':
                    self.assertTrue({'hook', 'claude-settings.json'} <= names)
                    settings = json.loads((bundle / 'claude-settings.json').read_text())
                    self.assertEqual(settings['hooks']['Stop'][0]['hooks'][0]['command'], str(bundle / 'hook'))
                else:
                    self.assertIn('tier1/vqro-pull.ts', names)
                    if tier1.testing_args(tier1.HERE):
                        self.assertTrue({'tier1/vqro-testing.ts', 'tier1/skills/vqro-setup-testing/SKILL.md',
                                         'testing_unit.py', 'testing_setup.py', 'vqro_testing.py', 'vqro_process.py', 'vqro_extension_names.py'} <= names)
                        self.assertEqual(spawn['env']['VQRO_TESTING_EXTENSIONS_DIR'], str(tier1.HERE.resolve()))
                        self.assertFalse(any(name.startswith(('tests/', 'manifests/')) for name in names))
                        self.assertNotIn('tests.json', names)

    def test_local_missing_or_changed_bundle_refuses_before_dispatch(self):
        original = self.f.ext.prepare_spawn
        for mode in ('missing', 'changed'):
            def prepare(*args, **kwargs):
                result = original(*args, **kwargs)
                manifest = Path(result[3]['env']['VQRO_TIER1_MANIFEST'])
                member = manifest.parent / 'tier1/vqro-pull.ts'
                if mode == 'missing':
                    member.unlink()
                else:
                    member.write_text('// changed after preparation\n')
                return result
            record = self.f.record(session={'id': mode, 'cwd': '/project', 'file': '/session.jsonl'})
            with self.subTest(mode=mode), patch.object(self.f.ext, 'prepare_spawn', side_effect=prepare):
                with self.assertRaises(VqroError) as caught:
                    self.f.restore(record)
                self.assertEqual(caught.exception.kind, tier1.PRE_SPAWN_REFUSED)
                self.assertFalse(self.f.spawns())

    def test_unexercised_bundle_or_wrong_launch_report_never_confirms_resume(self):
        self.f.core.resources['r1'] = {'id': 'r1', 'kind': 'terminal', 'state': 'live', 'available': True}
        value = {'launch': 'fresh', 'session': {'id': 'native-session'}}
        self.f.core.entries['doc/agents/terminals/r1'] = {'version': 1, 'value': value}
        with patch.object(tier1, 'RESTORE_CONFIRM_S', 0):
            self.assertEqual(self.f.ext.confirm_restore('r1', 'native-session', bundle='a' * 64, launch='fresh'),
                             {'outcome': 'unknown'})
            value['artifacts'] = {'v': 1, 'launch': 'wrong', 'bundle_sha256': 'a' * 64}
            self.assertEqual(self.f.ext.confirm_restore('r1', 'native-session', bundle='a' * 64, launch='fresh'),
                             {'outcome': 'unknown'})
            value['artifacts']['launch'] = 'fresh'
            self.assertEqual(self.f.ext.confirm_restore('r1', 'native-session', bundle='a' * 64, launch='fresh')['outcome'],
                             'resumed')

    @unittest.skipIf(os.name == 'nt', 'bundle cleanup uses POSIX descriptor-safe removal')
    def test_unknown_bundle_survives_until_positive_terminal_end(self):
        bundle = stage_bundle(self.f.state, 'sweep', {'transport.py': tier1.HERE / 'vqro_transport.py'})
        self.f.ext.sweep_bundles()
        self.assertTrue(bundle['root'].exists())
        self.f.core.resources['host'] = {'id': 'host', 'name': 'pi-sweep', 'state': 'live', 'available': True}
        self.f.ext.sweep_bundles()
        self.assertTrue(bundle['root'].exists())
        self.f.core.resources['host']['state'] = 'finished'
        self.f.ext.sweep_bundles()
        self.assertTrue(bundle['root'].exists(), 'a name cannot resolve an unknown launch outcome')
        self.bind_finished_bundle(bundle)
        self.f.ext.sweep_bundles()
        self.assertFalse(bundle['root'].exists())

    def bind_finished_bundle(self, bundle):
        self.f.core.entries['doc/agents/terminals/owned'] = {'version': 1, 'value': {
            'launch': bundle['nonce'], 'app': 'pi', 'launcher': {'runtime': 'pi'},
            'restore_bundle': {'v': 1, 'resource': 'owned', 'launch': bundle['nonce'],
                               'manifest_sha256': bundle['manifest_sha256']}}}
        self.f.core.resources['owned'] = {'id': 'owned', 'kind': 'terminal', 'state': 'finished', 'available': True}

    def test_mismatched_owned_launch_or_digest_cannot_authorize_cleanup(self):
        bundle = stage_bundle(self.f.state, 'bound', {'transport.py': tier1.HERE / 'vqro_transport.py'})
        self.bind_finished_bundle(bundle)
        marker = self.f.core.entries['doc/agents/terminals/owned']['value']['restore_bundle']
        for field, wrong in (('resource', 'different'), ('launch', 'different'), ('manifest_sha256', '0' * 64)):
            correct = marker[field]
            marker[field] = wrong
            self.f.ext.sweep_bundles()
            self.assertTrue(bundle['root'].exists())
            marker[field] = correct
        self.f.core.resources['owned']['available'] = False
        self.f.ext.sweep_bundles()
        self.assertTrue(bundle['root'].exists())

    def test_unrelated_finished_nonterminal_suffix_cannot_delete_unbound_bundle(self):
        bundle = stage_bundle(self.f.state, 'unbound', {'transport.py': tier1.HERE / 'vqro_transport.py'})
        self.f.core.resources['unrelated'] = {'id': 'unrelated', 'kind': 'panel', 'name': 'other-unbound',
                                             'state': 'finished', 'available': True}
        self.f.ext.sweep_bundles()
        self.assertTrue(bundle['root'].exists())

    def test_rebound_real_directory_never_replaces_verified_cleanup_target(self):
        bundle = stage_bundle(self.f.state, 'rebind', {'transport.py': tier1.HERE / 'vqro_transport.py'})
        self.bind_finished_bundle(bundle)
        moved = bundle['root'].with_name('inspected-moved')
        other = bundle['root'].with_name('unrelated-replacement')
        other.mkdir()
        (other / 'sentinel').write_text('unrelated data')
        rebound = False
        def rebind():
            nonlocal rebound
            if not rebound:
                bundle['root'].rename(moved)
                other.rename(bundle['root'])
                rebound = True
        remove = tier1.shutil.rmtree
        clear = tier1_assets._clear_directory
        def old_remove(*args, **kwargs):
            rebind()
            return remove(*args, **kwargs)
        def held_clear(fd):
            rebind()
            return clear(fd)
        with patch.object(tier1.shutil, 'rmtree', side_effect=old_remove), \
                patch.object(tier1_assets, 'clear_directory', side_effect=held_clear, create=True):
            self.f.ext.sweep_bundles()
        self.assertTrue(rebound)
        self.assertEqual((bundle['root'] / 'sentinel').read_text(), 'unrelated data')
        self.assertFalse((moved / 'transport.py').exists(), 'the held owned directory was reclaimed')

    def test_symlinked_ancestor_cannot_redirect_cleanup_outside_challenged_root(self):
        bundle = stage_bundle(self.f.state, 'anchored', {'transport.py': tier1.HERE / 'vqro_transport.py'})
        self.bind_finished_bundle(bundle)
        outside = self.f.state.parent / 'moved-tier1'
        (self.f.state / 'tier1').rename(outside)
        try:
            (self.f.state / 'tier1').symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('symlink creation unavailable')
        self.f.ext.sweep_bundles()
        self.assertTrue((outside / 'bundles/anchored').exists())


class BackendReads(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='tier1-read-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        asset = self.root / 'plugin-source.ts'
        asset.write_text('// staged fixture\n')
        self.bundle = stage_bundle(self.root, 'fresh', {'tier1_run.py': tier1.RUN,
            'vqro_transport.py': tier1.HERE / 'vqro_transport.py', 'plugin.ts': asset})
        asset.unlink()  # the backend cannot use the original source path

    def run_wrapper(self):
        mark = self.root / 'executed'
        env = {'HOME': str(self.root), 'PATH': os.environ['PATH'], 'VQRO_SOCKET': str(self.root / 'absent.sock'),
               'VQRO_TIER1_RESTORE': '1', 'VQRO_TIER1_LAUNCH': 'fresh',
               'VQRO_TIER1_MANIFEST': str(self.bundle['manifest']),
               'VQRO_TIER1_MANIFEST_SHA256': self.bundle['manifest_sha256'], 'VQRO_TIER1_ARTIFACTS': 'forged'}
        script = 'import os,pathlib; pathlib.Path(' + repr(str(mark)) + ').write_text(os.environ.get("VQRO_TIER1_ARTIFACTS", ""))'
        result = subprocess.run([sys.executable, '-I', str(self.bundle['paths']['tier1_run.py']), '--', sys.executable,
                                 '-I', '-c', script], env=env, capture_output=True, text=True, timeout=15)
        return result, mark

    @unittest.skipIf(os.name == 'nt', 'native restore is refused on Windows')
    def test_actual_wrapper_and_transport_run_from_staged_view_only(self):
        script = ('import sys,json;sys.path.insert(0,' + repr(str(self.bundle['root'])) + ');'
                  'import tier1_run,vqro_transport;'
                  'print(json.dumps(tier1_run.verify_bundle(' + repr(str(self.bundle['manifest'])) + ','
                  + repr(self.bundle['manifest_sha256']) + ',"fresh")));'
                  'print(vqro_transport.__file__)')
        result = subprocess.run([sys.executable, '-I', '-c', script], capture_output=True, text=True,
                                env={'HOME': str(self.root), 'PATH': os.environ['PATH']}, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.splitlines()[0]), {'v': 1, 'launch': 'fresh',
                                                       'bundle_sha256': self.bundle['manifest_sha256']})
        self.assertEqual(Path(result.stdout.splitlines()[1]), self.bundle['root'] / 'vqro_transport.py')
        # File reads alone do not authorize exec without a bound fresh endpoint.
        result, mark = self.run_wrapper()
        self.assertEqual(result.returncode, 2)
        self.assertFalse(mark.exists())

    @unittest.skipIf(os.name == 'nt', 'native restore is refused on Windows')
    def test_nonce_access_does_not_prove_a_missing_or_changed_artifact(self):
        for content in (None, 'changed'):
            with self.subTest(content=content):
                member = self.bundle['paths']['plugin.ts']
                if content is None:
                    member.unlink()
                else:
                    member.write_text(content)
                result, mark = self.run_wrapper()
                self.assertEqual(result.returncode, 2)
                self.assertFalse(mark.exists(), 'native runtime must not execute before artifact checks')

    def test_digest_match_cannot_authorize_a_symlink_escape(self):
        member = self.bundle['paths']['plugin.ts']
        external = self.root / 'outside.ts'
        external.write_bytes(member.read_bytes())
        member.unlink()
        try:
            member.symlink_to(external)
        except OSError:
            self.skipTest('symlink creation unavailable')
        with self.assertRaises(ValueError):
            tier1_run.verify_bundle(self.bundle['manifest'], self.bundle['manifest_sha256'], 'fresh')
