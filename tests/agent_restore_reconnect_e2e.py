"""Opt-in private core/production bridge/synthetic native reconnect regression.

--run --vqro /explicit/vqro --scratch-parent /private/short/root
No real Pi, model, credentials, HC server, live service, install or input replay.
An owned stopped bridge and non-final backend inventory are deterministic barriers.
"""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

from extension_layout import install_extensions
from pi_provider_e2e import E2E, identity, live

REPO = Path(__file__).resolve().parents[1]


def run(args):
    root = args.inside
    assert args.parent_net != os.readlink('/proc/self/ns/net') and os.getpid() == 1
    assert not any(key.startswith('HERDR_') for key in os.environ)
    test = E2E(SimpleNamespace(isolated_root=root, vqro=args.vqro, hc=Path('/bin/false'),
                               agents_extension=True, rust_bridge=True))
    install_extensions(REPO / 'extensions', root / 'ext', defaults=False,
        include=('*.py', 'manifests/*.json', 'pi_bridge/**', 'pi_accounts/**', 'tasking_tools/**'))
    backend = REPO / 'tests/fixtures/agent_restore_exec_backend.py'
    (root / 'ext/defaults.json').write_text(json.dumps({'version': 2, 'extensions': [{
        'name': 'herdr', 'kind': 'provider', 'default': True,
        'argv': [sys.executable, str(backend), str(REPO), str(root)]}]}))
    (root / 'inventory-ready').touch()
    native = root / 'native.py'
    source = (REPO / 'tests/fixtures/fake_pi.py').read_text()
    source = source.replace('import threading',
        'import threading\nif "--version" in sys.argv: print("synthetic-native");sys.exit(0)', 1)
    session = '00000000-0000-4000-8000-000000000169'
    saved = root / 'saved.jsonl'
    saved.write_text(json.dumps({'type': 'session', 'version': 3, 'id': session}) + '\n')
    source = source.replace('f"{session_prefix}-{session}"', repr(session))
    needle = '"messageCount": len(accepted)'
    assert needle in source
    source = source.replace(needle, '"sessionFile": ' + repr(str(saved)) + ', ' + needle)
    native.write_text(source)
    shim = root / 'synthetic-pi'
    shim.write_text('#!' + sys.executable + '\nimport os,sys\nos.execv(' + repr(sys.executable)
        + ',' + repr([sys.executable, str(native), '--bridge-e2e', '--trace-file', str(root / 'native.jsonl')])
        + '+sys.argv[1:])\n')
    shim.chmod(0o700)
    runtimes = [{'name': 'fake169', 'argv': [str(shim)]}]
    if args.restart_extension:
        other_session = '00000000-0000-4000-8000-000000000170'
        other_saved, other_native = root / 'saved-other.jsonl', root / 'native-other.py'
        other_saved.write_text(json.dumps({'type': 'session', 'version': 3, 'id': other_session}) + '\n')
        other_native.write_text(source.replace(session, other_session).replace(str(saved), str(other_saved)))
        other_shim = root / 'synthetic-pi-other'
        other_shim.write_text('#!' + sys.executable + '\nimport os,sys\nos.execv(' + repr(sys.executable)
            + ',' + repr([sys.executable, str(other_native), '--bridge-e2e', '--trace-file', str(root / 'native-other.jsonl')])
            + '+sys.argv[1:])\n')
        other_shim.chmod(0o700)
        runtimes.append({'name': 'fake169-other', 'argv': [str(other_shim)]})
    receipt = {'result': 'FAIL', 'delay_backend': args.delay_backend, 'real_Pi': False,
               'real_backend': False, 'runtime': 'production bridge + synthetic JSONL native'}
    bridge = None
    try:
        test.start()
        ops = [{'op': 'set', 'key': 'doc/settings/pi', 'value': {'runtimes': runtimes}}]
        ops += [{'op': 'set', 'key': 'extension/' + name, 'value': {'enabled': True,
            'argv': [sys.executable, str(root / 'ext' / (name.replace('-', '_') + '.py'))]}}
            for name in ('tabs', 'panes', 'sidebar', 'agents', 'pi', 'restore', 'agent-restore')]
        ops.append({'op': 'set', 'key': 'extension/coord', 'value': {'enabled': True,
            'kind': 'management', 'argv': [sys.executable, str(root / 'ext/coordination.py')]}})
        test.call('workspace.apply', {'ops': ops})
        test.wait(test.extension_ready, 'extensions')
        test.wait(lambda: test.call('command.invoke', {'name': 'coord.status'})['state'] == 'ready', 'coord readiness')
        made = test.call('command.invoke', {'name': 'pi.new', 'args': {
            'runtime': 'fake169', 'cwd': str(root / 'work')}})
        rid, host = made['agent'], made['host']
        view = 'agents-' + rid
        bridge = json.loads((root / 'backend-state.json').read_text())[0]['identity']
        test.tracked.append(bridge)
        test.wait(lambda: (test.call('workspace.get', {'key': 'doc/agent-restore/views/' + view})
            or {}).get('value', {}).get('session', {}).get('id') == session, 'durable native record')
        before = test.snapshot()
        assert live(bridge)
        os.kill(bridge['pid'], signal.SIGSTOP)
        if args.delay_backend:
            (root / 'inventory-ready').unlink()
        test.stop()
        assert live(bridge), 'core stop killed paused bridge'
        test.start()

        def attempt():
            value = (test.call('operational.get', {'domain': 'agent-restore',
                'key': 'operational/agent-restore/' + view}).get('entry') or {}).get('value') or {}
            return value if value.get('state') == 'deferred' or value.get('confirmed_restore') or value.get('resource') else None

        observed = test.wait(attempt, 'restore attempt/deferred decision', timeout=25)
        middle = test.snapshot()
        receipt.update(original={'agent': rid, 'host': host, 'bridge': bridge}, before_epoch=before['epoch'],
            after_epoch=middle['epoch'], middle_providers=middle['providers'], middle_resources=middle['resources'],
            attempt=observed, backend_spawns=json.loads((root / 'backend-state.json').read_text()))
        if args.delay_backend:
            (root / 'inventory-ready').touch()
        os.kill(bridge['pid'], signal.SIGCONT)
        test.wait(lambda: (test.resource(rid) or {}).get('available'), 'same original reconnects', timeout=40)
        after = test.snapshot()
        spawns = json.loads((root / 'backend-state.json').read_text())
        receipt.update(after_resources=after['resources'], spawn_count=len(spawns),
            same_bridge_alive=bool(live(bridge)), original_reconnected=bool((test.resource(rid) or {}).get('available')))
        assert len(spawns) == 1, 'original live bridge was relaunched while backend inventory was not ready'
        assert receipt['same_bridge_alive'], 'original backend-owned bridge must survive the core restart'
        native_rows = [json.loads(line) for line in (root / 'native.jsonl').read_text().splitlines()]
        assert len([row for row in native_rows if 'pid' in row]) == 1, 'native child was replaced'
        assert not any(row.get('type') in ('prompt', 'steer', 'follow_up') for row in native_rows), 'input was replayed'
        assert observed.get('dispatch_phase') != 'dispatched', 'unobserved original was treated as native restore permission'
        assert observed.get('state') == 'deferred', 'checking did not remain a no-effect deferral'
        if args.restart_extension:
            other = test.call('command.invoke', {'name': 'pi.new', 'args': {
                'runtime': 'fake169-other', 'cwd': str(root / 'work')}})
            agent_ids = [rid, other['agent']]
            bridges = [row['identity'] for row in json.loads((root / 'backend-state.json').read_text())]
            test.wait(lambda: (test.call('operational.get', {'domain': 'agent-restore',
                'key': 'operational/agent-restore/' + view}).get('entry') or {}).get('value', {}).get('state')
                == 'source_observed', 'read-only original observation settled')
            before_restart = test.snapshot()
            before_spawns = len(json.loads((root / 'backend-state.json').read_text()))
            # These are the currently enabled members of the qualified Python
            # dependency closure in this fixture; backend/runtime providers are not touched.
            restarted_names = ('pi', 'agents', 'agent-restore')
            generations = {name: before_restart['extensions'][name]['generation'] for name in restarted_names}
            operations = []
            for name in restarted_names:
                declaration = test.call('workspace.get', {'key': 'extension/' + name})
                value = dict(declaration['value'], argv=[*declaration['value']['argv'], '--fixture-restart'])
                operations.append({'op': 'set', 'key': 'extension/' + name,
                                   'expect': declaration['version'], 'value': value})
            test.call('workspace.apply', {'ops': operations, 'note': 'private same-epoch extension lifecycle control'})
            generation = generations['agent-restore']
            test.wait(lambda: all(test.snapshot()['extensions'][name]['generation'] > generations[name]
                and test.snapshot()['extensions'][name]['running'] for name in restarted_names), 'new Python extension generations')
            test.wait(lambda: any(row['name'] == 'agent-restore.reopen.cancel' and row.get('available')
                for row in test.call('command.list')['commands']), 'new restore command registration')
            # A rejected nonexistent-token command is an effect-free event-loop
            # barrier: the new extension's initial synchronous reconcile returned.
            barrier = test.call('command.invoke', {'name': 'agent-restore.reopen.cancel',
                'args': {'token': 'nonexistent-private-control'}}, allow_error=True)
            assert barrier.returncode and any(text in barrier.stderr for text in (
                'Reopen confirmation is no longer available',
                'Only the human workspace owner can reopen a saved Pi session')), barrier.stderr
            after_restart = test.snapshot()
            entries = test.call('operational.snapshot', {'domain': 'agent-restore'})['entries']
            prefix = 'operational/agent-restore/'
            plan = entries[prefix + 'pass']['value']
            pending = [name for name in plan['views'] if (entries.get(prefix + name, {}).get('value', {}).get('epoch')
                != after_restart['epoch'] or entries.get(prefix + name, {}).get('value', {}).get('state') == 'deferred')]
            from agent_restore import restart_candidate
            resources = {row['id']: row for row in after_restart['resources']}
            candidates = [name for name in agent_ids if restart_candidate(
                after_restart['entries']['doc/agent-restore/views/agents-' + name]['value'], resources)]
            after_spawns = len(json.loads((root / 'backend-state.json').read_text()))
            confirmed = any(row.get('value', {}).get('confirmed_restore') for row in entries.values())
            receipt['extension_restart'] = {'epoch_before': before_restart['epoch'], 'epoch_after': after_restart['epoch'],
                'generation_before': generation, 'generation_after': after_restart['extensions']['agent-restore']['generation'],
                'restarted_extensions': {name: {'before': generations[name],
                    'after': after_restart['extensions'][name]['generation']} for name in restarted_names},
                'live_agents': agent_ids, 'spawns_before': before_spawns, 'spawns_after': after_spawns,
                'plan_epoch': plan['epoch'], 'pending_views': pending, 'restart_candidates': candidates,
                'confirmed_restore': confirmed, 'same_processes': all(live(process) for process in bridges)}
            assert before_restart['epoch'] == after_restart['epoch'] == plan['epoch'], 'extension restart changed core epoch'
            assert before_spawns == after_spawns == 2 and not confirmed and not pending and not candidates
            assert all(live(process) for process in bridges), 'extension restart replaced a native bridge'
            for name in agent_ids:
                binding = after_restart['entries']['view/agents-' + name]['value']
                assert binding.get('resource') == name and binding.get('publication_paused') is not True
        receipt['result'] = 'PASS'
    except Exception as error:
        receipt['error'] = repr(error)
        raise
    finally:
        if bridge and live(bridge):
            os.kill(bridge['pid'], signal.SIGCONT)
        test.stop()
        # /proc is mounted inside this private PID namespace, never the host.
        pids = []
        for path in Path('/proc').iterdir():
            if path.name.isdecimal() and int(path.name) != os.getpid():
                found = identity(int(path.name))
                if found and found['state'] != 'Z':
                    pids.append(found)
        receipt['cleanup_owned'] = pids
        for process in reversed(pids):
            if live(process):
                os.kill(process['pid'], signal.SIGTERM)
        time.sleep(.2)
        for process in pids:
            if live(process):
                os.kill(process['pid'], signal.SIGKILL)
        time.sleep(.1)
        receipt['cleanup_live'] = [process for process in pids if live(process)]
        (root / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
        (root / 'rpc-log.json').write_text(json.dumps(test.log, indent=2) + '\n')
        print(json.dumps({'root': str(root), 'result': receipt['result'],
                          'spawn_count': receipt.get('spawn_count'), 'attempt': receipt.get('attempt')}), flush=True)
        assert not receipt['cleanup_live'], 'owned namespace descendants must be stopped'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--vqro', type=Path, required=True)
    parser.add_argument('--scratch-parent', type=Path, required=True)
    parser.add_argument('--delay-backend', action='store_true')
    parser.add_argument('--restart-extension', action='store_true')
    parser.add_argument('--inside', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--parent-net', help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.vqro = args.vqro.resolve()
    args.scratch_parent = args.scratch_parent.resolve()
    if not args.run:
        print('Not run: pass --run for the isolated fake-native regression.')
        return
    if args.inside:
        run(args)
        return
    args.scratch_parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='r169-', dir=args.scratch_parent))
    env = {'HOME': str(root), 'PATH': os.environ['PATH']}
    command = ['/usr/bin/unshare', '-Urnpmf', '--kill-child=KILL', '--mount-proc', sys.executable,
        str(Path(__file__).resolve()), '--run', '--vqro', str(args.vqro), '--scratch-parent', str(args.scratch_parent),
        '--inside', str(root), '--parent-net', os.readlink('/proc/self/ns/net')]
    if args.delay_backend:
        command.append('--delay-backend')
    if args.restart_extension:
        command.append('--restart-extension')
    result = subprocess.run(command, env=env, timeout=150)
    print('root', root, 'exit', result.returncode, flush=True)
    sys.exit(result.returncode)


if __name__ == '__main__':
    main()
