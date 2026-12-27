"""Normal Unix developer installation: stage, cut over, then qualify the new core.

Called by extension_release.py under the install lock. No old executable is run.
Every failure after the first published byte reports the precise cutover effects.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import restart_offer


def source_identity(r, root):
    try:
        commit = r.git(root, 'rev-parse', 'HEAD').decode().strip()
        return commit, not r.git(root, 'status', '--porcelain', '--untracked-files=all').strip()
    except subprocess.CalledProcessError:
        return 'unversioned', False


def installed_tree(r, installed):
    r.packages.plain(installed.parent)
    if not installed.exists():
        r.require(not installed.is_symlink(), 'broken installed extension pointer')
        return None
    if installed.is_symlink():
        resolved = installed.resolve()
        r.require(resolved.parent == installed.parent / 'extension-releases', 'unmanaged installed extension pointer')
        r.packages.plain(resolved)
        return resolved
    r.packages.plain(installed)
    return installed


def historical_asset_hashes(r, root, destinations):
    """Read prior copy maps and their source versions; never execute old installers.

    Before the JSON map, the approved predecessor is the literal Unix root-Python
    copy rule. Only regular Git blobs selected at that revision are evidence.
    """
    mapping_path = 'scripts/extension-install-map.json'
    legacy_path = 'scripts/dev-install.sh'
    legacy_rule = 'cp extensions/*.py extensions/defaults.json "$HOME/.local/share/vqro/extensions/"'
    def blob(revision, path):
        try:
            return r.git(root, 'show', f'{revision}:{path}')
        except subprocess.CalledProcessError:
            return None
    def rows(revision):
        data = blob(revision, mapping_path)
        if data is None:
            script = blob(revision, legacy_path) or b''
            if legacy_rule.encode() not in [line.strip() for line in script.splitlines()]:
                return []
            return [{'source': 'extensions/' + name, 'destination': name} for name in destinations
                    if Path(name).parent == Path('.') and name.endswith('.py')]
        mapping = json.loads(data)
        r.require(mapping.get('version') == 1, 'unsupported historical install map')
        return [row for row in mapping['files'] if row.get('destination') in destinations
                and 'source' in row and 'unix' in row.get('platforms', ['unix', 'windows'])]
    try:
        map_versions = r.git(root, 'rev-list', 'HEAD', '--', mapping_path).decode().splitlines()
    except subprocess.CalledProcessError:
        return {}  # Unversioned full installs stay unqualified; preserve all extras.
    sources = {'extensions/' + name for name in destinations
               if Path(name).parent == Path('.') and name.endswith('.py')}
    for revision in map_versions:
        sources.update(row['source'] for row in rows(revision))
    revisions = r.git(root, 'rev-list', 'HEAD', '--', mapping_path, legacy_path, *sorted(sources)).decode().splitlines()
    result, hashes = {}, {}
    for revision in revisions:
        for row in rows(revision):
            source = r.packages.relative(row['source']).as_posix()
            destination = r.packages.relative(row['destination']).as_posix()
            record = r.git(root, 'ls-tree', '-z', revision, '--', source)
            if not record:
                continue
            mode, kind, object_id = record.split(b'\t', 1)[0].split()
            if mode not in (b'100644', b'100755') or kind != b'blob':
                continue
            if object_id not in hashes:
                hashes[object_id] = r.digest(r.git(root, 'cat-file', 'blob', object_id.decode()))
            result.setdefault(destination, {}).setdefault(hashes[object_id], {'commit': revision, 'source': source})
    return result


def carry_extras(r, root, installed, staged):
    previous = installed_tree(r, installed)
    result = {'carried': [], 'custom_hashes': {}, 'retired': []}
    if previous is None:
        return result
    files = []
    for path in previous.rglob('*'):
        r.packages.plain(path)
        relative = path.relative_to(previous)
        if '__pycache__' in relative.parts or relative.as_posix() in (r.RECEIPT, r.CLOSURE_RECEIPT):
            continue
        target = staged / relative
        if target.exists():
            continue
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            r.require(path.is_file(), f'unsupported existing extension asset: {path}')
            files.append((path, relative, target))
    historical = historical_asset_hashes(r, root, {relative.as_posix() for _, relative, _ in files}) if files else {}
    for path, relative, target in files:
        name, checksum = relative.as_posix(), r.digest(path.read_bytes())
        known = historical.get(name, {}).get(checksum)
        if known is not None:
            result['retired'].append(dict(known, path=name, sha256=checksum, installed_path=str(path)))
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        result['carried'].append(name)
        result['custom_hashes'][name] = r.digest(target.read_bytes())
    return result


def archive_retired(r, retired, backup):
    for asset in retired:
        source = Path(asset['installed_path'])
        r.packages.plain(source)
        target = backup / 'retired-assets' / r.packages.relative(asset['path'])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        r.require(r.digest(target.read_bytes()) == asset['sha256'], 'retired asset changed while archiving; nothing published')
        asset['archive_path'] = str(target)
    # The old immutable closure remains untouched for existing readers/Undo.
    # Only the new active closure omits the archived asset.


def stop_core(r, endpoint):
    try:
        peer = r.Peer(endpoint)
    except (FileNotFoundError, ConnectionRefusedError):
        return None
    with peer:
        old = peer.hello['epoch']
        old_state = peer.hello.get('state_dir')
        peer.call('core.shutdown')  # One attempt. An unknown reply is never replayed.
    deadline = time.monotonic() + 8
    while endpoint.exists() and time.monotonic() < deadline:
        # An open TUI can replace the endpoint before an absent-path sample.
        # A different epoch on the SAME locked state is observed old-core exit,
        # not permission to resend shutdown to the successor.
        try:
            successor = r.Peer(endpoint)
        except (OSError, r.Refused, r.Dispatched):
            time.sleep(0.03)
            continue
        with successor:
            if successor.hello['epoch'] != old:
                r.require(successor.hello.get('state_dir') == old_state, 'successor core state differs; cutover aborted')
                return old
        time.sleep(0.03)
    r.require(not endpoint.exists(), 'old core shutdown was not observed; cutover aborted')
    return old


def publish_binaries(r, target, bin_dir, backup, effects):
    bin_dir.mkdir(parents=True, exist_ok=True)
    (backup / 'bin').mkdir()
    # Back up every prior binary BEFORE the first replacement.
    for name in r.BINS:
        old = bin_dir / name
        r.packages.plain(old)
        if old.exists():
            shutil.copy2(old, backup / 'bin' / name)
    for name in r.BINS:
        fd, temporary = tempfile.mkstemp(prefix='.' + name + '-', dir=bin_dir)
        try:
            with os.fdopen(fd, 'wb') as stream, (target / name).open('rb') as source:
                shutil.copyfileobj(source, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, 0o755)
            os.replace(temporary, bin_dir / name)
            effects['binary_paths_changed'].append(str(bin_dir / name))
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def publish_extensions(r, installed, staged, backup, effects):
    installed_tree(r, installed)
    temporary = installed.parent / ('.extensions-' + staged.name)
    temporary.symlink_to(staged)
    try:
        if installed.exists() and not installed.is_symlink():
            installed.rename(backup / 'extensions')
            effects['legacy_extensions_moved_to'] = str(backup / 'extensions')
        os.replace(temporary, installed)
        effects['extensions_pointer_changed'] = str(installed)
    finally:
        if temporary.is_symlink():
            temporary.unlink()


CORE_CALLER_WARNING = ('vqro core is not protected from terminal restarts here — next: use an independent OS service '
                       '(on Linux, enable a user systemd manager and restart the core).')


class DetachedCore:
    """Observe a launcher-reported Linux PID/birth; never pretend it is our waitable child."""
    def __init__(self, pid):
        self.pid = pid
        self.birth = self._identity()

    def _identity(self):
        try:
            fields = (Path('/proc') / str(self.pid) / 'stat').read_text().rsplit(') ', 1)[1].split()
        except FileNotFoundError:
            return None
        return None if fields[0] == 'Z' else fields[19]

    def poll(self):
        return None if self.birth is not None and self._identity() == self.birth else 0

    def wait(self, timeout):
        deadline = time.monotonic() + timeout
        while self.poll() is None and time.monotonic() < deadline:
            time.sleep(0.03)
        if self.poll() is None:
            raise subprocess.TimeoutExpired('detached core exit observation', timeout)
        return 0


def launch_core(binary, state, env, effects):
    log_path = state / 'install-core.log'
    with log_path.open('ab') as log:
        if sys.platform.startswith('linux'):
            # Same internal launcher as the client. Its stdout is a bounded launch report;
            # the core's stdout/stderr go to the original install log, not this pipe.
            effects['core_start_submitted'] = True
            launched = subprocess.run([str(binary), '__detach', '--report', '--log-file', str(log_path), '--', str(binary), 'serve'],
                                      env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
                                      timeout=15, check=True, text=True)
            report = json.loads(launched.stdout)
            pid = report['pid']
            if type(pid) is not int or pid <= 0 or type(report['caller_isolation_limited']) is not bool:
                raise ValueError('invalid detached-core launch report; no replay')
            effects['core_start_mechanism'] = report['mechanism']
            if report['caller_isolation_limited']:
                print(CORE_CALLER_WARNING, file=sys.stderr)
                effects['core_start_warning'] = CORE_CALLER_WARNING
            return DetachedCore(pid)
        # Unix installer only: preserve the known-child proof on non-Linux platforms.
        # A new session is not launchd ownership or a containing-job escape guarantee.
        print(CORE_CALLER_WARNING, file=sys.stderr)
        effects['core_start_warning'] = CORE_CALLER_WARNING
        env = dict(env, VQRO_CORE_CALLER_ISOLATION_LIMITED='1')
        return subprocess.Popen([str(binary), 'serve'], env=env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=log, start_new_session=True)


def start_core(r, binary, physical, endpoint, effects):
    state = Path(os.environ.get('VQRO_STATE_DIR', Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'vqro'))
    state.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, VQRO_EXTENSIONS_DIR=str(physical), VQRO_SOCKET=str(endpoint),
               VQRO_STATE_DIR=str(state), PYTHONDONTWRITEBYTECODE='1')
    env.pop('VQRO_SOCKET_SOURCE', None)
    env.pop('VQRO_INSTALL_LOCKED', None)
    env.pop('VQRO_HOST_CONTEXT', None)
    env.pop('VQRO_OBSERVATION_CONTEXT', None)
    process = None
    start_attempted = False
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if endpoint.exists():
            try:
                peer = r.Peer(endpoint)
            except (FileNotFoundError, ConnectionRefusedError):
                peer = None
            if peer is not None:
                try:
                    expected = process.pid if process is not None and process.poll() is None else None
                    proof = r.verify_runtime(peer, binary, state, expected_pid=expected)
                    if expected == proof['pid'] and not sys.platform.startswith('linux'):
                        # Linux independently inspects the connected process environment;
                        # never replace that observation with our requested launch root.
                        proof['package_root'] = str(physical)
                    peer.runtime_proof = proof
                    effects['new_core_pid'] = proof['pid']
                    effects['runtime_proof'] = proof
                    effects['adopted_competing_start'] = expected != proof['pid']
                    if process is not None and process.pid != proof['pid']:
                        # The verified existing core won. Reap only our losing startup child.
                        try:
                            # A detached losing candidate can still be waiting on the
                            # winner's state lock. Observe within the existing total start
                            # deadline; it is not a waitable child and is never signalled.
                            remaining = max(0, deadline - time.monotonic()) if isinstance(process, DetachedCore) else 2
                            process.wait(timeout=remaining)
                        except subprocess.TimeoutExpired:
                            if isinstance(process, DetachedCore):
                                raise r.Refused('losing detached startup is still live; inspect install-core.log; no PID signal or replay')
                            process.terminate()
                            process.wait(timeout=3)
                        process = None
                    return process, peer
                except FileNotFoundError:
                    peer.close()  # The new core can bind before its pidfile is written.
                except BaseException:
                    peer.close()
                    raise
        if process is None and not start_attempted:
            start_attempted = True
            try:
                process = launch_core(binary, state, env, effects)
                effects['installer_start_pid'] = process.pid
            except Exception as error:
                # A client can win while our service exits before reporting its PID.
                # Observe the connected successor with full native verification, never
                # replay the launch or substitute the intermediate's PID as evidence.
                effects['core_start_unconfirmed'] = str(error)
                print('vqro: core start unconfirmed; checking the existing endpoint without replay', file=sys.stderr)
        elif process is not None and process.poll() is not None and not endpoint.exists():
            raise r.Refused('new core exited; inspect install-core.log; no qualification written')
        time.sleep(0.03)
    raise r.Refused('new core did not become ready; inspect install-core.log; no qualification written')


def build_release(root, names):
    # Let Cargo resolve its configuration hierarchy and relative environment paths.
    # Pin that root for both operations, then use this build's artifact paths (as
    # the Windows installer does), including any configured target-triple leaf.
    # Rebuild workspace release artifacts so older checkouts cannot reuse stale bytes.
    metadata = json.loads(subprocess.check_output(
        ['cargo', 'metadata', '--format-version', '1', '--no-deps'], cwd=root))
    target = Path(metadata['target_directory']).resolve()
    members = set(metadata['workspace_members'])
    subprocess.run(['cargo', 'clean', '--release', '--workspace', '--target-dir', str(target)], cwd=root, check=True)
    built = subprocess.run(['cargo', 'build', '--release', '--target-dir', str(target), '--message-format=json-render-diagnostics'],
                           cwd=root, check=True, stdout=subprocess.PIPE, text=True)
    artifacts = {}
    for line in built.stdout.splitlines():
        row = json.loads(line)
        name = row.get('target', {}).get('name')
        if row.get('reason') != 'compiler-artifact' or name not in names or not row.get('executable'):
            continue  # A library can legitimately share its binary's target name.
        if (name in artifacts or row.get('package_id') not in members or row['target'].get('kind') != ['bin']
                or row.get('profile', {}).get('test') or row.get('fresh') is not False):
            raise ValueError(f'build reported an unexpected, stale or duplicate binary: {name}')
        executable = Path(row['executable']).resolve()
        if executable.name != name or not executable.is_relative_to(target) or not executable.is_file():
            raise ValueError(f'build artifact does not match {name} inside the selected target: {executable}')
        artifacts[name] = executable
    if set(artifacts) != set(names):
        raise ValueError('build did not report every installed binary: ' + ', '.join(sorted(set(names) - artifacts.keys())))
    directories = {path.parent for path in artifacts.values()}
    if len(directories) != 1:
        raise ValueError('installed binaries span multiple target/profile directories; nothing installed')
    return directories.pop()


def run(r, root, installed, bin_dir, endpoint):
    commit, qualified = source_identity(r, root)
    prior_agent_assets = restart_offer.snapshot(installed_tree(r, installed), bin_dir)
    target = build_release(root, r.BINS)
    expected_binaries = r.binary_hashes(target)
    installed.parent.mkdir(parents=True, exist_ok=True)
    closures = installed.parent / 'extension-releases'
    r.packages.plain(closures)
    closures.mkdir(exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix='base-' + commit[:12] + '-', dir=closures))
    effects = {'binary_paths_changed': [], 'extensions_pointer_changed': None,
               'new_core_pid': None, 'receipt_written': False, 'staged_closure': str(staged)}
    published = False
    try:
        r.package(root, staged, target)
        extras = carry_extras(r, root, installed, staged)
        defaults = json.loads((staged / 'defaults.json').read_bytes())['extensions']
        checked = {spec['name']: spec for spec in defaults
                   if spec.get('enabled', True) and spec.get('kind') != 'provider'}
        r.private_load(target / 'vqro', staged, checked)
        r.require(source_identity(r, root) == (commit, qualified), 'source identity changed during full staging; nothing published')
        r.freeze(staged, commit, custom_assets=extras['custom_hashes'])
        backups = installed.parent / 'install-backups'
        r.packages.plain(backups)
        backups.mkdir(exist_ok=True)
        backup = Path(tempfile.mkdtemp(prefix=commit[:12] + '-', dir=backups))
        effects['backup'] = str(backup)
        archive_retired(r, extras['retired'], backup)
        effects['archived_retired_assets'] = extras['retired']
        receipt = installed.parent / r.RECEIPT
        r.packages.plain(receipt)
        if receipt.exists():
            receipt.rename(backup / r.RECEIPT)
            effects['old_receipt_moved_to'] = str(backup / r.RECEIPT)
        published = True
        publish_binaries(r, target, bin_dir, backup, effects)
        r.require(r.binary_hashes(bin_dir) == expected_binaries, 'new installed binary verification failed')
        effects['old_core_epoch'] = stop_core(r, endpoint)
        publish_extensions(r, installed, staged, backup, effects)
        process, peer = start_core(r, bin_dir / 'vqro', staged, endpoint, effects)
        with peer:
            r.require(peer.hello['epoch'] != effects['old_core_epoch'], 'new core epoch was not observed')
            r.require(process is None or process.poll() is None, 'installer-started core exited before qualification')
            r.require(peer.runtime_proof['image_sha256'] == expected_binaries['vqro']
                      and r.binary_hashes(bin_dir) == expected_binaries,
                      'installed images changed during cutover; no qualification published')
            snapshot = peer.call('workspace.snapshot')
            actual_root = peer.runtime_proof.get('package_root')
            actual_version = snapshot['entries'].get('doc/vqro/defaults', {}).get('value', {}).get('version')
            expected_version = json.loads((staged / 'defaults.json').read_bytes()).get('version', 1)
            qualified = qualified and actual_root == str(staged) and actual_version == expected_version
            effects['core_package_root'] = actual_root
            effects['defaults_version'] = {'observed': actual_version, 'expected': expected_version}
            baseline = r.record_baseline(root, installed, bin_dir, commit, peer,
                                         qualified=qualified, physical=staged, custom_assets=extras['custom_hashes'])
            effects['receipt_written'] = True
            effects['new_core_epoch'] = baseline['core_epoch']
            effects['attribution'] = baseline['attribution']
            effects['baseline_transaction'] = peer.last_baseline_transaction
            effects['explicit_revert'] = {'method': 'workspace.revert', 'params': {'txn': peer.last_baseline_transaction['txn']}}
        effects['qualified'] = qualified
        effects['carried_custom_assets'] = extras['carried']
        effects['custom_asset_hashes'] = extras['custom_hashes']
        effects['retention'] = r.retention_summary(installed)
        effects['agent_restart_offer'] = restart_offer.offer(prior_agent_assets, restart_offer.snapshot(staged, bin_dir))
        return effects
    except Exception as error:
        if published:
            raise r.Dispatched('full cutover stopped: ' + str(error) + '; effects=' + json.dumps(effects, sort_keys=True)) from error
        raise
    finally:
        if not published:
            r.remove_closure(staged)
