#!/usr/bin/env python3
"""Opt-in real Pi1.5.2 View/Dismiss proof; model-free private runtime only.

The refusal is captured on the real public agents.send path BEFORE send_mode.
Only insertion of that captured shape into the local ledger is replayed. This is
not evidence of a Pi-runtime rejection. No native effect is retried.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import traceback

from extension_layout import install_extensions
from pi_provider_e2e import E2E, identity, live
from python_interpreter import python
from testing_scratch import scratch_root
from agents import VIEW_PANE

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('agent_menu_probe', REPO / 'tests/fixtures/agent_menu_probe.py')
probe_contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe_contract)
PROVENANCE = probe_contract.PROVENANCE
TAIL = 'R132-TAIL-65536'


def wrapped_marker_visible(screen, marker):
    """Keep actual cell text; join adjacent rows after trimming only panel gutters."""
    return marker in ''.join(row.strip(' │┃') for row in screen.splitlines())


def menu_options_visible(screen, labels):
    """Require standalone bordered option rows, not values in the background gear."""
    return all(re.search(r'[│┃][ \t]*' + re.escape(label) + r'[ \t]*[│┃]', screen) for label in labels)


def native_boot(boots, children):
    """Same audit as the materialize proof; no dependency on that unmerged stream."""
    probes = [row for row in boots if row['argv'][-1] == '--version']
    rpc = [row for row in boots if row['argv'][-1] != '--version']
    assert len(rpc) == 1, (boots, children)
    argv = rpc[0]['argv']
    assert any(argv[index:index + 2] == ['--mode', 'rpc'] for index in range(len(argv) - 1)), rpc[0]
    assert str(rpc[0]['pid']) in children, (rpc[0], children)
    return rpc[0], probes


def product_manifest_guard(extensions):
    """Fixture commands must never enter the staged/default product package."""
    extensions = Path(extensions)
    files = sorted((extensions / 'manifests').glob('*.json'))
    if not any(path.name == 'agents.json' for path in files):
        raise ValueError('staged agents manifest is missing')
    for path in files:
        if 'agents.fixture_' in json.dumps(json.loads(path.read_text())):
            raise ValueError('private fixture command leaked into a product manifest')
    if any((extensions / name).exists() for name in ('agent_menu_probe.py', 'agents-menu-probe.py')):
        raise ValueError('private controller must remain outside installed extensions')
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


def full_body():
    prefix = 'R132A captured refusal '
    return prefix + 'X' * (65536 - len(prefix) - len(TAIL)) + TAIL


def refusal_request(rid, text):
    if not isinstance(rid, str) or not rid or not isinstance(text, str) or not 0 < len(text.encode()) <= 65536:
        raise ValueError('bounded body and exact resource required')
    return {'resource': rid, 'mode': 'start', 'text': text, 'caps_rev': -1}


def validate_guard(events, native_pid=None):
    if (not isinstance(events, list) or any(not isinstance(row, dict) for row in events)
            or sum(row.get('type') == 'guard_loaded' for row in events) != 1
            or any(row.get('type') in ('agent_start', 'before_provider_request') for row in events)):
        raise ValueError('model-free guard missing, restarted or invoked')
    if native_pid is not None and any(row.get('pid') != native_pid for row in events):
        raise ValueError('guard is not bound to the witnessed real RPC process')


def guard_source(log):
    return ("import fs from 'node:fs';export default pi=>{" +
            'const log=x=>fs.appendFileSync(' + json.dumps(str(log)) + ",JSON.stringify({...x,pid:process.pid})+'\\n');" +
            "log({type:'guard_loaded'});for(const type of ['agent_start','before_provider_request'])" +
            "pi.on(type,()=>{log({type});throw new Error('Model-free proof forbids '+type)});};\n")


def native_argv(wrapper, sessions):
    # The private model guard is an extension: never disable its discovery.
    return [python(), str(wrapper), '--mode', 'rpc', '--session-dir', str(sessions),
            '--no-skills', '--no-prompt-templates', '--no-themes', '--no-tools']


def locate(screen, label):
    matches = [(row.index(label), y) for y, row in enumerate(screen.splitlines()) if label in row]
    if len(matches) != 1:
        raise ValueError('exactly one rendered target required: ' + repr(label))
    return matches[0]


def locate_disclosure(screen, label):
    x, y = locate(screen, label)
    prefix = screen.splitlines()[y][:x]
    markers = [index for index, value in enumerate(prefix) if value in ('▸', '▾')]
    if len(markers) != 1:
        raise ValueError('exactly one rendered disclosure caret before target required: ' + repr(label))
    return markers[0], y


def rows_in(rows):
    for row in rows:
        yield row
        for key in ('items', 'children', 'chips', 'actions'):
            yield from rows_in(row.get(key, []))


class MenuProof(E2E):
    def effect(self, name, args=None):
        return self.call('command.invoke', {'name': name, 'args': args or {}})

    def set_entries(self, entries):
        return self.call('workspace.apply', {'ops': [
            {'op': 'set', 'key': key, 'value': value} for key, value in entries.items()],
            'note': 'Private model-free agent menu fixture'})

    def screen(self, target='ui'):
        return self.ui('capture-pane', '-p', '-t', target + ':0.0')

    def frame(self, name, *texts, target='ui', wrapped=()):
        last_screen = None
        def rendered():
            nonlocal last_screen
            last_screen = self.screen(target)
            matches = all(text in last_screen for text in texts)
            matches = matches and all(wrapped_marker_visible(last_screen, marker) for marker in wrapped)
            return last_screen if matches else None
        try:
            screen = self.wait(rendered, 'rendered ' + name, timeout=12)
        except AssertionError:
            if last_screen is not None:
                (self.root / (name + '-timeout.txt')).write_text(last_screen)
            self.log.append({'capture_failed': name, 'target': target, 'last_frame': last_screen})
            raise
        (self.root / (name + '.txt')).write_text(screen)
        (self.root / (name + '.ansi')).write_text(self.ui('capture-pane', '-p', '-e', '-N', '-t', target + ':0.0'))
        self.log.append({'capture': name, 'target': target, 'contains': texts})
        return screen

    def keys(self, *keys, target='ui', literal=False):
        return self.ui('send-keys', '-t', target + ':0.0', *(['-l'] if literal else []), *keys)

    def click_label(self, label, target='ui'):
        def unique_target():
            try:
                return locate(self.screen(target), label)
            except ValueError:
                return None
        x, y = self.wait(unique_target, 'unique target ' + label)
        self.keys(f'\x1b[<0;{x+1};{y+1}M\x1b[<0;{x+1};{y+1}m', target=target, literal=True)

    def open_disclosure(self, label, target='ui'):
        def unique_target():
            try:
                return locate_disclosure(self.screen(target), label)
            except ValueError:
                return None
        x, y = self.wait(unique_target, 'unique disclosure caret for ' + label)
        self.keys(f'\x1b[<0;{x+1};{y+1}M\x1b[<0;{x+1};{y+1}m', target=target, literal=True)

    def open_command(self, name, target='ui'):
        self.keys('C-g', ':', target=target)
        header = 'commands:' if target == 'opentui' else 'commands (type to filter)'
        self.frame(target + '-palette-open-' + name, header, target=target)
        title = next(row['title'] for row in self.call('command.list')['commands'] if row['name'] == name)
        self.keys(name, target=target, literal=True)
        # At40cols the command name leaves room for only a short declared-title prefix.
        self.frame(target + '-palette-' + name, ' '.join(title.split()[:2]), target=target)
        self.keys('Enter', target=target)

    def guard_events(self):
        events = [json.loads(line) for line in (self.root / 'model-guard.jsonl').read_text().splitlines()]
        validate_guard(events, getattr(self, 'native_pid', None))
        return events

    def start_client(self, name, argv, width):
        self.ui('new-session', '-d', '-s', name, '-x', str(width), '-y', '35', '/usr/bin/env', '-i',
                *[key + '=' + value for key, value in self.env.items()], *argv)
        self.ui_running = True
        self.ui('set-option', '-g', 'status', 'off')
        for field in ('#{pid}', '#{pane_pid}'):
            self.tracked.append(identity(int(self.ui('display-message', '-p', '-t', name + ':0.0', field).strip())))
        # Match E2E.ui_launch's rendered readiness barrier before any input;
        # a freshly spawned pty can still echo keystrokes before the TUI starts.
        self.frame(name + '-client-ready', 'vqro', self.rid, target=name)

    def boot(self):
        assert self.args.parent_net != os.readlink('/proc/self/ns/net'), 'private network namespace required'
        assert not any(key.startswith('HERDR_') or key in ('AWS_PROFILE', 'AWS_BEARER_TOKEN_BEDROCK') for key in os.environ)
        assert len(self.env['HC_SOCKET'].encode()) + 21 < 103
        package = self.args.pi_package
        version = json.loads((package / 'package.json').read_text())['version']
        assert version == '1.5.2', version
        cli = package / 'dist/bundle/cli.js'
        assert cli.is_file()
        self.env.update(VQRO_PRINCIPAL='owner', PI_SKIP_VERSION_CHECK='1')
        (self.root / 'empty/git').symlink_to('/usr/bin/git')
        self.hc_process = identity(self.hc('server', 'start')['pid'])
        install_extensions(REPO / 'extensions', self.root / 'ext', defaults=False,
            include=('*.py', 'manifests/*.json', 'pi_bridge/**', 'pi_accounts/**', 'tasking_tools/**'))
        self.log.append({'product_manifests_without_fixture_commands': product_manifest_guard(self.root / 'ext')})
        fixture = self.root / 'agents-menu-probe.py'
        shutil.copyfile(REPO / 'tests/fixtures/agent_menu_probe.py', fixture)
        profile = self.root / 'agent'
        (profile / 'extensions').mkdir(exist_ok=True)
        guard_log = self.root / 'model-guard.jsonl'
        guard_log.write_text('')
        (profile / 'extensions/model-free.ts').write_text(guard_source(guard_log))
        boot_file = self.root / 'native-boots.jsonl'
        (self.root / 'tmp').mkdir()
        wrapper = self.root / 'native-exec.py'
        wrapper.write_text('import json,os,sys\nargv=["/usr/bin/node",' + repr(str(cli)) + ']+sys.argv[1:]\n'
            'with open(' + repr(str(boot_file)) + ',"a") as out: out.write(json.dumps({"pid":os.getpid(),"argv":argv})+"\\n")\n'
            'env=dict(os.environ,NODE_COMPILE_CACHE=' + repr(str(self.root / 'node-cache')) + ',TMPDIR=' + repr(str(self.root / 'tmp')) + ')\n'
            'env.pop("AWS_PROFILE",None);env.pop("AWS_BEARER_TOKEN_BEDROCK",None)\nos.execve("/usr/bin/node",argv,env)\n')
        native = native_argv(wrapper, self.root / 'sessions')
        self.start()
        entries = {'doc/settings/testing': {'enabled': False},
            'doc/settings/workspaces': {'open_shell_when_empty': False},
            'doc/settings/pi': {'runtimes': [{'name': 'menu-pi1', 'argv': native,
                'bridge_env': {'PI_CODING_AGENT_DIR': str(profile), 'PI_SKIP_VERSION_CHECK': '1'}}]},
            'view/menu-sentinel': {'kind': 'panel', 'items': [{'text': 'Private menu setup'}]},
            'layout/main': {'tabs': [{'title': 'Setup', 'node': {'view': 'menu-sentinel'}}], 'active': 0},
            'workspace/active': {'layout': 'main'}}
        modules = {'tabs': 'tabs', 'panes': 'panes', 'agents': 'agents', 'pi': 'pi', 'sidebar': 'sidebar',
                   'workspaces': 'workspaces', 'coord': 'coordination', 'agent-notices': 'agent_notices',
                   'agent-restore': 'agent_restore', 'accounts': 'accounts'}
        for name, module in modules.items():
            argv = [python(), str(self.root / 'ext' / (module + '.py'))]
            if name == 'agents':
                argv = [python(), str(fixture), str(self.root / 'ext'), str(self.root)]
            entries['extension/' + name] = {'enabled': True, 'argv': argv}
        self.set_entries(entries)
        self.wait(self.extension_ready, 'private menu commands')
        self.wait(lambda: self.effect('coord.status').get('state') == 'ready', 'private coordination ready')
        self.wait(lambda: any(row['name'] == 'agents.fixture_replay_rejection' and row.get('available')
                             for row in self.call('command.list')['commands']), 'private fixture controller')
        launched = self.effect('pi.new', {'runtime': 'menu-pi1', 'cwd': str(self.root / 'work'),
                                          'context': {'layout': 'main'}})
        rid, host = launched['agent'], launched['host']
        self.rid = rid
        self.wait(lambda: (resource if (resource := self.resource(rid)) and resource.get('available')
                          and type(resource.get('data', {}).get('agent', {}).get('caps', {}).get('rev')) is int
                          and 'start' in resource['data']['agent']['caps'].get('agent.send', {}).get('modes', {}) else None),
                  'real Pi declared send revision')
        self.wait(lambda: (guard_log.exists() and 'guard_loaded' in guard_log.read_text()), 'runtime model guard')
        self.guard_events()
        terminal = self.hc('get', self.resource(host)['backend_ref'])
        children = Path(f'/proc/{terminal["pid"]}/task/{terminal["pid"]}/children').read_text().split()
        boot, probes = native_boot([json.loads(line) for line in boot_file.read_text().splitlines()], children)
        assert boot['argv'][:2] == ['/usr/bin/node', str(cli)]
        assert Path(f'/proc/{boot["pid"]}/exe').resolve() == Path('/usr/bin/node').resolve()
        self.bridge_identity, self.native_identity = identity(terminal['pid']), identity(boot['pid'])
        self.tracked.extend([self.bridge_identity, self.native_identity])
        self.native_pid = boot['pid']
        self.guard_events()
        environment = dict(item.split('=', 1) for item in Path(f'/proc/{boot["pid"]}/environ').read_bytes().decode().split('\0') if '=' in item)
        assert environment['PI_CODING_AGENT_DIR'] == str(profile)
        assert not any(key.startswith('HERDR_') or key in ('AWS_PROFILE', 'AWS_BEARER_TOKEN_BEDROCK') for key in environment)
        self.set_entries({'layout/main': {'view': 'agents-' + rid}})
        self.log.append({'real_pi_version': version, 'real_pi_cli': str(cli), 'native_pid': boot['pid'],
                         'native_argv': boot['argv'], 'version_probes': probes, 'resource': rid, 'host': host})
        self.start_client('ui', [str(self.args.vqro), 'tui'], 80)

    def gear_proof(self):
        for width in (80, 40):
            self.ui('resize-window', '-t', 'ui', '-x', str(width), '-y', '35')
            self.open_command('agents.pane')
            frame = self.frame(f'rust-{width}-gear-collapsed', 'Tools:', 'Delivery details', 'Usage details')
            assert not any(text in frame for text in ('trigger=', 'ledger limit', 'Usage last observed',
                                                       'Auto: Prompt', 'Usage updated'))
            content = self.snapshot()['live']['agents-pane-' + self.rid]
            for name in ('Delivery details', 'Usage details'):
                section = next(row for row in content['items'] if row.get('text') == name)
                assert section['expanded'] is False, section
            if width == 80:
                tools = next(row for row in content['items'] if row.get('args', {}).get('set') == 'tools')
                assert [option['value'] for option in tools['options']] == ['show', 'summary', 'hide']
                before = self.snapshot()['entries']['layout/main']
                self.click_label(tools['text'])
                self.wait(lambda: menu_options_visible(self.screen(), ('Show', 'Summary', 'Hide')),
                          'actual open View picker rows')
                self.frame('rust-view-picker', 'Show', 'Summary', 'Hide')
                self.keys('Home', 'Enter')
                self.wait(lambda: self.snapshot()['entries'].get(VIEW_PANE + self.rid, {}).get('value', {}).get('tools') == 'show',
                          'actual public View pick')
                assert self.snapshot()['entries']['layout/main'] == before
                self.log.append({'public_view_pick': {'resource': self.rid, 'set': 'tools', 'value': 'show'}, 'layout_unchanged': True})
            self.keys('Escape')

    def capture_refusals(self):
        for slot, body in (('a', full_body()), ('b', 'R132B retained control record')):
            request = refusal_request(self.rid, body)
            before = [row['delivery'] for row in self.effect('agents.fixture_record_status')['retained']]
            process = subprocess.run([str(self.args.vqro), 'run', '--json', 'agents.send', json.dumps(request)],
                env=self.env, cwd=self.root / 'work', stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=20)
            self.log.append({'live_api_refusal_capture': slot, 'code': process.returncode,
                             'stderr': process.stderr, 'request_sha256': hashlib.sha256(json.dumps(request).encode()).hexdigest()})
            assert process.returncode and not process.stdout.strip(), 'a real refusal, not an accepted send, is required'
            after = [row['delivery'] for row in self.effect('agents.fixture_record_status')['retained']]
            probe_contract.ledger_unchanged(before, after)
            value = {'provenance': PROVENANCE, 'request': request, 'error': json.loads(process.stderr)['error'],
                     'ledger_before': before, 'ledger_after': after}
            self.log.append({'live_refusal_ledger_unchanged': True, 'before_count': len(before),
                             'after_count': len(after), 'before': before, 'after': after})
            probe_contract.validate_capture(value)
            (self.root / ('captured-' + slot + '.json')).write_text(json.dumps(value, indent=2) + '\n')
            self.guard_events()
            replay = self.effect('agents.fixture_replay_rejection', {'slot': slot})
            self.log.append({'captured_api_refusal': value['error'], 'replay': replay,
                             'provenance': PROVENANCE, 'native_runtime_rejection': False})
        return self.effect('agents.fixture_record_status')['replayed']

    def focus_message_from_row(self, delivery, marker, target='ui'):
        self.open_disclosure(marker, target=target)
        self.frame(target + '-full-message-action-' + marker, marker, 'Full message…', target=target)
        content = self.snapshot()['live']['agents-send-queue-' + self.rid]
        actions = [row for row in rows_in(content['items'])
                   if row.get('command') == 'agents.send_queue'
                   and row.get('args', {}).get('delivery') == delivery]
        assert len(actions) == 1, actions
        action = actions[0]
        assert action['text'] == 'Full message…', action
        assert action['args']['resource'] == action['args']['selected_resource'] == self.rid, action
        # Popup-returning commands belong to the real client's interaction, never a script invoke.
        self.click_label(action['text'], target=target)
        self.log.append({'focused_via_public_row_action': action})

    def message_proof(self, deliveries):
        self.ui('resize-window', '-t', 'ui', '-x', '80', '-y', '35')
        self.open_command('agents.send_queue')
        self.frame('rust-queue-two-failures', 'Clear failed', 'R132A')
        self.focus_message_from_row(deliveries['a'], 'R132A')
        for width in (80, 40):
            self.ui('resize-window', '-t', 'ui', '-x', str(width), '-y', '35')
            screen = self.frame(f'rust-{width}-focused-default', 'Dismiss', 'Details', 'R132A', 'options', 'changed')
            assert TAIL not in screen and 'ledger limit' not in screen
            assert sum(row.count('X') >= 20 for row in screen.splitlines()) <= 1, 'full body was visible before Details'
            content = self.snapshot()['live']['agents-send-queue-' + self.rid]
            assert content['items'][1]['text'] == "The agent's send options changed. Choose again."
            details = next(row for row in content['items'] if row.get('text') == 'Details')
            assert details['expanded'] is False and details['children'][0]['text'] == full_body()
            assert not any(row.get('text', '').startswith('Clear failed') for row in rows_in(content['items']))
        self.open_disclosure('Details')
        self.keys('End')
        self.frame('rust-40-full-message-tail', wrapped=(TAIL,))
        self.keys('Home')
        self.frame('rust-40-dismiss-target', 'Dismiss')
        content = self.snapshot()['live']['agents-send-queue-' + self.rid]
        action = next(row for row in rows_in(content['items']) if row.get('text') == 'Dismiss')
        assert action['command'] == 'agents.queue_dismiss'
        assert action['args']['resource'] == action['args']['selected_resource'] == self.rid
        assert action['args']['delivery'] == deliveries['a']
        assert len(action['args']['selection']) == 1 and action['args']['selection'][0]['delivery'] == deliveries['a']
        self.log.append({'actual_public_dismiss_action': action})
        self.click_label('Dismiss')
        def dismissed():
            value = self.effect('agents.fixture_record_status')
            return value if deliveries['a'] not in {row['delivery'] for row in value['retained']} else None
        status = self.wait(dismissed, 'exact Dismiss removed only A')
        assert deliveries['b'] in {row['delivery'] for row in status['retained']}, status
        def one_visible_failure():
            items = self.snapshot()['live']['agents-' + self.rid]['items']
            return any(row.get('id') == 'agents:' + self.rid + ':send-rejected'
                       and row.get('text') == '1 send failed' for row in items)
        self.wait(one_visible_failure, 'canonical pane refreshed to one failed record')
        self.log.append({'public_dismiss_verified': status, 'provenance': PROVENANCE})

    def smoke(self):
        if self.args.opentui_client is None:
            self.smoke_result = 'NOT_RUN'
            self.log.append({'opentui_smoke': 'NOT_RUN; separate approved smoke still required'})
            return
        argv = json.loads(self.args.opentui_client)
        assert isinstance(argv, list) and argv and all(isinstance(arg, str) and arg for arg in argv)
        assert Path(argv[0]).is_absolute(), 'use an existing approved runtime, never install tools'
        self.start_client('opentui', argv, 80)
        self.open_command('agents.send_queue', target='opentui')
        self.frame('opentui-one-smoke', 'Dismiss', 'Details', 'R132B', target='opentui')
        self.smoke_result = 'PASS'
        self.log.append({'opentui_smoke': 'PASS', 'argv': argv})

    def run_case(self):
        self.boot()
        self.gear_proof()
        deliveries = self.capture_refusals()
        self.message_proof(deliveries)
        self.smoke()
        assert live(self.bridge_identity) and live(self.native_identity), 'real runtime must survive the changed path'
        assert self.resource(self.rid).get('available') is True
        self.log.append({'model_requests': 0, 'guard_events': self.guard_events(), 'provenance': PROVENANCE,
                         'native_runtime_rejection': False, 'native_send_executed': False})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true', required=True)
    parser.add_argument('--vqro', type=Path, required=True)
    parser.add_argument('--hc', type=Path, required=True)
    parser.add_argument('--pi-package', type=Path, default=Path.home() / '.local/share/pi1/node_modules/@earendil-works/pi-coding-agent')
    parser.add_argument('--scratch-parent', type=Path)
    parser.add_argument('--inside', type=Path)
    parser.add_argument('--parent-net')
    parser.add_argument('--opentui-client', help='Optional JSON argv for one existing approved OpenTUI smoke')
    args = parser.parse_args()
    if sys.platform != 'linux':
        raise SystemExit(77)
    if args.inside is None:
        if args.scratch_parent is None:
            root = scratch_root('r132-')
        else:
            args.scratch_parent.mkdir(parents=True, exist_ok=True)
            root = Path(tempfile.mkdtemp(prefix='m-', dir=args.scratch_parent))
        root.chmod(0o700)
        (root / '.private-e2e').touch()
        command = ['/usr/bin/unshare', '-Urn', python(), str(Path(__file__).resolve()), '--run',
                   '--vqro', str(args.vqro.resolve()), '--hc', str(args.hc.resolve()),
                   '--pi-package', str(args.pi_package.resolve()), '--inside', str(root),
                   '--parent-net', os.readlink('/proc/self/ns/net')]
        if args.opentui_client is not None:
            command += ['--opentui-client', args.opentui_client]
        result = subprocess.run(command, cwd=root, env={'HOME': str(root / 'home'), 'PATH': '/usr/bin:/bin',
                                'LANG': 'C.UTF-8'}, timeout=300)
        print(json.dumps({'code': result.returncode, 'receipt': str(root / 'receipt.json')}), flush=True)
        raise SystemExit(result.returncode)
    assert (args.inside / '.private-e2e').is_file()
    args.isolated_root = args.inside
    args.agents_extension = args.rust_bridge = True
    args.with_coordination = False
    proof = MenuProof(args)
    receipt = {'result': 'FAIL', 'cleanup': 'FAIL', 'provenance': PROVENANCE,
               'scope': 'real Pi / Rust 80 and 40; OpenTUI only when explicitly requested',
               'opentui_requested': args.opentui_client is not None,
               'native_runtime_rejection': False, 'producer_revision': subprocess.check_output(
                   ['/usr/bin/git', 'rev-parse', 'HEAD'], cwd=REPO, env=proof.env, text=True).strip(),
               'binary_sha256': hashlib.sha256(args.vqro.read_bytes()).hexdigest()}
    try:
        assert not subprocess.check_output(['/usr/bin/git', 'status', '--porcelain'], cwd=REPO, env=proof.env, text=True).strip()
        proof.run_case()
        receipt['result'] = 'PASS'
    except BaseException:
        receipt['error'] = traceback.format_exc()
        traceback.print_exc()
    finally:
        try:
            proof.cleanup()
            receipt['cleanup'] = 'PASS'
        except BaseException:
            receipt['cleanup_error'] = traceback.format_exc()
        receipt['log'] = proof.log
        receipt['opentui_smoke'] = getattr(proof, 'smoke_result', 'NOT_REACHED')
        (proof.root / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    raise SystemExit(0 if receipt['result'] == receipt['cleanup'] == 'PASS' else 1)


if __name__ == '__main__':
    main()
