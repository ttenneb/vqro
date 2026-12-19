#!/usr/bin/env python3
"""Private end-to-end extension release and real TUI connection controls; no builds.

Usage: python3 scripts/test-extension-release.py --binary-dir /private/target/debug --root /private/test-root
The root must not exist. Uses only stdlib, fake backend and private provider endpoints.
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

import extension_release as release


def wait_for(function, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = function()
        if value:
            return value
        time.sleep(0.03)
    raise AssertionError('private control timed out')


def copy_inputs(source, target):
    paths = {release.packages.MAP, 'extensions/tests.json', 'scripts/check_manifest_deps.py',
             'scripts/install_extensions.py', 'scripts/check.sh', 'docs/spec/vqro-plugin-v0.md',
             'tests/test_plugin_staging.py', 'extensions/observer-qualifications.json',
             'extensions/vqro_plugin_plan.py', 'extensions/claude_plugin.py', 'extensions/codex_plugin.py',
             *release.observers.PI_ASSETS}
    paths.update(row['source'] for row in release.packages.inventory(source))
    for files in release.suites.test_files(source).values():
        paths.update(files)
    # This is a disposable SOURCE fixture, never an installed changed-file copier.
    for name in paths:
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary-dir', type=Path, required=True)
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    root = args.root.absolute()
    root.mkdir(parents=True, exist_ok=False)
    source, installed, bins = root / 'source', root / 'install/extensions', root / 'bin'
    source.mkdir()
    bins.mkdir()
    installed.parent.mkdir()
    copy_inputs(release.ROOT, source)
    for name in release.BINS:
        shutil.copy2(args.binary_dir / name, bins / name)
    for command in (('init', '-q'), ('config', 'user.name', 'Private release fixture'),
                    ('config', 'user.email', 'fixture@example.invalid')):
        release.git(source, *command)

    def commit():
        release.git(source, 'add', '.')
        release.git(source, 'commit', '-qm', 'private extension release control')
        return release.clean_commit(source)

    base = commit()
    release.package(source, installed, bins)
    endpoint = root / 'p.sock'
    env = {key: os.environ[key] for key in ('PATH',) if key in os.environ}
    env.update(HOME=str(root / 'home'), TERM='xterm-256color', XDG_RUNTIME_DIR=str(root / 'runtime'),
               HC_SOCKET=str(root / 'h.sock'), HC_SESSION='private-release', VQRO_HERDR='["/bin/false"]',
               VQRO_STATE_DIR=str(root / 'state'), VQRO_SOCKET=str(endpoint),
               VQRO_EXTENSIONS_DIR=str(installed), PYTHONDONTWRITEBYTECODE='1')
    Path(env['HOME']).mkdir()
    Path(env['XDG_RUNTIME_DIR']).mkdir()
    core_log = (root / 'core.log').open('wb')
    core = subprocess.Popen([str(bins / 'vqro'), 'serve', '--fake'], env=env, stdout=core_log, stderr=core_log)
    tui = None
    master = slave = None
    output = bytearray()
    try:
        wait_for(endpoint.exists)
        with release.Peer(endpoint) as peer:
            wait_for(lambda: peer.call('extension.list')['extensions'].get('themes', {}).get('running'))
            baseline = release.record_baseline(source, installed, bins, base, peer)
            assert release.entry(peer.call('workspace.snapshot'), release.INSTALL_KEY)['value'] == baseline
            # Use the actual rendering client, not a mock connection named "UI".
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

            reader = threading.Thread(target=drain, daemon=True)
            reader.start()

            def ui_ids():
                return {client['id'] for client in peer.call('client.list')['clients']
                        if client.get('client') == 'tui'}

            connected = wait_for(ui_ids)
            before = peer.call('workspace.snapshot')
            (source / 'extensions/themes/main.py').write_bytes(
                (source / 'extensions/themes/main.py').read_bytes() + b'\n# Private extension release control.\n')
            new_commit = commit()
            report = release.release(source, installed, bins, endpoint)
            after = peer.call('workspace.snapshot')
            assert report['core_epoch_unchanged'] and before['epoch'] == after['epoch']
            assert connected == ui_ids() and tui.poll() is None
            assert after['extensions']['themes']['generation'] > before['extensions']['themes']['generation']
            for name in ('icons', 'keys', 'gestures'):
                assert after['extensions'][name]['generation'] == before['extensions'][name]['generation'], name
            assert release.tree_hash(installed) == baseline['closure']
            assert set(report['extensions']) == {'themes'}
            # The ordinary Undo restores both declaration and release identity; no filesystem editing.
            peer.call('workspace.revert', {'txn': report['transaction']['txn']})
            undone = peer.call('workspace.snapshot')
            assert undone['entries']['extension/themes']['value'] == before['entries']['extension/themes']['value']
            assert release.entry(undone, release.KEY)['value'] is None
            assert Path(report['closure']).is_dir()
            # Safe mode remains authoritative: switching must not start a stopped extension.
            peer.call('command.invoke', {'name': 'vqro.safe_mode', 'args': {'on': True}})
            safe_report = release.release(source, installed, bins, endpoint)
            safe = peer.call('workspace.snapshot')
            assert safe['safe_mode'] and not safe['extensions']['themes']['running']
            assert safe['epoch'] == before['epoch'] and connected == ui_ids()
            # A real full-baseline completion repins all installer-owned scripts to
            # a fresh immutable snapshot. Previous release/Undo bytes stay intact.
            old_baseline_hash = release.tree_hash(Path(baseline['base_closure']))
            release.package(source, installed, bins)
            new_baseline = release.record_baseline(source, installed, bins, new_commit, peer)
            retention = release.prune_unreferenced(installed, peer)
            repinned = peer.call('workspace.snapshot')
            assert release.fields(repinned['entries']['extension/themes']['value']) == new_baseline['declarations']['themes']
            assert release.entry(repinned, release.KEY)['value'] is None
            assert release.tree_hash(Path(baseline['base_closure'])) == old_baseline_hash
            assert Path(report['closure']).is_dir() and Path(safe_report['closure']).is_dir()
            assert connected == ui_ids() and repinned['epoch'] == before['epoch']
            baseline = new_baseline
            # Mixed commit is rejected BEFORE any installed bytes/declaration changes.
            (source / 'src').mkdir()
            (source / 'src/lib.rs').write_text('// deliberately mixed core change\n')
            commit()
            frozen = peer.call('workspace.snapshot')
            directories = set(installed.parent.glob('extension-releases/*'))
            try:
                release.release(source, installed, bins, endpoint)
            except release.Refused:
                pass
            else:
                raise AssertionError('mixed release was accepted')
            refused = peer.call('workspace.snapshot')
            assert refused['entries'] == frozen['entries']
            assert release.tree_hash(installed) == baseline['closure']
            assert directories == set(installed.parent.glob('extension-releases/*'))
            assert connected == ui_ids() and tui.poll() is None
            evidence = {'baseline_commit': base, 'extension_commit': new_commit, 'release': report,
                        'safe_mode_release': safe_report, 'ui_connection_ids_before_after': sorted(connected),
                        'core_epoch': before['epoch'], 'undo': 'passed', 'full_repin': 'passed',
                        'mixed_refusal_no_effects': 'passed', 'real_tui_alive': True,
                        'full_upgrade_preserves_undo_closures': True, 'retention': retention}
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
        if core.poll() is None:
            try:
                with release.Peer(endpoint) as peer:
                    peer.call('core.shutdown')
                core.wait(timeout=5)
            except Exception:
                core.terminate()
                try:
                    core.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    core.kill()
                    core.wait(timeout=5)
        core_log.close()


if __name__ == '__main__':
    main()
