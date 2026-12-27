#!/usr/bin/env python3
"""Opt-in private caller-unit controls for production core launch paths (Linux)."""
import argparse
import json
import os
from pathlib import Path
import pty
import shutil
import signal
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]


def identity(pid):
    try:
        parts = (Path('/proc') / str(pid) / 'stat').read_text().rsplit(') ', 1)[1].split()
    except FileNotFoundError:
        return None
    return None if parts[0] == 'Z' else (pid, parts[19])


def cgroup(pid):
    return (Path('/proc') / str(pid) / 'cgroup').read_text().strip().split('::', 1)[1]


def process_umask(pid):
    return next(line.split(':', 1)[1].strip() for line in (Path('/proc') / str(pid) / 'status').read_text().splitlines() if line.startswith('Umask:'))


def selected_environment(pid, keys):
    # Inspect only named inert fixture variables, never publish an entire environment.
    result = {}
    for entry in (Path('/proc') / str(pid) / 'environ').read_bytes().split(b'\0'):
        key, sep, value = entry.partition(b'=')
        if sep and key.decode(errors='replace') in keys:
            result[key.decode()] = value.decode()
    return result


def wait(check, label, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.03)
    raise AssertionError('timeout: ' + label)


def environment(root):
    work = root / 'literal %n space'
    state = work / 'st'
    path = os.environ['PATH']
    path = str(root / 'tools') + ':' + path
    env = dict(HOME=str(root / 'home'), PATH=path, LANG='C.UTF-8',
                # User-manager orchestration needs its scoped runtime; backend routes are
                # independently private/disabled, never selected from this directory.
                XDG_RUNTIME_DIR=os.environ.get('XDG_RUNTIME_DIR', '/run/user/' + str(os.getuid())),
                DBUS_SESSION_BUS_ADDRESS=os.environ.get('DBUS_SESSION_BUS_ADDRESS', 'unix:path=/run/user/' + str(os.getuid()) + '/bus'),
                VQRO_STATE_DIR=str(state), VQRO_SOCKET=str(state / 's'), VQRO_EXTENSIONS_DIR=str(work / 'ext'),
                VQRO_HERDR='["/bin/false"]', HC_SOCKET=str(root / 'private-hc.sock'), HC_SESSION='core-detach-private',
                CORE_DETACH_CALLER_EMPTY='', CORE_DETACH_CALLER_LITERAL="space %n $HOME 'quoted' literal")
    if (root / 'manager-environment').is_file():
        env.pop('VQRO_HERDR')
    return env


def command(binary, env, *args):
    return subprocess.run([str(binary), *args], env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)


def status(binary, env):
    result = command(binary, env, 'status')
    if result.returncode or not result.stdout.startswith('running: '):
        return None
    return json.loads(result.stdout.splitlines()[0].removeprefix('running: '))


def caller(root, route, scripts):
    env = environment(root)
    os.environ.clear()
    os.environ.update(env)
    os.chdir(root / 'literal %n space')
    terms = [0]
    def stop_after_tree_probe(_signal, _frame):
        terms[0] += 1
        (root / 'caller-terms.json').write_text(json.dumps({'term_count': terms[0]}) + '\n')
        if terms[0] >= 2:
            raise SystemExit(0)
    # The first TERM probes the whole caller tree. The second, from stop, exits cleanly.
    signal.signal(signal.SIGTERM, stop_after_tree_probe)
    binary = root / 'literal %n space/bin/vqro'
    report = {'route': route, 'cwd': str(Path.cwd()), 'umask': process_umask(os.getpid())}
    if route in ('client', 'race'):
        pid, master = pty.fork()
        if pid == 0:
            os.execve(binary, [str(binary), 'tui'], env)
        report.update(ui_pid=pid, ui_birth=identity(pid), ui_pgid=os.getpgid(pid))
        # Keep the PTY master open and drain it without imposing any UI/input behavior.
        os.set_blocking(master, False)
    if route in ('installer', 'race'):
        sys.path.insert(0, str(scripts))
        import extension_release
        import full_install
        effects = {}
        _, peer = full_install.start_core(extension_release, binary, Path(env['VQRO_EXTENSIONS_DIR']), Path(env['VQRO_SOCKET']), effects)
        peer.close()
        report['effects'] = effects
    (root / 'caller.json').write_text(json.dumps(report, indent=2) + '\n')
    while True:
        if route in ('client', 'race'):
            try:
                data = os.read(master, 65536)
                with (root / 'ui.ansi').open('ab') as log:
                    log.write(data)
            except (BlockingIOError, OSError):
                pass
        time.sleep(0.03)


def unit_call(*args, env=None):
    result = subprocess.run(['systemctl', '--user', *args], env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise RuntimeError('private unit command failed: ' + ' '.join(args) + ': ' + result.stderr)
    return result.stdout.strip()


def run_case(args):
    root = Path(tempfile.mkdtemp(prefix='cd-', dir=args.scratch_parent)).resolve()
    (root / '.private-core-detach').touch()
    if args.manager_environment:
        (root / 'manager-environment').touch()
    (root / 'tools').mkdir()
    (root / 'submitted').mkdir()
    observer = root / 'tools/systemd-run'
    observer.write_text('#!' + sys.executable + '\n' + '''import json,os,sys,time
from pathlib import Path
root=Path(__file__).resolve().parent.parent
unit=next(x.split('=',1)[1] for x in sys.argv[1:] if x.startswith('--unit='))
role='installer' if any('install-core.log' in x for x in sys.argv[1:]) else 'client'
path=root/'submitted'/(str(os.getpid())+'.json')
temporary=path.with_suffix('.tmp')
temporary.write_text(json.dumps({'unit':unit,'role':role}))
os.replace(temporary,path)
if (root/'race-winner').is_file():
    deadline=time.monotonic()+10
    while len(list((root/'submitted').glob('*.json')))<2:
        assert time.monotonic()<deadline,'both real launch paths must reach submission'
        time.sleep(.01)
    if role!=(root/'race-winner').read_text():
        while not (root/'literal %n space/st/serve.pid').is_file():
            assert time.monotonic()<deadline,'winner did not publish its real PID'
            time.sleep(.01)
arguments=sys.argv[1:]
if (root/'manager-environment').is_file():
    at=arguments.index('--')
    arguments[at:at]=['--setenv=VQRO_HERDR=["/bin/false"]','--setenv=CORE_DETACH_MANAGER_ONLY_CONFIG=inert-manager-only']
os.execv('/usr/bin/systemd-run',['systemd-run',*arguments])
''')
    observer.chmod(0o700)
    if args.route == 'race':
        (root / 'race-winner').write_text(args.race_winner)
    if args.limited:
        (root / 'limited').touch()
        probe = root / 'tools/systemctl'
        probe.write_text('#!/bin/sh\nexit 1\n')
        probe.chmod(0o700)
    work = root / 'literal %n space'
    for path in (root / 'home', root / 'runtime', work / 'st', work / 'ext', work / 'bin'):
        path.mkdir(parents=True, exist_ok=True)
    sentinel_script = work / 'ext/sentinel.py'
    sentinel_script.write_text('import os,subprocess,sys\\nfrom pathlib import Path\\np=subprocess.Popen(["/bin/sleep","120"],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)\\nPath(os.environ["VQRO_STATE_DIR"]).joinpath("provider.pid").write_text(str(os.getpid()))\\nPath(os.environ["VQRO_STATE_DIR"]).joinpath("sentinel.pid").write_text(str(p.pid))\\nsys.stdin.buffer.read()\\n'.replace('\\n', '\n'))
    (work / 'ext/defaults.json').write_text(json.dumps({'version': 1, 'extensions': [
        {'name': 'sentinel', 'argv': [sys.executable, str(sentinel_script)], 'kind': 'provider'}]}) + '\n')
    binary = work / 'bin/vqro'
    shutil.copy2(args.binary, binary)
    env = environment(root)
    assert len(env['VQRO_SOCKET'].encode()) < 103, 'private socket path too long'
    unit = 'vqro-detach-test-' + root.name + '.service'
    before_units = unit_call('list-units', '--all', '--plain', '--no-legend', '--no-pager')
    (root / 'units-before.txt').write_text(before_units + '\n')
    assert unit not in before_units, 'private caller unit collision'
    report = {'root': str(root), 'route': args.route, 'race_winner': args.race_winner, 'baseline': args.baseline, 'limited': args.limited,
              'manager_environment_fixture': args.manager_environment, 'environment_negative_control': args.environment_negative_control,
              'caller_unit': unit, 'result': 'FAIL', 'cleanup': 'FAIL'}
    stopped = False
    stop_attempted = False
    known = None
    sentinel = None
    core_stop_attempted = False
    failure = None
    try:
        # No credentials in argv: pass only this deliberately minimal fixture environment.
        driver_env = {key: os.environ[key] for key in ('HOME', 'PATH', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS') if key in os.environ}
        argv = ['systemd-run', '--user', '--quiet', '--collect', '--service-type=exec', '--expand-environment=no',
                '--unit=' + unit, '--property=KillMode=control-group',
                '--property=StandardOutput=append:' + str(root / 'caller.log'),
                '--property=StandardError=append:' + str(root / 'caller.log')]
        argv += ['--setenv=' + key for key in driver_env]
        argv += ['--', sys.executable, str(Path(__file__).resolve()), '--caller', str(root), '--route', args.route,
                 '--scripts', str(args.scripts)]
        subprocess.run(argv, env=driver_env, check=True, stdin=subprocess.DEVNULL, timeout=15)
        wait(lambda: (root / 'caller.json').is_file(), 'private caller ready')
        launched = json.loads((root / 'caller.json').read_text())
        before = wait(lambda: status(binary, env), 'core status')
        pid = int((Path(env['VQRO_STATE_DIR']) / 'serve.pid').read_text())
        known = identity(pid)
        assert known, 'core absent at readiness'
        sentinel_file = Path(env['VQRO_STATE_DIR']) / 'sentinel.pid'
        wait(sentinel_file.is_file, 'backend-lifetime stand-in started')
        sentinel = identity(int(sentinel_file.read_text()))
        assert sentinel, 'backend-lifetime stand-in absent'
        core_group = cgroup(pid)
        caller_group = unit_call('show', unit, '--property=ControlGroup', '--value', env=driver_env)
        inside = core_group == caller_group or core_group.startswith(caller_group + '/')
        assert cgroup(sentinel[0]) == core_group, 'stand-in did not inherit the core unit'
        report.update(core_identity=known, sentinel_identity=sentinel, epoch=before['epoch'], core_cgroup=core_group,
                      caller_cgroup=caller_group, caller=launched)
        assert inside == (args.baseline or args.limited), 'protected core must be outside caller unit; baseline/limited must remain inside'
        report['core_cwd'] = str((Path('/proc') / str(pid) / 'cwd').resolve())
        report['core_umask'] = process_umask(pid)
        assert report['core_cwd'] == launched['cwd'], 'core cwd changed'
        assert report['core_umask'] == launched['umask'], 'core umask changed'
        if not args.baseline and not args.limited:
            core_unit = core_group.rsplit('/', 1)[-1]
            report['service_main_pid'] = int(unit_call('show', core_unit, '--property=MainPID', '--value', env=driver_env))
            assert report['service_main_pid'] == pid, 'bootstrap did not exec in the service main PID'
            kernel_argv = (Path('/proc') / str(pid) / 'cmdline').read_bytes().split(b'\0')
            assert kernel_argv[1] == b'serve' and b'__core-exec' not in kernel_argv, 'bootstrap recursed or selected auto-start'
        if args.manager_environment:
            assert 'VQRO_HERDR' not in env and 'CORE_DETACH_MANAGER_ONLY_CONFIG' not in env
            core_unit = core_group.rsplit('/', 1)[-1]
            service_environment = unit_call('show', core_unit, '--property=Environment', '--value', env=driver_env)
            assert 'VQRO_HERDR=' in service_environment and 'CORE_DETACH_MANAGER_ONLY_CONFIG=' in service_environment, 'manager-side fixture was not delivered to the service'
            provider_file = Path(env['VQRO_STATE_DIR']) / 'provider.pid'
            wait(provider_file.is_file, 'provider PID observation')
            provider_pid = int(provider_file.read_text())
            report['environment_observations'] = {}
            keys = {'VQRO_HERDR', 'CORE_DETACH_MANAGER_ONLY_CONFIG', 'CORE_DETACH_CALLER_EMPTY', 'CORE_DETACH_CALLER_LITERAL'}
            for role, observed_pid in [('core', pid), ('provider', provider_pid), ('stand_in', sentinel[0])]:
                observed = selected_environment(observed_pid, keys)
                present = 'VQRO_HERDR' in observed and 'CORE_DETACH_MANAGER_ONLY_CONFIG' in observed
                assert present == args.environment_negative_control, role + ' manager-only absence not preserved'
                if present:
                    assert observed['VQRO_HERDR'] == '["/bin/false"]' and observed['CORE_DETACH_MANAGER_ONLY_CONFIG'] == 'inert-manager-only'
                else:
                    assert 'VQRO_HERDR' not in observed and 'CORE_DETACH_MANAGER_ONLY_CONFIG' not in observed
                assert observed.get('CORE_DETACH_CALLER_EMPTY') == ''
                assert observed.get('CORE_DETACH_CALLER_LITERAL') == env['CORE_DETACH_CALLER_LITERAL']
                report['environment_observations'][role] = {'pid': observed_pid, 'manager_only_present': present, 'empty_preserved': True, 'literal_preserved': True}
            report['manager_injection_observed_in_service'] = True
            report['manager_only_keys_configured'] = ['VQRO_HERDR', 'CORE_DETACH_MANAGER_ONLY_CONFIG']
            submissions = [json.loads(p.read_text()) for p in (root / 'submitted').glob('*.json')]
            assert len(submissions) == 1, 'bootstrap recursed or replayed service start'
            report['service_start_count'] = len(submissions)
        if args.limited:
            assert before['startup_notice'] == 'caller_restart_unprotected'
            observed_status = command(binary, env, 'status')
            assert 'vqro core is not protected from terminal restarts here' in observed_status.stdout
            assert 'next:' in observed_status.stdout
            report['limited_status_warning'] = observed_status.stdout
        if args.route in ('client', 'race'):
            # Only our exact known UI group; never a discovered/global process group.
            assert launched['ui_birth'] and identity(launched['ui_pid']) == tuple(launched['ui_birth']), 'caller UI exited before the kill control'
            os.killpg(launched['ui_pgid'], signal.SIGTERM)
            report['ui_group_term'] = True
        if args.route == 'race':
            submissions = [json.loads(p.read_text()) for p in (root / 'submitted').glob('*.json')]
            assert {row['role'] for row in submissions} == {'installer', 'client'} and len(submissions) == 2
            winner_unit = core_group.rsplit('/', 1)[-1]
            winner = next(row['role'] for row in submissions if row['unit'] == winner_unit)
            assert winner == args.race_winner, 'controlled scheduler did not produce the requested real winner'
            if winner == 'client':
                assert launched['effects']['adopted_competing_start'], 'installer did not adopt the client winner'
            for row in submissions:
                if row['unit'] != winner_unit:
                    wait(lambda: unit_call('show', row['unit'], '--property=MainPID', '--value', env=driver_env) in ('', '0'),
                         'losing candidate exits before stop', seconds=15)
            report['race_submissions'] = submissions
            report['race_actual_winner'] = winner
        # The unit owns the remaining caller tree, including any subreaper descendants.
        unit_call('kill', '--kill-whom=all', '--signal=TERM', unit, env=driver_env)
        wait(lambda: (root / 'caller-terms.json').is_file(), 'caller tree TERM observed')
        stop_attempted = True
        unit_call('stop', unit, env=driver_env)
        stopped = True
        caller_procs = Path('/sys/fs/cgroup') / caller_group.lstrip('/') / 'cgroup.procs'
        report['caller_remaining_pids'] = caller_procs.read_text().split() if caller_procs.exists() else []
        assert not report['caller_remaining_pids'], 'caller cgroup still contains processes'
        if args.baseline or args.limited:
            wait(lambda: identity(pid) != known, 'baseline dies with caller cgroup')
            report['unprotected_expected_exit'] = True
        else:
            after = wait(lambda: status(binary, env), 'core survives caller stop')
            assert identity(pid) == known and after['epoch'] == before['epoch'], 'replacement is not survival'
            report['same_identity_after_caller_stop'] = True
            core_stop_attempted = True
            stopped_core = command(binary, env, 'stop')
            report['stop'] = {'code': stopped_core.returncode, 'stdout': stopped_core.stdout, 'stderr': stopped_core.stderr}
            assert stopped_core.returncode == 0, 'explicit stop failed'
            wait(lambda: identity(pid) != known, 'explicit core stop native exit')
            assert identity(sentinel[0]) == sentinel, 'service cleanup swept backend-owned stand-in'
            report['backend_stand_in_survived_core_stop'] = True
        report['result'] = 'PASS'
    except BaseException as error:
        failure = error
        report['error'] = repr(error)
    finally:
        cleanup_errors = []
        if not stopped:
            try:
                # Only this freshly generated caller unit; no user session or live service.
                if stop_attempted:
                    raise RuntimeError('caller stop outcome unconfirmed; no replay')
                stop_attempted = True
                unit_call('stop', unit)
            except BaseException as error:
                cleanup_errors.append(repr(error))
        if known and identity(known[0]) == known:
            try:
                if core_stop_attempted:
                    raise RuntimeError('core is still live after an attempted stop; no replay')
                core_stop_attempted = True
                stopped_core = command(binary, env, 'stop')
                if stopped_core.returncode:
                    raise RuntimeError(stopped_core.stderr)
                wait(lambda: identity(known[0]) != known, 'cleanup native core exit')
            except BaseException as error:
                cleanup_errors.append(repr(error))
        operations = []
        for entry in (root / 'submitted').glob('*.json'):
            try:
                owned_unit = json.loads(entry.read_text())['unit']
                assert owned_unit.startswith('vqro-core-') and owned_unit not in before_units, 'unit was not freshly submitted by this fixture'
                main = unit_call('show', owned_unit, '--property=MainPID', '--value')
                if main not in ('', '0'):
                    if core_stop_attempted:
                        raise RuntimeError('core unit still has a main process after stop; no replay: ' + owned_unit)
                    unit_call('stop', owned_unit)
                    operations.append({'stop_own_unit': owned_unit})
                loaded = unit_call('show', owned_unit, '--property=LoadState', '--value')
                if loaded != 'not-found':
                    unit_call('reset-failed', owned_unit)
                    operations.append({'reset_own_unit': owned_unit})
            except BaseException as error:
                cleanup_errors.append(repr(error))
        try:
            sentinel_file = Path(env['VQRO_STATE_DIR']) / 'sentinel.pid'
            if sentinel is None and sentinel_file.is_file():
                candidate = int(sentinel_file.read_text())
                if (Path('/proc') / str(candidate)).exists():
                    assert (Path('/proc') / str(candidate)).stat().st_uid == os.getuid()
                    sentinel = identity(candidate)
            if sentinel and identity(sentinel[0]) == sentinel:
                os.kill(sentinel[0], signal.SIGTERM)  # Exact fixture PID/birth; never a user backend.
                wait(lambda: identity(sentinel[0]) != sentinel, 'stand-in native cleanup exit')
        except BaseException as error:
            cleanup_errors.append(repr(error))
        report['unit_cleanup_operations'] = operations
        try:
            caller_loaded = unit_call('show', unit, '--property=LoadState', '--value')
            if caller_loaded != 'not-found':
                unit_call('reset-failed', unit)
            after_units = unit_call('list-units', '--all', '--plain', '--no-legend', '--no-pager')
            (root / 'units-after.txt').write_text(after_units + '\n')
        except BaseException as error:
            cleanup_errors.append(repr(error))
        report['cleanup_errors'] = cleanup_errors
        report['cleanup'] = 'PASS' if not cleanup_errors else 'FAIL'
        (root / 'receipt.json').write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps({'root': str(root), 'result': report['result'], 'cleanup': report['cleanup']}), flush=True)
    if failure:
        raise failure
    assert report['cleanup'] == 'PASS'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--binary', type=Path)
    parser.add_argument('--scratch-parent', type=Path)
    parser.add_argument('--route', choices=['installer', 'client', 'race'], required=True)
    parser.add_argument('--race-winner', choices=['installer', 'client'], default='client')
    parser.add_argument('--baseline', action='store_true')
    parser.add_argument('--manager-environment', action='store_true', help='per-private-service manager-side Environment overlay fixture')
    parser.add_argument('--environment-negative-control', action='store_true', help='copied pre-fix image must really leak the fixture variables')
    parser.add_argument('--limited', action='store_true', help='mock manager unavailability; assert warning and native cgroup-exit limit')
    parser.add_argument('--scripts', type=Path, default=REPO / 'scripts')
    parser.add_argument('--caller', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.caller:
        caller(args.caller, args.route, args.scripts)
        return
    if not args.run or not args.binary or not args.scratch_parent:
        parser.error('explicit --run --binary --scratch-parent required; never ordinary unit discovery')
    if not sys.platform.startswith('linux') or any(key.startswith('HERDR_') for key in os.environ):
        parser.error('Linux and an env-i driver with no HERDR variables are required')
    if args.environment_negative_control and not args.manager_environment:
        parser.error('environment-negative-control requires manager-environment')
    if args.manager_environment and (args.baseline or args.limited or args.route == 'race'):
        parser.error('manager-environment cases use the direct installer/client routes only')
    args.scratch_parent.mkdir(parents=True, exist_ok=True)
    run_case(args)


if __name__ == '__main__':
    main()
