#!/usr/bin/env python3
"""Private core restart: paused bindings lose live cards, not their honest fallback.

Uses only synthetic facts and an explicitly supplied binary. No backend or agent runtime.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from e2e_sidebar_scale import Client

REPO = Path(__file__).resolve().parents[1]


class Observer(Client):
    def __init__(self, endpoint):
        self.ready = False
        super().__init__(endpoint)

    def read(self):
        for wire in self.reader:
            row = json.loads(wire)
            with self.cv:
                if 'method' not in row:
                    self.replies[row['id']] = row
                elif row['method'] == 'event':
                    event = row['params']
                    if event['type'] == 'view.content':
                        self.view_event(event, len(wire))
                    if event['type'] == 'command' and event['data'].get('name') == 'agents.answer':
                        self.ready = event['data'].get('available') is not False
                self.cv.notify_all()


def run(binary, scratch):
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='af-', dir=scratch) as temporary:
        root = Path(temporary)
        for name in ('home', 'state', 'extensions', 'runtime'):
            (root / name).mkdir()
        socket = root / 'p.sock'
        assert len(os.fsencode(socket)) < 103
        env = {'HOME': str(root / 'home'), 'PATH': os.environ['PATH'],
               'XDG_RUNTIME_DIR': str(root / 'runtime'), 'HC_SOCKET': str(root / 'h.sock'),
               'HC_SESSION': 'agent-fallback-fixture', 'VQRO_HERDR': '["/bin/false"]',
               'VQRO_STATE_DIR': str(root / 'state'), 'VQRO_SOCKET': str(socket),
               'VQRO_EXTENSIONS_DIR': str(root / 'extensions')}
        process = None
        clients = []

        def start():
            child = subprocess.Popen([str(binary), 'serve', '--fake'], env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            # Core's listening line is the startup barrier; no retry/sleep loop.
            for line in child.stderr:
                if ' listening on ' in line:
                    return child
            raise AssertionError('private core exited before listening')

        try:
            process = start()
            owner = Client(str(socket))
            clients.append(owner)
            owner.call('workspace.apply', {'ops': [
                {'op': 'set', 'key': 'view/agents-r900', 'value': {
                    'kind': 'panel', 'owner': 'agents', 'resource': 'r901',
                    'agent_binding': True, 'publication_paused': True,
                    'items': [{'type': 'text', 'text': 'Agents extension is not running.'}]}},
                {'op': 'set', 'key': 'layout/fixture', 'value': {'view': 'agents-r900'}},
                # The live shape that crashed agents at start (92e72e15): agent-restore's persisted
                # pane menu for the paused view. The fallback reuses it as a clickable row.
                {'op': 'set', 'key': 'menu/agent-restore.unpause.agents-r900', 'value': {
                    'where': 'pane', 'when': {'view': 'agents-r900'},
                    'command': 'agent-restore.unpause', 'label': 'Unpause'}},
                {'op': 'set', 'key': 'extension/agents', 'value': {'enabled': False,
                    'argv': [sys.executable, str(REPO / 'extensions/agents.py')]}}]})
            owner.call('view.publish', {'view': 'agents-r900', 'content': {
                'items': [{'type': 'text', 'text': 'Previous publisher card'}]}})
            owner.call('core.shutdown')
            process.wait(timeout=10)
            for client in clients:
                client.close()
            clients.clear()
            process.stderr.close()
            process = start()
            owner = Observer(str(socket))
            clients.append(owner)
            snapshot = owner.call('workspace.snapshot')
            assert 'agents-r900' not in snapshot['live'], 'live content must not persist'
            owner.call('events.subscribe', {'types': ['command', 'view.content']})
            owner.call('command.invoke', {'name': 'vqro.extension.enable', 'args': {'name': 'agents'}})
            with owner.cv:
                assert owner.cv.wait_for(lambda: owner.ready, 30), 'agents command registration barrier'
            snapshot = owner.call('workspace.snapshot')
            entry = snapshot['entries']['view/agents-r900']['value']
            assert entry['resource'] == 'r901' and entry['publication_paused'] is True
            assert 'agents-r900' not in snapshot['live'], 'startup must not steal paused publication'
            assert entry['items'] == [{'type': 'text', 'text': 'This agent pane is paused.'},
                {'text': 'Unpause', 'command': 'agent-restore.unpause', 'args': {}}], entry['items']
            assert all(isinstance(item.get('text'), str) for item in entry['items']), entry['items']
            print('PASS: private core restart reconstructs paused fallback without unpausing or publishing')
        finally:
            if process is not None:
                if process.poll() is None and clients:
                    clients[0].call('core.shutdown')
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=10)
                process.stderr.close()
            for client in clients:
                client.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('scratch', type=Path)
    args = parser.parse_args()
    run(args.binary.resolve(), args.scratch.resolve())
