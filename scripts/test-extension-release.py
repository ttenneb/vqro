#!/usr/bin/env python3
"""Private real-TUI/full-installer regression fixture; no build or real backend.

Prebuilt private binaries are copied; a fixture cargo command records the build
step without rebuilding. This qualifies cutover mechanics, not compiler provenance.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import pty
import shutil
import struct
import subprocess
import sys
import termios
import threading
import time
from unittest.mock import patch

import extension_release as release
import full_install


def wait_for(function, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = function()
        if value:
            return value
        time.sleep(0.03)
    raise AssertionError('private control timed out')


def copy_inputs(source, target):
    paths = {release.packages.MAP, 'extensions/tests.json', 'scripts/check_manifest_deps.py',
             'scripts/install_extensions.py', 'scripts/install_extension_tests.py', 'scripts/full_install.py',
             'scripts/install_observer_assets.py', 'scripts/extension_release.py', 'scripts/restart_offer.py', 'scripts/dev-install.sh',
             'scripts/check.sh', 'docs/spec/vqro-plugin-v0.md', 'tests/test_plugin_staging.py',
             'extensions/observer-qualifications.json', 'extensions/vqro_plugin_plan.py',
             'extensions/claude_plugin.py', 'extensions/codex_plugin.py', *release.observers.PI_ASSETS}
    paths.update(row['source'] for row in release.packages.inventory(source))
    for files in release.suites.test_files(source).values():
        paths.update(files)
    for name in paths:
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary-dir', type=Path, required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--retired-variant', choices=('known', 'edited'))
    args = parser.parse_args()
    root = args.root.absolute()
    root.mkdir(parents=True, exist_ok=False)
    source, home, target = root / 'source', root / 'home', root / 'target/release'
    source.mkdir()
    home.mkdir()
    target.mkdir(parents=True)
    copy_inputs(release.ROOT, source)
    for name in release.BINS:
        shutil.copy2(args.binary_dir / name, target / name)
    tools = root / 'tools'
    tools.mkdir()
    (tools / 'cargo').write_text(
        '#!' + sys.executable + '\nimport json, os, sys\nfrom pathlib import Path\n'
        'target = Path(os.environ["CARGO_TARGET_DIR"]).resolve()\n'
        'if sys.argv[1] == "metadata":\n'
        ' print(json.dumps({"target_directory":str(target),"workspace_members":["fixture-owned"]}))\n'
        'elif sys.argv[1] == "build":\n'
        f' for name in {release.BINS!r}:\n'
        '  print(json.dumps({"reason":"compiler-artifact","package_id":"fixture-owned","fresh":False,'
        '"target":{"name":name,"kind":["bin"]},"profile":{"test":False},'
        '"executable":str(target/"release"/name)}))\n')
    (tools / 'cargo').chmod(0o755)
    for command in (('init', '-q'), ('config', 'user.name', 'Private release fixture'),
                    ('config', 'user.email', 'fixture@example.invalid')):
        release.git(source, *command)

    def commit():
        release.git(source, 'add', '.')
        release.git(source, 'commit', '-qm', 'private release control')
        return release.clean_commit(source)

    retired_bytes = None
    retired_fixture_commit = None
    if args.retired_variant:
        # Real retired bytes and predecessor rule, read from this repository's
        # history, then committed into the private fixture's own ancestry.
        retired_bytes = release.git(release.ROOT, 'show', '40063fba^:extensions/account_profiles.py')
        old_script = release.git(release.ROOT, 'show', '40063fba^:scripts/dev-install.sh')
        mapping = (source / release.packages.MAP).read_bytes()
        script = (source / 'scripts/dev-install.sh').read_bytes()
        (source / release.packages.MAP).unlink()
        (source / 'scripts/dev-install.sh').write_bytes(old_script)
        (source / 'extensions/account_profiles.py').write_bytes(retired_bytes)
        retired_fixture_commit = commit()
        (source / release.packages.MAP).write_bytes(mapping)
        (source / 'scripts/dev-install.sh').write_bytes(script)
        (source / 'extensions/account_profiles.py').unlink()
    commit()
    installed, bins, endpoint = home / '.local/share/vqro/extensions', home / '.local/bin', root / 'p.sock'
    if args.retired_variant:
        installed.mkdir(parents=True)
        if args.retired_variant == 'edited':
            retired_bytes += b'\n# Deliberate private user customization.\n'
        (installed / 'account_profiles.py').write_bytes(retired_bytes)
    env = {'PATH': str(tools) + os.pathsep + os.environ.get('PATH', os.defpath), 'HOME': str(home),
           'TERM': 'xterm-256color', 'XDG_RUNTIME_DIR': str(root / 'runtime'),
           'HC_SOCKET': str(root / 'h.sock'), 'HC_SESSION': 'private-release', 'VQRO_HERDR': '["/bin/false"]',
           'VQRO_STATE_DIR': str(root / 'state'), 'VQRO_SOCKET': str(endpoint),
           'CARGO_TARGET_DIR': str(target.parent), 'PYTHONDONTWRITEBYTECODE': '1',
           'VQRO_PRINCIPAL': 'fixture-owner'}
    Path(env['XDG_RUNTIME_DIR']).mkdir()

    def cli(*arguments, success=True):
        completed = subprocess.run(['sh', str(source / 'scripts/dev-install.sh'), *arguments], cwd=source,
                                   env=env, capture_output=True, text=True, timeout=100)
        if not success:
            assert completed.returncode != 0, completed.stdout
            return completed
        assert completed.returncode == 0, completed.stdout + completed.stderr
        return json.JSONDecoder().raw_decode(completed.stdout[completed.stdout.index('{'):])[0]

    tui = None
    master = slave = None
    output = bytearray()
    evidence = {}
    try:
        # Actual normal shell install from a stopped root, using real private core binaries.
        first = cli()
        assert first['qualified'] and first['receipt_written']
        baseline = release.read_baseline(installed, bins)
        if args.retired_variant == 'known':
            asset, = first['archived_retired_assets']
            assert asset['path'] == 'account_profiles.py' and asset['commit'] == retired_fixture_commit
            assert Path(asset['archive_path']).read_bytes() == retired_bytes
            assert not (installed / 'account_profiles.py').exists()
            assert not first['carried_custom_assets']
        elif args.retired_variant == 'edited':
            expected = {'account_profiles.py': release.digest(retired_bytes)}
            assert first['custom_asset_hashes'] == baseline['custom_assets'] == expected
            assert not first['archived_retired_assets']
            assert (installed / 'account_profiles.py').read_bytes() == retired_bytes
            assert json.loads((installed / release.CLOSURE_RECEIPT).read_bytes())['custom_assets'] == expected
        evidence['retired_fixture'] = {'variant': args.retired_variant, 'source_commit': '40063fba^',
                                      'fixture_commit': retired_fixture_commit, 'first_full_install': first}
        old_base = Path(baseline['base_closure'])
        old_hash = release.tree_hash(old_base)
        with release.Peer(endpoint) as owner:
            wait_for(lambda: owner.call('extension.list')['extensions'].get('themes', {}).get('running'))
            master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 36, 120, 0, 0))
            def controlling_tty():
                os.setsid()
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            tui = subprocess.Popen([str(bins / 'vqro'), 'tui'], env=env, stdin=slave, stdout=slave,
                                   stderr=slave, preexec_fn=controlling_tty)
            os.close(slave)
            slave = None
            def drain():
                while True:
                    try:
                        data = os.read(master, 65536)
                    except OSError:
                        return
                    if not data:
                        return
                    output.extend(data)
                    if len(output) > 1024 * 1024:
                        del output[:-1024 * 1024]
            threading.Thread(target=drain, daemon=True).start()
            def ui_ids():
                return {client['id'] for client in owner.call('client.list')['clients'] if client.get('client') == 'tui'}
            connections = wait_for(ui_ids)
            before = owner.call('workspace.snapshot')
            theme = source / 'extensions/themes/main.py'
            theme.write_bytes(theme.read_bytes() + b'\n# Private pure extension release.\n')
            commit()
            report = cli('--extensions-only')
            after = owner.call('workspace.snapshot')
            assert before['epoch'] == after['epoch'] and connections == ui_ids() and tui.poll() is None
            assert set(report['extensions']) == {'themes'} and report['extensions']['themes']['restarted']
            assert report['attribution']['principal'] == 'fixture-owner' and report['attribution']['default_tui_undo_matches']
            for name in ('icons', 'keys', 'gestures'):
                assert before['extensions'][name]['generation'] == after['extensions'][name]['generation']
            assert report['unit_evidence']['applicable_to_released_extensions'] is False
            if args.retired_variant == 'edited':
                assert (Path(report['closure']) / 'account_profiles.py').read_bytes() == retired_bytes
            # An unrelated later principal transaction must not hide owner Undo.
            with release.Peer(endpoint, identity={'kind': 'principal', 'principal': 'other'}) as other:
                other.call('workspace.apply', {'ops': [{'op': 'set', 'key': 'doc/other', 'value': 'keep'}]})
            os.write(master, b'\x07u')  # Actual TUI built-in default Undo, not explicit transaction revert.
            undone = wait_for(lambda: (snapshot if release.entry(snapshot, release.KEY)['value'] is None else None)
                              if (snapshot := owner.call('workspace.snapshot')) else None)
            assert undone['entries']['extension/themes']['value'] == before['entries']['extension/themes']['value']
            assert undone['entries']['doc/other']['value'] == 'keep'
            assert Path(report['closure']).exists()
            owner.call('command.invoke', {'name': 'vqro.safe_mode', 'args': {'on': True}})
            safe = cli('--extensions-only')
            assert not safe['extensions']['themes']['running'] and connections == ui_ids()
            # Competing exact CAS rejection discards its unpublished full stage.
            theme.write_bytes(theme.read_bytes() + b'# Next candidate.\n')
            candidate = commit()
            directories = set((installed.parent / 'extension-releases').iterdir())
            original_call = release.Peer.call
            def conflicting(peer, method, params=None):
                if method == 'workspace.apply' and (params or {}).get('note') == 'release qualified extension closure':
                    row = owner.call('workspace.snapshot')['entries']['extension/themes']
                    original_call(owner, 'workspace.apply', {'ops': [{'op': 'set', 'key': 'extension/themes',
                        'expect': row['version'], 'value': row['value']}]})
                return original_call(peer, method, params)
            with patch.dict(os.environ, env, clear=True), patch.object(release.Peer, 'call', conflicting):
                try:
                    release.release(source, installed, bins, endpoint)
                except release.Rejected as error:
                    assert error.code == 'conflict'
                else:
                    raise AssertionError('CAS conflict was not definite')
            assert directories == set((installed.parent / 'extension-releases').iterdir())
            # A lost reply after actual adoption retains the image, without replay.
            offers = []
            def lost_reply(peer, method, params=None):
                result = original_call(peer, method, params)
                if method == 'workspace.apply' and (params or {}).get('note') == 'release qualified extension closure':
                    offers.append(method)
                    raise ConnectionResetError('private lost-reply control')
                return result
            with patch.dict(os.environ, env, clear=True), patch.object(release.Peer, 'call', lost_reply):
                try:
                    release.release(source, installed, bins, endpoint)
                except release.Dispatched:
                    pass
                else:
                    raise AssertionError('lost reply was not indeterminate')
            assert len(offers) == 1
            state = release.entry(owner.call('workspace.snapshot'), release.KEY)['value']
            assert state['commit'] == candidate and all(Path(path).exists() for path in state['closures'])
            theme.write_bytes(theme.read_bytes() + b'# Adopted-image observation boundary.\n')
            adopted_commit = commit()
            adopted = []
            def rejected_after_apply(peer, method, params=None):
                if method == 'workspace.snapshot' and adopted:
                    raise release.Rejected({'code': -32000, 'data': {'kind': 'too_large'}, 'message': 'private read refusal'})
                result = original_call(peer, method, params)
                if method == 'workspace.apply' and (params or {}).get('note') == 'release qualified extension closure':
                    adopted.append(result['txn'])
                return result
            with patch.dict(os.environ, env, clear=True), patch.object(release.Peer, 'call', rejected_after_apply):
                try:
                    release.release(source, installed, bins, endpoint)
                except release.Dispatched:
                    pass
                else:
                    raise AssertionError('post-adoption read refusal was not reported with retained state')
            observed = release.entry(owner.call('workspace.snapshot'), release.KEY)['value']
            assert len(adopted) == 1 and observed['commit'] == adopted_commit
            assert all(Path(path).exists() for path in observed['closures'])
            evidence['adopted_image_retained_after_rejected_observation'] = True
            (source / 'src').mkdir()
            (source / 'src/lib.rs').write_text('// deliberately mixed control\n')
            commit()
            frozen = owner.call('workspace.snapshot')['entries']
            cli('--extensions-only', success=False)
            assert owner.call('workspace.snapshot')['entries'] == frozen
            assert release.tree_hash(old_base) == old_hash
            evidence.update(release=report, safe_mode_release=safe, owner_tui_default_undo=True,
                            unrelated_principal_preserved=True, mixed_refusal=True, cas_stage_discarded=True,
                            lost_reply_retained_no_replay=True, ui_connections=sorted(connections), core_epoch=before['epoch'])
            # A pre-publication private-validation failure changes no installed bytes.
            hashes = release.binary_hashes(bins)
            receipt = (installed.parent / release.RECEIPT).read_bytes()
            with patch.dict(os.environ, env, clear=True), patch.object(release, 'private_load', side_effect=release.Refused('injected private load failure')):
                try:
                    full_install.run(release, source, installed, bins, endpoint)
                except release.Refused:
                    pass
                else:
                    raise AssertionError('pre-publication failure accepted')
            assert hashes == release.binary_hashes(bins) and receipt == (installed.parent / release.RECEIPT).read_bytes()
            # Failed old-core shutdown may follow binary replacement, but MUST revoke qualification.
            with patch.dict(os.environ, env, clear=True), patch.object(full_install, 'stop_core', side_effect=release.Refused('injected stop refusal')):
                try:
                    full_install.run(release, source, installed, bins, endpoint)
                except release.Dispatched as error:
                    assert 'binary_paths_changed' in str(error) and 'receipt_written' in str(error)
                else:
                    raise AssertionError('failed stop accepted')
            assert not (installed.parent / release.RECEIPT).exists()
            assert owner.call('workspace.snapshot')['epoch'] == before['epoch']
            evidence.update(prepublication_no_effects=True, failed_stop_no_qualification=True)
            # Deterministically put a new-image competitor between stop and installer
            # start, while the actual TUI remains open and may race its own ensure_core.
            original_start = full_install.start_core
            competitors = []
            def competing_start(r, binary, physical, socket_path, effects):
                core_env = dict(env, VQRO_EXTENSIONS_DIR=str(physical))
                with (root / 'race-core.log').open('ab') as log:
                    competitor = subprocess.Popen([str(binary), 'serve'], env=core_env, stdin=subprocess.DEVNULL,
                        stdout=log, stderr=log, start_new_session=True)
                competitors.append(competitor)
                wait_for(socket_path.exists)
                return original_start(r, binary, physical, socket_path, effects)
            with patch.dict(os.environ, env, clear=True), patch.object(full_install, 'start_core', competing_start):
                raced = full_install.run(release, source, installed, bins, endpoint)
            assert raced['receipt_written'] and raced['qualified'] and raced['adopted_competing_start']
            assert raced['runtime_proof']['image_sha256'] == release.binary_hashes(bins)['vqro']
            assert raced['new_core_epoch'] != before['epoch'] and tui.poll() is None
            with release.Peer(endpoint) as restarted:
                wait_for(lambda: any(client.get('client') == 'tui' for client in restarted.call('client.list')['clients']))
            for competitor in competitors:
                if competitor.pid != raced['new_core_pid']:
                    competitor.wait(timeout=5)
            evidence['open_tui_competing_new_core_cutover'] = raced
            tui.terminate()
            tui.wait(timeout=5)
        with release.Peer(endpoint) as restarted:
            restarted.call('core.shutdown')
        wait_for(lambda: not endpoint.exists())
        # A genuinely different running executable inode must not be qualified.
        # The private ELF copy has an inert fixture trailer, so it still serves the
        # same protocol while having a deliberately OLD/nonmatching image digest.
        old_image = root / 'old-core-image'
        shutil.copy2(target / 'vqro', old_image)
        with old_image.open('ab') as stream:
            stream.write(b'\0OLD_IMAGE_FIXTURE\n')
        original_start = full_install.start_core
        def old_image_start(r, binary, physical, socket_path, effects):
            core_env = dict(env, VQRO_EXTENSIONS_DIR=str(physical))
            with (root / 'old-image-core.log').open('ab') as log:
                subprocess.Popen([str(old_image), 'serve'], env=core_env, stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=log, start_new_session=True)
            wait_for(socket_path.exists)
            return original_start(r, binary, physical, socket_path, effects)
        with patch.dict(os.environ, env, clear=True), patch.object(full_install, 'start_core', old_image_start):
            try:
                full_install.run(release, source, installed, bins, endpoint)
            except release.Dispatched as error:
                assert 'not the NEW installed binary' in str(error)
                assert '"receipt_written": false' in str(error)
            else:
                raise AssertionError('running old image was qualified')
        assert not (installed.parent / release.RECEIPT).exists()
        evidence['running_old_image_refused_before_qualification'] = True
        with release.Peer(endpoint) as old_runtime:
            old_runtime.call('core.shutdown')
        wait_for(lambda: not endpoint.exists())
        # Old executable is now broken AND core stopped; a normal recovery still succeeds.
        broken = root / 'broken-vqro'
        broken.write_text('#!/bin/sh\nexit 1\n')
        broken.chmod(0o755)
        os.replace(broken, bins / 'vqro')
        recovered = cli()
        assert recovered['receipt_written'] and recovered['new_core_epoch'] != before['epoch']
        assert old_base.exists() and release.tree_hash(old_base) == old_hash
        evidence['stopped_broken_old_core_full_recovery'] = recovered
        # Regular custom extras are carried and explicitly disqualify pure package provenance.
        current = installed.resolve()
        current.chmod(0o755)
        (current / 'custom-note.txt').write_text('preserve custom data\n')
        current.chmod(0o555)
        custom = cli()
        assert 'custom-note.txt' in custom['carried_custom_assets'] and custom['qualified']
        assert custom['custom_asset_hashes']['custom-note.txt'] == release.digest(b'preserve custom data\n')
        assert (installed / 'custom-note.txt').read_text() == 'preserve custom data\n'
        evidence['custom_assets_carried_qualified_with_hashes'] = True
        (root / 'evidence.json').write_text(json.dumps(evidence, indent=2) + '\n')
        print(json.dumps(evidence, indent=2))
    finally:
        if tui is not None and tui.poll() is None:
            tui.terminate()
            tui.wait(timeout=5)
        if master is not None:
            os.close(master)
        if slave is not None:
            os.close(slave)
        (root / 'tui.raw').write_bytes(output)
        if endpoint.exists():
            with release.Peer(endpoint) as peer:
                peer.call('core.shutdown')
            wait_for(lambda: not endpoint.exists())


if __name__ == '__main__':
    main()
