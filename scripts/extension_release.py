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
import re
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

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


class Rejected(Refused):
    """An explicit protocol rejection proves the transaction was not adopted."""
    def __init__(self, error):
        self.code = (error.get('data') or {}).get('kind', error.get('code'))
        super().__init__(str(error))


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
    def __init__(self, endpoint, *, identity=None):
        require(len(os.fsencode(endpoint)) <= 100, 'endpoint path exceeds portable Unix limit')
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.settimeout(10)
        try:
            self.socket.connect(str(endpoint))
            self.stream = self.socket.makefile('rwb')
            self.sequence = 0
            self.hello = self.call('hello', {'client': 'extension-release', 'identity': identity or {'kind': 'owner'}})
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
                error = reply['error']
                kind = (error.get('data') or {}).get('kind', error.get('code'))
                if kind in {'conflict', 'invalid', 'forbidden', 'not_found', 'unsupported',
                                         'too_large', 'stale_generation', 'overloaded'}:
                    raise Rejected(error)
                raise Dispatched(f'{method}: outcome not proven unadopted: {error}')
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


def record_baseline(root, installed, bin_dir, source_commit, peer=None, *, qualified=True, physical=None):
    if qualified:
        require(clean_commit(root) == source_commit, 'source commit differs from the pre-build commit')
    require(peer is not None and physical is not None, 'a validated new-core cutover is required before baseline recording')
    before = peer.call('workspace.snapshot')
    require(peer.hello.get('principal') not in (None, 'undeclared', 'owner-unset'), 'workspace owner attribution is unavailable')
    previous = entry(before, INSTALL_KEY)['value'] or {'declarations': {}}
    state = entry(before, KEY)['value'] or {'pins': {}}
    declarations, ops = {}, []
    for spec in json.loads((physical / 'defaults.json').read_bytes())['extensions']:
        if not any(arg.endswith('.py') for arg in spec['argv']):
            continue
        name = spec['name']
        row = entry(before, 'extension/' + name)
        if not isinstance(row['value'], dict):
            continue
        target = standard_fields(spec, physical)
        target['manifest'] = str(physical / 'manifests' / (name + '.json'))
        known = [standard_fields(spec, installed), standard_fields(spec, physical), target,
                 state['pins'].get(name, {}).get('to'), previous['declarations'].get(name)]
        if fields(row['value']) not in known:
            continue  # Keep customized declarations; they cannot use extension-only qualification.
        declarations[name] = target
        if fields(row['value']) != target:
            ops.append({'op': 'set', 'key': 'extension/' + name, 'expect': row['version'],
                        'value': set_fields(row['value'], target)})
    baseline = {'v': 2, 'qualified': qualified, 'commit': source_commit, 'root': str(installed),
                'binaries': binary_hashes(bin_dir), 'core_epoch': before['epoch'],
                'base_closure': str(physical), 'base_hash': tree_hash(physical), 'declarations': declarations}
    ops.append({'op': 'set', 'key': INSTALL_KEY, 'expect': entry(before, INSTALL_KEY)['version'], 'value': baseline})
    if entry(before, KEY)['version']:
        ops.append({'op': 'delete', 'key': KEY, 'expect': entry(before, KEY)['version']})
    peer.call('workspace.apply', {'ops': ops, 'note': 'pin full-install immutable extension baseline'})
    fd, temporary = tempfile.mkstemp(prefix='.receipt-', dir=installed.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(encoded(baseline) + b'\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, installed.parent / RECEIPT)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return baseline


def read_baseline(installed, bin_dir):
    path = installed.parent / RECEIPT
    packages.plain(path)
    require(path.is_file(), 'no qualified installed baseline; run an approved normal full install first')
    baseline = json.loads(path.read_bytes())
    require(baseline.get('v') == 2 and baseline.get('root') == str(installed), 'invalid baseline identity')
    require(baseline.get('qualified') is True, 'full-install source was dirty/unqualified; a clean approved full install is required')
    require(baseline['binaries'] == binary_hashes(bin_dir), 'installed binary bytes changed since baseline')
    require(str(installed.resolve()) == baseline['base_closure'], 'installed extension pointer changed since baseline')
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
    with tempfile.TemporaryDirectory(prefix='vqr-') as temporary:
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
                        missing = [command for name in affected for command in
                                   (facts[name].get('manifest') or {}).get('contributes', {}).get('commands', [])
                                   if re.fullmatch(r'[a-z][a-z0-9_-]*(?:\.[a-z0-9_-]+)+', command) and command not in commands]
                        if all(facts[name]['running'] for name in affected) and not missing:
                            break
                        time.sleep(0.05)
                    else:
                        raise Refused(f'private extension startup/command registration did not qualify; missing={missing}')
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
        require(before['epoch'] == baseline['core_epoch'], 'core restarted since full qualification; qualify a new full install')
        require(peer.hello.get('principal') not in (None, 'undeclared', 'owner-unset'), 'workspace owner attribution is unavailable')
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
            report['undo'] = 'Owner Undo returns to the previous extension version; retained closures remain available.'
            report['explicit_revert'] = {'method': 'workspace.revert', 'params': {'txn': result['txn']}}
            report['unit_evidence'] = {'applicable_to_released_extensions': False,
                'covers': 'BASELINE version until the next full install', 'affected': sorted(affected)}
            report['retention'] = retention_summary(installed)
            return report
        except Rejected:
            dispatched = False
            raise
        except Exception as error:
            if dispatched:
                raise Dispatched(f'switch dispatched; outcome may be partial/indeterminate: {error}; closure retained at {staged}') from error
            raise
        finally:
            if not dispatched:
                remove_closure(staged)


def retention_summary(installed):
    directories, allocated = [], 0
    for kind in ('extension-releases', 'install-backups'):
        parent = installed.parent / kind
        packages.plain(parent)
        if not parent.exists():
            continue
        for directory in parent.iterdir():
            packages.plain(directory)
            if not directory.is_dir():
                continue
            directories.append(str(directory))
            for path in directory.rglob('*'):
                packages.plain(path)
                if path.is_file():
                    info = path.stat()
                    allocated += getattr(info, 'st_blocks', (info.st_size + 511) // 512) * 512
    return {'automatic_pruning': False, 'retained_directory_count': len(directories),
            'allocated_bytes': allocated, 'directories': sorted(directories)}


def prune_unreferenced(installed, peer, *, apply=False, quiescent=False):
    """An explicit dry-run plan; observation is not a reference-admission fence."""
    require(not apply or quiescent, '--apply requires --confirm-quiescent and an operator-confirmed maintenance exclusion')
    parent = installed.parent / 'extension-releases'
    if not parent.exists():
        return {'dry_run': True, 'pruned': [], 'candidates': [], 'kept': []}
    references = encoded({'snapshot': peer.call('workspace.snapshot'),
                          'history': peer.call('workspace.history', {'limit': 500})})
    unused, kept = [], []
    for directory in sorted(parent.iterdir()):
        packages.plain(directory)
        marker = directory / CLOSURE_RECEIPT
        if directory.name.startswith('.prune-') or not directory.is_dir() or not marker.is_file():
            kept.append({'path': str(directory), 'why': 'unqualified tree; manual inspection required'})
        elif encoded(str(directory))[1:-1] in references:
            kept.append({'path': str(directory), 'why': 'current declaration, resource or Undo history reference'})
        else:
            proof = json.loads(marker.read_bytes())
            if proof.get('v') != 1 or proof.get('hash') != tree_hash(directory):
                kept.append({'path': str(directory), 'why': 'modified tree; manual inspection required'})
            else:
                unused.append(directory)
    unused.sort(key=lambda path: path.stat().st_mtime_ns, reverse=True)
    if unused:
        kept.append({'path': str(unused.pop(0)), 'why': 'one unreferenced previous backup'})
    result = {'dry_run': not apply, 'pruned': [], 'candidates': [str(path) for path in unused], 'kept': kept,
              'warning': 'No automatic reference fence: destructive pruning relies on the explicitly confirmed maintenance exclusion.'}
    if not apply or not unused:
        return result
    require(sys.stdin.isatty(), 'destructive pruning requires a human terminal and typed confirmation')
    confirmation = 'DELETE ' + json.dumps(result['candidates'])
    require(input('No concurrent writers or external/retiring lifetimes may use these closures.\nType exactly: '
                  + confirmation + '\n> ') == confirmation, 'prune confirmation did not match; nothing renamed')
    before = maintenance_snapshot(peer)
    time.sleep(2.1)  # Existing supervisor stop/reap bound; never stop a lifetime here.
    current = maintenance_snapshot(peer)
    require((before['epoch'], before['seq']) == (current['epoch'], current['seq']),
            'workspace changed during maintenance observation; pruning refused')
    receipt_dir = installed.parent / 'prune-receipts'
    packages.plain(receipt_dir)
    receipt_dir.mkdir(mode=0o700, exist_ok=True)
    receipt = receipt_dir / (uuid.uuid4().hex + '.json')
    result['receipt'] = str(receipt)
    renamed = []
    try:
        for directory in unused:
            latest = maintenance_snapshot(peer)
            refs = encoded({'snapshot': latest, 'history': peer.call('workspace.history', {'limit': 500})})
            require((latest['epoch'], latest['seq']) == (current['epoch'], current['seq'])
                    and encoded(str(directory))[1:-1] not in refs, 'new writer/reference observed before rename')
            quarantine = parent / ('.prune-' + uuid.uuid4().hex)
            directory.rename(quarantine)
            renamed.append((directory, quarantine))
            result['renamed_aside'] = [{'from': str(a), 'to': str(b)} for a, b in renamed]
            write_json(receipt, result)
        latest = maintenance_snapshot(peer)
        refs = encoded({'snapshot': latest, 'history': peer.call('workspace.history', {'limit': 500})})
        require((latest['epoch'], latest['seq']) == (current['epoch'], current['seq'])
                and all(encoded(str(path))[1:-1] not in refs for pair in renamed for path in pair),
                'new writer/reference observed after rename; restoring candidates')
        for directory, quarantine in renamed:
            remove_closure(quarantine)
            result['pruned'].append(str(directory))
            write_json(receipt, result)
        return result
    except Exception as error:
        for original, quarantine in renamed:
            if quarantine.exists() and not original.exists():
                quarantine.rename(original)
        result['error'] = str(error)
        write_json(receipt, result)
        if result['pruned']:
            raise Dispatched(f'pruning stopped after partial deletion; inspect receipt {receipt}: {error}') from error
        raise Refused(f'pruning refused; renamed candidates restored; receipt {receipt}: {error}') from error


def maintenance_snapshot(peer):
    snapshot = peer.call('workspace.snapshot')
    require(snapshot.get('safe_mode') is True, 'destructive pruning requires safe mode')
    require(not snapshot.get('resources'), 'external resource lifetimes are visible; pruning refused')
    require(all(not facts.get('running') and facts.get('status') not in ('starting', 'restarting')
                for facts in snapshot.get('extensions', {}).values()), 'active or retiring extension lifetime visible')
    require(all(facts.get('state') == 'disconnected' for facts in snapshot.get('providers', {}).values()),
            'external provider lifetime visible')
    clients = peer.call('client.list')['clients']
    require(all(client.get('author') == peer.hello['you'] for client in clients),
            'another client/workspace writer is visible; pruning refused')
    return snapshot


def write_json(destination, value):
    fd, temporary = tempfile.mkstemp(prefix='.receipt-', dir=destination.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(encoded(value) + b'\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def endpoint_default():
    state = Path(os.environ.get('VQRO_STATE_DIR', Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'vqro'))
    if os.environ.get('VQRO_SOCKET_SOURCE') == 'terminal' and 'VQRO_STATE_DIR' in os.environ:
        return state / 'vqro.sock'
    return Path(os.environ.get('VQRO_SOCKET', state / 'vqro.sock'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installed', type=Path, default=Path.home() / '.local/share/vqro/extensions')
    parser.add_argument('--bin-dir', type=Path, default=Path.home() / '.local/bin')
    parser.add_argument('--socket', type=Path, default=endpoint_default())
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--full', action='store_true')
    mode.add_argument('--prune', action='store_true')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--confirm-quiescent', action='store_true')
    args = parser.parse_args()
    installed, bin_dir = Path(os.path.abspath(args.installed)), Path(os.path.abspath(args.bin_dir))
    if (args.apply or args.confirm_quiescent) and not args.prune:
        parser.error('--apply/--confirm-quiescent are only valid with --prune')
    if os.environ.get('VQRO_INSTALL_LOCKED') != '1':
        packages.plain(installed.parent)
        installed.parent.mkdir(parents=True, exist_ok=True)
        lock = installed.parent / '.install.lock'
        packages.plain(lock)
        with lock.open('a') as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | (fcntl.LOCK_NB if args.prune else 0))
            except BlockingIOError:
                print('extension-release: another install/release is in progress; pruning refused', file=sys.stderr)
                return 1
            env = dict(os.environ, VQRO_INSTALL_LOCKED='1')
            return subprocess.run([sys.executable, __file__, *sys.argv[1:]], env=env).returncode
    dispatched = False
    try:
        if args.full:
            import full_install
            print(json.dumps(full_install.run(sys.modules[__name__], ROOT, installed, bin_dir, args.socket), indent=2))
        elif args.prune:
            with Peer(args.socket) as peer:
                print(json.dumps(prune_unreferenced(installed, peer, apply=args.apply,
                                                  quiescent=args.confirm_quiescent), indent=2))
        else:
            report = release(ROOT, installed, bin_dir, args.socket)
            print(json.dumps(report, indent=2))
            print('Only the listed supervised declarations were switched; core and UI connections were not restarted.')
            print('Notice arms may be revoked. Installed test.unit still tests the BASELINE version of released extensions until the next full install; that evidence is NOT APPLICABLE to the released versions.')
            print('Existing bridges keep their loaded image; new launches use selected assets. No agent input is replayed.')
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
