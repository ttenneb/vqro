"""Extension release eligibility and private lifecycle controls (no user's endpoint)."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

if os.name != 'posix':
    raise unittest.SkipTest('extension-only installer is Unix-only')

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import extension_release as release
import full_install


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.put('scripts/extension-install-map.json', json.dumps({'version': 1, 'replace_directories': [], 'files': [
            {'source': 'extensions/one.py', 'destination': 'one.py'},
            {'source': 'extensions/two.py', 'destination': 'two.py'},
            {'source': 'extensions/shared.py', 'destination': 'shared.py'},
            {'source': 'extensions/defaults.json', 'destination': 'defaults.json'},
            {'source': 'extensions/clients/text.py', 'destination': 'clients/text.py'},
            {'source': 'extensions/pi_bridge/client.py', 'destination': 'pi_bridge/client.py'},
            {'source': 'extensions/manifests/one.json', 'destination': 'manifests/one.json'},
            {'source': 'extensions/manifests/two.json', 'destination': 'manifests/two.json'}]}))
        self.put('extensions/defaults.json', json.dumps({'extensions': [
            {'name': name, 'argv': ['python3', name + '.py']} for name in ('one', 'two')]}))
        for name in ('one', 'two'):
            self.put('extensions/' + name + '.py', 'import shared\n')
            self.put('extensions/manifests/' + name + '.json', json.dumps({'name': name}))
        self.put('extensions/shared.py', 'VALUE = 1\n')
        self.put('extensions/clients/text.py', '# client\n')
        self.put('extensions/pi_bridge/client.py', '# bridge\n')
        self.put('src/lib.rs', '// core\n')
        self.run_git('init', '-q')
        self.run_git('config', 'user.name', 'Private fixture')
        self.run_git('config', 'user.email', 'fixture@example.invalid')
        self.base = self.commit()

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run_git(self, *args):
        return release.git(self.root, *args).decode().strip()

    def commit(self):
        self.run_git('add', '.')
        self.run_git('commit', '-qm', 'private fixture')
        return self.run_git('rev-parse', 'HEAD')

    def qualify(self):
        return release.qualification(self.root, self.base, self.commit())

    def test_entry_changes_only_its_owner(self):
        self.put('extensions/one.py', 'import shared\n# update\n')
        self.assertEqual(set(self.qualify()), {'one'})

    def test_shared_helper_restarts_both_importers(self):
        self.put('extensions/shared.py', 'VALUE = 2\n')
        self.assertEqual(set(self.qualify()), {'one', 'two'})

    def test_removed_import_still_affects_old_owner(self):
        self.put('extensions/one.py', '# removed import\n')
        self.put('extensions/shared.py', 'VALUE = 2\n')
        self.assertEqual(set(self.qualify()), {'one', 'two'})

    def test_manifest_only_has_owner(self):
        self.put('extensions/manifests/one.json', '{"name":"one", "version":"2"}')
        self.assertEqual(set(self.qualify()), {'one'})

    def test_mixed_rust_change_refuses(self):
        self.put('extensions/one.py', '# update\n')
        self.put('src/lib.rs', '// new core\n')
        with self.assertRaisesRegex(release.Refused, 'mixed change'):
            self.qualify()

    def test_clients_bridges_defaults_and_unmapped_refuse(self):
        for path in ('extensions/clients/text.py', 'extensions/pi_bridge/client.py',
                     'extensions/defaults.json', 'docs/spec/core-protocol.md'):
            with self.subTest(path=path):
                self.run_git('reset', '--hard', self.base)
                self.put(path, '# changed\n')
                with self.assertRaises(release.Refused):
                    self.qualify()

    def test_added_or_deleted_source_refuses(self):
        (self.root / 'extensions/one.py').unlink()
        with self.assertRaisesRegex(ValueError, 'missing install source|unqualified'):
            self.qualify()

    def test_docs_unmapped_tests_and_uninstalled_scripts_do_not_mix_the_release(self):
        self.put('extensions/one.py', 'import shared\n# extension change\n')
        self.put('docs/spec/core-protocol.md', '# explanation only\n')
        self.put('tests/unshipped_helper.py', '# not in tests.json\n')
        self.put('scripts/uninstalled_check.py', '# not installed\n')
        self.assertEqual(set(self.qualify()), {'one'})

    def test_mapped_test_is_an_extension_input(self):
        self.put('extensions/tests.json', json.dumps({'suites': {'one': ['tests/test_one.py']}}))
        self.put('tests/test_one.py', '# old test\n')
        self.base = self.commit()
        self.put('tests/test_one.py', '# new test\n')
        self.assertEqual(set(self.qualify()), {'one'})

    def test_real_0a3d2941_to_92e72e15_shape_qualifies(self):
        try:
            release.git(ROOT, 'rev-parse', '--verify', '0a3d2941^{commit}')
            release.git(ROOT, 'rev-parse', '--verify', '92e72e15^{commit}')
        except Exception:
            self.skipTest('requires the historical release commits in this repository')
        affected = release.qualification(ROOT, '0a3d2941', '92e72e15')
        self.assertIn('agents', affected)

    def test_historical_pair_ignores_later_head_install_map_sources(self):
        self.put('extensions/one.py', 'import shared\n# candidate\n')
        candidate = self.commit()
        mapping = json.loads((self.root / release.packages.MAP).read_bytes())
        mapping['files'].append({'source': 'extensions/later.py', 'destination': 'later.py'})
        self.put(release.packages.MAP, json.dumps(mapping))
        self.put('extensions/later.py', '# added only after the historical pair\n')
        self.commit()
        self.assertEqual(set(release.qualification(self.root, self.base, candidate)), {'one'})

    def test_historical_pair_validates_new_tests_not_later_head_tests(self):
        self.put('extensions/tests.json', json.dumps({'suites': {'one': ['tests/test_one.py']}}))
        self.put('tests/test_one.py', '# baseline\n')
        self.base = self.commit()
        self.put('tests/test_one.py', '# candidate test\n')
        candidate = self.commit()
        self.put('extensions/tests.json', json.dumps({'suites': {'not-a-bundled-owner': ['tests/test_later.py']}}))
        self.put('tests/test_later.py', '# later metadata must not be inspected\n')
        self.commit()
        self.assertEqual(set(release.qualification(self.root, self.base, candidate)), {'one'})

    def test_historical_pair_uses_new_defaults_not_later_head_defaults(self):
        self.put('extensions/one.py', 'import shared\n# candidate\n')
        candidate = self.commit()
        defaults = json.loads((self.root / 'extensions/defaults.json').read_bytes())
        defaults['extensions'][0]['argv'] = ['python3', 'two.py']
        self.put('extensions/defaults.json', json.dumps(defaults))
        self.commit()
        self.assertEqual(set(release.qualification(self.root, self.base, candidate)), {'one'})

    def test_git_snapshot_still_refuses_linked_install_sources(self):
        (self.root / 'extensions/one.py').unlink()
        (self.root / 'extensions/one.py').symlink_to('shared.py')
        candidate = self.commit()
        with self.assertRaisesRegex(release.Refused, 'non-regular Git input'):
            release.qualification(self.root, self.base, candidate)

    def test_dynamic_dependency_refuses(self):
        self.put('extensions/one.py', 'exec("import shared")\n')
        with self.assertRaisesRegex(release.Refused, 'dynamic'):
            self.qualify()

    def test_unknown_owner_refuses(self):
        self.put('extensions/two.py', '# no imports\n')
        self.put('extensions/one.py', '# no imports\n')
        self.base = self.commit()
        self.put('extensions/shared.py', 'VALUE = 2\n')
        with self.assertRaisesRegex(release.Refused, 'no fully qualified'):
            self.qualify()

    def test_dirty_source_refuses(self):
        self.put('extensions/one.py', '# dirty\n')
        with self.assertRaisesRegex(release.Refused, 'not clean'):
            release.clean_commit(self.root)


class RetiredAssetTests(unittest.TestCase):
    def test_known_predecessor_bytes_retire_but_edited_bytes_are_carried(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'source'
            (root / 'extensions').mkdir(parents=True)
            (root / 'scripts').mkdir()
            old = b'# historical bundled account helper\n'
            (root / 'extensions/account_profiles.py').write_bytes(old)
            (root / 'scripts/dev-install.sh').write_text(
                'cp extensions/*.py extensions/defaults.json "$HOME/.local/share/vqro/extensions/"\n')
            for args in (('init', '-q'), ('config', 'user.name', 'Private fixture'),
                         ('config', 'user.email', 'fixture@example.invalid')):
                release.git(root, *args)
            release.git(root, 'add', '.')
            release.git(root, 'commit', '-qm', 'historical predecessor install selection')
            historical = release.git(root, 'rev-parse', 'HEAD').decode().strip()
            (root / 'extensions/account_profiles.py').unlink()
            (root / 'scripts/extension-install-map.json').write_text(json.dumps(
                {'version': 1, 'files': [], 'replace_directories': []}))
            release.git(root, 'add', '.')
            release.git(root, 'commit', '-qm', 'retire bundled helper')
            for edited in (False, True):
                with self.subTest(edited=edited):
                    installed = Path(temporary) / ('edited' if edited else 'known')
                    staged = Path(temporary) / ('edited-stage' if edited else 'known-stage')
                    installed.mkdir(); staged.mkdir()
                    data = old + (b'# user edit\n' if edited else b'')
                    (installed / 'account_profiles.py').write_bytes(data)
                    result = full_install.carry_extras(release, root, installed, staged)
                    if edited:
                        self.assertEqual(result['retired'], [])
                        self.assertEqual(result['custom_hashes'], {'account_profiles.py': release.digest(data)})
                        self.assertEqual((staged / 'account_profiles.py').read_bytes(), data)
                    else:
                        self.assertEqual(result['carried'], [])
                        self.assertFalse((staged / 'account_profiles.py').exists())
                        self.assertEqual(result['retired'][0]['commit'], historical)
                        self.assertEqual(result['retired'][0]['sha256'], release.digest(old))
                    self.assertEqual((installed / 'account_profiles.py').read_bytes(), data)


class ReceiptTests(unittest.TestCase):
    def test_inventory_detects_code_mode_and_extra_files_but_not_caches(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            code = root / 'code.py'
            code.write_text('a = 1\n')
            old = release.tree_hash(root)
            (root / '__pycache__').mkdir()
            (root / '__pycache__/code.pyc').write_bytes(b'cache')
            self.assertEqual(old, release.tree_hash(root))
            code.chmod(0o700)
            self.assertNotEqual(old, release.tree_hash(root))
            (root / 'extra.py').write_text('# stale\n')
            self.assertNotEqual(old, release.tree_hash(root))

    def test_symlink_refuses(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'one').write_text('hello')
            (root / 'two').symlink_to('one')
            with self.assertRaisesRegex(ValueError, 'linked'):
                release.tree_hash(root)

    def test_missing_baseline_refuses(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(release.Refused, 'no qualified installed baseline'):
                release.read_baseline(Path(temporary), Path(temporary))

    def test_baseline_commit_must_match_prebuild(self):
        with patch.object(release, 'clean_commit', return_value='new'):
            with self.assertRaisesRegex(release.Refused, 'pre-build'):
                release.record_baseline(Path('.'), Path('.'), Path('.'), 'old')

    def test_path_repin_preserves_enabled_and_other_user_choices(self):
        original = {'argv': ['python3', '/old/one.py'], 'enabled': False, 'description': 'custom label'}
        target = {'argv': ['python3', '/new/one.py'], 'manifest': '/new/manifests/one.json'}
        self.assertEqual(release.set_fields(original, target), dict(target, enabled=False, description='custom label'))
        self.assertEqual(original['argv'], ['python3', '/old/one.py'])


class ReviewRegressions(unittest.TestCase):
    def test_stopped_baseline_does_not_block_full_recovery(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            (state / 'workspace.json').write_text(json.dumps({'entries': {
                release.INSTALL_KEY: {'version': 1, 'value': {'commit': 'old'}}}}))
            with patch.object(release, 'Peer', side_effect=FileNotFoundError):
                self.assertIsNone(full_install.stop_core(release, state / 'missing.sock'))
            self.assertIn(release.INSTALL_KEY, json.loads((state / 'workspace.json').read_bytes())['entries'])

    def test_explicitly_selected_owner_identity_is_not_invented(self):
        class Stream:
            def __init__(self):
                self.writes = []
            def write(self, data):
                self.writes.append(json.loads(data))
            def flush(self):
                pass
            def readline(self, *_):
                return b'{"jsonrpc":"2.0","id":1,"result":{"principal":"owner"}}\n'
            def close(self):
                pass
        stream = Stream()
        with patch.object(release.socket, 'socket') as socket:
            socket.return_value.makefile.return_value = stream
            with release.Peer('/private-fixture.sock', identity={'kind': 'owner'}):
                pass
        self.assertEqual(stream.writes[0]['params'].get('identity'), {'kind': 'owner'})

    def test_confirmed_conflict_has_a_definite_rejection_type(self):
        class Stream:
            def write(self, _):
                pass
            def flush(self):
                pass
            def readline(self, *_):
                return b'{"jsonrpc":"2.0","id":1,"error":{"code":-32000,"data":{"kind":"conflict"},"message":"changed"}}\n'
        peer = object.__new__(release.Peer)
        peer.sequence = 0
        peer.stream = Stream()
        with self.assertRaises(release.Rejected) as caught:
            peer.call('workspace.apply', {'ops': []})
        self.assertEqual(caught.exception.code, 'conflict')

    def test_normal_installer_does_not_ignore_failed_shutdown(self):
        script = (ROOT / 'scripts/dev-install.sh').read_text()
        self.assertNotIn('stop || true', script)
        self.assertNotIn('--full-check', script)

    def test_prune_defaults_to_no_deletion(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            parent = root / 'extension-releases'
            parent.mkdir()
            directories = []
            for index in range(3):
                path = parent / str(index)
                path.mkdir()
                (path / 'entry.py').write_text('# snapshot\n')
                release.freeze(path, 'fixture')
                directories.append(path)
            class FakePeer:
                def call(self, *_):
                    return {}
            try:
                release.prune_unreferenced(root / 'extensions', FakePeer())
                self.assertTrue(all(path.exists() for path in directories))
            finally:
                for path in directories:
                    if path.exists():
                        release.remove_closure(path)


class SecondReviewRegressions(unittest.TestCase):
    def test_adopted_image_survives_a_rejected_later_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            installed = root / 'extensions'
            installed.mkdir()
            baseline = {'core_epoch': 'epoch', 'commit': 'old', 'declarations': {
                'one': {'argv': ['python3', '/baseline/one.py']}}}
            snapshot = {'epoch': 'epoch', 'entries': {release.INSTALL_KEY: {'version': 1, 'value': baseline},
                'extension/one': {'version': 2, 'value': baseline['declarations']['one']}},
                'extensions': {'one': {'generation': 1, 'running': True, 'status': 'running'}}}
            class FakePeer:
                hello = {'principal': 'owner', 'you': 'owner-client'}
                applied = False
                def __enter__(self):
                    return self
                def __exit__(self, *_):
                    pass
                def call(self, method, params=None):
                    if method == 'client.list':
                        return {'clients': []}
                    if method == 'workspace.apply':
                        self.applied = True
                        return {'txn': 9}
                    if self.applied:
                        raise release.Rejected({'code': -32000, 'data': {'kind': 'too_large'}, 'message': 'read too large'})
                    return snapshot
            def package(_, directory, __):
                (directory / 'one.py').write_text('# candidate\n')
            with patch.object(release, 'Peer', return_value=FakePeer()), \
                 patch.object(release, 'clean_commit', return_value='new'), \
                 patch.object(release, 'read_baseline', return_value=baseline), \
                 patch.object(release, 'qualification', return_value={'one': {'argv': ['python3', 'one.py']}}), \
                 patch.object(release, 'package', side_effect=package), patch.object(release, 'private_load'):
                with self.assertRaises(release.Dispatched):
                    release.release(root, installed, root / 'bin', root / 'socket')
            images = list((root / 'extension-releases').iterdir())
            try:
                self.assertEqual(len(images), 1, 'successful switch image must never be discarded on a later read rejection')
                self.assertTrue((images[0] / 'one.py').is_file())
            finally:
                for image in images:
                    release.remove_closure(image)

    def test_indeterminate_error_is_not_a_definite_rejection(self):
        class Stream:
            def write(self, _):
                pass
            def flush(self):
                pass
            def readline(self, *_):
                return b'{"id":1,"error":{"code":-32000,"data":{"kind":"too_large","outcome":"indeterminate"}}}\n'
        peer = object.__new__(release.Peer)
        peer.sequence, peer.stream = 0, Stream()
        with self.assertRaises(release.Dispatched):
            peer.call('workspace.apply')

    def test_prune_retains_current_pointer_without_workspace_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            parent = root / 'extension-releases'
            parent.mkdir()
            images = []
            for index in range(3):
                image = parent / str(index)
                image.mkdir()
                (image / 'code.py').write_text('# immutable\n')
                release.freeze(image, 'fixture')
                os.utime(image, (index + 1, index + 1))
                images.append(image)
            installed = root / 'extensions'
            installed.symlink_to(images[0])
            class FakePeer:
                def call(self, *_):
                    return {}
            try:
                with patch.object(release, 'core_package_root', return_value=images[1], create=True):
                    plan = release.prune_unreferenced(installed, FakePeer())
                self.assertNotIn(str(images[0]), plan['candidates'])
                self.assertNotIn(str(images[1]), plan['candidates'])
            finally:
                for image in images:
                    release.remove_closure(image)

    def test_new_image_competitor_is_checked_instead_of_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            endpoint = root / 'p.sock'
            endpoint.touch()
            (root / 'serve.pid').write_text('99')
            class Peer:
                hello = {'epoch': 'new', 'state_dir': str(root)}
                def close(self):
                    pass
            class LosingChild:
                pid = 100
                def poll(self):
                    return 1
            effects = {}
            proof = {'pid': 99, 'epoch': 'new', 'image_sha256': 'new-image'}
            with patch.dict(os.environ, {'VQRO_STATE_DIR': str(root)}), \
                 patch.object(release, 'Peer', return_value=Peer()), \
                 patch.object(release, 'verify_runtime', return_value=proof, create=True), \
                 patch.object(full_install.subprocess, 'Popen', return_value=LosingChild()):
                _, peer = full_install.start_core(release, root / 'vqro', root, endpoint, effects)
            self.assertEqual(peer.hello['epoch'], 'new')

    def test_cli_default_does_not_invent_owner_identity(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(release.configured_identity())
        with patch.dict(os.environ, {'VQRO_PRINCIPAL': 'undeclared'}):
            self.assertIsNone(release.configured_identity())

    def test_installer_preserves_configured_cli_principal(self):
        class Stream:
            sent = None
            def write(self, data):
                self.sent = json.loads(data)
            def flush(self):
                pass
            def readline(self, *_):
                return b'{"id":1,"result":{"principal":"configured-agent"}}\n'
            def close(self):
                pass
        stream = Stream()
        with patch.dict(os.environ, {'VQRO_PRINCIPAL': 'configured-agent'}), patch.object(release.socket, 'socket') as socket:
            socket.return_value.makefile.return_value = stream
            with release.Peer('/fixture.sock'):
                pass
        self.assertEqual(stream.sent['params']['identity'], {'kind': 'principal', 'principal': 'configured-agent'})


class NarrowReviewControls(unittest.TestCase):
    def test_missing_core_home_is_unknown_not_the_installer_home(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            process, cwd, releases = root / 'proc', root / 'core-cwd', root / 'extension-releases'
            process.mkdir(); cwd.mkdir(); releases.mkdir()
            live = releases / 'live'
            live.mkdir()
            default = cwd / '.local/share/vqro/extensions'
            default.parent.mkdir(parents=True)
            default.symlink_to(live)
            (process / 'cwd').symlink_to(cwd)
            (process / 'environ').write_bytes(b'UNRELATED=value\0')
            class Peer:
                def call(self, *_):
                    return {}
            with patch.object(release, 'local_core_process', return_value=(7, process)):
                with self.assertRaises(release.Refused):
                    release.core_package_root(Peer())
                plan = release.prune_unreferenced(root / 'extensions', Peer())
                self.assertEqual(plan['candidates'], [])
                with self.assertRaisesRegex(release.Refused, 'unidentifiable'):
                    release.prune_unreferenced(root / 'extensions', Peer(), apply=True, quiescent=True)

    def test_cli_host_context_valid_retired_and_principal_precedence(self):
        token = 'synthetic-fixture-host-context'
        class Stream:
            def __init__(self, retired):
                self.retired = retired
                self.writes = []
            def write(self, data):
                self.writes.append(json.loads(data))
            def flush(self):
                pass
            def readline(self, *_):
                sent = self.writes[-1]
                if sent['method'] == 'client.list':
                    return release.encoded({'id': sent['id'], 'result': {'clients': []}}) + b'\n'
                if sent['params'].get('host_context') == token and self.retired:
                    return release.encoded({'id': sent['id'], 'error': {'code': -32000,
                        'data': {'kind': 'forbidden'}, 'message': 'retired host context'}}) + b'\n'
                principal = sent['params'].get('identity', {}).get('principal') or (
                    'host:fixture' if sent['params'].get('host_context') == token else 'undeclared')
                return release.encoded({'id': sent['id'], 'result': {'principal': principal}}) + b'\n'
            def close(self):
                pass
        for principal, retired in ((None, False), ('undeclared', False), (None, True), ('agent', True)):
            with self.subTest(principal=principal, retired=retired):
                env = {'VQRO_HOST_CONTEXT': token}
                if principal is not None:
                    env['VQRO_PRINCIPAL'] = principal
                stream = Stream(retired)
                with patch.dict(os.environ, env, clear=True), patch.object(release.socket, 'socket') as socket:
                    socket.return_value.makefile.return_value = stream
                    if retired and principal is None:
                        with self.assertRaises(release.Rejected):
                            release.Peer('/synthetic-fixture.sock')
                        self.assertEqual(len(stream.writes), 1, 'retired context must not downgrade/retry')
                    else:
                        with release.Peer('/synthetic-fixture.sock') as peer:
                            expected = 'agent' if principal == 'agent' else 'host:fixture'
                            self.assertEqual(peer.hello['principal'], expected)
                            report = release.attribution(peer, {'entries': {}})
                            self.assertNotIn(token, json.dumps(report))
                    sent = stream.writes[0]['params']
                    self.assertEqual(sent.get('host_context'), None if principal == 'agent' else token)

    def test_private_validation_never_selects_ambient_tool_host_context(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'p.sock').touch()
            class Context:
                def __enter__(self):
                    return str(root)
                def __exit__(self, *_):
                    pass
            class Child:
                returncode = None
                def poll(self):
                    return self.returncode
                def wait(self, **_):
                    self.returncode = 0
            class Peer:
                def __enter__(self):
                    return self
                def __exit__(self, *_):
                    pass
                def call(self, method, params=None):
                    if method == 'extension.list':
                        return {'extensions': {'one': {'running': True, 'manifest': None}}}
                    return {'commands': []} if method == 'workspace.snapshot' else {}
            with patch.dict(os.environ, {'VQRO_HOST_CONTEXT': 'ambient-must-not-reach-private-core'}, clear=True), \
                 patch.object(release.tempfile, 'TemporaryDirectory', return_value=Context()), \
                 patch.object(release.subprocess, 'Popen', return_value=Child()) as launch, \
                 patch.object(release, 'Peer', return_value=Peer()) as connect:
                release.private_load(root / 'not-executed', root, {'one': {}})
                self.assertNotIn('VQRO_HOST_CONTEXT', launch.call_args.kwargs['env'])
                self.assertIsNotNone(connect.call_args.kwargs.get('identity'))

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux runtime proof controls')
    def test_old_image_and_peer_pid_mismatch_cannot_qualify(self):
        import struct
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binary = root / 'vqro'
            binary.write_bytes(b'deliberately not the running Python image')
            class Socket:
                def getsockopt(self, *_):
                    return struct.pack('3i', os.getpid(), os.getuid(), os.getgid())
            class Peer:
                socket = Socket()
                hello = {'state_dir': str(root), 'epoch': 'new'}
            (root / 'serve.pid').write_text(str(os.getpid()))
            with self.assertRaisesRegex(release.Refused, 'not the NEW installed binary'):
                release.verify_runtime(Peer(), binary, root)
            (root / 'serve.pid').write_text(str(os.getpid() + 1))
            with self.assertRaisesRegex(release.Refused, 'not the connected core'):
                release.verify_runtime(Peer(), binary, root)

    def test_endpoint_replaced_during_shutdown_is_not_stopped_again(self):
        with tempfile.TemporaryDirectory() as temporary:
            endpoint = Path(temporary) / 'socket'
            endpoint.touch()
            calls = []
            class Peer:
                def __init__(self, epoch):
                    self.hello = {'epoch': epoch, 'state_dir': 'same-locked-state'}
                def __enter__(self):
                    return self
                def __exit__(self, *_):
                    pass
                def call(self, method, params=None):
                    calls.append((self.hello['epoch'], method))
            with patch.object(release, 'Peer', side_effect=[Peer('old'), Peer('new')]):
                self.assertEqual(full_install.stop_core(release, endpoint), 'old')
            self.assertEqual(calls, [('old', 'core.shutdown')])


class MaintenancePruneTests(unittest.TestCase):
    def test_rename_recheck_restores_a_new_reference_and_refuses_retiring_lifetime(self):
        for boundary in ('new_reference', 'retiring', 'other_writer', 'quiet'):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                parent = root / 'extension-releases'
                parent.mkdir()
                directories = []
                for index in range(3):
                    path = parent / str(index)
                    path.mkdir()
                    (path / 'entry.py').write_text('# snapshot\n')
                    release.freeze(path, 'fixture')
                    directories.append(path)
                class FakePeer:
                    hello = {'you': 'owner-client'}
                    runtime_proof = {'package_root': str(root)}
                    def call(self, method, params=None):
                        if method == 'workspace.history':
                            return {'txns': []}
                        if method == 'client.list':
                            return {'clients': [{'author': 'other'}] if boundary == 'other_writer' else []}
                        snapshot = {'epoch': 'fixture', 'seq': 1, 'safe_mode': True, 'resources': {},
                                    'providers': {}, 'extensions': {}}
                        if boundary == 'retiring':
                            snapshot['extensions'] = {'old': {'running': False, 'status': 'restarting'}}
                        if boundary == 'new_reference' and list(parent.glob('.prune-*')):
                            snapshot['seq'] = 2
                            snapshot['entries'] = {'new': str(directories[0] / 'entry.py')}
                        return snapshot
                peer = FakePeer()
                plan = release.prune_unreferenced(root / 'extensions', peer)
                confirmation = 'DELETE ' + json.dumps(plan['candidates'])
                try:
                    with patch.object(release.sys.stdin, 'isatty', return_value=True), \
                         patch('builtins.input', return_value=confirmation), patch.object(release.time, 'sleep'):
                        if boundary == 'quiet':
                            result = release.prune_unreferenced(root / 'extensions', peer, apply=True, quiescent=True)
                            self.assertEqual(len(result['pruned']), 2)
                            self.assertTrue(Path(result['receipt']).is_file())
                        else:
                            with self.assertRaises(release.Refused):
                                release.prune_unreferenced(root / 'extensions', peer, apply=True, quiescent=True)
                            self.assertTrue(all(path.exists() for path in directories))
                            self.assertEqual(list(parent.glob('.prune-*')), [])
                finally:
                    for path in directories:
                        if path.exists():
                            release.remove_closure(path)

    def test_apply_requires_explicit_maintenance_confirmation(self):
        with self.assertRaisesRegex(release.Refused, 'confirm-quiescent'):
            release.prune_unreferenced(Path('/not-used'), None, apply=True)


class RetentionTests(unittest.TestCase):
    def test_history_resources_unicode_and_one_unused_backup_are_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'é'
            installed = root / 'extensions'
            parent = root / 'extension-releases'
            parent.mkdir(parents=True)
            directories = []
            for index in range(5):
                path = parent / str(index)
                path.mkdir()
                (path / 'entry.py').write_text('# immutable\n')
                release.freeze(path, 'fixture')
                directories.append(path)
            class FakePeer:
                runtime_proof = {'package_root': str(root)}
                def call(self, method, params=None):
                    if method == 'workspace.history':
                        self.assert_limit = params['limit']
                        return {'txns': [{'before': str(directories[0] / 'entry.py')}]}
                    return {'entries': {}, 'resources': {'agent': {'argv': [str(directories[1] / 'entry.py')]}}}
            peer = FakePeer()
            result = release.prune_unreferenced(installed, peer)
            self.assertEqual(peer.assert_limit, 500)
            self.assertTrue(directories[0].exists())
            self.assertTrue(directories[1].exists())
            self.assertTrue(all(path.exists() for path in directories))
            self.assertEqual(len(result['candidates']), 2)
            self.assertEqual(result['pruned'], [])
            for path in directories:
                if path.exists():
                    release.remove_closure(path)

    def test_unknown_or_modified_tree_is_not_pruned(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            parent = root / 'extension-releases'
            parent.mkdir()
            unknown = parent / 'unknown'
            unknown.mkdir()
            modified = parent / 'modified'
            modified.mkdir()
            code = modified / 'entry.py'
            code.write_text('# original\n')
            release.freeze(modified, 'fixture')
            code.chmod(0o600)
            code.write_text('# changed\n')
            class FakePeer:
                def call(self, *_):
                    return {}
            result = release.prune_unreferenced(root / 'extensions', FakePeer())
            self.assertEqual(result['pruned'], [])
            self.assertTrue(unknown.exists())
            self.assertTrue(modified.exists())
            release.remove_closure(modified)


if __name__ == '__main__':
    unittest.main()
