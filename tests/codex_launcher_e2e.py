#!/usr/bin/env python3
"""Private New Codex agent public-command E2E; fake native only, never auth/model APIs."""

import sys
if __name__ == "__main__" and sys.platform != "linux":
    print("SKIP codex_launcher_e2e: requires Linux /proc and namespace/process probes")
    raise SystemExit(77)

from python_interpreter import python
from extension_layout import install_extensions
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import uuid

from pi_provider_e2e import E2E, REPO, SandboxClient, identity, live


class CodexLaunch(E2E):
    def run(self):
        self.env['VQRO_PRINCIPAL'] = 'owner'  # configured human caller; launcher must not inherit it
        (self.root / 'empty/vqro-bridge-codex').symlink_to(self.args.bridge)
        install_extensions(REPO / 'extensions', self.root / 'ext', defaults=False,
                           include=('*.py', 'manifests/*.json', 'pi_bridge/**', 'pi_accounts/**', 'tasking_tools/**'))
        started = self.hc('server', 'start'); self.hc_process = identity(started['pid'])
        assert not self.hc('ls', '--all')['terminals']
        self.start()
        self.call('workspace.apply', {'ops': [{'op': 'set', 'key': 'extension/' + name,
            'value': {'enabled': True, 'kind': kind, 'argv': [python(), str(self.root / 'ext' / file)]}}
            for name, kind, file in [('tabs', 'interface', 'tabs.py'), ('agents', 'management', 'agents.py'),
                ('coord', 'management', 'coordination.py'), ('codex', 'runtime', 'codex.py')]], 'note': 'Private Codex launch fixture'})
        required = {'codex.new', 'coord.request_route', 'agents.show', 'agents.send', 'tabs.show'}
        self.wait(lambda: required <= {row['name'] for row in self.call('command.list')['commands'] if row.get('available')}, 'launcher/public UI commands')
        profile = self.root / 'profile'; (profile / 'home').mkdir(parents=True); (profile / 'config').mkdir()
        sentinel = self.root / 'home/.codex/untouched'
        sentinel.parent.mkdir(); sentinel.write_bytes(b'no launcher or adapter profile writes\n')
        before = {str(path): path.read_bytes() for path in sentinel.parent.iterdir()}
        created = []
        for mode in ('dedicated', 'default'):
            observation, ledger = self.root / (mode + '-environment.json'), self.root / (mode + '-native.jsonl')
            native = [python(), '-I', str(REPO / 'tests/fixtures/codex_launcher_native.py'),
                      '--observe', str(observation), '--ledger', str(ledger)]
            runtime = {'name': mode, 'argv': native}
            if mode == 'dedicated': runtime.update(home=str(profile / 'home'), codex_home=str(profile / 'config'))
            self.call('workspace.apply', {'ops': [{'op': 'set', 'key': 'doc/settings/codex', 'value': {'runtimes': [runtime]}}],
                                         'note': 'Private fake native profile selection'})
            launched = self.call('command.invoke', {'name': 'codex.new', 'args': {'runtime': mode, 'cwd': str(self.root / 'work')}})
            assert launched.get('agent') and launched['outcome'] == 'observed', launched
            assert launched['request_route'] == {'configured': 'human', 'route': 'human', 'confirmed': True}, launched
            assert launched['session'] == {'confirmed': True, 'created': True}, launched
            rid, host = launched['agent'], launched['host']
            resource = self.resource(rid)
            assert resource['host'] == host and resource['available'], resource
            # Generic resource.principal is the core's terminal-launch marker;
            # native endpoint identity is its public agent fact (coordination_requests.principal_for).
            assert resource['data']['agent'].get('principal') == launched['principal'] and launched['principal'].startswith('p:'), resource
            assert resource.get('principal') in (None, launched['principal']), resource
            route = self.call('command.invoke', {'name': 'coord.request_route', 'args': {'action': 'inspect', 'agent': rid}})
            assert route['configured'] == route['route'] == 'human', route
            snapshot = self.snapshot()
            assert snapshot['entries']['doc/agents/request-routes/' + rid]['value'] == {'route': 'human'}
            layouts = [row['value'] for key, row in snapshot['entries'].items() if key.startswith('layout/')]
            assert ('agents-' + rid) in json.dumps(layouts), layouts
            observed = json.loads(observation.read_text())
            assert not observed['bridge_token_present'] and not observed['principal_present'] and not observed['herdr_present'], observed
            assert observed['home'] == str(profile / 'home' if mode == 'dedicated' else self.root / 'home'), observed
            assert observed['codex_home'] == (str(profile / 'config') if mode == 'dedicated' else None), observed
            messages = [json.loads(line) for line in ledger.read_text().splitlines()]
            assert sum(row.get('method') == 'thread/start' for row in messages) == 1, messages
            assert not any(row.get('method') in ('turn/start', 'turn/steer') for row in messages), messages
            terminal = self.hc('get', self.resource(host)['backend_ref'])
            self.tracked.append(identity(terminal['pid'])); self.tracked.append(identity(observed['pid']))
            self.log.append({'codex_launch': mode, 'result': launched, 'resource': resource, 'route': route,
                             'native_environment': observed, 'startup_native_methods': [row.get('method') for row in messages]})
            created.append(launched)
        # A real configured SDK caller mapped to the first native endpoint chooses
        # coordinator initialization; role/title/body assertions are never supplied.
        parent = created[0]
        def coord(name, args):
            window = self.call('command.invoke', {'name': 'coord.inbox.window', 'args': {}})
            return self.call('command.invoke', {'name': 'coord.' + name,
                'args': {'op': window['epoch'] + ':codex-test:' + uuid.uuid4().hex, **args}})
        coord('membership.set', {'agent': parent['agent'], 'project': None, 'reports_to': None, 'expect': 0})
        coord('grants', {'id': 'codex-test-launch-standing', 'expect': 0,
            'value': {'who': parent['principal'], 'can': ['configure', 'membership', 'answer'], 'on': '*'}})
        observation = self.root / 'coordinator-environment.json'; ledger = self.root / 'coordinator-native.jsonl'
        native = [python(), '-I', str(REPO / 'tests/fixtures/codex_launcher_native.py'),
                  '--observe', str(observation), '--ledger', str(ledger)]
        self.call('workspace.apply', {'ops': [{'op': 'set', 'key': 'doc/settings/codex',
            'value': {'runtimes': [{'name': 'child', 'argv': native}]}}], 'note': 'Private caller-driven child fixture'})
        self.env['VQRO_PRINCIPAL'] = parent['principal']
        try:
            child = self.call('command.invoke', {'name': 'codex.new', 'args': {'runtime': 'child', 'cwd': str(self.root / 'work')}})
        finally:
            self.env['VQRO_PRINCIPAL'] = 'owner'
        assert child.get('agent') and child['request_route'] == {'configured': 'coordinator', 'route': 'coordinator', 'confirmed': True}, child
        inspected = self.call('command.invoke', {'name': 'coord.request_route', 'args': {'action': 'inspect', 'agent': child['agent']}})
        assert inspected['coordinator'] == parent['agent'] and inspected['human'] is False, inspected
        membership = self.snapshot()['entries']['doc/agents/members/' + child['agent']]['value']
        assert membership['reports_to'] == parent['agent'], membership
        resource = self.resource(child['agent']); observed = json.loads(observation.read_text())
        assert resource['data']['agent']['principal'] == child['principal'] and resource['host'] == child['host'], resource
        assert child['session']['confirmed'] is True and not observed['bridge_token_present'] and not observed['herdr_present'], child
        messages = [json.loads(line) for line in ledger.read_text().splitlines()]
        assert sum(row.get('method') == 'thread/start' for row in messages) == 1 and not any(row.get('method') == 'turn/start' for row in messages)
        terminal = self.hc('get', self.resource(child['host'])['backend_ref'])
        self.tracked.extend([identity(terminal['pid']), identity(observed['pid'])])
        self.log.append({'codex_launch': 'coordinator-child', 'actual_caller': parent['principal'], 'result': child,
                         'route': inspected, 'membership': membership, 'resource': resource, 'native_environment': observed})
        created.append(child)
        assert len({row['principal'] for row in created}) == len({row['host'] for row in created}) == 3
        assert len({row['agent'] for row in created}) == 3
        layouts = [row['value'] for key, row in self.snapshot()['entries'].items() if key.startswith('layout/')]
        for row in created: assert json.dumps(layouts).count('agents-' + row['agent'] + '"') == 1, layouts
        assert {str(path): path.read_bytes() for path in sentinel.parent.iterdir()} == before
        self.delayed_finish(parent)
        # Scripts choose an advertised mode up front: agents.prompt means start, which Codex
        # does not declare, so its interactive fallback would require a delivery-mode chooser.
        first = created[0]
        modes = self.resource(first['agent'])['data']['agent']['caps']['agent.send']['modes']
        assert 'admit' in modes and 'start' not in modes, modes
        assert not any(json.loads(line).get('method') == 'turn/start' for line in (self.root / 'dedicated-native.jsonl').read_text().splitlines())
        self.call('command.invoke', {'name': 'agents.send', 'args': {
            'resource': first['agent'], 'mode': 'admit', 'text': 'synthetic launcher hello'}})
        def prompted():
            rows = [json.loads(line) for line in (self.root / 'dedicated-native.jsonl').read_text().splitlines()]
            return rows if any(row.get('method') == 'turn/start' for row in rows) else None
        rows = self.wait(prompted, 'fake user prompt native admission')
        assert sum(row.get('method') == 'turn/start' for row in rows) == 1, rows
        prompt, = [row for row in rows if row.get('method') == 'turn/start']
        assert [block['text'] for block in prompt['params']['input']] == ['synthetic launcher hello'], prompt
        # An unbound SDK/CLI caller must still send, but with conservative attribution rather than owner bytes.
        self.env['VQRO_PRINCIPAL'] = 'p:unbound'
        try:
            self.call('command.invoke', {'name': 'agents.send', 'args': {'resource': first['agent'], 'mode': 'admit', 'text': 'synthetic unbound hello'}})
        finally:
            self.env['VQRO_PRINCIPAL'] = 'owner'
        def unbound_prompted():
            messages = [json.loads(line) for line in (self.root / 'dedicated-native.jsonl').read_text().splitlines()]
            return next((row for row in messages if row.get('method') == 'turn/start' and
                         any(block.get('text') == 'synthetic unbound hello' for block in row.get('params', {}).get('input', []))), None)
        unbound = self.wait(unbound_prompted, 'unknown-origin native admission')
        assert unbound['params']['input'][0]['text'] == 'Message from unknown sender (unverified)', unbound
        self.wait(lambda: 'synthetic launcher hello' in json.dumps(self.snapshot().get('live', {}).get('agents-' + first['agent'], {})),
                  'actual native assistant text in the agent pane')
        self.log.append({'fake_user_prompt': 'PASS', 'native_assistant_view': True, 'model_calls': 0, 'no_automatic_prompt': True,
                         'fresh_principals': True, 'new_tabs': True, 'human_routes': True,
                         'adapter_profile_writes': False, 'bridge_sha256': hashlib.sha256(self.args.bridge.read_bytes()).hexdigest()})

    LAUNCH_BUDGET_MS = 25000

    def delayed_finish(self, parent):
        """Late registration: deny an unrelated caller, then allow owner recovery.

        A 25 s callback budget minus the launcher's 10 s setup reserve keeps
        this controlled reply after the removed 12 s cutoff and inside the
        harness's existing 20 s call guard. The later registration observation
        has its own whole-phase bound equal to that command budget, not a fresh
        timeout per socket read. It never claims setup met the original deadline.
        A FIFO event, not a sleep or status poll, releases bridge registration.
        """
        gate = self.root / 'bridge-registration.fifo'
        os.mkfifo(gate, 0o600)
        observation, ledger = self.root / 'late-environment.json', self.root / 'late-native.jsonl'
        runtime = {'name': 'late', 'argv': [python(), '-I', str(REPO / 'tests/fixtures/codex_launcher_native.py'),
                   '--observe', str(observation), '--ledger', str(ledger)],
                   'bridge_argv': [python(), '-I', str(REPO / 'tests/fixtures/delayed_codex_bridge.py'),
                                   '--gate', str(gate), '--bridge', str(self.args.bridge)]}
        self.call('workspace.apply', {'ops': [{'op': 'set', 'key': 'doc/settings/codex',
                   'value': {'runtimes': [runtime]}}], 'note': 'Event-controlled late bridge fixture'})
        budget = self.LAUNCH_BUDGET_MS / 1000
        client = SandboxClient(self.env['VQRO_SOCKET'], self.root, timeout=budget)
        release = None
        try:
            client.step_deadline = time.monotonic() + budget
            client.call('hello', {'client': 'late-launch-event-fixture'})
            client.call('events.subscribe', {'types': ['resource', 'resource.removed']})
            del client.step_deadline
            self.env['VQRO_PRINCIPAL'] = parent['principal']
            launched = time.monotonic()
            try:
                starting = self.call('command.invoke', {'name': 'codex.new', 'deadline_ms': self.LAUNCH_BUDGET_MS,
                                     'args': {'runtime': 'late', 'cwd': str(self.root / 'work')}})
            finally:
                self.env['VQRO_PRINCIPAL'] = 'owner'
            host = starting['host']
            terminal = self.hc('get', self.resource(host)['backend_ref'])
            self.tracked.append(identity(terminal['pid']))
            assert starting.get('state') == 'starting' and starting.get('ready') is False, starting
            assert 'NOT set up yet' in starting['notice'] and 'agents.finish_launch' in starting['notice'], starting
            # Keep the byte available even if the fixture has not opened its end
            # yet. Neither opening the FIFO nor unrelated events can renew the bound.
            observing = time.monotonic()
            deadline = observing + budget
            release = os.open(gate, os.O_RDWR | os.O_NONBLOCK)
            os.write(release, b'x')
            while True:
                if time.monotonic() >= deadline:
                    raise TimeoutError('late agent registration observation deadline')
                message = client.next_event(deadline)
                event = message.get('params') or {}
                assert message.get('method') != 'missed', message
                resource = event.get('data') or {}
                if (event.get('type') == 'resource' and resource.get('kind') == 'agent'
                        and resource.get('host') == host and resource.get('available')):
                    now = time.monotonic()
                    self.log.append({'late_agent_observation': {
                        'late': True, 'launch_state': starting['state'], 'setup_confirmed': False,
                        'observed_ms': (now-launched)*1000, 'registration_wait_ms': (now-observing)*1000,
                        'observer_budget_ms': self.LAUNCH_BUDGET_MS,
                        'past_launch_deadline': now > launched+budget}})
                    break
        finally:
            if release is not None:
                os.close(release)
            client.close()
        rid = resource['id']
        snapshot = self.snapshot()
        assert 'doc/agents/request-routes/' + rid not in snapshot['entries'], snapshot['entries'].keys()
        assert resource['data']['agent'].get('session') is None, resource
        self.env['VQRO_PRINCIPAL'] = 'p:unrelated-finisher'
        try:
            denied = self.call('command.invoke', {'name': 'agents.finish_launch', 'args': starting['finish_launch']['args']}, allow_error=True)
        finally:
            self.env['VQRO_PRINCIPAL'] = 'owner'
        assert denied.returncode != 0 and 'forbidden' in denied.stdout + denied.stderr, (denied.stdout, denied.stderr)
        messages = [json.loads(line) for line in ledger.read_text().splitlines()]
        assert not any(row.get('method') in ('thread/start', 'turn/start', 'turn/steer') for row in messages), messages
        assert 'doc/agents/request-routes/' + rid not in self.snapshot()['entries']
        finished = self.call('command.invoke', {'name': 'agents.finish_launch', 'args': starting['finish_launch']['args']})
        route_version = self.snapshot()['entries']['doc/agents/request-routes/' + rid]['version']
        again = self.call('command.invoke', {'name': 'agents.finish_launch', 'args': {'host': host}})
        assert finished['agent'] == rid and finished['setup_confirmed'] is True, finished
        assert finished['request_route'] == {'configured': 'human', 'route': 'human', 'confirmed': True}, finished
        assert finished['session'] == {'confirmed': True, 'created': True}, finished
        assert again['state'] == 'already_set_up', again
        assert again['agent'] == finished['agent'] and again['host'] == finished['host'], again
        assert finished['finish_notice'] == {
            'state':'not_armed','recipient':'none','required':False,'observation':'launch_setup',
            'delivery_gate':{'state':'unknown'}}, finished
        assert again['finish_notice'] == finished['finish_notice'], again
        # The independent notice warning survives a cached setup-success read.
        assert again['notice'] == finished['notice'] and 'no finish notice will reach you' in again['notice'], again
        assert again['next'] == finished['next'], again
        assert again['next']['text'] == f'inspect notices for {rid}' and again['next']['text'] in again['notice'], again
        assert again['next']['argv'][:3] == ['vqro','run','agent-notices.status'], again
        assert len(again['next']['argv']) == 4 and json.loads(again['next']['argv'][3]) == {'agent':rid}, again
        snapshot = self.snapshot()
        assert snapshot['entries']['doc/agents/request-routes/' + rid]['version'] == route_version, snapshot['entries']
        assert 'doc/agents/members/' + rid not in snapshot['entries'], snapshot['entries']
        assert snapshot['entries']['doc/agent-restore/views/agents-' + rid]['value']['session']['id'], snapshot['entries']
        messages = [json.loads(line) for line in ledger.read_text().splitlines()]
        assert sum(row.get('method') == 'thread/start' for row in messages) == 1, messages
        assert not any(row.get('method') in ('turn/start', 'turn/steer') for row in messages), messages
        observed = json.loads(observation.read_text())
        self.tracked.append(identity(observed['pid']))
        self.log.append({'event_controlled_late_registration': True, 'starting': starting,
                         'launch_actual_caller': parent['principal'], 'unrelated_finish_denied': True,
                         'finish_actual_caller': 'owner', 'finished': finished, 'again': again,
                         'one_empty_session': True, 'no_prompt': True})


def main():
    if sys.platform != "linux":
        print("SKIP codex_launcher_e2e: requires Linux /proc and namespace/process probes")
        raise SystemExit(77)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true', required=True)
    target = Path(os.environ.get('CARGO_TARGET_DIR') or REPO / 'target') / 'debug'
    for key, default in (('vqro', target / 'vqro'), ('bridge', target / 'vqro-bridge-codex'),
                         ('hc', Path(shutil.which('herdr-core') or 'herdr-core').resolve())):
        parser.add_argument('--' + key, type=Path, default=default)
    parser.add_argument('--scratch-parent', type=Path, default=REPO / '.run')
    parser.add_argument('--isolated-root', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--parent-net', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.isolated_root is None:
        assert all(getattr(args, key).is_absolute() for key in ('vqro', 'bridge', 'hc'))
        args.scratch_parent.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix='cx-', dir=args.scratch_parent)); (root / '.private-e2e').touch()
        command = ['/usr/bin/unshare', '-Urnpmf', '--kill-child=KILL', '--mount-proc', python(), str(Path(__file__).resolve()),
                   '--run', '--vqro', str(args.vqro), '--bridge', str(args.bridge), '--hc', str(args.hc),
                   '--isolated-root', str(root), '--parent-net', os.readlink('/proc/self/ns/net')]
        code = subprocess.run(command, cwd=root, env={'HOME': str(root), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8',
                              'PYTHONDONTWRITEBYTECODE': '1'}, timeout=180).returncode
        print(json.dumps({'exit': code, 'receipt': str(root / 'receipt.json')}))
        return code
    assert (args.isolated_root / '.private-e2e').is_file() and args.parent_net != os.readlink('/proc/self/ns/net')
    assert not any(key.startswith('HERDR_') for key in os.environ)
    args.agents_extension = args.rust_bridge = True
    test, failed = CodexLaunch(args), False
    try: test.run()
    except BaseException:
        failed = True; test.log.append({'failure': traceback.format_exc()}); traceback.print_exc()
    finally:
        try: test.cleanup()
        except BaseException:
            failed = True; test.log.append({'cleanup_failure': traceback.format_exc()}); traceback.print_exc()
        (test.root / 'receipt.json').write_text(json.dumps({'fixture_native': True, 'model_calls': 0, 'failed': failed,
            'environment': test.env, 'log': test.log}, indent=2) + '\n')
    return int(failed)


if __name__ == '__main__': raise SystemExit(main())
