#!/usr/bin/env python3
"""Private core + herdr (qualified) or tmux (unknown -> shell) + fake CLIs, no models/logins/network.

python3 tests/tier1_restore_e2e.py --target TARGET --root PRIVATE_ROOT
"""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time

from extension_layout import copy_packages


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--target', required=True)
    parser.add_argument('--root', required=True)
    parser.add_argument('--backend', choices=('herdr', 'tmux'), default='herdr')
    args = parser.parse_args()
    root = Path(args.root).resolve()
    if root.exists():
        raise RuntimeError('private root must not exist')
    repo = Path(__file__).resolve().parents[1]
    target = Path(args.target).resolve() / 'debug'
    root.mkdir(mode=0o700, parents=True)
    for directory in ('home', 'ext', 'state', 'xrun', 'bin', 'work'):
        (root / directory).mkdir(mode=0o700)
    endpoint, tmux_socket = str(root / 'v.sock'), str(root / 't.sock')
    assert len(endpoint.encode()) < 103 and len(tmux_socket.encode()) < 103
    env = {'HOME': str(root / 'home'), 'PATH': str(root / 'bin') + ':' + str(target) + ':' + os.environ['PATH'],
           'XDG_RUNTIME_DIR': str(root / 'xrun'), 'VQRO_SOCKET': endpoint,
           'VQRO_STATE_DIR': str(root / 'state'), 'VQRO_EXTENSIONS_DIR': str(root / 'ext'),
           'HC_SOCKET': str(root / 'h.sock'), 'HC_SESSION': 'tier1-restore-test',
           'XDG_STATE_HOME': str(root / 'home' / 'state'), 'XDG_CONFIG_HOME': str(root / 'home' / 'config'),
           'VQRO_HERDR': '["/bin/false"]', 'VQRO_CLAUDE_STATE': str(root / 'hook-state'), 'TERM': 'xterm-256color'}
    ext = root / 'ext'
    for source in (repo / 'extensions').glob('*.py'):
        shutil.copy(source, ext)
    shutil.copytree(repo / 'extensions' / 'manifests', ext / 'manifests')
    copy_packages(str(repo / 'extensions'), str(ext))
    (ext / 'tier1').mkdir()
    shutil.copy(repo / 'integrations/pi/vqro-pull.ts', ext / 'tier1')
    defaults = json.loads((repo / 'extensions/defaults.json').read_text())
    defaults['extensions'] = [row for row in defaults['extensions']
                              if row['name'] in ('coord', 'tier1', 'tabs', 'restore', 'agent-restore')]
    (ext / 'defaults.json').write_text(json.dumps(defaults))
    for runtime in ('claude', 'pi'):
        command = [sys.executable, str(repo / 'tests/fixtures/tier1_restore_runtime.py'), runtime, str(root)]
        shim = root / 'bin' / runtime
        shim.write_text('#!/bin/sh\nexec ' + shlex.join(command) + ' "$@"\n')
        shim.chmod(0o700)
    core = None
    client = None

    def tmux(*argv):
        return subprocess.run(['/usr/bin/tmux', '-S', tmux_socket, '-f', '/dev/null', *argv],
                              env=env, capture_output=True, text=True, timeout=10)

    hc_binary = Path.home() / '.local/bin/herdr-core'

    def hc(*argv):
        return subprocess.run([str(hc_binary), *argv], env=env, capture_output=True, text=True, timeout=15)

    def start_backend():
        result = hc('server', 'start') if args.backend == 'herdr' else tmux('new-session', '-d', '-s', 'fixture', '/bin/sh')
        assert result.returncode == 0, result.stderr

    def stop_backend():
        if args.backend == 'herdr':
            hc('server', 'stop')
        else:
            tmux('kill-server')

    def wait(predicate, seconds=30):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            value = predicate()
            if value:
                return value
            time.sleep(.1)
        raise AssertionError('timed out; inspect ' + str(root))

    class Client:
        def __init__(self):
            self.socket = socket.socket(socket.AF_UNIX)
            self.socket.settimeout(40)
            self.socket.connect(endpoint)
            self.reader = self.socket.makefile('rb')
            self.seq = 0
            self.call('hello', {'client': 'tier1-restore-e2e', 'identity': {'kind': 'owner'}})

        def call(self, method, params=None):
            self.seq += 1
            self.socket.sendall((json.dumps({'jsonrpc': '2.0', 'id': self.seq, 'method': method,
                                            'params': params or {}}) + '\n').encode())
            while True:
                row = json.loads(self.reader.readline())
                if row.get('id') == self.seq:
                    if 'error' in row:
                        raise RuntimeError(row['error'])
                    return row['result']

        def command(self, name, **args):
            return self.call('command.invoke', {'name': name, 'args': args})

        def get(self, key):
            return (self.call('workspace.get', {'key': key}) or {}).get('value')

        def close(self):
            self.reader.close()
            self.socket.close()

    def start_core(label):
        nonlocal core, client
        with (root / (label + '.log')).open('w') as log:
            core = subprocess.Popen([str(target / 'vqro'), 'serve'], env=env, stdout=log,
                                    stderr=subprocess.STDOUT, start_new_session=True)
        wait(lambda: Path(endpoint).exists())
        client = Client()
        wait(lambda: {'tier1.claude', 'tier1.pi', 'coord.status', 'agent-restore.unpause'} <=
             {row['name'] for row in client.call('command.list')['commands']})
        wait(lambda: client.command('coord.status').get('state') == 'ready')

    def stop_core():
        nonlocal client
        client.call('core.shutdown')
        client.close()
        client = None
        core.wait(timeout=15)
        wait(lambda: not Path(endpoint).exists())

    def rows():
        path = root / 'native-launches.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    try:
        start_backend()
        start_core('core-initial')
        client.call('workspace.apply', {'ops': [
            {'op': 'set', 'key': 'extension/' + args.backend, 'value': {'kind': 'provider', 'argv':
                ([str(target / 'vqro-herdr'), '--hc', str(hc_binary), '--session', 'tier1-restore-test', '--name', 'herdr']
                 if args.backend == 'herdr' else [str(target / 'vqro-tmux'), '--tmux', '/usr/bin/tmux',
                                                '--tmux-socket', tmux_socket, '--name', 'tmux'])}},
            {'op': 'set', 'key': 'doc/settings/tier1', 'value': {
             'claude': [str(root / 'bin/claude')], 'pi': [str(root / 'bin/pi')],
             'hook': str(target / 'vqro-claude-hook')}}]})
        wait(lambda: client.call('workspace.snapshot')['providers'].get(args.backend, {}).get('synced'))
        # Explicit private-fixture owner grant, not an implicit production privilege.
        op = client.command('coord.inbox.window')['epoch'] + ':fixture-restore-rights'
        client.command('coord.grants', op=op, id='fixture-restore-rights', expect=0,
                       value={'who': 'extension:agent-restore', 'on': '*',
                              'can': ['pause']})
        original = {}
        for runtime in ('claude', 'pi'):
            launched = client.command('tier1.' + runtime, cwd=str(root / 'work'), account='normal')
            rid = launched['resource']
            view = 'term-' + rid
            wait(lambda: (client.get('doc/agent-restore/views/' + view) or {}).get('session', {}).get('id'))
            original[runtime] = {'resource': rid, 'view': view,
                                 'record': client.get('doc/agent-restore/views/' + view)}
        wait(lambda: len(rows()) == 2)
        stop_core()
        # Backend owns execution: stop ONLY this fixture's server while the core is absent.
        stop_backend()
        if args.backend == 'tmux':
            wait(lambda: tmux('list-sessions').returncode != 0)
        start_backend()
        start_core('core-restarted')
        if args.backend == 'tmux':
            for old in original.values():
                wait(lambda: client.get('doc/agent-restore/views/' + old['view']) is None)
                assert client.get('view/' + old['view'])['resource'] != old['resource']
            assert len(rows()) == 2, 'unknown shared-file evidence must not dispatch native resume'
            (root / 'result.json').write_text(json.dumps({'passed': True, 'scope': 'unknown-proof-shell',
                                                         'original': original, 'native': rows()}, indent=2))
            print('PASS private-core tier1 unknown-proof fallback: plain shells, zero native resumes')
            return
        wait(lambda: len(rows()) == 4, 60)
        def settled():
            for old in original.values():
                receipt = client.call('operational.get', {'domain': 'agent-restore',
                    'key': 'operational/agent-restore/' + old['view']})
                if ((receipt.get('entry') or {}).get('value') or {}).get('state') != 'resumed':
                    return False
            return True
        wait(settled)
        for runtime, old in original.items():
            view = old['view']
            wait(lambda: (client.get('view/' + view) or {}).get('resource') != old['resource'])
            record = client.get('doc/agent-restore/views/' + view)
            assert record['session']['id'] == old['record']['session']['id'], record
            assert record['cwd'] == str(root / 'work')
            declaration = client.get('doc/agents/terminals/' + record['resource'])
            artifacts = declaration.get('artifacts') or {}
            assert artifacts.get('launch') == declaration['launch'] and len(artifacts.get('bundle_sha256', '')) == 64, declaration
            bundle = root / 'state' / 'tier1' / 'bundles' / declaration['launch']
            import hashlib
            assert hashlib.sha256((bundle / 'manifest.json').read_bytes()).hexdigest() == artifacts['bundle_sha256']
            assert client.get('view/' + view)['kind'] == 'terminal'
            gate = client.command('coord.scope', action='inspect', scope='agent:' + record['resource'])
            assert gate['gates'][record['resource']]['open'] is False, gate
            assert gate['gates'][record['resource']]['reason'] == 'restart', gate
            assert client.get('doc/agents/grants/tier1-' + record['resource']) is None
            client.command('agent-restore.unpause', view=view)
            receive = client.get('doc/agents/grants/tier1-' + record['resource'])
            assert receive['who'] == record['principal'] and receive['can'] == ['receive'], receive
            opened = client.command('coord.scope', action='inspect', scope='agent:' + record['resource'])
            assert opened['gates'][record['resource']]['open'] is True, opened
        events = rows()
        for runtime in ('claude', 'pi'):
            native = [row for row in events if row['runtime'] == runtime]
            assert len(native) == 2 and native[0]['session'] == native[1]['session'], native
            resumed = native[1]['argv']
            flag = '--resume' if runtime == 'claude' else '--session'
            assert flag in resumed and native[1]['cwd'] == str(root / 'work'), native
        # Observe that the settled pass does not issue any further native launches.
        time.sleep(.5)
        assert len(rows()) == 4
        (root / 'result.json').write_text(json.dumps({'passed': True, 'original': original, 'native': rows()}, indent=2))
        print('PASS private-core tier1 restore: Claude + Pi, same panes/session/cwd, paused, no input/model')
    finally:
        if client:
            try:
                client.call('core.shutdown')
            except (OSError, RuntimeError):
                pass
            client.close()
        if core and core.poll() is None:
            try:
                core.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(core.pid, signal.SIGKILL)
                core.wait()
        stop_backend()


if __name__ == '__main__':
    main()
