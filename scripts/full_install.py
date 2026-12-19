"""Normal Unix developer installation: stage, cut over, then qualify the new core.

Called by extension_release.py under the install lock. No old executable is run.
Every failure after the first published byte reports the precise cutover effects.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time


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


def carry_extras(r, installed, staged):
    previous = installed_tree(r, installed)
    carried = []
    if previous is None:
        return carried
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
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            carried.append(relative.as_posix())
    return carried


def stop_core(r, endpoint):
    try:
        peer = r.Peer(endpoint)
    except (FileNotFoundError, ConnectionRefusedError):
        return None
    with peer:
        old = peer.hello['epoch']
        peer.call('core.shutdown')  # One attempt. An unknown reply is never replayed.
    deadline = time.monotonic() + 8
    while endpoint.exists() and time.monotonic() < deadline:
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


def start_core(r, binary, physical, endpoint, effects):
    state = Path(os.environ.get('VQRO_STATE_DIR', Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'vqro'))
    state.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, VQRO_EXTENSIONS_DIR=str(physical), VQRO_SOCKET=str(endpoint),
               VQRO_STATE_DIR=str(state), PYTHONDONTWRITEBYTECODE='1')
    env.pop('VQRO_SOCKET_SOURCE', None)
    env.pop('VQRO_INSTALL_LOCKED', None)
    with (state / 'install-core.log').open('ab') as log:
        process = subprocess.Popen([str(binary), 'serve'], env=env, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, start_new_session=True)
    effects['new_core_pid'] = process.pid
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        r.require(process.poll() is None, 'new core exited; inspect install-core.log; no qualification written')
        pidfile = state / 'serve.pid'
        if endpoint.exists() and pidfile.exists() and pidfile.read_text().strip() == str(process.pid):
            try:
                peer = r.Peer(endpoint)
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.03)
                continue
            try:
                pidfile = state / 'serve.pid'
                r.require(pidfile.exists() and pidfile.read_text().strip() == str(process.pid),
                          'new endpoint is not the installer-started core; no qualification written')
                r.require(Path(peer.hello['state_dir']).resolve() == state.resolve(), 'new core state identity differs')
                return process, peer
            except BaseException:
                peer.close()
                raise
        time.sleep(0.03)
    raise r.Refused('new core did not become ready; inspect install-core.log; no qualification written')


def run(r, root, installed, bin_dir, endpoint):
    commit, qualified = source_identity(r, root)
    subprocess.run(['cargo', 'build', '--release'], cwd=root, check=True)
    target = Path(os.environ.get('CARGO_TARGET_DIR', root / 'target')) / 'release'
    target = target.absolute()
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
        carried = carry_extras(r, installed, staged)
        defaults = json.loads((staged / 'defaults.json').read_bytes())['extensions']
        checked = {spec['name']: spec for spec in defaults
                   if spec.get('enabled', True) and spec.get('kind') != 'provider'}
        r.private_load(target / 'vqro', staged, checked)
        r.require(source_identity(r, root) == (commit, qualified), 'source identity changed during full staging; nothing published')
        r.freeze(staged, commit)
        # Custom assets are preserved, but are not a source-qualified bundled closure.
        qualified = qualified and not carried
        backups = installed.parent / 'install-backups'
        r.packages.plain(backups)
        backups.mkdir(exist_ok=True)
        backup = Path(tempfile.mkdtemp(prefix=commit[:12] + '-', dir=backups))
        effects['backup'] = str(backup)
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
            r.require(process.poll() is None, 'installer-started core exited before qualification')
            baseline = r.record_baseline(root, installed, bin_dir, commit, peer,
                                         qualified=qualified, physical=staged)
            effects['receipt_written'] = True
            effects['new_core_epoch'] = baseline['core_epoch']
        effects['qualified'] = qualified
        effects['carried_custom_assets'] = carried
        effects['retention'] = r.retention_summary(installed)
        return effects
    except Exception as error:
        if published:
            raise r.Dispatched('full cutover stopped: ' + str(error) + '; effects=' + json.dumps(effects, sort_keys=True)) from error
        raise
    finally:
        if not published:
            r.remove_closure(staged)
