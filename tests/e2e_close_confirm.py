#!/usr/bin/env python3
"""Real-core/PTY regression: render tab/pane close confirmations and click Stop/Keep.

Uses the existing private Pi E2E environment and private herdr-core/tmux, never live
sessions. OpenTUI optionally borrows a lockfile-matched dependency tree read-only.
Usage: e2e_close_confirm.py TARGET --client tui|opentui [--modules NODE_MODULES]
The nightly OpenTUI step passes --require-opentui: missing Bun/dependencies then FAIL rather than SKIP.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import time

from e2e_agent_stop import StopE2E, base, install_extensions, python
from opentui_runtime import find_bun


class CloseE2E(StopE2E):
    def stop_ui(self):
        try:
            super().stop_ui()
        finally:
            # Same private HOME/socket/executable guards as e2e_opentui.py:
            # Bun may survive PTY HUP after its vqro launcher exits.
            def ours(pid):
                try:
                    bun = getattr(self.args, 'bun', None)
                    if not bun or Path(f'/proc/{pid}/exe').resolve() != Path(bun).resolve():
                        return False
                    env = dict(item.split(b'=', 1) for item in Path(f'/proc/{pid}/environ').read_bytes().split(b'\0') if b'=' in item)
                    return (env.get(b'HOME') == self.env['HOME'].encode()
                            and env.get(b'VQRO_SOCKET') == self.env['VQRO_SOCKET'].encode())
                except OSError:
                    return False
            owned = [base.identity(int(pid)) for pid in os.listdir('/proc') if pid.isdigit() and ours(pid)]
            for sig in (signal.SIGTERM, signal.SIGKILL):
                for process in owned:
                    if base.live(process) and ours(process['pid']):
                        try:
                            os.kill(process['pid'], sig)
                        except ProcessLookupError:
                            pass
                end = time.monotonic() + 1
                while time.monotonic() < end and any(base.live(process) for process in owned):
                    time.sleep(.05)
            assert not any(base.live(process) for process in owned), 'private OpenTUI process survived cleanup'

    def start_client(self):
        argv = [str(self.args.vqro), 'tui']
        if self.args.client == 'opentui':
            source = base.REPO / 'extensions/clients/opentui'
            target = self.root / 'ext/clients/opentui'
            shutil.copytree(source, target, ignore=shutil.ignore_patterns('node_modules'))
            shutil.copyfile(source.parent / 'opentui.json', target.parent / 'opentui.json')
            (target / 'node_modules').symlink_to(self.args.modules)
            (self.root / 'empty/bun').symlink_to(self.args.bun)
            argv = [str(self.args.vqro), 'ui', 'opentui']
        self.ui('new-session', '-d', '-s', 'ui', '-x', '150', '-y', '36',
                '/usr/bin/env', '-i', *[k + '=' + v for k, v in self.env.items()], *argv)
        self.ui_running = True
        self.ui_frame('initial', 'vqro')
        client = self.wait(lambda: next((row for row in self.call('client.list')['clients']
                           if row.get('client') == self.args.client), None), 'actual client hello')
        owner = self.call('workspace.get', {'key': 'doc/principals/owner'})['value']
        assert 'VQRO_PRINCIPAL' not in self.env, 'this client proves the default owner hello route'
        assert client.get('actor') == owner, ('actual client did not bind the private owner', client, owner)
        self.log.append({'actual_client': client, 'private_owner': owner, 'default_owner_client': True})

    def click(self, screen, label):
        lines = screen.splitlines()
        row = next(i for i, line in enumerate(lines) if label in line)
        column = lines[row].index(label) + 2
        self.ui('send-keys', '-t', 'ui:0.0', '-l',
                f'\x1b[<0;{column};{row+1}M\x1b[<0;{column};{row+1}m')

    def shown(self, view):
        return view in json.dumps(self.layout()[2])

    def ordinary_close(self, command, keep):
        spawned = self.call('resource.spawn', {'argv': ['/usr/bin/sleep', '600'], 'name': 'close-control'})
        rid = spawned['resource']['id']
        self.call('command.invoke', {'name': 'tabs.show', 'args': {'resource': rid}})
        self.wait(lambda: self.shown('term-' + rid), 'control tab shown')
        self.ui_frame(f'{command}-{keep}-control', 'close-control')
        self.ui_command(command, 'Close a tab' if command == 'tabs.close' else 'Close a pane')
        stop_label = 'Close and stop it'
        keep_label = 'Keep it running, close the tab' if command == 'tabs.close' else 'Keep it running, close the pane'
        frame = self.ui_frame(f'{command}-{keep}-confirmation', stop_label, keep_label)
        assert self.resource(rid)['state'] == 'live', 'opening the popup must not stop the program'
        self.ui('send-keys', '-t', 'ui:0.0', 'Enter')
        self.wait(lambda: stop_label not in self.ui('capture-pane', '-p', '-t', 'ui:0.0'),
                  'fresh confirmation Enter dismisses the popup')
        assert self.shown('term-' + rid), 'fresh confirmation Enter removed the tab/pane'
        assert self.resource(rid)['state'] == 'live', 'fresh confirmation Enter stopped the program'
        self.log.append({'fresh_enter': 'PASS', 'client': self.args.client,
                         'command': command, 'resource': rid, 'effect': 'cancel only'})
        self.ui_command(command, 'Close a tab' if command == 'tabs.close' else 'Close a pane')
        frame = self.ui_frame(f'{command}-{keep}-reopened', stop_label, keep_label)
        self.click(frame, keep_label if keep else stop_label)
        self.wait(lambda: not self.shown('term-' + rid), 'clicked confirmation removes view')
        if keep:
            assert self.resource(rid)['state'] == 'live', 'Keep killed its program'
        else:
            self.wait(lambda: self.resource(rid)['state'] == 'finished', 'Stop ends its program')
        assert self.shown(self.sentinel), 'unrelated tab was removed'
        self.log.append({'close_control': 'PASS', 'client': self.args.client, 'command': command,
                         'choice': 'keep' if keep else 'stop', 'resource': rid})
        if keep:
            self.call('resource.kill', {'resource': rid})  # owned fixture cleanup only

    def bridge_close(self):
        native = [python(), str(base.REPO / 'tests/fixtures/fake_pi.py'), '--bridge-e2e',
                  '--trace-file', str(self.root / 'native.jsonl'), '--timing-file', str(self.root / 'timing.jsonl')]
        self.call('workspace.apply', {'ops': [{'op': 'set', 'key': 'doc/settings/pi', 'value': {
            'runtimes': [{'name': 'fake', 'argv': native,
                          'bridge_argv': [python(), '-I', str(self.root / 'ext/pi_bridge/python_launch.py')]}]}}]})
        made = self.call('command.invoke', {'name': 'pi.new', 'args': {'runtime': 'fake', 'cwd': str(self.root / 'work')}})
        assert made.get('agent'), ('private launch did not produce an agent; never retry', made)
        rid, host = made['agent'], made['host']
        native_pid = json.loads((self.root / 'native.jsonl').read_text().splitlines()[0])['pid']
        for command in ('tabs.close', 'panes.close'):
            self.call('command.invoke', {'name': 'agents.pane', 'args': {'resource': rid, 'value': 'bridge'}})
            self.ui_frame(command + '-bridge', 'bridge')
            self.ui_command(command, 'Close a tab' if command == 'tabs.close' else 'Close a pane')
            self.wait(lambda: not self.shown('term-' + host), 'bridge close hides without a confirmation')
            assert self.resource(host)['state'] == 'live'
            assert self.resource(rid)['available'] and self.shown('agents-' + rid)
            assert Path('/proc', str(native_pid)).exists(), 'native Pi exited'
            assert self.shown(self.sentinel)
        self.log.append({'bridge_close': 'PASS', 'client': self.args.client,
                         'agent': rid, 'host': host, 'native_pid_survived': native_pid})
        # Exercise the real default-owner client callback, not an owner-labelled CLI.
        self.call('command.invoke', {'name': 'tabs.show', 'args': {'view': 'agents-' + rid, 'title': 'Owner stop fixture'}})
        self.ui_frame('owner-agent-card', 'Pi ' + rid)
        self.ui_command('agents.stop', 'Stop an agent')
        popup = self.wait(lambda: self.snapshot()['live'].get('agents-stop-' + rid), 'actual owner Stop popup')
        action = next(row for row in popup['items'] if row.get('command') == 'agents.stop')
        frame = self.ui_frame('owner-agent-stop-confirmation', action['text'])
        assert Path('/proc', str(native_pid)).exists(), 'consent popup stopped the synthetic native'
        self.click(frame, action['text'])
        self.wait(lambda: self.resource(host) and self.resource(host)['state'] == 'finished', 'owner client stop ends host')
        self.wait(lambda: not Path('/proc', str(native_pid)).exists(), 'owner client stop reaps synthetic native')
        assert self.shown(self.sentinel), 'owner stop removed unrelated sentinel'
        self.log.append({'owner_agent_stop': 'PASS', 'client': self.args.client, 'agent': rid,
                         'host': host, 'default_owner_hello': True, 'native_pid': native_pid})

    def run(self):
        started = self.hc('server', 'start')
        self.hc_process = base.identity(started['pid'])
        install_extensions(base.REPO / 'extensions', self.root / 'ext', defaults=False,
                           include=('*.py', 'pi_bridge/**', 'pi_accounts/**', 'tasking_tools/**'))
        self.start()
        self.call('workspace.apply', {'ops': [{'op': 'set', 'key': 'extension/' + name, 'value': {
            'enabled': True, 'argv': [python(), str(self.root / 'ext' / (name + '.py'))]}}
            for name in ('tabs', 'panes', 'agents', 'pi', 'sidebar')]})
        self.wait(self.extension_ready, 'commands')
        self.call('command.invoke', {'name': 'tabs.open'})
        self.sentinel = self.layout()[2]['tabs'][0]['node']['view']
        self.start_client()
        for command in ('tabs.close', 'panes.close'):
            for keep in (False, True):
                self.ordinary_close(command, keep)
        self.bridge_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', type=Path)
    parser.add_argument('--client', choices=('tui', 'opentui'), default='tui')
    parser.add_argument('--modules', type=Path)
    parser.add_argument('--require-opentui', action='store_true',
                        help='fail rather than skip when required OpenTUI runtime/dependencies are absent (full gate)')
    args = parser.parse_args()
    if sys.platform != 'linux' or not Path('/usr/bin/tmux').exists():
        print('SKIP close-confirm: Linux and tmux required')
        return 77
    if args.client == 'opentui':
        source = base.REPO / 'extensions/clients/opentui'
        args.modules = (args.modules or source / 'node_modules').resolve()
        args.bun = find_bun()
        if not args.bun or not (args.modules / '@opentui').is_dir():
            required = args.require_opentui
            print(('FAIL' if required else 'SKIP') + ' close-confirm OpenTUI: existing Bun/dependencies required; nothing installed')
            return 1 if required else 77
        for name in ('package.json', 'bun.lock'):
            if (source / name).read_bytes() != (args.modules.parent / name).read_bytes():
                raise RuntimeError('OpenTUI dependency tree does not match ' + name)
    (base.REPO / '.run').mkdir(exist_ok=True)
    args.isolated_root = Path(tempfile.mkdtemp(prefix='cc-', dir=base.REPO / '.run'))
    args.vqro = args.target.resolve() / 'debug/vqro'
    args.hc = Path.home() / '.local/bin/herdr-core'
    args.agents_extension, args.rust_bridge, args.with_coordination = True, False, False
    test = CloseE2E(args)
    print('private root:', args.isolated_root, flush=True)
    try:
        test.run()
    finally:
        try:
            test.cleanup()
        finally:
            (test.root / 'receipt.json').write_text(json.dumps(test.log, indent=2))
    print('PASS close confirmation Stop/Keep and bridge hide:', args.client)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
