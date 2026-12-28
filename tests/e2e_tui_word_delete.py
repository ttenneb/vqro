#!/usr/bin/env python3
"""Opt-in relay-155: real bytes in an 80-column agent composer and panel filter.

Uses the existing private fake-core + outer-tmux test pattern, with no extensions,
backend, inference or live endpoint. Keep the private root as raw evidence.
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
    parser.add_argument('--scratch-parent', type=Path, required=True)
    args = parser.parse_args()
    binary = args.binary.resolve()
    args.scratch_parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='w-', dir=args.scratch_parent))
    for name in ('home', 'st', 'run', 'cfg', 'ext'):
        (root / name).mkdir()
    (root / 'run').chmod(0o700)
    (root / 'ext/defaults.json').write_text(json.dumps({'version': 2, 'extensions': []}))
    assert len(os.fsencode(root / 't.sock')) < 103
    env = {'HOME': str(root / 'home'), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'TERM': 'xterm-256color',
           'SHELL': '/bin/sh', 'VQRO_STATE_DIR': str(root / 'st'), 'VQRO_SOCKET': str(root / 'v.sock'),
           'VQRO_EXTENSIONS_DIR': str(root / 'ext'), 'VQRO_HERDR': '["/bin/false"]',
           'XDG_RUNTIME_DIR': str(root / 'run'), 'XDG_CONFIG_HOME': str(root / 'cfg'),
           'XDG_STATE_HOME': str(root / 'state'), 'HC_SOCKET': str(root / 'h.sock'), 'HC_SESSION': 'word-delete'}
    tmux = ['/usr/bin/tmux', '-S', str(root / 't.sock'), '-f', '/dev/null']
    checks = []
    core = None
    ui = None
    receipt = {'root': str(root), 'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
               'width': 80, 'checks': checks, 'result': 'FAIL', 'cleanup': 'FAIL'}

    def mux(*words, check=True):
        return subprocess.run([*tmux, *words], env=env, text=True, capture_output=True, timeout=10, check=check)

    def call(method, params=None):
        result = subprocess.run([str(binary), 'call', method, json.dumps(params or {})], env=env,
                                text=True, capture_output=True, timeout=10, check=True)
        return json.loads(result.stdout)

    def screen():
        return mux('capture-pane', '-p', '-t', '0').stdout

    def send(raw):
        # Literal bytes, not tmux's named-key aliases. The byte matrix is also tested directly through crossterm.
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
        return value

    def publish(view, panel):
        entries = call('workspace.snapshot')['entries']
        values = {f'view/{view}': panel, 'layout/main': {'view': view}, 'workspace/active': {'layout': 'main'}}
        call('workspace.apply', {'label': 'word-delete private fixture', 'ops': [
            {'op': 'set', 'key': key, 'value': value, 'expect': entries.get(key, {}).get('version', 0)}
            for key, value in values.items()]})

    try:
        core = subprocess.Popen([str(binary), 'serve', '--fake'], env=env,
                                stdout=(root / 'core.log').open('w'), stderr=subprocess.STDOUT)
        receipt['core_start'] = identity(core.pid)
        wait(lambda: (root / 'v.sock').exists(), 'private core socket')
        source = Path(__file__).parent / 'fixtures/client/agent-adaptive.json'
        panel = json.loads(source.read_text())
        panel['kind'] = 'panel'
        publish('agent-word-delete', panel)
        script = root / 'tui.sh'
        script.write_text('exec ' + shlex.join(['/usr/bin/env', '-i', *[f'{k}={v}' for k, v in env.items()], str(binary), 'tui']) + '\n')
        mux('new-session', '-d', '-x', '80', '-y', '30', '/bin/sh ' + shlex.quote(str(script)))
        mux('set-option', '-g', 'remain-on-exit', 'on')
        ui = int(mux('display-message', '-p', '-t', '0', '#{pane_pid}').stdout.strip())
        receipt['ui_start'] = identity(ui)
        wait(lambda: 'Message Pi' in screen(), 'real agent composer')
        first = save('composer-initial')
        y = max(index for index, line in enumerate(first.splitlines()) if 'Message Pi' in line)
        send(f'\x1b[<0;5;{y+1}M\x1b[<0;5;{y+1}m'.encode())
        previous = [('alt-del', b'\x1b\x7f'), ('alt-bs', b'\x1b\x08'), ('ctrl-bs', b'\x08'),
                    ('ctrl-del-csiu', b'\x1b[127;5u'), ('ctrl-bs-csiu', b'\x1b[8;5u'),
                    ('alt-del-csiu', b'\x1b[127;3u'), ('alt-bs-csiu', b'\x1b[8;3u'),
                    ('ctrl-alt-del-csiu', b'\x1b[127;7u'), ('ctrl-w', b'\x17')]
        for name, raw in previous:
            send(b'\x7f' * 40)
            send(b'WORDA WORDB')
            wait(lambda: 'WORDA WORDB' in screen(), name + ' seed')
            send(raw)
            wait(lambda: 'WORDA' in screen() and 'WORD' not in screen().split('WORDA', 1)[1].split('\n', 1)[0], name + ' deletes whole previous word')
            save('composer-' + name)
            checks.append({'context': 'agent-composer', 'key': name, 'bytes': list(raw), 'result': 'PASS'})
        for name, raw in [('alt-d', b'\x1bd'), ('ctrl-delete', b'\x1b[3;5~')]:
            send(b'\x7f' * 40)
            send(b'WORDA WORDB')
            send(b'\x1b[H')
            send(raw)
            wait(lambda: 'WORDB' in screen() and 'WORDA' not in screen(), name + ' deletes whole next word')
            save('composer-' + name)
            checks.append({'context': 'agent-composer', 'key': name, 'bytes': list(raw), 'result': 'PASS'})
            send(b'\x1b[F')
        send(b'\x7f' * 40)
        send(b'WORDA WORDB')
        send(b'\x7f')
        wait(lambda: 'WORDA WORD' in screen() and 'WORDA WORDB' not in screen(), 'plain Backspace still deletes one character')
        save('composer-plain-backspace')
        checks.append({'context': 'agent-composer', 'key': 'plain-del', 'bytes': [127], 'result': 'PASS'})
        publish('filter-word-delete', {'kind': 'panel', 'title': 'Word filter', 'items': [
            {'text': 'alpha beta MATCH'}, {'text': 'alpha gamma MATCH'}]})
        wait(lambda: 'Word filter' in screen(), 'filter panel')
        send(b'/')
        for name, raw in previous:
            send(b'\x7f' * 40)
            send(b'alpha beta')
            wait(lambda: 'alpha beta MATCH' in screen() and 'alpha gamma MATCH' not in screen(), name + ' filter seed')
            send(raw)
            wait(lambda: 'alpha beta MATCH' in screen() and 'alpha gamma MATCH' in screen(), name + ' widens filter by one word')
            save('filter-' + name)
            checks.append({'context': 'panel-filter', 'key': name, 'bytes': list(raw), 'result': 'PASS'})
        send(b'\x1b')
        receipt['result'] = 'PASS'
    finally:
        cleanup_errors = []
        try:
            if ui is not None and identity(ui) is not None:
                try:
                    send(b'\x07q')
                    wait(lambda: ended(ui, receipt['ui_start']), 'owned TUI exits')
                except Exception as error:
                    cleanup_errors.append(str(error))
            mux('kill-server', check=False)  # this fixture's explicit private socket only
            if core is not None and core.poll() is None:
                try:
                    call('core.shutdown')
                    core.wait(timeout=10)
                except Exception as error:
                    cleanup_errors.append(str(error))
                    if core.poll() is None:
                        core.terminate()  # unreaped child handle: no PID reuse or foreign process
                        core.wait(timeout=5)
            receipt['ui_end'] = identity(ui) if ui else None
            receipt['core_end'] = identity(core.pid) if core else None
            assert ui is None or ended(ui, receipt.get('ui_start'))
            assert core is None or ended(core.pid, receipt.get('core_start'))
            receipt['cleanup'] = 'PASS' if not cleanup_errors else 'FAIL'
        finally:
            receipt['cleanup_errors'] = cleanup_errors
            (root / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
            print(json.dumps({'root': str(root), 'result': receipt['result'], 'cleanup': receipt['cleanup'], 'checks': len(checks)}), flush=True)
    assert receipt['result'] == receipt['cleanup'] == 'PASS'


if __name__ == '__main__':
    main()
