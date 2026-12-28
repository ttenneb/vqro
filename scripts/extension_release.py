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
import select
from pathlib import Path
import shutil
import socket
import struct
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
BUILD_WAIT_SECONDS = 5.0
MAX_RECORD_BYTES = 16 * 1024 * 1024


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


def cli_env(name):
    """Rust std::env::var ignores non-Unicode values rather than asserting them."""
    value = os.environ.get(name)
    if value is not None:
        try:
            value.encode('utf-8')
        except UnicodeEncodeError:
            return None
    return value


def configured_identity():
    """Match client::connect_with_deadlines: configured principal, otherwise no identity."""
    principal = cli_env('VQRO_PRINCIPAL')
    return {'kind': 'principal', 'principal': principal} if principal is not None and principal != 'undeclared' else None


def attribution(peer, snapshot):
    principal = peer.hello.get('principal')
    configured = cli_env('VQRO_PRINCIPAL')
    expected = configured if configured is not None and configured != 'undeclared' else entry(snapshot, 'doc/principals/owner')['value']
    clients = peer.call('client.list')['clients']
    tui = sorted({client.get('actor') for client in clients if client.get('client') == 'tui' and client.get('actor')})
    matches = principal not in (None, 'undeclared', 'owner-unset') and (tui == [principal] if tui else principal == expected)
    return {'identity': getattr(peer, 'identity', None),
            'host_context_selected': getattr(peer, 'host_context_selected', False),
            'actor': peer.hello.get('actor'), 'principal': principal,
            'connected_tui_principals': tui, 'default_tui_undo_matches': matches,
            'scope': 'observed connected TUIs; if none, the TUI rule under this configured environment; not authorization proof'}


class Peer:
    """One bounded, non-reconnecting owner connection; effects are sent once only."""
    def __init__(self, endpoint, *, identity=None):
        require(len(os.fsencode(endpoint)) <= 100, 'endpoint path exceeds portable Unix limit')
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.settimeout(10)
        try:
            self.socket.connect(str(endpoint))
            self.stream = self.socket.makefile('rwb', buffering=0)
            self._record_bytes = bytearray()
            self.sequence = 0
            self.identity = identity if identity is not None else configured_identity()
            hello = {'client': 'extension-release'}
            self.host_context_selected = False
            if self.identity is not None:
                hello['identity'] = self.identity
            else:
                # Match client::host_context_hello. Refusal is final: never downgrade.
                token = cli_env('VQRO_HOST_CONTEXT')
                if token:
                    hello['host_context'] = token
                    self.host_context_selected = True
            self.hello_params = hello
            self.hello = self.call('hello', hello)
        except BaseException:
            if hasattr(self, 'stream'):
                self.stream.close()
            self.socket.close()
            raise

    def _remaining_metadata_budget(self):
        deadline = getattr(self, '_metadata_deadline', None)
        if deadline is not None:
            remaining = deadline - time.monotonic()
            require(remaining > 0, 'core build identity is still unknown after the bounded wait; no release dispatched')
            return remaining
        return None

    def _wait_metadata(self, writing=False):
        while True:
            remaining = self._remaining_metadata_budget()
            if remaining is None:
                return
            try:
                readable, writable, failed = select.select(
                    [] if writing else [self.socket], [self.socket] if writing else [],
                    [self.socket], remaining)
            except InterruptedError:
                continue  # Retry readiness, never reset the original absolute deadline.
            self._remaining_metadata_budget()
            require(not failed and (writable if writing else readable),
                    'core build identity deadline expired; no release dispatched')
            return

    def _write_record(self, data):
        view = memoryview(data)
        while view:
            self._wait_metadata(writing=True)
            count = self.stream.write(view)
            self._remaining_metadata_budget()
            if count is None:
                continue  # Nonblocking write raced readiness; select again with the SAME budget.
            require(count > 0, 'core disconnected while writing; inspect state, never replay')
            view = view[count:]

    def _read_record(self):
        pending = getattr(self, '_record_bytes', None)
        if pending is None:
            pending = self._record_bytes = bytearray()
        chunk = bytearray(64 * 1024)
        while True:
            self._remaining_metadata_budget()
            end = pending.find(b'\n')
            if end >= 0:
                require(end + 1 <= MAX_RECORD_BYTES, 'oversized core reply; inspect state, never replay')
                line = bytes(pending[:end + 1])
                del pending[:end + 1]
                self._remaining_metadata_budget()
                return line
            require(len(pending) <= MAX_RECORD_BYTES, 'oversized core reply; inspect state, never replay')
            self._wait_metadata()
            count = self.stream.readinto(chunk)  # Unbuffered SocketIO: at most ONE recv, no hidden line loop.
            self._remaining_metadata_budget()
            if count is None:
                continue
            require(count > 0, 'core disconnected; inspect state, never replay')
            pending.extend(chunk[:count])

    def call_until(self, method, params, deadline):
        timeout = self.socket.gettimeout()
        self._metadata_deadline = deadline
        self.socket.setblocking(False)
        try:
            return self.call(method, params)
        finally:
            self._metadata_deadline = None
            self.socket.settimeout(timeout)

    def refresh_build(self, deadline):
        hello = self.call_until('hello', self.hello_params, deadline)
        require(hello['epoch'] == self.hello['epoch'], 'core epoch changed during build discovery; no release dispatched')
        self.hello = hello
        if hello.get('build') is None:
            return None  # Poll only small hello metadata while pending, not full inventories.
        return self.call_until('workspace.snapshot', {}, deadline)

    def call(self, method, params=None):
        self._remaining_metadata_budget()
        self.sequence += 1
        self._write_record(encoded({'jsonrpc': '2.0', 'id': self.sequence,
                                    'method': method, 'params': params or {}}) + b'\n')
        while True:
            line = self._read_record()
            reply = json.loads(line)
            self._remaining_metadata_budget()
            if reply.get('id') != self.sequence:
                continue
            if 'error' in reply:
                error = reply['error']
                kind = (error.get('data') or {}).get('kind', error.get('code'))
                outcome = (error.get('data') or {}).get('outcome')
                if outcome not in ('indeterminate', 'unknown', 'unconfirmed') and kind in {'conflict', 'invalid', 'forbidden', 'not_found', 'unsupported',
                                         'too_large', 'stale_generation', 'overloaded'}:
                    raise Rejected(error)
                raise Dispatched(f'{method}: outcome not proven unadopted: {error}')
            self._remaining_metadata_budget()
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


def freeze(directory, commit, *, custom_assets=None):
    """Never hot-edit a published closure; files and directories are read-only."""
    for path in directory.rglob('*'):
        packages.plain(path)
        if path.is_file():
            path.chmod(path.stat().st_mode & 0o555)
            with path.open('rb') as stream:
                os.fsync(stream.fileno())
    checksum = tree_hash(directory)
    (directory / CLOSURE_RECEIPT).write_bytes(encoded({'v': 1, 'commit': commit, 'hash': checksum,
                                                    'custom_assets': custom_assets or {}}))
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


def record_baseline(root, installed, bin_dir, source_commit, peer=None, *, qualified=True, physical=None, custom_assets=None):
    if qualified:
        require(clean_commit(root) == source_commit, 'source commit differs from the pre-build commit')
    require(peer is not None and physical is not None, 'a validated new-core cutover is required before baseline recording')
    before = peer.call('workspace.snapshot')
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
                'base_closure': str(physical), 'base_hash': tree_hash(physical), 'declarations': declarations,
                'attribution': attribution(peer, before), 'runtime': getattr(peer, 'runtime_proof', None),
                'custom_assets': custom_assets or {}}
    ops.append({'op': 'set', 'key': INSTALL_KEY, 'expect': entry(before, INSTALL_KEY)['version'], 'value': baseline})
    if entry(before, KEY)['version']:
        ops.append({'op': 'delete', 'key': KEY, 'expect': entry(before, KEY)['version']})
    peer.last_baseline_transaction = peer.call('workspace.apply', {'ops': ops, 'note': 'pin full-install immutable extension baseline'})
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
    require(baseline.get('qualified') is True, 'full-install source/runtime was unqualified; a clean approved full install is required')
    require(baseline['binaries'] == binary_hashes(bin_dir), 'installed binary bytes changed since baseline')
    require(str(installed.resolve()) == baseline['base_closure'], 'installed extension pointer changed since baseline')
    require(baseline['base_hash'] == tree_hash(Path(baseline['base_closure'])), 'immutable baseline closure changed')
    return baseline


def revision_inputs(root, revision, mapping):
    """Validate Git-selected inputs through the existing producers, not the checkout.

    The private snapshot is discarded after inventory validation; it is never an
    installation, and a historical symlink cannot masquerade as a regular input.
    """
    with tempfile.TemporaryDirectory(prefix='vqro-inputs-') as temporary:
        snapshot = Path(temporary)
        written = set()
        def materialize(name, data=None):
            relative = packages.relative(name)
            if name in written:
                return
            records = git(root, 'ls-tree', '-z', revision, '--', name).split(b'\0')[:-1]
            require(len(records) == 1 and records[0].split(b'\t', 1)[1] == os.fsencode(name)
                    and records[0].split(b' ', 1)[0] in (b'100644', b'100755'),
                    f'missing install source or non-regular Git input at {revision}: {name}')
            target = snapshot / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(git(root, 'show', f'{revision}:{name}') if data is None else data)
            written.add(name)
        materialize(packages.MAP)
        require(isinstance(mapping.get('files'), list), 'invalid install map files')
        for row in mapping['files']:
            require(isinstance(row, dict) and isinstance(row.get('platforms', []), list), 'invalid install map row')
            if 'source' in row and 'unix' in row.get('platforms', ['unix', 'windows']):
                materialize(row['source'])
        materialize('extensions/defaults.json')
        try:
            test_data = git(root, 'show', f'{revision}:extensions/tests.json')
        except subprocess.CalledProcessError:
            test_data = None
        if test_data is not None:
            materialize('extensions/tests.json', test_data)
            for files in json.loads(test_data)['suites'].values():
                for name in files:
                    materialize(name)
        rows = packages.inventory(snapshot, platform='unix')
        tests = suites.test_files(snapshot) if test_data is not None else {}
        defaults_data = (snapshot / 'extensions/defaults.json').read_bytes()
        return rows, tests, defaults_data


def qualification(root, old, new):
    """Static ownership over the *installed* Python graph; unknown asset owners fail closed."""
    git(root, 'merge-base', '--is-ancestor', old, new)
    old_map = json.loads(git(root, 'show', f'{old}:{packages.MAP}'))
    new_map = json.loads(git(root, 'show', f'{new}:{packages.MAP}'))
    require(old_map == new_map, 'install-map shape changed; a full install is required')
    rows, new_tests, defaults_data = revision_inputs(root, new, new_map)
    mapped = {row['source']: row['destination'] for row in rows if 'source' in row}
    def test_mapping(revision):
        try:
            return json.loads(git(root, 'show', f'{revision}:extensions/tests.json'))['suites']
        except subprocess.CalledProcessError:
            return {}
    old_tests = test_mapping(old)
    test_owners = {}
    for mapping in (old_tests, new_tests):
        for owner, files in mapping.items():
            for source in files:
                source = packages.relative(source).as_posix()
                require(Path(source).parent == Path('tests') and source.endswith('.py'), 'invalid mapped test source')
                test_owners.setdefault(source, set()).add(owner)
    # These package inputs are installed by the existing observer producer, not
    # ordinary uninstalled documentation/build tooling. Python helpers and mapped
    # suites keep their extension ownership even when also shipped as provenance.
    observer_inputs = {*observers.PI_ASSETS, 'extensions/observer-qualifications.json',
                       'tests/test_plugin_staging.py', 'scripts/check.sh', 'docs/spec/vqro-plugin-v0.md'}
    changes = git(root, 'diff', '--no-renames', '--name-status', '-z', old, new).split(b'\0')[:-1]
    changed, tested = set(), set()
    for index in range(0, len(changes), 2):
        status, source = changes[index].decode(), os.fsdecode(changes[index + 1])
        native = (source.endswith('.rs') or source.startswith(('src/', 'vendor/', 'build/', 'clients/',
                  'extensions/clients/', 'extensions/pi_bridge/', 'spikes/opentui/'))
                  or source in ('Cargo.toml', 'Cargo.lock', 'build.rs'))
        require(not native, f'native/client/bridge or mixed change: {source}')
        if source in test_owners:
            tested.update(test_owners[source])
            continue
        if source == 'extensions/tests.json':
            tested.update(owner for owner in old_tests.keys() | new_tests.keys()
                          if old_tests.get(owner) != new_tests.get(owner))
            continue
        if source not in mapped:
            require(source not in observer_inputs, f'mapped non-extension package asset changed: {source}')
            continue  # Uninstalled docs/research/tests/scripts are not release inputs.
        require(status == 'M' and source.startswith('extensions/'), f'unqualified or mixed change: {source}')
        destination = mapped[source]
        require(not destination.startswith(('clients/', 'pi_bridge/', 'pi_accounts/', 'tasking_tools/'))
                and destination not in ('defaults.json', 'vqro_ext.py', 'vqro_transport.py',
                                        'vqro_extension_names.py', 'vqro_provider.py', 'vqro_provider_stream.py'),
                f'client, bridge, defaults, wire SDK or native asset change: {source}')
        require(destination.endswith('.py') or destination.startswith('manifests/'),
                f'asset dependency ownership is not qualified: {source}')
        changed.add(destination)
    require(changed or tested, 'no installed extension changes to release')
    defaults = json.loads(defaults_data)['extensions']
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
        if seen & changed or spec['name'] in tested:
            require(starts and spec.get('kind') != 'provider', f'{spec["name"]}: non-Python provider closure is not qualified')
            affected[spec['name']] = spec
            owned |= seen & changed
    require(owned == changed, 'changed files have no fully qualified bundled extension owner: ' + ', '.join(sorted(changed - owned)))
    require(tested <= affected.keys(), 'mapped test owner is not a qualified bundled extension')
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
                with Peer(endpoint, identity={'kind': 'principal', 'principal': 'release-private-validation'}) as peer:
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


def qualified_build(peer, snapshot, baseline):
    """A new epoch is not a new image; qualify image bytes plus workspace CAS, not uptime."""
    binaries = baseline.get('binaries')
    expected = binaries.get('vqro') if isinstance(binaries, dict) else None
    require(isinstance(expected, str) and re.fullmatch('[0-9a-f]{64}', expected),
            'qualified baseline has no canonical core image hash; qualify a full install')
    for label, row in (('hello', peer.hello), ('snapshot', snapshot)):
        build = row.get('build') if isinstance(row, dict) else None
        observed = build.get('sha256') if isinstance(build, dict) else None
        require(observed == expected,
                f'{label} core image differs from the qualified baseline or is unknown; qualify a full install')
    return expected


def wait_qualified_build(peer, snapshot, baseline):
    """Only preflight metadata reads may repeat, inside one absolute five-second budget."""
    binaries = baseline.get('binaries')
    expected = binaries.get('vqro') if isinstance(binaries, dict) else None
    require(isinstance(expected, str) and re.fullmatch('[0-9a-f]{64}', expected),
            'qualified baseline has no canonical core image hash; qualify a full install')
    deadline = time.monotonic() + BUILD_WAIT_SECONDS
    while True:
        require(time.monotonic() < deadline,
                'core build identity is still unknown after the bounded wait; no release dispatched')
        known = []
        for label, row in (('hello', peer.hello), ('snapshot', snapshot)):
            build = row.get('build')
            if build is None:
                known.append(False)
            else:
                require(isinstance(build, dict) and build.get('sha256') == expected,
                        f'{label} core image differs from the qualified baseline; qualify a full install')
                known.append(True)
        if all(known):
            image = qualified_build(peer, snapshot, baseline)
            require(time.monotonic() < deadline,
                    'core build identity deadline expired before qualification; no release dispatched')
            return snapshot, image
        remaining = deadline - time.monotonic()
        require(remaining > 0, 'core build identity is still unknown after the bounded wait; no release dispatched')
        time.sleep(min(0.05, remaining))
        try:
            refreshed = peer.refresh_build(deadline)
            if refreshed is not None:
                snapshot = refreshed
        except (TimeoutError, OSError) as error:
            raise Refused('core build identity is still unknown within the bounded wait; no release dispatched') from error


def release(root, installed, bin_dir, endpoint):
    commit = clean_commit(root)
    baseline = read_baseline(installed, bin_dir)
    with Peer(endpoint) as peer:
        before = peer.call('workspace.snapshot')
        before, image = wait_qualified_build(peer, before, baseline)
        require(entry(before, INSTALL_KEY)['value'] == baseline,
                'running workspace baseline differs from installed receipt (Undo or incomplete full install); qualify a full install first')
        state = release_state(before, baseline)
        selected_attribution = attribution(peer, before)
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
        result = None
        try:
            package(root, staged, bin_dir)
            for name, checksum in baseline.get('custom_assets', {}).items():
                source = Path(baseline['base_closure']) / packages.relative(name)
                target = staged / packages.relative(name)
                require(not target.exists(), f'custom asset now collides with a package output: {name}')
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                require(digest(target.read_bytes()) == checksum, f'custom asset changed: {name}')
            private_load(bin_dir / 'vqro', staged, affected)
            require(clean_commit(root) == commit, 'checkout changed during staging')
            require(read_baseline(installed, bin_dir) == baseline, 'baseline changed during staging')
            after_stage = peer.call('workspace.snapshot')
            qualified_build(peer, after_stage, baseline)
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
            checksum = freeze(staged, commit, custom_assets=baseline.get('custom_assets', {}))
            active = {str(Path(pin['to']['manifest']).parent.parent) for pin in pins.values()}
            new_state = {'baseline': state['baseline'], 'commit': commit,
                         'closures': {path: value for path, value in state['closures'].items() if path in active}, 'pins': pins}
            new_state['closures'][str(staged)] = checksum
            ops.append({'op': 'set', 'key': KEY, 'expect': entry(before, KEY)['version'], 'value': new_state})
            dispatched = True  # From here even a failed write/reply can be indeterminate. Never replay/auto-undo.
            try:
                result = peer.call('workspace.apply', {'ops': ops, 'note': 'release qualified extension closure'})
            except Rejected:
                dispatched = False  # ONLY this request's definite non-adoption permits disposal.
                raise
            after = peer.call('workspace.snapshot')
            qualified_build(peer, after, baseline)
            require(after['epoch'] == before['epoch'], 'core epoch changed after switch; inspect state')
            report = {'commit_from': state['commit'], 'commit_to': commit, 'core_image_sha256': image,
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
            report['attribution'] = selected_attribution
            report['undo'] = ('Default TUI Undo returns to the previous extension version.'
                              if report['attribution']['default_tui_undo_matches'] else
                              'Default TUI Undo does not select this identity; use the exact workspace.revert below.')
            report['explicit_revert'] = {'method': 'workspace.revert', 'params': {'txn': result['txn']}}
            report['explicit_revert_command'] = "vqro call workspace.revert '" + json.dumps({'txn': result['txn']}) + "'"
            report['endpoint'] = str(endpoint)
            report['unit_evidence'] = {'applicable_to_released_extensions': False,
                'covers': 'BASELINE version until the next full install', 'affected': sorted(affected)}
            report['retention'] = retention_summary(installed)
            return report
        except Exception as error:
            if dispatched:
                outcome = f'switch ADOPTED with receipt {result}; subsequent observation/report failed' if result is not None else 'switch outcome INDETERMINATE'
                raise Dispatched(f'{outcome}: {error}; closure retained at {staged}') from error
            raise
        finally:
            if not dispatched:
                remove_closure(staged)


def local_core_process(peer):
    require(sys.platform.startswith('linux') and hasattr(socket, 'SO_PEERCRED'),
            'independent running-core image/package-root inspection is unavailable on this platform')
    pid, uid, _ = struct.unpack('3i', peer.socket.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i')))
    require(uid == os.getuid(), 'connected core is not owned by this user')
    return pid, Path('/proc') / str(pid)


def core_package_root(peer):
    proof = getattr(peer, 'runtime_proof', None)
    if proof and proof.get('package_root'):
        return Path(proof['package_root'])
    _, process = local_core_process(peer)
    # Select configuration only; never retain or publish other environment values.
    environment = {}
    for item in (process / 'environ').read_bytes().split(b'\0'):
        key, separator, value = item.partition(b'=')
        if separator and key in (b'HOME', b'VQRO_EXTENSIONS_DIR'):
            environment[key] = value
    if b'VQRO_EXTENSIONS_DIR' in environment:
        value = environment[b'VQRO_EXTENSIONS_DIR'].decode('utf-8')
        require(bool(value), 'core extensions override is empty; package root is unidentifiable')
        path = Path(value)
    else:
        require(bool(environment.get(b'HOME')), 'core HOME is absent/empty; package root is unidentifiable')
        home = Path(environment[b'HOME'].decode('utf-8'))
        require(home.is_absolute(), 'core HOME is relative; package root is unidentifiable')
        path = home / '.local/share/vqro/extensions'
    require(path.is_absolute(), 'core extension root is relative; refusing to guess its startup resolution')
    require(path.is_dir(), 'core package root does not exist as a directory; root is unidentifiable')
    return path.resolve(strict=True)


def verify_runtime(peer, binary, state, expected_pid=None):
    require(Path(peer.hello['state_dir']).resolve() == state.resolve(), 'core state identity differs')
    pidfile = state / 'serve.pid'
    pid = int(pidfile.read_text().strip())
    expected_hash = digest(binary.read_bytes())
    if sys.platform.startswith('linux') and hasattr(socket, 'SO_PEERCRED'):
        connected_pid, process = local_core_process(peer)
        require(pid == connected_pid, 'pidfile is not the connected core')
        before = (process / 'stat').read_text().rsplit(') ', 1)[1].split()[19]
        image = digest((process / 'exe').read_bytes())
        after = (process / 'stat').read_text().rsplit(') ', 1)[1].split()[19]
        require(before == after and pidfile.read_text().strip() == str(pid), 'core process identity changed during inspection')
        require(image == expected_hash, 'running core is not the NEW installed binary; no qualification published')
        return {'pid': pid, 'process_birth': before, 'epoch': peer.hello['epoch'], 'image_sha256': image,
                'package_root': str(core_package_root(peer)), 'proof': 'Linux connected peer PID and running executable bytes'}
    require(expected_pid == pid, 'competing core image is unidentifiable on this platform; no qualification published')
    return {'pid': pid, 'epoch': peer.hello['epoch'], 'image_sha256': expected_hash,
            'proof': 'known installer child; competing-start inspection unavailable'}


def retained_references(installed, peer, snapshot=None):
    snapshot = snapshot if snapshot is not None else peer.call('workspace.snapshot')
    references = {'snapshot': snapshot, 'history': peer.call('workspace.history', {'limit': 500})}
    if installed.is_symlink() or installed.exists():
        target = installed.resolve()
        packages.plain(target)
        references['installed_filesystem_target'] = str(target)
    receipt = installed.parent / RECEIPT
    packages.plain(receipt)
    if receipt.is_file():
        references['independent_install_receipt'] = json.loads(receipt.read_bytes())
    try:
        references['live_core_package_root'] = str(core_package_root(peer))
    except (OSError, ValueError, AttributeError) as error:
        references['unverified_core_root'] = str(error)
    return references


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
    roots = retained_references(installed, peer)
    require(not apply or 'unverified_core_root' not in roots, 'core package root is unidentifiable; destructive pruning refused')
    references = encoded(roots)
    unused, kept = [], []
    for directory in sorted(parent.iterdir()):
        packages.plain(directory)
        marker = directory / CLOSURE_RECEIPT
        if directory.name.startswith('.prune-') or not directory.is_dir() or not marker.is_file():
            kept.append({'path': str(directory), 'why': 'unqualified tree; manual inspection required'})
        elif 'unverified_core_root' in roots or encoded(str(directory))[1:-1] in references:
            kept.append({'path': str(directory), 'why': 'installed/core root, current state/history reference, or unverified core root'})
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
            latest_roots = retained_references(installed, peer, latest)
            require('unverified_core_root' not in latest_roots, 'core package root became unidentifiable; pruning refused')
            refs = encoded(latest_roots)
            require((latest['epoch'], latest['seq']) == (current['epoch'], current['seq'])
                    and encoded(str(directory))[1:-1] not in refs, 'new writer/reference observed before rename')
            quarantine = parent / ('.prune-' + uuid.uuid4().hex)
            directory.rename(quarantine)
            renamed.append((directory, quarantine))
            result['renamed_aside'] = [{'from': str(a), 'to': str(b)} for a, b in renamed]
            write_json(receipt, result)
        latest = maintenance_snapshot(peer)
        latest_roots = retained_references(installed, peer, latest)
        require('unverified_core_root' not in latest_roots, 'core package root became unidentifiable; restoring candidates')
        refs = encoded(latest_roots)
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
            report = full_install.run(sys.modules[__name__], ROOT, installed, bin_dir, args.socket)
            dispatched = True
            print(json.dumps(report, indent=2))
        elif args.prune:
            with Peer(args.socket) as peer:
                report = prune_unreferenced(installed, peer, apply=args.apply, quiescent=args.confirm_quiescent)
                dispatched = bool(report['pruned'])
                print(json.dumps(report, indent=2))
        else:
            report = release(ROOT, installed, bin_dir, args.socket)
            dispatched = True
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
