"""Opt-in single real Pi 1.5.2 saved-session timeout/recovery run.

Default is an offline dry proof (no Pi process). --run uses one private Pi CLI,
private HOME/config/session, isolated user/PID/network namespaces, an offline
public provider, and a loopback-only rejecting HTTP stub. No live credentials,
Herdr endpoint, external model, install, or replay. Evidence stays in --root.
"""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time

REPO = Path(__file__).resolve().parents[1]
KEY = 'vqro.saved-session.v1'


def run(args):
    root = args.root.resolve()
    assert args.parent_net != os.readlink('/proc/self/ns/net')
    assert not any(key.startswith('HERDR_') for key in os.environ)
    assert Path.home() == root / 'home'
    subprocess.run(['/usr/bin/ip', 'link', 'set', 'lo', 'up'], check=True)
    requests = []

    class Stub(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(503)
            self.end_headers()
        do_POST = do_GET

        def log_message(self, *_):
            pass

    server = HTTPServer(('127.0.0.1', 0), Stub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    agent = root / 'agent'
    agent.mkdir()
    (agent / 'settings.json').write_text(json.dumps({'retry': {'enabled': False}, 'compaction': {'enabled': False}}))
    extension = root / 'pi_accounts'
    shutil.copytree(REPO / 'extensions/pi_accounts', extension, ignore=shutil.ignore_patterns('__pycache__'))
    source = (extension / 'session.mjs').read_text()
    needle = 'export async function readSaved(file,previous'
    assert source.count(needle) == 1
    start = source.index('{', source.index(needle)) + 1
    # The only instrumentation: delay this observer, not Pi's native file/cache.
    slow = root / 'slow'
    injection = '\n  if (existsSync(' + json.dumps(str(slow)) + ')) await new Promise(resolve=>setTimeout(resolve,1800));'
    source = source[:start] + injection + source[start:]
    source = source.replace("import {constants} from 'node:fs';", "import {constants,existsSync} from 'node:fs';")
    (extension / 'session.mjs').write_text(source)
    provider = root / 'offline.ts'
    provider.write_text((REPO / 'tests/fixtures/pi_real_barrier.ts').read_text().replace(
        'http://127.0.0.1:1/never-used', 'http://127.0.0.1:' + str(server.server_port)))
    (root / 'release').touch()
    saved = root / 'saved.jsonl'
    session = '00000000-0000-4000-8000-000000000162'
    rows = [{'type': 'session', 'version': 3, 'id': session, 'timestamp': '2026-01-01T00:00:00.000Z', 'cwd': str(root)},
            {'type': 'custom', 'id': 'padding', 'parentId': None, 'customType': 'private-padding', 'data': 'x' * (12 * 1024 * 1024)}]
    rows += [{'type': 'custom', 'id': 'r' + str(i), 'parentId': 'r' + str(i-1) if i else 'padding',
              'customType': 'private-seed', 'data': i} for i in range(12)]
    saved.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    slow.touch()
    env = dict(os.environ, PI_CODING_AGENT_DIR=str(agent), PI_SKIP_VERSION_CHECK='1', A1_REAL_ROOT=str(root))
    argv = ['/usr/bin/node', str(args.package / 'dist/bundle/cli.js'), '--mode', 'rpc', '--session', str(saved),
            '--provider', 'a1-offline', '--model', 'barrier', '--thinking', 'off',
            '-e', str(extension / 'index.mjs'), '-e', str(provider)]
    output = []
    events = queue.Queue()
    receipt = {'version': '1.5.2', 'result': 'FAIL', 'session_bytes': saved.stat().st_size,
               'instrumentation': 'readSaved only: owned marker adds 1800ms asynchronous delay',
               'source_sha256': hashlib.sha256((REPO / 'extensions/pi_accounts/session.mjs').read_bytes()).hexdigest()}
    child = None
    try:
        with (root / 'stderr.log').open('wb') as stderr:
            child = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr)
            (root / 'native-pid').write_text(str(child.pid))

            def read():
                with (root / 'stdout.jsonl').open('wb') as log:
                    for line in child.stdout:
                        log.write(line)
                        log.flush()
                        try:
                            events.put(json.loads(line))
                        except ValueError:
                            pass
                    events.put({'native_exit': child.wait()})

            reader = threading.Thread(target=read, daemon=True)
            reader.start()

            def wait(predicate, label, seconds=25):
                end = time.monotonic() + seconds
                while time.monotonic() < end:
                    try:
                        event = events.get(timeout=max(0.01, end-time.monotonic()))
                    except queue.Empty:
                        break
                    output.append(event)
                    if 'native_exit' in event:
                        raise AssertionError(('native exited', event))
                    if predicate(event):
                        return event
                raise AssertionError('missing ' + label)

            def status(event):
                return json.loads(event['statusText']) if event.get('statusKey') == KEY and event.get('statusText') else {}

            def send(identifier, text):
                child.stdin.write((json.dumps({'id': identifier, 'type': 'prompt', 'message': text}) + '\n').encode())
                child.stdin.flush()

            miss = wait(lambda event: status(event).get('reason') == 'observation_budget', 'slow check')
            assert status(miss)['state'] == 'pending', status(miss)
            send('held', 'q162 held while checking')
            wait(lambda event: event.get('type') == 'response' and event.get('id') == 'held', 'held prompt response')
            assert not any(event.get('type') == 'message_end' and event.get('message', {}).get('role') == 'user' for event in output)
            slow.unlink()
            wait(lambda event: status(event).get('state') == 'current', 'fresh fast observation')
            send('recovered', 'q162 explicit new send after recovery')
            wait(lambda event: event.get('type') == 'agent_end', 'admitted recovered turn')
            assert any(event.get('type') == 'message_end' and event.get('message', {}).get('role') == 'user' for event in output)
            with saved.open('a') as file:
                file.write(json.dumps({'type': 'custom', 'id': 'foreign', 'parentId': None, 'customType': 'foreign', 'data': None}) + '\n')
            wait(lambda event: status(event).get('state') == 'stale', 'positive change fence')
            before = saved.read_bytes()
            send('fenced', 'q162 must stay fenced')
            wait(lambda event: event.get('type') == 'response' and event.get('id') == 'fenced', 'fenced prompt response')
            assert saved.read_bytes() == before, 'positive fence must not admit or rewrite input'
            assert not requests, requests
            receipt.update(result='PASS', timeout_is_pending=True, fast_check_resumes=True,
                           positive_change_latches=True, native_processes=1, external_model_calls=0,
                           loopback_requests=requests)
    finally:
        if child is not None:
            receipt['namespace_pids_at_stop'] = sorted(int(path.name) for path in Path('/proc').iterdir() if path.name.isdecimal())
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=5)
            receipt['native_exit'] = child.returncode
            receipt['native_pid_reaped'] = not Path('/proc/' + str(child.pid)).exists()
            receipt['namespace_pids_after_stop'] = sorted(int(path.name) for path in Path('/proc').iterdir()
                                                        if path.name.isdecimal() and int(path.name) != os.getpid())
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        (root / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
        if child is not None:
            assert receipt['native_pid_reaped'], 'owned native PID must be reaped'
            assert not receipt['namespace_pids_after_stop'], 'every descendant in the private PID namespace must be gone'
    print(json.dumps(receipt))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--package', type=Path, required=True)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--inside', action='store_true')
    parser.add_argument('--parent-net')
    args = parser.parse_args()
    args.root = args.root.resolve()
    args.package = args.package.resolve()
    assert json.loads((args.package / 'package.json').read_text())['version'] == '1.5.2'
    if not args.run:
        print(json.dumps({'dry_proof': True, 'Pi_started': False, 'root': str(args.root),
                          'package': str(args.package), 'namespace': 'private user/PID/network; only loopback up',
                          'environment': 'allowlist only; private HOME/XDG/config/temp; no HERDR_* or credentials',
                          'native_processes': 1, 'slow_observation_ms': 1800, 'saved_file_MiB': 12,
                          'checks': ['pending on timeout', 'no admission while checking', 'fresh fast recovery', 'positive fence retained'],
                          'provider': 'public offline stub; rejecting loopback HTTP server; external network unavailable'}))
        return
    if args.inside:
        run(args)
        return
    args.root.mkdir(parents=True, exist_ok=False)
    for name in ('home', 'tmp', 'config', 'cache', 'data', 'runtime'):
        (args.root / name).mkdir(mode=0o700)
    env = {'HOME': str(args.root / 'home'), 'PATH': '/usr/bin:/bin', 'TMPDIR': str(args.root / 'tmp'),
           'XDG_CONFIG_HOME': str(args.root / 'config'), 'XDG_CACHE_HOME': str(args.root / 'cache'),
           'XDG_DATA_HOME': str(args.root / 'data'), 'XDG_RUNTIME_DIR': str(args.root / 'runtime')}
    command = ['/usr/bin/unshare', '--user', '--map-root-user', '--pid', '--fork', '--mount-proc', '--net',
               '--kill-child=SIGTERM', sys.executable, str(Path(__file__).resolve()), '--run', '--inside',
               '--parent-net', os.readlink('/proc/self/ns/net'), '--root', str(args.root), '--package', str(args.package)]
    subprocess.run(command, env=env, check=True, timeout=120)


if __name__ == '__main__':
    main()
