"""Opt-in private E2E: Stop agent, prompt removal of dead agents, unknown agents kept until Forget,
closing the last tab or only pane.

python3 tests/e2e_agent_stop.py --run --vqro /absolute/vqro --hc /absolute/herdr-core
Reuses tests/pi_provider_e2e.py isolation: new user/network namespace, empty PATH, private HOME, state,
sockets and herdr-core. Fake Pi and a fake non-Pi provider only; no model calls. Retention runs with a
short grace (GRACE seconds): a stopped agent must go well inside it, an unknown one must outlive it.
"""

import sys
if __name__ == "__main__" and sys.platform != "linux":
    print("SKIP e2e_agent_stop: requires Linux /proc and namespace/process probes")
    raise SystemExit(77)

from python_interpreter import python
from extension_layout import install_extensions
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pi_provider_e2e as base  # noqa: E402

REPO = base.REPO
GRACE = 6.0


def tabs_path(node, path=()):
    """Path to the first tab group (the layout's main tabs), as clients send it in tab context."""
    if 'tabs' in node:
        return list(path)
    for i, child in enumerate(node.get('children', [])):
        found = tabs_path(child, path+(i,))
        if found is not None:
            return found
    return None


def node_at(node, path):
    for i in path:
        node = node['children'][i] if 'children' in node else node['tabs'][i]['node']
    return node


class StopE2E(base.E2E):
    def interactive(self, name, args, allow_error=False):
        """Interaction selects consent UX, never caller identity or permission."""
        return self.command([str(self.args.vqro), 'call', '--legacy-interaction', 'command.invoke',
                             json.dumps({'name': name, 'args': args})], allow_error=allow_error)

    def act_as_private_owner(self):
        owner = self.call('workspace.get', {'key': 'doc/principals/owner'})['value']
        assert isinstance(owner, str) and owner not in ('', 'undeclared'), owner
        self.env['VQRO_PRINCIPAL'] = owner
        self.log.append({'private_owner_selected': owner, 'source': 'actual private workspace owner entry'})

    def layout(self):
        snap = self.snapshot()
        name = snap['entries']['workspace/active']['value']['layout']
        entry = snap['entries']['layout/'+name]
        return name, entry['version'], entry['value']

    def run(self):
        started = self.hc('server', 'start')
        self.hc_process = base.identity(started['pid'])
        install_extensions(REPO / 'extensions', self.root / 'ext', defaults=False,
                           include=('*.py', 'pi_bridge/**', 'pi_accounts/**', 'tasking_tools/**'))
        self.start()
        self.act_as_private_owner()
        native = [python(), str(REPO/'tests/fixtures/fake_pi.py'), '--bridge-e2e',
                  '--trace-file', str(self.root/'native.jsonl'), '--timing-file', str(self.root/'timing.jsonl')]
        # Retention/confirmation coverage uses the explicit legacy fixture; the Rust-default
        # profile and v0 stop receipt are exercised separately by pi_provider_e2e.py --rust-bridge.
        ops = [{'op': 'set', 'key': 'doc/settings/pi', 'value': {'runtimes': [{'name': 'fake', 'argv': native,
            'bridge_argv': [python(), '-I', str(self.root/'ext/pi_bridge/python_launch.py')]}]}}]
        argv = {name: [python(), str(self.root/'ext'/(name+'.py'))] for name in ('tabs', 'panes', 'agents', 'pi', 'sidebar', 'retention')}
        argv['retention'] += ['--grace', str(GRACE)]
        ops += [{'op': 'set', 'key': 'extension/'+name, 'value': {'enabled': True, 'argv': value}} for name, value in argv.items()]
        self.call('workspace.apply', {'ops': ops, 'note': 'Private stop/last-tab E2E'})
        names = {'pi.new', 'agents.stop', 'tabs.close', 'panes.close', 'sidebar.show'}
        self.wait(lambda: names <= {c['name'] for c in self.call('command.list')['commands'] if c.get('available')}, 'commands')
        identity = self.call('command.invoke', {'name': 'agents.context', 'args': {}})['identity']
        assert all(identity.get(key) == self.env['VQRO_PRINCIPAL'] for key in ('principal', 'actor', 'initiator')), identity
        self.log.append({'stop_owner_callback': identity})
        self.stop_agent()
        self.owner_cli_hint()
        self.unexplained_disconnect()
        self.close_last()

    def stop_agent(self):
        created = self.call('command.invoke', {'name': 'pi.new', 'args': {'runtime': 'fake', 'cwd': str(self.root/'work')}})
        assert created.get('agent'), ('private launch did not produce an agent; never retry', created)
        rid, host = created['agent'], created['host']
        backend_ref = self.resource(host)['backend_ref']
        terminal = self.hc('get', backend_ref)
        bridge = base.identity(terminal['pid'])
        self.tracked.append(bridge)
        # The unbound CLI remains refused; the following deliberate owner action is separate.
        owner = self.env.pop('VQRO_PRINCIPAL')
        try:
            refused = self.interactive('agents.stop', {'resource': rid}, allow_error=True)
            assert refused.returncode and 'not_authorized' in refused.stderr + refused.stdout, refused
            assert self.resource(host)['state'] == 'live' and base.live(bridge), 'unbound refusal stopped a fixture'
            assert 'agents-stop-' + rid not in self.snapshot()['live'], 'unbound caller got a consent popup'
            self.log.append({'unbound_stop_denied': True, 'native_effect': False})
        finally:
            self.env['VQRO_PRINCIPAL'] = owner
        # This fixture deliberately inspects consent before executing its observed action.
        asked = self.interactive('agents.stop', {'context': {'view': 'agents-'+rid}})
        assert asked['client']['popup']['view'] == 'agents-stop-'+rid, asked
        assert self.resource(host)['state'] == 'live' and base.live(bridge), 'asking must not kill'
        popup = self.snapshot()['live']['agents-stop-'+rid]
        assert 'terminal '+host in json.dumps(popup), popup
        confirm = next(row for row in popup['items'] if row.get('command') == 'agents.stop')
        start = time.monotonic()
        result = self.call('command.invoke', {'name': 'agents.stop', 'args': confirm['args']})
        assert result['outcome'] in ('accepted', 'observed'), result
        self.wait(lambda: self.resource(rid) is None, 'stopped agent removed', timeout=GRACE-1)
        removed = time.monotonic()-start
        self.wait(lambda: not base.live(bridge), 'bridge process ended')
        assert self.wait(lambda: self.hc('get', backend_ref)['state'] == 'finished', 'host terminal finished')
        self.log.append({'stop_agent': 'PASS', 'agent': rid, 'host': host, 'kill_outcome': result['outcome'],
                         'removed_after_s': round(removed, 2), 'grace_s': GRACE})

    def owner_cli_hint(self):
        # A separate synthetic agent on the production-default Rust bridge proves the
        # exact offered auto command, once. The legacy Python fixture above stays unchanged.
        bridge_program = self.args.vqro.parent/'vqro-bridge-pi'
        assert bridge_program.is_file(), bridge_program
        (self.root/'empty/vqro-bridge-pi').symlink_to(bridge_program)
        settings = self.call('workspace.get', {'key': 'doc/settings/pi'})['value']
        runtime = dict(settings['runtimes'][0], name='fake-owner-cli')
        runtime.pop('bridge_argv', None)
        settings = dict(settings, runtimes=[*settings['runtimes'], runtime])
        self.call('workspace.apply', {'ops': [{'op': 'set', 'key': 'doc/settings/pi', 'value': settings}],
                                      'note': 'Private fake-native owner CLI command proof'})
        created = self.call('command.invoke', {'name': 'pi.new', 'args': {'runtime': 'fake-owner-cli', 'cwd': str(self.root/'work')}})
        assert created.get('agent'), ('private hint fixture did not start; never retry', created)
        rid, host = created['agent'], created['host']
        terminal = self.hc('get', self.resource(host)['backend_ref'])
        bridge = base.identity(terminal['pid'])
        self.tracked.append(bridge)
        owner = self.env.pop('VQRO_PRINCIPAL')
        try:
            refused = self.interactive('agents.stop', {'resource': rid}, allow_error=True)
            assert refused.returncode and 'not_authorized' in refused.stderr, refused
            next_lines = [line.removeprefix('next: ') for line in refused.stderr.splitlines()
                          if line.startswith('next: ')]
            assert len(next_lines) == 1, refused
            command = next_lines[0]
            assert command.startswith('VQRO_PRINCIPAL="$(vqro call workspace.get '), command
            assert '(not_authorized)' not in command, 'RPC classification must not contaminate the command'
            assert 'VQRO_PRINCIPAL="' + owner + '"' not in command, 'hint exposed a literal owner value'
            assert self.resource(host)['state'] == 'live' and base.live(bridge), 'refusal stopped fixture'
            assert 'agents-stop-' + rid not in self.snapshot()['live'], 'refusal published consent'
            # Reuse the base fixture's Python allowlist; add only the deliberately tested CLI.
            assert (self.root/'empty/python3').resolve() == Path(python()).resolve()
            (self.root/'empty/vqro').symlink_to(self.args.vqro)
            result = self.command(['/bin/sh', '-c', command])
            assert result['outcome'] in ('accepted', 'observed'), result
            self.wait(lambda: self.resource(host) and self.resource(host)['state'] == 'finished', 'offered owner command stops host')
            self.wait(lambda: not base.live(bridge), 'offered owner command ends bridge')
            self.log.append({'owner_cli_hint': 'PASS', 'agent': rid, 'host': host,
                             'exact_offered_command': command, 'executions': 1, 'model_calls': 0})
        finally:
            self.env['VQRO_PRINCIPAL'] = owner

    def unexplained_disconnect(self):
        self.call('workspace.apply', {'ops': [{'op': 'set', 'key': 'extension/other-agent', 'value': {'enabled': True,
            'argv': [python(), str(REPO/'tests/fixtures/other_agent.py')]}}], 'note': 'Hostless provider fixture'})
        other = self.wait(lambda: next((r for r in self.snapshot()['resources'] if r.get('provider') == 'other-agent' and r.get('available')), None), 'other agent')
        rid = other['id']
        refused = self.call('command.invoke', {'name': 'agents.stop', 'args': {'resource': rid}}, allow_error=True)
        assert refused.returncode and "can't be stopped from vqro" in refused.stdout+refused.stderr, refused
        connected = self.call('command.invoke', {'name': 'agents.forget', 'args': {'resource': rid}}, allow_error=True)
        assert connected.returncode and 'is connected' in connected.stdout+connected.stderr, connected
        self.call('command.invoke', {'name': 'vqro.extension.disable', 'args': {'name': 'other-agent'}})
        start = time.monotonic()
        self.wait(lambda: self.resource(rid) and not self.resource(rid).get('available'), 'other agent disconnected')
        self.wait(lambda: 'state unknown since' in json.dumps(self.snapshot()['live'].get('agents-'+rid, {})) or None, 'panel: unknown since')
        def sidebar_badge():
            rows, stack = [], list(self.snapshot()['live'].get('sidebar', {}).get('items', []))
            while stack:
                row = stack.pop()
                rows.append(row)
                stack.extend(row.get('children', []))
            row = next((row for row in rows if row.get('args', {}).get('resource') == rid), None)
            return row and any(b['text'].startswith('unknown since') for b in row.get('badges', [])) and row
        row = self.wait(sidebar_badge, 'sidebar: unknown since')
        assert any(item.get('command') == 'agents.forget' for item in row['menu']), row
        # Retention's grace (GRACE) no longer forgets agents by time: still here well after it.
        time.sleep(max(0, GRACE+2-(time.monotonic()-start)))
        assert self.resource(rid) is not None, 'unexplained disconnect must not be forgotten by time'
        forgot = time.monotonic()
        result = self.call('command.invoke', {'name': 'agents.forget', 'args': {'resource': rid}})
        assert result['outcome'] == 'observed', result
        self.wait(lambda: self.resource(rid) is None, 'explicit Forget removes it', timeout=3)
        self.log.append({'unexplained_disconnect': 'PASS', 'agent': rid, 'kept_for_s': round(forgot-start, 2),
                         'grace_s': GRACE, 'explicit_forget_s': round(time.monotonic()-forgot, 2)})

    def close_last(self):
        name, _, root = self.layout()
        path = tabs_path(root)
        assert path is not None, root
        before = {r['id'] for r in self.snapshot()['resources'] if r['kind'] == 'terminal' and r['state'] == 'live'}
        closed = 0
        while True:
            name, version, root = self.layout()
            tabs = node_at(root, path)['tabs']
            last = len(tabs) == 1
            # Main's chooser-free keep behavior also replaces the last tab with a shell;
            # prove that this remains an ordinary non-TTY script call, without a legacy flag.
            selection = {'keep': True, 'context': {
                'layout': name, 'layout_version': version, 'tab_path': path, 'tab_index': 0}}
            self.call('command.invoke', {'name': 'tabs.close', 'args': selection})
            closed += 1
            if last:
                break
        name, version, root = self.layout()
        tabs = node_at(root, path)['tabs']
        assert len(tabs) == 1, tabs
        view = tabs[0]['node'].get('view', '')
        value = self.snapshot()['entries']['view/'+view]['value']
        shell = self.resource(value['resource'])
        assert value['kind'] == 'terminal' and shell['state'] == 'live' and shell['id'] not in before, (value, shell)
        still = {r['id'] for r in self.snapshot()['resources'] if r['kind'] == 'terminal' and r['state'] == 'live'}
        assert before <= still, 'closing tabs with keep killed a program'
        # The only pane of the last tab, closed the default way (batch 6): its plain shell stops without asking, and
        # the tabs extension marking the tab ended meanwhile does not make the close conflict.
        reply = self.call('command.invoke', {'name': 'panes.close', 'args': {'context': {
            'layout': name, 'layout_version': version, 'path': path+[0], 'view': view}}})
        assert 'popup' not in ((reply or {}).get('client') or {}), reply
        name, version, root = self.layout()
        tabs = node_at(root, path)['tabs']
        assert len(tabs) == 1 and tabs[0]['node'].get('view') not in (None, view), tabs
        self.wait(lambda: self.resource(shell['id']) is None or self.resource(shell['id'])['state'] != 'live', 'closing stopped the shell')
        self.log.append({'close_last': 'PASS', 'tabs_closed': closed, 'replacement': shell['id'],
                         'pane_replacement': tabs[0]['node']['view']})


def main():
    if sys.platform != "linux":
        print("SKIP e2e_agent_stop: requires Linux /proc and namespace/process probes")
        raise SystemExit(77)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--vqro', type=Path, default=Path(os.environ.get('CARGO_TARGET_DIR') or REPO / 'target') / 'debug/vqro')
    parser.add_argument('--hc', type=Path, default=Path(shutil.which('herdr-core') or 'herdr-core').resolve())
    parser.add_argument('--scratch-parent', type=Path, default=REPO / '.run')
    parser.add_argument('--isolated-root', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--parent-net', help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.agents_extension, args.agents_ui, args.real_pi_metadata = True, False, False
    args.probe_terminal_invoke, args.large_workspace, args.bridge_program = False, False, None
    if not args.isolated_root:
        if not args.run:
            parser.error('requires --run; never part of ordinary unit discovery')
        assert args.vqro.is_absolute() and args.hc.is_absolute()
        args.scratch_parent.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix='es-', dir=args.scratch_parent))
        (root/'.private-e2e').touch()
        (root/'home').mkdir()
        command = ['/usr/bin/unshare', '-Urn', python(), str(Path(__file__).resolve()), '--run',
                   '--vqro', str(args.vqro), '--hc', str(args.hc), '--isolated-root', str(root),
                   '--parent-net', os.readlink('/proc/self/ns/net')]
        result = subprocess.run(command, cwd=root, env={'HOME': str(root/'home'), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
        print(json.dumps({'code': result.returncode, 'receipt': str(root/'receipt.json')}), flush=True)
        raise SystemExit(result.returncode)
    assert (args.isolated_root/'.private-e2e').is_file()
    assert args.parent_net != os.readlink('/proc/self/ns/net')
    assert not any(k.startswith('HERDR_') for k in os.environ)
    test, failed = StopE2E(args), False
    try:
        test.run()
    except BaseException:
        failed = True
        test.log.append({'failure': traceback.format_exc()})
        traceback.print_exc()
    finally:
        try:
            test.cleanup()
        except BaseException:
            failed = True
            test.log.append({'cleanup_failure': traceback.format_exc()})
            traceback.print_exc()
        (test.root/'receipt.json').write_text(json.dumps({'environment': test.env,
            'network_namespace': os.readlink('/proc/self/ns/net'), 'log': test.log}, indent=2)+'\n')
    raise SystemExit(1 if failed else 0)


if __name__ == '__main__':
    main()
