#!/usr/bin/env python3
"""Opt-in, private real Pi 1.5.2 placement into a never-opened worktree; no model calls.

Run with --vqro /frozen/bin/vqro --hc /absolute/herdr-core. Reuses the provider harness's
private backend, command driver, UI and identity-guarded teardown. Linux only.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import traceback

from extension_layout import install_extensions
from pi_provider_e2e import E2E, identity
from testing_scratch import scratch_root
from vqro_empty_tabs import EMPTY_PANEL, placeholder_tab

REPO = Path(__file__).resolve().parents[1]
PACKAGE = Path.home() / '.local/share/pi1/node_modules/@earendil-works/pi-coding-agent'


def native_boot(boots, children):
    """One RPC exec belongs to the live bridge child; metadata probes may also still be alive."""
    probes = [row for row in boots if row['argv'][-1] == '--version']
    rpc = [row for row in boots if row['argv'][-1] != '--version']
    assert len(rpc) == 1, (boots, children)
    argv = rpc[0]['argv']
    assert any(argv[i:i + 2] == ['--mode', 'rpc'] for i in range(len(argv) - 1)), rpc[0]
    assert str(rpc[0]['pid']) in children, (rpc[0], children)
    return rpc[0], probes


class Materialize(E2E):
    def set_entries(self, values):
        return self.call('workspace.apply', {'ops': [
            {'op': 'set', 'key': key, 'value': value} for key, value in values.items()],
            'note': 'Private workspace materialization fixture'})

    def run_case(self):
        package = self.args.pi_package
        version = json.loads((package / 'package.json').read_text())['version']
        assert version == '1.5.2', version
        cli = package / 'dist/bundle/cli.js'
        assert cli.is_file()
        assert self.args.parent_net != os.readlink('/proc/self/ns/net'), 'private network namespace required'
        assert not any(k.startswith('HERDR_') or k in ('AWS_PROFILE', 'AWS_BEARER_TOKEN_BEDROCK') for k in os.environ)
        self.env.update(VQRO_PRINCIPAL='owner', PI_SKIP_VERSION_CHECK='1')
        (self.root / 'empty/git').symlink_to('/usr/bin/git')
        started = self.hc('server', 'start')
        self.hc_process = identity(started['pid'])
        install_extensions(REPO / 'extensions', self.root / 'ext', defaults=False,
                           include=('*.py', 'manifests/*.json', 'pi_bridge/**', 'pi_accounts/**', 'tasking_tools/**'))
        self.start()
        repo, worktree = self.root / 'work/repo', self.root / 'work/linked'
        repo.mkdir()
        for command in (['init', '-q', '-b', 'main'], ['commit', '-q', '--allow-empty', '-m', 'fixture'],
                        ['worktree', 'add', '-q', '-b', 'linked', str(worktree)]):
            subprocess.run(['/usr/bin/git', '-c', 'user.name=fixture', '-c', 'user.email=fixture@localhost',
                            '-C', str(repo), *command], env=dict(self.env, GIT_CONFIG_NOSYSTEM='1',
                            GIT_CONFIG_GLOBAL=os.devnull), check=True, capture_output=True, timeout=15)
        # Pi rewrites process.title (dist/cli/setup.js), so /proc/cmdline is not an argv record.
        # Record this single private exec before Pi changes its title, then match that PID to the
        # bridge's child and its live Node executable/private environment; never guess from a name.
        boot_file = self.root / 'native-boots.jsonl'
        wrapper = self.root / 'native-exec.py'
        (self.root / 'tmp').mkdir(exist_ok=True)
        wrapper.write_text('import json,os,sys\n'
            'argv=["/usr/bin/node",' + repr(str(cli)) + ']+sys.argv[1:]\n'
            'with open(' + repr(str(boot_file)) + ',"a") as out: out.write(json.dumps({"pid":os.getpid(),"argv":argv})+"\\n")\n'
            'os.execve("/usr/bin/node",argv,dict(os.environ,NODE_COMPILE_CACHE=' + repr(str(self.root / 'node-cache')) +
            ',TMPDIR=' + repr(str(self.root / 'tmp')) + '))\n')
        native = [sys.executable, str(wrapper), '--mode', 'rpc', '--session-dir', str(self.root / 'sessions'),
                  '--no-extensions', '--no-skills', '--no-prompt-templates', '--no-themes', '--no-tools']
        values = {
            'doc/settings/workspaces': {'open_shell_when_empty': False},
            'doc/settings/testing': {'enabled': False},
            'doc/settings/pi': {'runtimes': [{'name': 'materialize-pi1', 'argv': native,
                'bridge_env': {'PI_CODING_AGENT_DIR': str(self.root / 'agent'), 'PI_SKIP_VERSION_CHECK': '1'}}]},
            'view/fixture': {'kind': 'panel', 'items': [{'type': 'text', 'text': 'MATERIALIZE-MAIN-FOCUS'}]},
            'layout/main': {'tabs': [{'title': 'Main fixture', 'node': {'view': 'fixture'}}], 'active': 0},
            'workspace/active': {'layout': 'main'},
        }
        values.update({'extension/' + name: {'enabled': True, 'argv': [sys.executable,
            str(self.root / 'ext' / (('coordination' if name == 'coord' else name) + '.py'))]}
            for name in ('tabs', 'panes', 'agents', 'pi', 'sidebar', 'workspaces', 'coord')})
        self.set_entries(values)
        self.wait(lambda: self.extension_ready() and any(c['name'] == 'workspaces.open' and c.get('available')
            for c in self.call('command.list')['commands']), 'workspace and launcher registration')
        self.wait(lambda: self.call('command.invoke', {'name': 'coord.status'})['state'] == 'ready', 'private coordination ready')
        self.call('command.invoke', {'name': 'workspaces.add', 'args': {'path': str(repo)}})
        self.ui('new-session', '-d', '-s', 'ui', '-x', '120', '-y', '35', '/usr/bin/env', '-i',
                *[key + '=' + value for key, value in self.env.items()], str(self.args.vqro), 'tui')
        self.ui_running = True
        for field in ('#{pid}', '#{pane_pid}'):
            self.tracked.append(identity(int(self.ui('display-message', '-p', '-t', 'ui:0.0', field).strip())))
        self.ui_frame('before', 'MATERIALIZE-MAIN-FOCUS')
        before = self.snapshot()
        target_name = 'ws-' + hashlib.sha256(str(worktree.resolve()).encode()).hexdigest()[:12]
        assert 'layout/' + target_name not in before['entries'], 'worktree was already opened'
        materialized = self.call('command.invoke', {'name': 'workspaces.open', 'args': {
            'path': str(worktree), 'materialize': True, 'context': {'layout': 'main'}}})
        assert materialized['layout'] == target_name and materialized['created'] is True, materialized
        assert 'client' not in materialized, materialized
        empty = self.snapshot()
        target = empty['entries']['layout/' + target_name]
        assert target['value'] == {'tabs': [placeholder_tab()], 'active': 0}, target
        assert empty['entries']['view/tabs-empty']['value'] == dict(EMPTY_PANEL, owner='tabs')
        assert empty['resources'] == before['resources'], 'materialization started a shell'
        assert empty['entries']['doc/layout/' + target_name]['value'] == {'cwd': str(worktree), 'title': 'linked'}
        self.ui_frame('materialized-without-navigation', 'MATERIALIZE-MAIN-FOCUS')
        launched = self.call('command.invoke', {'name': 'pi.new', 'args': {'runtime': 'materialize-pi1',
            'context': {'layout': target_name},
            'placement': {'where': 'tab', 'layout': target_name, 'path': [], 'expect': target['version']}}})
        assert launched.get('agent'), launched
        rid, host = launched['agent'], launched['host']
        after = self.snapshot()
        tabs = after['entries']['layout/' + target_name]['value']['tabs']
        assert len(tabs) == 1 and tabs[0]['node']['view'] == 'agents-' + rid, tabs
        assert self.resource(rid)['cwd'] == str(worktree), self.resource(rid)
        for snapshot in (empty, after):
            for key in ('layout/main', 'workspace/active'):
                assert snapshot['entries'][key] == before['entries'][key], key
        self.ui_frame('placed-without-navigation', 'MATERIALIZE-MAIN-FOCUS')
        terminal = self.hc('get', self.resource(host)['backend_ref'])
        bridge = identity(terminal['pid'])
        children = Path(f'/proc/{terminal["pid"]}/task/{terminal["pid"]}/children').read_text().split()
        boots = [json.loads(line) for line in boot_file.read_text().splitlines()]
        boot, probes = native_boot(boots, children)
        pid = boot['pid']
        assert boot['argv'][:2] == ['/usr/bin/node', str(cli)], boot
        assert Path(f'/proc/{pid}/exe').resolve() == Path('/usr/bin/node').resolve()
        self.tracked.extend([bridge, identity(pid)])
        environment = dict(row.split('=', 1) for row in Path(f'/proc/{pid}/environ').read_bytes().decode().split('\0') if '=' in row)
        assert environment['PI_CODING_AGENT_DIR'] == str(self.root / 'agent')
        assert environment['NODE_COMPILE_CACHE'] == str(self.root / 'node-cache')
        assert environment['TMPDIR'] == str(self.root / 'tmp')
        assert not any(k.startswith('HERDR_') or k in ('AWS_PROFILE', 'AWS_BEARER_TOKEN_BEDROCK') for k in environment)
        repeat_before = self.snapshot()['entries']
        repeat = self.call('command.invoke', {'name': 'workspaces.open', 'args': {'path': str(worktree), 'materialize': True}})
        assert repeat == {'layout': target_name, 'created': False}, repeat
        repeat_after = self.snapshot()['entries']
        for key in ('layout/' + target_name, 'doc/layout/' + target_name):
            assert repeat_before[key] == repeat_after[key], key
        self.log.append({'real_pi_version': version, 'real_pi_cli': str(cli), 'native_pid': pid,
            'native_argv': boot['argv'], 'runtime_argv': native, 'version_probe_execs': probes,
            'native_cmdline_after_title_change': Path(f'/proc/{pid}/cmdline').read_bytes().decode().split('\0'),
            'bridge_image': str(Path(f'/proc/{terminal["pid"]}/exe').resolve()),
            'materialized': materialized, 'agent': rid, 'host': host, 'placement_layout': target_name,
            'real_store_materialization': True, 'placeholder_replaced': True, 'placeholder_owner': 'tabs',
            'no_shell': True, 'no_window_focus_change': True, 'no_shared_selection_change': True,
            'existing_tabs_preserved': True, 'no_prompt_sent': True, 'model_calls': 0})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--vqro', type=Path, required=True)
    parser.add_argument('--hc', type=Path, required=True)
    parser.add_argument('--pi-package', type=Path, default=PACKAGE)
    parser.add_argument('--scratch', type=Path, help='Optional private parent; default uses testing_scratch')
    parser.add_argument('--inside', type=Path)
    parser.add_argument('--parent-net')
    args = parser.parse_args()
    if sys.platform != 'linux':
        print('SKIP materialize real Pi: Linux namespace harness required')
        return 77
    if args.inside is None:
        if args.scratch is None:
            root = scratch_root('wm-')
        else:
            args.scratch.mkdir(parents=True, exist_ok=True)
            root = Path(tempfile.mkdtemp(prefix='t-', dir=args.scratch))
        root.chmod(0o700)
        (root / '.private-materialize').touch()
        command = ['/usr/bin/unshare', '-Urn', sys.executable, str(Path(__file__).resolve()),
                   '--vqro', str(args.vqro.resolve()), '--hc', str(args.hc.resolve()),
                   '--pi-package', str(args.pi_package.resolve()), '--inside', str(root),
                   '--parent-net', os.readlink('/proc/self/ns/net')]
        result = subprocess.run(command, env={'HOME': str(root / 'home'), 'PATH': '/usr/bin:/bin',
                                'LANG': 'C.UTF-8'}, cwd=root, timeout=180)
        print(json.dumps({'exit': result.returncode, 'receipt': str(root / 'receipt.json')}), flush=True)
        return result.returncode
    assert (args.inside / '.private-materialize').is_file()
    args.isolated_root = args.inside
    args.agents_extension, args.rust_bridge, args.with_coordination = True, True, False
    probe = Materialize(args)
    code = 0
    try:
        probe.run_case()
    except BaseException:
        code = 1
        probe.log.append({'failure': traceback.format_exc()})
        traceback.print_exc()
    finally:
        try:
            probe.cleanup()
        except BaseException:
            code = 1
            probe.log.append({'cleanup_error': traceback.format_exc()})
        (args.inside / 'receipt.json').write_text(json.dumps({'result': 'PASS' if code == 0 else 'FAIL',
            'repo': str(REPO), 'steps': probe.log}, indent=2))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
