#!/usr/bin/env python3
"""Opt-in relay174: private80-column PTY, sidebar collapse and scroll bounds.

Uses a private fake core, no extensions/backend/inference/live endpoint. Retains raw
screen/ANSI evidence and native PID/birth/exit. No physical-font rendering claim.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import time


def identity(pid):
    try:
        raw = Path(f'/proc/{pid}/stat').read_text()
        fields = raw[raw.rfind(')') + 2:].split()
        return {'pid': pid, 'birth': fields[19], 'state': fields[0]}
    except FileNotFoundError:
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--binary', type=Path, required=True)
    parser.add_argument('--fixture', type=Path, required=True)
    parser.add_argument('--scratch-parent', type=Path, required=True)
    args = parser.parse_args()
    binary = args.binary.resolve()
    args.scratch_parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='p-', dir=args.scratch_parent))
    for name in ('home', 'st', 'run', 'cfg', 'ext'):
        (root / name).mkdir()
    (root / 'run').chmod(0o700)
    (root / 'ext/defaults.json').write_text(json.dumps({'version': 2, 'extensions': []}))
    assert len(os.fsencode(root / 't.sock')) < 103
    env = {'HOME': str(root / 'home'), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'TERM': 'xterm-256color',
           'SHELL': '/bin/sh', 'VQRO_STATE_DIR': str(root / 'st'), 'VQRO_SOCKET': str(root / 'v.sock'),
           'VQRO_EXTENSIONS_DIR': str(root / 'ext'), 'VQRO_HERDR': '["/bin/false"]',
           'XDG_RUNTIME_DIR': str(root / 'run'), 'XDG_CONFIG_HOME': str(root / 'cfg'),
           'XDG_STATE_HOME': str(root / 'state'), 'HC_SOCKET': str(root / 'h.sock'), 'HC_SESSION': 'relay174'}
    tmux = ['/usr/bin/tmux', '-S', str(root / 't.sock'), '-f', '/dev/null']
    core = None
    ui = None
    checks = []
    receipt = {'root': str(root), 'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
               'fixture_sha256': hashlib.sha256(args.fixture.read_bytes()).hexdigest(),
               'width': 80, 'checks': checks, 'result': 'FAIL', 'cleanup': 'FAIL'}

    def mux(*words, check=True):
        return subprocess.run([*tmux, *words], env=env, text=True, capture_output=True, timeout=10, check=check)

    def call(method, params=None):
        result = subprocess.run([str(binary), 'call', method, json.dumps(params or {})], env=env,
                                text=True, capture_output=True, timeout=10)
        if result.returncode:
            raise RuntimeError(f'{method}: {result.stderr.strip() or result.stdout.strip()}')
        return json.loads(result.stdout)

    def screen():
        return mux('capture-pane', '-p', '-t', '0').stdout

    def send(raw):
        mux('send-keys', '-t', '0', '-l', '--', raw.decode('utf-8'))

    def wait(predicate, label, seconds=8):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if predicate():
                return
            time.sleep(0.05)
        raise AssertionError(label)

    def ended(pid, start):
        current = identity(pid)
        return current is None or current['state'] == 'Z' or (start is not None and current['birth'] != start['birth'])

    def save(name):
        value = screen()
        (root / (name + '.txt')).write_text(value)
        (root / (name + '.ansi')).write_text(mux('capture-pane', '-e', '-p', '-t', '0').stdout)
        return value

    try:
        core = subprocess.Popen([str(binary), 'serve', '--fake'], env=env,
                                stdout=(root / 'core.log').open('w'), stderr=subprocess.STDOUT)
        receipt['core_start'] = identity(core.pid)
        wait(lambda: (root / 'v.sock').exists(), 'private core socket')
        panel = json.loads(args.fixture.read_text())
        entries = call('workspace.snapshot')['entries']
        values = {'view/fixture': panel, 'layout/main': {'view': 'fixture'}, 'workspace/active': {'layout': 'main'}}
        call('workspace.apply', {'note': 'relay174 private fixture', 'ops': [
            {'op': 'set', 'key': key, 'value': value, 'expect': entries.get(key, {}).get('version', 0)}
            for key, value in values.items()]})
        script = root / 'tui.sh'
        script.write_text('exec ' + shlex.join(['/usr/bin/env', '-i', *[f'{k}={v}' for k, v in env.items()], str(binary), 'tui']) + '\n')
        mux('new-session', '-d', '-x', '80', '-y', '24', '/bin/sh ' + shlex.quote(str(script)))
        mux('set-option', '-g', 'remain-on-exit', 'on')
        ui = int(mux('display-message', '-p', '-t', '0', '#{pane_pid}').stdout.strip())
        receipt['ui_start'] = identity(ui)
        wait(lambda: 'Repository 00' in screen() and 'Workspace group' in screen(), 'sidebar-like fixture visible')
        save('initial')
        send(b'\x1b[<65;5;5M' * 3)
        wait(lambda: 'Pane 15' in screen() and 'Repository 00' not in screen(), 'real SGR wheel reaches bottom')
        bottom = save('bottom')
        lines = bottom.splitlines()
        group_y = next(i for i, line in enumerate(lines) if 'Workspace group' in line)
        group_x = lines[group_y].index('▾')
        assert any(len(line) > 78 and line[78] == '┃' for line in lines), 'overflow has a scrollbar'
        checks.append({'check': 'wheel reaches bottom while group disclosure remains visible', 'result': 'PASS'})
        send(f'\x1b[<0;{group_x + 1};{group_y + 1}M\x1b[<0;{group_x + 1};{group_y + 1}m'.encode())
        wait(lambda: 'Repository 00' in screen() and 'Pane 00' not in screen(), 'collapse clamps to the first fitting row')
        collapsed = save('collapsed')
        for index in range(8):
            assert f'Repository {index:02}' in collapsed
        assert 'Workspace group' in collapsed
        bottom_y = next(i for i, line in enumerate(collapsed.splitlines()) if line.startswith('└'))
        assert all(line[78] == ' ' for line in collapsed.splitlines()[1:bottom_y]), 'no scrollbar once nine rows fit'
        checks.append({'check': 'collapse shows all nine fitting rows and removes scrollbar', 'result': 'PASS'})
        receipt['result'] = 'PASS'
    finally:
        errors = []
        try:
            if ui is not None and identity(ui) is not None:
                try:
                    send(b'\x07q')
                    wait(lambda: ended(ui, receipt['ui_start']), 'owned TUI exits')
                except Exception as error:
                    errors.append(str(error))
            mux('kill-server', check=False)
            if core is not None and core.poll() is None:
                try:
                    call('core.shutdown')
                    core.wait(timeout=10)
                except Exception as error:
                    errors.append(str(error))
                    if core.poll() is None:
                        core.terminate()
                        core.wait(timeout=5)
            receipt['ui_end'] = identity(ui) if ui else None
            receipt['core_end'] = identity(core.pid) if core else None
            assert ui is None or ended(ui, receipt.get('ui_start'))
            assert core is None or ended(core.pid, receipt.get('core_start'))
            receipt['cleanup'] = 'PASS' if not errors else 'FAIL'
        finally:
            receipt['cleanup_errors'] = errors
            (root / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
            print(json.dumps(receipt, indent=2))
    assert receipt['result'] == receipt['cleanup'] == 'PASS'


if __name__ == '__main__':
    main()
