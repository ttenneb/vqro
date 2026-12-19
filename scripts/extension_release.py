#!/usr/bin/env python3
"""Qualified Unix extension releases; never build, auto-start, or restart a core.

The atomic switch is workspace.apply, not a mutable filesystem alias. Physical
closures remain available to old supervised processes and Undo.
"""
import argparse
import ast
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import install_extensions as packages
import install_extension_tests as suites
import install_observer_assets as observers

ROOT = Path(__file__).resolve().parents[1]
KEY = 'doc/vqro/extension-release'
INSTALL_KEY = 'doc/vqro/extension-install'
RECEIPT = '.install-receipt.json'
CLOSURE_RECEIPT = '.closure-receipt.json'
BINS = ('vqro-herdr', 'vqro-tmux', 'vqro-rex', 'vqro-bridge-pi',
        'vqro-bridge-codex', 'vqro-bridge-claude', 'vqro-claude-hook',
        'vqro-session-report', 'vqro')
FIELDS = ('argv', 'cwd', 'manifest')


class Refused(ValueError):
    pass


class Dispatched(RuntimeError):
    """A switch may have happened. Never turn this into a preflight refusal."""


def require(condition, message):
    if not condition:
        raise Refused(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], stderr=subprocess.PIPE)


def clean_commit(root):
    require(not git(root, 'status', '--porcelain', '--untracked-files=all').strip(),
            'source checkout is not clean; commit first')
    return git(root, 'rev-parse', 'HEAD').decode().strip()


def tree_hash(directory):
    """Complete code/data inventory, including modes; interpreter caches are not code inputs."""
    packages.plain(directory)
    require(directory.is_dir(), f'missing closure: {directory}')
    files = {}
    for path in sorted(directory.rglob('*')):
        packages.plain(path)
        relative = path.relative_to(directory)
        if '__pycache__' in relative.parts or path.name in (RECEIPT, CLOSURE_RECEIPT):
            continue
        if path.is_dir():
            continue
        require(path.is_file(), f'not a regular closure file: {path}')
        files[relative.as_posix()] = [digest(path.read_bytes()), path.stat().st_mode & 0o777]
    return digest(encoded(files))


def binary_hashes(bin_dir):
    result = {}
    for name in BINS:
        path = bin_dir / name
        packages.plain(path)
        require(path.is_file() and os.access(path, os.X_OK), f'missing executable: {path}')
        result[name] = digest(path.read_bytes())
    return result


def package(root, destination, bin_dir):
    """Use the same complete package producers as a normal install, not a changed-file copier."""
    packages.install(root, destination, platform='unix')
    suites.install_tests(root, destination)
    observers.install(root, bin_dir / 'vqro-session-report', destination)
    subprocess.run([sys.executable, '-B', str(root / 'scripts/check_manifest_deps.py'),
                    '--extensions', str(destination)], check=True)
    for path in destination.rglob('*.py'):
        compile(path.read_bytes(), str(path), 'exec')


class Peer:
    """One bounded, non-reconnecting owner connection; effects are sent once only."""
    def __init__(self, endpoint):
        require(len(os.fsencode(endpoint)) <= 100, 'endpoint path exceeds portable Unix limit')
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.settimeout(10)
        try:
            self.socket.connect(str(endpoint))
            self.stream = self.socket.makefile('rwb')
            self.sequence = 0
            self.hello = self.call('hello', {'client': 'extension-release'})
        except BaseException:
            self.socket.close()
            raise

    def call(self, method, params=None):
        self.sequence += 1
        self.stream.write(encoded({'jsonrpc': '2.0', 'id': self.sequence,
                                   'method': method, 'params': params or {}}) + b'\n')
        self.stream.flush()
        while True:
            line = self.stream.readline(16 * 1024 * 1024 + 1)
            require(line and len(line) <= 16 * 1024 * 1024, 'core disconnected or oversized reply; inspect state, never replay')
            reply = json.loads(line)
            if reply.get('id') != self.sequence:
                continue
            if 'error' in reply:
                raise Refused(f'{method}: {reply["error"]}')
            return reply['result']

    def close(self):
        self.stream.close()
        self.socket.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def fields(spec):
    return {key: spec[key] for key in FIELDS if key in spec}


def set_fields(spec, values):
    return dict({key: value for key, value in spec.items() if key not in FIELDS}, **values)


def entry(snapshot, key):
    return snapshot['entries'].get(key, {'version': 0, 'value': None})


def release_state(snapshot, baseline):
    state = entry(snapshot, KEY)['value']
    if state is None:
        return {'baseline': digest(encoded(baseline)), 'commit': baseline['commit'],
                'closures': {}, 'pins': {}}
    require(state.get('baseline') == digest(encoded(baseline)),
            'release state does not match the qualified full-install baseline')
    return state


def repin_ops(snapshot, state):
    """Only exact installer-owned path fields are restored; preserve user enable/settings choices."""
    ops = []
    for name, pin in state['pins'].items():
        row = entry(snapshot, 'extension/' + name)
        require(isinstance(row['value'], dict) and fields(row['value']) == pin['to'],
                f'{name}: release-pinned declaration was customized; resolve before a full install')
        ops.append({'op': 'set', 'key': 'extension/' + name, 'expect': row['version'],
                    'value': set_fields(row['value'], pin['from'])})
    if entry(snapshot, KEY)['version']:
        ops.append({'op': 'delete', 'key': KEY, 'expect': entry(snapshot, KEY)['version']})
    return ops


def freeze(directory, commit):
    """Never hot-edit a published closure; files and directories are read-only."""
    for path in directory.rglob('*'):
        packages.plain(path)
        if path.is_file():
            path.chmod(path.stat().st_mode & 0o555)
            with path.open('rb') as stream:
                os.fsync(stream.fileno())
    checksum = tree_hash(directory)
    (directory / CLOSURE_RECEIPT).write_bytes(encoded({'v': 1, 'commit': commit, 'hash': checksum}))
    (directory / CLOSURE_RECEIPT).chmod(0o444)
    for path in directory.rglob('*'):
        if path.is_dir():
            path.chmod(0o555)
    directory.chmod(0o555)
    # Persist the staged tree before a durable workspace transaction names it.
    with (directory / CLOSURE_RECEIPT).open('rb') as stream:
        os.fsync(stream.fileno())
    directories = [path for path in directory.rglob('*') if path.is_dir()]
    for path in [*reversed(directories), directory, directory.parent]:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    return checksum


def remove_closure(directory):
    packages.plain(directory)
    directory.chmod(0o700)
    for path in directory.rglob('*'):
        packages.plain(path)
        if path.is_dir():
            path.chmod(0o700)
    shutil.rmtree(directory)


def standard_fields(spec, directory):
    values = {'argv': [str(directory / arg) if arg.endswith('.py') else arg for arg in spec['argv']]}
    for key in ('cwd', 'manifest'):
        if key in spec:
            values[key] = spec[key]
    return values


def record_baseline(root, installed, bin_dir, source_commit, peer=None, *, qualified=True):
    commit = clean_commit(root) if qualified else git(root, 'rev-parse', 'HEAD').decode().strip()
    require(commit == source_commit, 'source commit differs from the pre-build commit')
    require(peer is not None, 'baseline pinning requires a running installed core; no baseline recorded')
    before = peer.call('workspace.snapshot')
    previous = entry(before, INSTALL_KEY)['value'] or {'declarations': {}}
    state = entry(before, KEY)['value'] or {'pins': {}}
    repin_ops(before, state)  # Refuse changed release-owned paths before staging.
    binaries = binary_hashes(bin_dir)
    closures = installed.parent / 'extension-releases'
    packages.plain(closures)
    closures.mkdir(exist_ok=True)
    physical = Path(tempfile.mkdtemp(prefix='base-' + commit[:12] + '-', dir=closures))
    dispatched = False
    try:
        package(root, physical, bin_dir)
        require(tree_hash(installed) == tree_hash(physical),
                'installed closure has missing, stale or modified files; no qualified baseline recorded')
        declarations, ops = {}, []
        defaults = json.loads((root / 'extensions/defaults.json').read_bytes())['extensions']
        for spec in defaults:
            if not any(arg.endswith('.py') for arg in spec['argv']):
                continue
            name = spec['name']
            row = entry(before, 'extension/' + name)
            if not isinstance(row['value'], dict):
                continue  # Never recreate a declaration the human removed.
            known = state['pins'].get(name, {}).get('to') or previous['declarations'].get(name)
            known = known or standard_fields(spec, installed)
            if fields(row['value']) != known:
                continue  # Preserve custom, non-installer-owned declarations.
            target = standard_fields(spec, physical)
            target['manifest'] = str(physical / 'manifests' / (name + '.json'))
            declarations[name] = target
            ops.append({'op': 'set', 'key': 'extension/' + name, 'expect': row['version'],
                        'value': set_fields(row['value'], target)})
        require(declarations, 'no installer-qualified bundled declarations to pin')
        baseline = {'v': 1, 'qualified': qualified, 'commit': commit, 'root': str(installed), 'binaries': binaries,
                    'closure': tree_hash(installed), 'base_closure': str(physical),
                    'base_hash': freeze(physical, commit), 'declarations': declarations}
        if qualified:
            require(clean_commit(root) == commit, 'checkout changed while recording baseline')
        ops.append({'op': 'set', 'key': INSTALL_KEY, 'expect': entry(before, INSTALL_KEY)['version'], 'value': baseline})
        if entry(before, KEY)['version']:
            ops.append({'op': 'delete', 'key': KEY, 'expect': entry(before, KEY)['version']})
        dispatched = True
        peer.call('workspace.apply', {'ops': ops, 'note': 'pin full-install immutable extension baseline'})
        fd, temporary = tempfile.mkstemp(prefix='.receipt-', dir=installed)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(encoded(baseline) + b'\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, installed / RECEIPT)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return baseline
    except Exception as error:
        if dispatched:
            raise Dispatched(f'full baseline switch dispatched; inspect state; retained {physical}: {error}') from error
        raise
    finally:
        if not dispatched:
            remove_closure(physical)


def read_baseline(installed, bin_dir):
    path = installed / RECEIPT
    packages.plain(path)
    require(path.is_file(), 'no qualified installed baseline; run an approved normal full install first')
    baseline = json.loads(path.read_bytes())
    require(baseline.get('v') == 1 and baseline.get('root') == str(installed), 'invalid baseline identity')
    require(baseline.get('qualified') is True, 'full-install source was dirty/unqualified; a clean approved full install is required')
    require(baseline['binaries'] == binary_hashes(bin_dir), 'installed binary bytes changed since baseline')
    require(baseline['closure'] == tree_hash(installed), 'installed extension closure changed since baseline')
    require(baseline['base_hash'] == tree_hash(Path(baseline['base_closure'])), 'immutable baseline closure changed')
    return baseline


def qualification(root, old, new):
    """Static ownership over the *installed* Python graph; unknown asset owners fail closed."""
    git(root, 'merge-base', '--is-ancestor', old, new)
    rows = packages.inventory(root, platform='unix')
    mapped = {row['source']: row['destination'] for row in rows if 'source' in row}
    changes = git(root, 'diff', '--no-renames', '--name-status', old, new).decode().splitlines()
    require(changes, 'no extension changes to release')
    changed = set()
    for change in changes:
        status, source = change.split('\t', 1)
        require(status == 'M' and source in mapped and source.startswith('extensions/'),
                f'unqualified or mixed change: {source}')
        destination = mapped[source]
        require(not destination.startswith(('clients/', 'pi_bridge/', 'pi_accounts/', 'tasking_tools/'))
                and destination not in ('defaults.json', 'vqro_ext.py', 'vqro_transport.py',
                                        'vqro_extension_names.py', 'vqro_provider.py', 'vqro_provider_stream.py'),
                f'client, bridge, defaults, wire SDK or native asset change: {source}')
        require(destination.endswith('.py') or destination.startswith('manifests/'),
                f'asset dependency ownership is not qualified: {source}')
        changed.add(destination)
    defaults = json.loads((root / 'extensions/defaults.json').read_bytes())['extensions']
    # Compare both import graphs so removing an old dependency still restarts its users.
    graphs = []
    for revision in (old, new):
        graph = {}
        for source, destination in mapped.items():
            if not destination.endswith('.py') or destination.startswith(('clients/', 'pi_bridge/')):
                continue
            tree = ast.parse(git(root, 'show', f'{revision}:{source}'), source)
            dependencies = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    require(node.func.id not in ('__import__', 'exec', 'eval'),
                            f'dynamic Python dependency is not qualified: {source}')
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    module = node.module or ''
                    if node.level:
                        parent = Path(destination).parent
                        for _ in range(node.level - 1):
                            parent = parent.parent
                        module = '.'.join((*parent.parts, module)).strip('.')
                    modules = [module, *(module + '.' + alias.name for alias in node.names)]
                else:
                    modules = []
                for module in modules:
                    require(not module.startswith('importlib'), f'dynamic dependency is not qualified: {source}')
                    stem = module.replace('.', '/')
                    for candidate in (stem + '.py', stem + '/__init__.py'):
                        if candidate in mapped.values():
                            dependencies.add(candidate)
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.endswith('.py'):
                    if node.value in mapped.values():
                        dependencies.add(node.value)
            graph[destination] = dependencies
        graphs.append(graph)
    affected = {}
    owned = set()
    for spec in defaults:
        starts = {arg for arg in spec['argv'] if arg.endswith('.py')}
        seen = set()
        pending = list(starts)
        while pending:
            path = pending.pop()
            if path in seen:
                continue
            seen.add(path)
            for graph in graphs:
                pending.extend(graph.get(path, set()) - seen)
        manifest = 'manifests/' + spec['name'] + '.json'
        seen.add(manifest)
        if seen & changed:
            require(starts and spec.get('kind') != 'provider', f'{spec["name"]}: non-Python provider closure is not qualified')
            affected[spec['name']] = spec
            owned |= seen & changed
    require(owned == changed, 'changed files have no fully qualified bundled extension owner: ' + ', '.join(sorted(changed - owned)))
    return affected


def private_load(binary, staged, affected):
    # Short socket path independent of a potentially deep install root; private HOME/providers.
    with tempfile.TemporaryDirectory(prefix='vqr-', dir=str(Path.home())) as temporary:
        root = Path(temporary)
        endpoint = root / 'p.sock'
        env = {key: os.environ[key] for key in ('PATH',) if key in os.environ}
        env.update(HOME=str(root), XDG_RUNTIME_DIR=str(root), HC_SOCKET=str(root / 'h.sock'),
                   HC_SESSION='extension-release-check', VQRO_HERDR='["/bin/false"]',
                   VQRO_STATE_DIR=str(root / 'state'), VQRO_SOCKET=str(endpoint),
                   VQRO_EXTENSIONS_DIR=str(staged), PYTHONDONTWRITEBYTECODE='1')
        with (root / 'core.log').open('wb') as log:
            child = subprocess.Popen([str(binary), 'serve', '--fake', '--safe'], env=env, stdout=log, stderr=log)
            try:
                deadline = time.monotonic() + 15
                while not endpoint.exists() and child.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                require(endpoint.exists(), 'private core did not start: ' + (root / 'core.log').read_text(errors='replace')[-2000:])
                with Peer(endpoint) as peer:
                    facts = peer.call('extension.list')['extensions']
                    for name in affected:
                        require(name in facts and not facts[name].get('manifest_error'), f'{name}: private manifest load failed')
                        peer.call('command.invoke', {'name': 'vqro.safe_mode.allow', 'args': {'name': name, 'on': True}})
                    while time.monotonic() < deadline:
                        facts = peer.call('extension.list')['extensions']
                        require(all(not facts[name].get('failure') and not facts[name].get('crashes_total') for name in affected),
                                'affected extension failed private startup')
                        commands = {command['name'] for command in peer.call('workspace.snapshot')['commands']}
                        if all(facts[name]['running'] for name in affected) and all(
                                command in commands for name in affected for command in
                                (facts[name].get('manifest') or {}).get('contributes', {}).get('commands', [])):
                            break
                        time.sleep(0.05)
                    else:
                        raise Refused('private extension startup/command registration did not qualify')
                    peer.call('core.shutdown')
                child.wait(timeout=5)
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=5)


def release(root, installed, bin_dir, endpoint):
    commit = clean_commit(root)
    baseline = read_baseline(installed, bin_dir)
    with Peer(endpoint) as peer:
        before = peer.call('workspace.snapshot')
        require(entry(before, INSTALL_KEY)['value'] == baseline,
                'running workspace baseline differs from installed receipt (Undo or incomplete full install); qualify a full install first')
        state = release_state(before, baseline)
        affected = qualification(root, state['commit'], commit)
        for closure, checksum in state['closures'].items():
            require(tree_hash(Path(closure)) == checksum, f'previous immutable closure changed: {closure}')
        ops, pins = [], dict(state['pins'])
        for name, spec in affected.items():
            row = entry(before, 'extension/' + name)
            require(isinstance(row['value'], dict), f'{name}: bundled declaration is absent')
            require(name in baseline['declarations'], f'{name}: declaration is not in the qualified baseline')
            original = baseline['declarations'][name]
            pin = pins.get(name, {'from': original, 'to': original})
            require(fields(row['value']) == pin['to'], f'{name}: declaration paths are not installer-qualified')
            pins[name] = pin
        # Eligibility checks above do not create directories or modify installed/workspace files.
        closures = installed.parent / 'extension-releases'
        packages.plain(closures)
        closures.mkdir(exist_ok=True)
        staged = Path(tempfile.mkdtemp(prefix=commit[:12] + '-', dir=closures))
        dispatched = False
        try:
            package(root, staged, bin_dir)
            private_load(bin_dir / 'vqro', staged, affected)
            require(clean_commit(root) == commit, 'checkout changed during staging')
            require(read_baseline(installed, bin_dir) == baseline, 'baseline changed during staging')
            after_stage = peer.call('workspace.snapshot')
            require(after_stage['epoch'] == before['epoch'], 'core epoch changed during staging')
            for name in affected:
                key = 'extension/' + name
                row = entry(before, key)
                require(entry(after_stage, key) == row, f'{name}: declaration changed during staging')
                target = standard_fields(affected[name], staged)
                target['manifest'] = str(staged / 'manifests' / (name + '.json'))
                pins[name] = {'from': pins[name]['from'], 'to': target}
                ops.append({'op': 'set', 'key': key, 'expect': row['version'],
                            'value': set_fields(row['value'], target)})
            checksum = freeze(staged, commit)
            active = {str(Path(pin['to']['manifest']).parent.parent) for pin in pins.values()}
            new_state = {'baseline': state['baseline'], 'commit': commit,
                         'closures': {path: value for path, value in state['closures'].items() if path in active}, 'pins': pins}
            new_state['closures'][str(staged)] = checksum
            ops.append({'op': 'set', 'key': KEY, 'expect': entry(before, KEY)['version'], 'value': new_state})
            dispatched = True  # From here even a failed write/reply can be indeterminate. Never replay/auto-undo.
            result = peer.call('workspace.apply', {'ops': ops, 'note': 'release qualified extension closure'})
            after = peer.call('workspace.snapshot')
            require(after['epoch'] == before['epoch'], 'core epoch changed after switch; inspect state')
            report = {'commit_from': state['commit'], 'commit_to': commit,
                      'core_epoch_before': before['epoch'], 'core_epoch_after': after['epoch'],
                      'core_epoch_unchanged': True, 'transaction': result, 'closure': str(staged),
                      'backups': [baseline['base_closure'], *state['closures']], 'extensions': {}}
            for name in affected:
                old = after_stage['extensions'][name]
                new = after['extensions'][name]
                report['extensions'][name] = {'old_generation': old['generation'],
                    'new_generation': new['generation'], 'old_running': old['running'],
                    'restarted': bool(old['running'] and new['running'] and old['generation'] != new['generation']),
                    'running': new['running'], 'status': new['status'], 'failure': new.get('failure'),
                    'observation': 'supervisor process facts, not native agent completion'}
            report['undo'] = 'Undo returns to the previous extension version; retained closures remain available.'
            try:
                report['retention'] = prune_unreferenced(installed, peer)
            except (ValueError, OSError, KeyError) as error:
                report['retention'] = {'warning': f'pruning not qualified; old closures retained: {error}'}
            return report
        except Exception as error:
            if dispatched:
                raise Dispatched(f'switch dispatched; outcome may be partial/indeterminate: {error}; closure retained at {staged}') from error
            raise
        finally:
            if not dispatched:
                remove_closure(staged)


def prune_unreferenced(installed, peer):
    """Keep all current/history/resource references and ONE additional unused backup.

    Unknown or modified trees are never deleted. The bounded history is requested
    in full (core horizon: 500 records); it is not inferred from recent activity.
    """
    parent = installed.parent / 'extension-releases'
    if not parent.exists():
        return {'pruned': [], 'kept': []}
    references = encoded({'snapshot': peer.call('workspace.snapshot'),
                          'history': peer.call('workspace.history', {'limit': 500})})
    unused, kept, pruned = [], [], []
    for directory in sorted(parent.iterdir()):
        packages.plain(directory)
        marker = directory / CLOSURE_RECEIPT
        if not directory.is_dir() or not marker.is_file():
            kept.append({'path': str(directory), 'why': 'unqualified tree; manual inspection required'})
        elif encoded(str(directory))[1:-1] in references:
            kept.append({'path': str(directory), 'why': 'current declaration, resource or Undo history reference'})
        else:
            proof = json.loads(marker.read_bytes())
            if proof.get('v') != 1 or proof.get('hash') != tree_hash(directory):
                kept.append({'path': str(directory), 'why': 'closure bytes changed; manual inspection required'})
            else:
                unused.append(directory)
    unused.sort(key=lambda path: path.stat().st_mtime_ns, reverse=True)
    for index, directory in enumerate(unused):
        if index == 0:
            kept.append({'path': str(directory), 'why': 'one unreferenced previous backup'})
        else:
            # Refresh before each removal: a just-created history/resource reference
            # is a reason to retain, never an excuse to delete an active tree.
            latest = encoded({'snapshot': peer.call('workspace.snapshot'),
                              'history': peer.call('workspace.history', {'limit': 500})})
            if encoded(str(directory))[1:-1] in latest:
                kept.append({'path': str(directory), 'why': 'new reference observed before pruning'})
                continue
            remove_closure(directory)
            pruned.append(str(directory))
    return {'pruned': pruned, 'kept': kept}


def offline_full_check():
    state = Path(os.environ.get('VQRO_STATE_DIR', Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'vqro'))
    workspace = state / 'workspace.json'
    require(not workspace.exists() or not any(key in json.loads(workspace.read_bytes()).get('entries', {})
                                              for key in (KEY, INSTALL_KEY)),
            'stopped core has release/baseline pins; start the installed core before a full install')


def endpoint_default():
    state = Path(os.environ.get('VQRO_STATE_DIR', Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'vqro'))
    if os.environ.get('VQRO_SOCKET_SOURCE') == 'terminal' and 'VQRO_STATE_DIR' in os.environ:
        return state / 'vqro.sock'
    return Path(os.environ.get('VQRO_SOCKET', state / 'vqro.sock'))


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == '--lock-run':
        # Hold one advisory install lock across the normal shell build/copy/switch,
        # or extension-only release. No separate process supervisor or replay.
        destination = Path.home() / '.local/share/vqro'
        packages.plain(destination)
        destination.mkdir(parents=True, exist_ok=True)
        lock = destination / '.install.lock'
        packages.plain(lock)
        with lock.open('a') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            env = dict(os.environ, VQRO_INSTALL_LOCKED='1')
            return subprocess.run(['sh', *sys.argv[2:]], env=env).returncode
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installed', type=Path, default=Path.home() / '.local/share/vqro/extensions')
    parser.add_argument('--bin-dir', type=Path, default=Path.home() / '.local/bin')
    parser.add_argument('--socket', type=Path, default=endpoint_default())
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--record-baseline', action='store_true')
    mode.add_argument('--full-check', action='store_true')
    mode.add_argument('--full-reconcile', action='store_true')
    parser.add_argument('--source-commit')
    parser.add_argument('--unqualified', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    installed, bin_dir = Path(os.path.abspath(args.installed)), Path(os.path.abspath(args.bin_dir))
    dispatched = False
    try:
        if args.record_baseline:
            if not args.socket.exists():
                offline_full_check()
                print('dev-install: no running core to pin; start the UI and repeat the approved full install to qualify extension-only releases')
                return 0
            with Peer(args.socket) as peer:
                baseline = record_baseline(ROOT, installed, bin_dir, args.source_commit, peer,
                                           qualified=not args.unqualified)
                try:
                    retention = prune_unreferenced(installed, peer)
                except (ValueError, OSError, KeyError) as error:
                    retention = {'warning': f'pruning unavailable; old closures retained: {error}'}
                print(json.dumps({'baseline': baseline, 'retention': retention}, indent=2))
        elif args.full_reconcile or args.full_check:
            if not args.socket.exists():
                # Never edit protected workspace state offline.
                offline_full_check()
                return 0
            with Peer(args.socket) as peer:
                snapshot = peer.call('workspace.snapshot')
                state = entry(snapshot, KEY)['value']
                if state is not None:
                    ops = repin_ops(snapshot, state)
                    if args.full_reconcile:
                        dispatched = True
                        print(json.dumps(peer.call('workspace.apply', {'ops': ops, 'note': 'restore full-install extension paths'})))
        else:
            report = release(ROOT, installed, bin_dir, args.socket)
            print(json.dumps(report, indent=2))
            print('Only the listed supervised declarations were switched; core and UI connections were not restarted.')
            print('Notice arms may be revoked; testing may need to run again. Existing bridges keep their loaded image; new launches use the selected assets. No agent input is replayed.')
    except Dispatched as error:
        print(f'extension-release: {error}; inspect state before retrying; nothing replayed', file=sys.stderr)
        return 1
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        status = 'dispatch attempted; inspect state, never replay' if dispatched else 'refused; installed files and declarations unchanged'
        print(f'extension-release: {error}; {status}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
