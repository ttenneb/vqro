"""Bounded, private restore artifacts. Callers select the closure and classify failures before effects.

No environment/default state path, source mutation, cache or credential/profile discovery.
Publication is one directory rename after all bytes and the manifest have been written.
A short per-nonce mkdir reservation prevents competing stagers from replacing a nonce.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

MAX_FILES = 64
# Debug hook binaries are currently about 100 MiB; keep a finite bound usable by the private E2E too.
MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
MANIFEST = 'manifest.json'
_RESERVED = {'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(1, 10)), *(f'lpt{i}' for i in range(1, 10))}


def _component(name):
    return (isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', name)
            and name not in ('.', '..') and not name.endswith('.')
            and name.split('.')[0].lower() not in _RESERVED)


def _relative(name):
    if not isinstance(name, str) or len(name) > 512 or not all(_component(part) for part in name.split('/')):
        raise ValueError('bundle paths must be safe portable relative names')
    return name


def _mode(path, mode):
    if os.name != 'nt':  # Windows chmod is not an owner-only ACL mechanism.
        os.chmod(path, mode)


def _reparse(metadata):
    return bool(getattr(metadata, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0))


def _directory(path):
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or _reparse(metadata):
        raise ValueError('bundle destination must be a directory, not a symlink')
    _mode(path, 0o700)


def _copy_regular(source, destination, executable, remaining):
    before = source.lstat()
    if not stat.S_ISREG(before.st_mode) or _reparse(before):
        raise ValueError('bundle sources must be regular files, not symlinks')
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    fd = os.open(source, flags)
    with os.fdopen(fd, 'rb') as incoming:
        opened = os.fstat(incoming.fileno())
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError('bundle source changed during open')
        if opened.st_size > min(MAX_FILE_BYTES, remaining):
            raise ValueError('bundle byte limit exceeded')
        size, digest = 0, hashlib.sha256()
        out = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
        with os.fdopen(out, 'wb') as outgoing:
            while True:
                chunk = incoming.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > min(MAX_FILE_BYTES, remaining):
                    raise ValueError('bundle byte limit exceeded')
                outgoing.write(chunk)
                digest.update(chunk)
            after = os.fstat(incoming.fileno())
            if size != opened.st_size or (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                    opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns):
                raise ValueError('bundle source changed during copy')
            outgoing.flush()
            os.fsync(outgoing.fileno())
        _mode(destination, 0o700 if executable else 0o600)
        return {'sha256': digest.hexdigest(), 'size': size, 'executable': executable}


def stage_bundle(root, nonce, files, executables=()):
    """Copy a complete closure into the exact supplied state root; errors never publish partial bundles.

    root must be an existing absolute directory with no symlink components. All returned paths are Paths.
    Manifest bytes are deterministic UTF-8 JSON; manifest_sha256 hashes those exact published bytes.
    Bounds include file bytes, not source metadata; executables must be a subset of the supplied names.
    """
    root = Path(root)
    if not root.is_absolute() or '..' in root.parts:
        raise ValueError('an exact absolute core state directory is required')
    for directory in (*reversed(root.parents), root):
        metadata = directory.lstat()
        if not stat.S_ISDIR(metadata.st_mode) or _reparse(metadata):
            raise ValueError('core state path must contain only directories, not symlinks')
    if not isinstance(nonce, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', nonce) or not _component(nonce):
        raise ValueError('invalid bundle nonce')
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES:
        raise ValueError('bundle file count is out of bounds')
    names = sorted(_relative(name) for name in files)
    normalized = {name.casefold() for name in names}
    if len(normalized) != len(names) or MANIFEST in normalized:
        raise ValueError('duplicate or reserved bundle path')
    for name in normalized:
        parts = name.split('/')
        if any('/'.join(parts[:i]) in normalized for i in range(1, len(parts))):
            raise ValueError('bundle file and directory paths conflict')
    if isinstance(executables, (str, bytes)):
        raise ValueError('executables must be a collection of bundle names')
    executable_names = set(executables)
    if not executable_names <= set(names):
        raise ValueError('executable name is absent from bundle')
    tier1, bundles = root / 'tier1', root / 'tier1' / 'bundles'
    _directory(tier1)
    _directory(bundles)
    final, reservation = bundles / nonce, bundles / ('.' + nonce + '.lock')
    # mkdir is exclusive even for dangling symlinks; remove only the reservation we created.
    reservation.mkdir(mode=0o700)
    temporary = None
    try:
        _mode(reservation, 0o700)
        if os.path.lexists(final):
            raise FileExistsError('bundle nonce already exists')
        temporary = Path(tempfile.mkdtemp(prefix='.' + nonce + '-', dir=bundles))
        _mode(temporary, 0o700)
        records, total = [], 0
        for name in names:
            destination = temporary / name
            for directory in reversed(destination.parent.relative_to(temporary).parents):
                if directory != Path('.'):
                    _directory(temporary / directory)
            if destination.parent != temporary:
                _directory(destination.parent)
            record = _copy_regular(Path(files[name]), destination, name in executable_names, MAX_TOTAL_BYTES - total)
            records.append({'path': name, **record})
            total += record['size']
        manifest = {'v': 1, 'nonce': nonce, 'files': records}
        encoded = (json.dumps(manifest, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')
        if len(encoded) > MAX_MANIFEST_BYTES:
            raise ValueError('bundle manifest byte limit exceeded')
        manifest_path = temporary / MANIFEST
        fd = os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
        with os.fdopen(fd, 'wb') as output:
            output.write(encoded)
            output.flush()
            os.fsync(output.fileno())
        _mode(manifest_path, 0o600)
        if os.path.lexists(final):
            raise FileExistsError('bundle nonce already exists')
        temporary.rename(final)
        temporary = None  # published bundles are never removed by cleanup
        return {'root': final, 'manifest': final / MANIFEST, 'manifest_sha256': hashlib.sha256(encoded).hexdigest(),
                'paths': {name: final / name for name in names}, 'nonce': nonce}
    finally:
        try:
            if temporary is not None:
                shutil.rmtree(temporary)
        finally:
            reservation.rmdir()
