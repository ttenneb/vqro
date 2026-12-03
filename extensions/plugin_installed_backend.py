"""Finite installed-package backend reads. No native process, probe, registry or grant.

Descriptors originate in the canonical frontend verifier and are sealed by the restore
bundle. Every path is reconstructed from the SAME finite manifest/footprint before read.
"""
from contextlib import ExitStack
import copy
import hashlib
import os
from pathlib import Path
import re
import stat
import time

import tier1_assets as guards
from agent_integrations_files import Files
from vqro_plugin import parse_binding, PACKAGES
from vqro_plugin_plan import package_manifest


class PackageChanged(ValueError):
    pass


def descriptor(snapshot):
    """Internal verified-snapshot projection, not acceptance of arbitrary workspace data."""
    if snapshot.get('v') != 2 or snapshot.get('bytes_verified') is not True or snapshot.get('native_loaded') is not False:
        raise PackageChanged('installed_snapshot_unavailable')
    value = snapshot['profile']
    root = Path(snapshot['bundle']['root'])
    return {'v': 1, 'runtime': value['runtime'], 'family': value['family'],
            'binding': copy.deepcopy(snapshot['binding']), 'config_dir': value['config_dir'],
            'state_root': str(root.parents[3]), 'bundle': copy.deepcopy(snapshot['bundle']),
            'assets': copy.deepcopy(snapshot['assets']), 'entry': copy.deepcopy(snapshot['entry']),
            'policy': copy.deepcopy(snapshot['autoload']), 'receipt': copy.deepcopy(snapshot['receipt']),
            'executable_prefix': list(value['executable_argv'])}


def policy_paths(runtime, config_dir):
    """One finite native-discovery footprint shared by both host-side readers."""
    config = Path(config_dir)
    if runtime in ('pi', 'pi1'):
        return ([config / 'extensions' / name for name in
                 ('package.json', 'index.ts', 'index.js', '.gitignore', '.ignore', '.fdignore')]
                + [config / 'settings.json', config / 'extensions/vqro/package.json'])
    return [config / name for name in {'codex': ('config.toml', 'hooks.json'), 'claude': ('settings.json',)}[runtime]]


def _entry_members(fd, links):
    """Check the retained owned entry-directory descriptor, never pathname enumeration."""
    stable = lambda meta: (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns,
                           meta.st_ctime_ns, meta.st_mode, meta.st_uid, meta.st_nlink)
    before = stable(os.fstat(fd))
    # A dup shares a directory offset. Open '.' relative to the retained FD for
    # an independent fresh enumeration, without reopening a mutable pathname.
    fresh = os.open('.', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
    try:
        names = tuple(sorted(os.listdir(fresh)))
        if names != ('index.ts',):
            raise PackageChanged('installed_entry_directory_changed')
        entry = os.stat('index.ts', dir_fd=fresh, follow_symlinks=False)
        if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            raise PackageChanged('installed_entry_directory_changed')
        if stable(os.fstat(fresh)) != before:
            raise PackageChanged('installed_entry_directory_changed')
    finally:
        os.close(fresh)
    if stable(os.fstat(fd)) != before:
        raise PackageChanged('installed_entry_directory_changed')
    Files._verify(links)
    return before, names, stable(entry)


def _entry_members_unchanged(fd, links, initial):
    if _entry_members(fd, links) != initial:
        raise PackageChanged('installed_entry_directory_changed')


def retain_pi_entry_directory(config_dir, stack):
    # Canonical A writer owns only index.ts here; the eight package assets live
    # in the separate immutable digest tree, not as extra native entry siblings.
    parent, links = Files()._parent(Path(config_dir) / 'extensions/vqro/index.ts', stack)
    if parent is None:
        raise PackageChanged('installed_entry_directory_unavailable')
    initial = _entry_members(parent, links)
    # Keep the descriptor and compare both independent membership/identity
    # snapshots after all byte reads, before closing any retained descriptor.
    stack.callback(_entry_members_unchanged, parent, links, initial)


def _path(value):
    if (not isinstance(value, str) or not value or len(value.encode('utf-8')) > 4096
            or not value.isprintable() or not Path(value).is_absolute() or '..' in Path(value).parts
            or str(Path(value)) != value):
        raise PackageChanged('installed_path_invalid')
    return Path(value)


def _read(path, bound, deadline):
    try:
        with ExitStack() as stack:
            try:
                # Reuse exactly the frontend ancestor owner/shared-write policy,
                # including root-owned sticky system directories and missing parents.
                parent, links = Files()._parent(path, stack)
                if parent is None:
                    return {'exists': False}
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            except FileNotFoundError:
                return {'exists': False}
            stack.callback(os.close, fd)
            before = os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != os.getuid()
                    or before.st_mode & 0o022 or not 0 <= before.st_size <= bound):
                raise PackageChanged('installed_asset_changed')
            digest, size = hashlib.sha256(), 0
            while True:
                if time.monotonic() >= deadline:
                    raise PackageChanged('installed_verification_deadline')
                data = os.read(fd, min(65536, bound + 1 - size))
                if not data: break
                size += len(data)
                if size > bound: raise PackageChanged('installed_asset_changed')
                digest.update(data)
            after = os.fstat(fd)
            named = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            same = lambda meta: (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_mode)
            if same(before) != same(after) or same(before) != same(named) or size != before.st_size:
                raise PackageChanged('installed_asset_changed')
            for ancestor, name, child in links: guards._same_entry(ancestor, name, child)
            return {'exists': True, 'sha256': digest.hexdigest(), 'size': size, 'mode': stat.S_IMODE(before.st_mode)}
    except (OSError, RuntimeError):
        raise PackageChanged('installed_asset_unavailable') from None


def _matches(actual, expected):
    return (actual.get('exists') is True and type(expected.get('size')) is int
            and type(expected.get('mode')) is int and 0 <= expected['mode'] <= 0o777
            and not expected['mode'] & 0o022 and isinstance(expected.get('sha256'), str)
            and re.fullmatch(r'[0-9a-f]{64}', expected['sha256']) is not None
            and all(actual.get(key) == expected[key] for key in ('sha256', 'size', 'mode')))


def verify(value, state_root):
    """Actual execution-host reads, not an inference that D23 covers another tree."""
    try:
        with ExitStack() as stack:
            return _verify(value, state_root, stack)
    except PackageChanged:
        raise
    except (OSError, ValueError, TypeError, KeyError, NotImplementedError):
        raise PackageChanged('installed_descriptor_or_parent_invalid') from None


def _verify(value, state_root, stack):
    if not guards._secure_supported(): raise PackageChanged('installed_verification_unavailable')
    if not isinstance(value, dict) or type(value.get('v')) is not int or value['v'] != 1:
        raise PackageChanged('installed_descriptor_invalid')
    binding = parse_binding(value.get('binding'))
    runtime = value.get('runtime')
    if (binding['kind'] != 'package' or binding['selection'] != 'installed'
            or not isinstance(runtime, str) or runtime not in PACKAGES
            or PACKAGES[runtime] != (value.get('family'), binding['package_id'])):
        raise PackageChanged('installed_descriptor_invalid')
    state, config = _path(value.get('state_root')), _path(value.get('config_dir'))
    if state != _path(str(state_root)): raise PackageChanged('installed_state_root_changed')
    if runtime in ('pi', 'pi1'):
        retain_pi_entry_directory(config, stack)
    bundle = value.get('bundle')
    manifest = bundle.get('manifest') if isinstance(bundle, dict) else None
    if not isinstance(manifest, dict): raise PackageChanged('installed_manifest_invalid')
    package = manifest.get('package') or {}
    profile = {'legacy': False, 'runtime': runtime, 'family': value['family'],
               'package': package, 'installed_asset_revision': binding['asset_revision']}
    checked = package_manifest(profile, {'v': 2, 'runtimes': {runtime: {
        'family': value['family'], 'package': package, 'assets': manifest.get('assets')}}})
    if checked != manifest or package.get('id') != binding['package_id']:
        raise PackageChanged('installed_manifest_invalid')
    root = state / 'integrations/packages' / binding['package_id'] / checked['bundle_digest']
    if _path(bundle.get('root')) != root: raise PackageChanged('installed_bundle_root_changed')
    entry_path = config / {'pi': 'extensions/vqro/index.ts', 'pi1': 'extensions/vqro/index.ts',
                           'claude': 'settings.json', 'codex': 'hooks.json'}[runtime]
    expected = {str(root / row['path']): row for row in checked['assets']}
    entries = value.get('assets')
    if (not isinstance(entries, list) or len(entries) != len(expected) + 1
            or any(not isinstance(row, dict) for row in entries)
            or len({row.get('path') for row in entries}) != len(entries)
            or {row.get('path') for row in entries} != set(expected) | {str(entry_path)}):
        raise PackageChanged('installed_asset_set_changed')
    deadline = time.monotonic() + 10
    for row in entries:
        path = _path(row.get('path'))
        source = expected.get(str(path))
        if source and (row.get('sha256') != source['sha256'] or row.get('mode') != source['mode']
                       or row.get('relative_path') != source['path'] or row.get('role') != 'asset'):
            raise PackageChanged('installed_asset_descriptor_changed')
        if path == entry_path and (row != value.get('entry')
                or row.get('role') != ('asset' if value['family'] == 'pi' else 'config')
                or value['family'] == 'pi' and (row.get('mode') != 0o600 or row.get('size', 0) > 128 * 1024)):
            raise PackageChanged('installed_entry_descriptor_changed')
        bound = 128 * 1024 * 1024 if source and source['role'] == 'reporter' else 2 * 1024 * 1024
        if not _matches(_read(path, bound, deadline), row): raise PackageChanged('installed_asset_changed')
    paths = policy_paths(runtime, config)
    policy = value.get('policy')
    if (not isinstance(policy, list) or any(not isinstance(row, dict) for row in policy)
            or len(policy) != len(paths) or {row.get('path') for row in policy} != {str(path) for path in paths}):
        raise PackageChanged('installed_policy_set_changed')
    for row in policy:
        snapshot = row.get('snapshot') or {}
        actual = _read(_path(row['path']), 2 * 1024 * 1024, deadline)
        if (type(snapshot.get('exists')) is not bool or actual.get('exists') != snapshot['exists']
                or snapshot['exists'] and not _matches(actual, snapshot)):
            raise PackageChanged('installed_policy_changed')
    receipt = value.get('receipt') or {}
    receipt_path = state / 'integrations/profiles' / binding['profile'] / 'receipt.json'
    if _path(receipt.get('path')) != receipt_path or not _matches(_read(receipt_path, 2 * 1024 * 1024, deadline), receipt.get('snapshot') or {}):
        raise PackageChanged('installed_receipt_changed')
