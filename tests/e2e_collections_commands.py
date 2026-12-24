#!/usr/bin/env python3
"""Opt-in real-Pi collections create/remove/Undo proof using the landed MENU harness.

Reuses the landed e2e_agent_menu metadata-only real-Pi bootstrap and rendered-client
helpers. No native prompt/stop/forget operation; a live process is not claimed to
be an actively generating model turn. Collections use the existing non-ended guard.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback

from e2e_agent_menu import MenuProof, REPO, locate
from pi_provider_e2e import live
from python_interpreter import python


def cancelled_confirmation_target(screen, label, title):
    """Wait on rendered closure, never infer it from an unchanged workspace layout."""
    if title in screen or 'Programs keep running.' in screen:
        return None
    try:
        return locate(screen, label)
    except ValueError:
        return None


class CollectionsProof(MenuProof):
    def wait_cancel_closed(self):
        last = None
        def closed():
            nonlocal last
            last = self.screen()
            return cancelled_confirmation_target(last, 'R131 live child', self.confirmation_title)
        try:
            self.wait(closed, 'Cancel confirmation visibly closed and exactly one child target', timeout=12)
        except AssertionError:
            (self.root/'cancel-close-timeout.txt').write_text(last or '')
            (self.root/'cancel-close-timeout.ansi').write_text(self.ui('capture-pane', '-p', '-e', '-N', '-t', 'ui:0.0'))
            self.log.append({'cancel_close_timeout': last})
            raise
        screen = self.frame('cancel-closed-child-restored', 'R131 live child')
        assert cancelled_confirmation_target(screen, 'R131 live child', self.confirmation_title), screen

    def script(self, name, args):
        p = subprocess.run([str(self.args.vqro), 'run', '--json', name, json.dumps(args)],
                           env=self.env, cwd=self.root/'work', stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=20)
        self.log.append({'script': name, 'args': args, 'code': p.returncode, 'stderr': p.stderr})
        assert p.returncode == 0 and not p.stderr, p.stderr
        result = json.loads(p.stdout)
        assert not result.get('client', {}).get('popup'), result
        return result

    def layout(self):
        return self.call('workspace.get', {'key': 'layout/main'})

    def open_remove(self):
        marker = 'R131 live child'
        self.frame('running-child-before-menu', marker)
        x, y = locate(self.screen(), marker)
        self.keys(f'\x1b[<2;{x+1};{y+1}M\x1b[<2;{x+1};{y+1}m', literal=True)
        self.frame('remove-child-menu', 'Remove from collection…')
        self.click_label('Remove from collection…')
        self.frame('remove-confirmation-open', 'Cancel', 'Programs keep running', 'Remove from collection')
        candidates = [content for content in self.snapshot()['live'].values()
                      if content.get('title', '').startswith('Remove ')
                      and any(row.get('args', {}).get('entry_id') == self.entry_id
                              for row in content.get('items', []))]
        assert len(candidates) == 1, candidates
        content = candidates[0]
        self.confirmation_title = content['title']
        selectable = [row for row in content['items'] if row.get('command')]
        assert selectable[0]['args']['cancel'] is True
        assert content['items'][0]['focusable'] is False
        action = content['items'][-1]
        assert action['command'] == 'collections.remove'
        assert action['args']['entry_id'] == self.entry_id and action['args']['stack_id'] == self.stack_id
        assert action['args']['confirm'] is True and action['args']['bindings']
        self.log.append({'actual_remove_confirmation': content})

    def run_case(self):
        self.boot()
        self.set_entries({'extension/collections': {'enabled': True,
            'argv': [python(), str(self.root/'ext/agent_collections.py')]}})
        self.wait(lambda: {'collections.create', 'collections.rename', 'collections.remove'} <= {
            row['name'] for row in self.call('command.list')['commands'] if row.get('available')},
            'actual collections command declarations')
        assert live(self.native_identity) and live(self.bridge_identity)
        before_resource = copy.deepcopy(self.resource(self.rid))
        original = {'tabs': [{'title': 'Original agent', 'node': {'view': 'agents-' + self.rid}}], 'active': 0}
        self.set_entries({'layout/main': original})
        active = copy.deepcopy(self.snapshot()['entries']['workspace/active'])
        result = self.script('collections.create', {'layout': 'main', 'title': 'Workers', 'agents': [self.rid]})
        self.stack_id = result['stack_id']
        created = self.layout()['value']
        assert created['active'] == 0 and created['tabs'][0] == original['tabs'][0]
        assert self.snapshot()['entries']['workspace/active'] == active
        assert self.resource(self.rid)['id'] == before_resource['id'] and live(self.native_identity)
        stack = created['tabs'][1]['node']
        assert stack['id'] == self.stack_id and stack['tabs'][0]['node'] == {'view': 'agents-' + self.rid}
        self.entry_id = stack['tabs'][0]['id']
        renamed = self.script('collections.rename', {'stack_id': self.stack_id, 'title': 'Review'})
        assert renamed['state'] == 'renamed'
        assert self.layout()['value']['tabs'][1]['title'] == 'Review'
        assert self.layout()['value']['tabs'][1]['node']['title'] == 'Review'
        # Explicit fixture navigation only AFTER testing create's unchanged selection.
        shown = self.layout()['value']
        shown['active'] = 1
        shown['tabs'][1]['node']['tabs'][0]['title'] = 'R131 live child'
        self.set_entries({'layout/main': shown})
        before_remove = copy.deepcopy(self.layout()['value'])
        renamed_frame = self.frame('rename-tab-and-stack', 'Review', 'R131 live child')
        assert renamed_frame.count('Review') >= 2 and 'Workers' not in renamed_frame, renamed_frame
        self.open_remove()
        for width in (80, 40):
            self.ui('resize-window', '-t', 'ui', '-x', str(width), '-y', '35')
            self.frame(f'remove-confirmation-rust-{width}', 'Cancel', 'Programs keep running', 'Remove from collection')
        self.click_label('Cancel')
        self.wait_cancel_closed()
        assert self.layout()['value'] == before_remove
        assert live(self.native_identity) and live(self.bridge_identity)
        self.open_remove()
        start = max(row['id'] for row in self.call('workspace.history', {'limit': 100})['txns'])
        # The published confirmation has Cancel first and Remove as its last action.
        self.keys('End', 'Enter')
        def removed():
            value = self.layout()['value']
            node = value['tabs'][1]['node']
            return value if not any(child['id'] == self.entry_id for child in node['tabs']) else None
        after = self.wait(removed, 'exact collection child removed')
        assert after['tabs'][1]['node']['tabs'][0]['node'] == {'view': 'tabs-empty'}
        assert self.call('workspace.get', {'key': 'view/agents-' + self.rid})
        assert self.resource(self.rid).get('available') is True
        assert live(self.native_identity) and live(self.bridge_identity)
        txns = [row for row in self.call('workspace.history', {'limit': 100})['txns']
                if row['id'] > start and row.get('note', '').startswith('collections: remove occurrence only')]
        assert len(txns) == 1, txns
        self.call('workspace.revert', {'txn': txns[0]['id']})
        self.wait(lambda: self.layout()['value'] == before_remove, 'public Undo restores exact occurrence')
        self.frame('remove-undo-restored-child', 'R131 live child')
        assert live(self.native_identity) and live(self.bridge_identity)
        assert not any(row.get('type') in ('agent_start', 'before_provider_request') for row in self.guard_events())
        self.log.append({'real_pi_create_remove_undo': 'PASS', 'native_identity': self.native_identity,
                         'native_lifecycle': self.resource(self.rid).get('data', {}).get('agent', {}).get('lifecycle'),
                         'model_requests': 0, 'native_send_stop_forget_executed': False})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true', required=True)
    parser.add_argument('--vqro', type=Path, required=True)
    parser.add_argument('--hc', type=Path, required=True)
    parser.add_argument('--pi-package', type=Path, required=True)
    parser.add_argument('--scratch-parent', type=Path, required=True)
    parser.add_argument('--inside', type=Path)
    parser.add_argument('--parent-net')
    args = parser.parse_args()
    if args.inside is None:
        args.scratch_parent.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix='c-', dir=args.scratch_parent)); root.chmod(0o700)
        (root/'.private-e2e').touch()
        command = ['/usr/bin/unshare', '-Urn', python(), str(Path(__file__).resolve()), '--run',
                   '--vqro', str(args.vqro.resolve()), '--hc', str(args.hc.resolve()),
                   '--pi-package', str(args.pi_package.resolve()), '--scratch-parent', str(args.scratch_parent),
                   '--inside', str(root), '--parent-net', os.readlink('/proc/self/ns/net')]
        p = subprocess.run(command, cwd=root, env={'HOME': str(root/'home'), 'PATH': '/usr/bin:/bin',
                           'LANG': 'C.UTF-8'}, timeout=300)
        print(json.dumps({'code': p.returncode, 'receipt': str(root/'receipt.json')}), flush=True)
        raise SystemExit(p.returncode)
    assert (args.inside/'.private-e2e').is_file()
    args.isolated_root = args.inside
    args.agents_extension = args.rust_bridge = True
    args.with_coordination = False
    proof = CollectionsProof(args)
    receipt = {'result': 'FAIL', 'cleanup': 'FAIL', 'scope': 'real live Pi, create/rename/remove-only/Undo, Rust80/40',
               'source': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip(),
               'binary_sha256': hashlib.sha256(args.vqro.read_bytes()).hexdigest()}
    try:
        proof.run_case(); receipt['result'] = 'PASS'
    except BaseException:
        receipt['error'] = traceback.format_exc(); traceback.print_exc()
    finally:
        try: proof.cleanup(); receipt['cleanup'] = 'PASS'
        except BaseException: receipt['cleanup_error'] = traceback.format_exc()
        receipt['log'] = proof.log
        (proof.root/'receipt.json').write_text(json.dumps(receipt, indent=2)+'\n')
    raise SystemExit(0 if receipt['result'] == receipt['cleanup'] == 'PASS' else 1)


if __name__ == '__main__':
    main()
