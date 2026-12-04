"""Bounded private restore artifacts, published only after complete descriptor-anchored staging.

POSIX secure-dirfd support is required. There is deliberately no pathname-write fallback.
Callers select the closure and classify preparation errors; no source writes or discovery occur here.
"""
from contextlib import ExitStack
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

MAX_FILES = 64
MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
MANIFEST = 'manifest.json'
_RESERVED = {'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(1, 10)), *(f'lpt{i}' for i in range(1, 10))}


def _secure_supported():
    return (os.name == 'posix' and bool(getattr(os, 'O_NOFOLLOW', 0)) and bool(getattr(os, 'O_DIRECTORY', 0))
            and bool(getattr(os, 'O_NONBLOCK', 0))
            and hasattr(os, 'fchmod') and os.listdir in os.supports_fd
            and all(fn in os.supports_dir_fd for fn in (os.open, os.mkdir, os.stat, os.unlink, os.rmdir, os.rename))
            and os.stat in os.supports_follow_symlinks)


def _component(name):
    return (isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', name)
            and name not in ('.', '..') and not name.endswith('.')
            and name.split('.')[0].lower() not in _RESERVED)


def _relative(name):
    if not isinstance(name, str) or len(name) > 512 or not all(_component(part) for part in name.split('/')):
        raise ValueError('bundle paths must be safe portable relative names')
    return name


def _identity(metadata):
    return metadata.st_dev, metadata.st_ino


def _open_directory(parent, name):
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise ValueError('bundle path must contain only directories, not symlinks') from None
        raise


def _open_chain(path, stack):
    """Read-only traversal from /, retaining ancestors so publication can verify their identities."""
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stack.callback(os.close, fd)
    links = []
    for name in path.parts[1:]:
        child = _open_directory(fd, name)
        stack.callback(os.close, child)
        links.append((fd, name, child))
        fd = child
    return fd, links


def _mkdir_open(parent, name, stack, *, exclusive=False):
    created = False
    try:
        os.mkdir(name, 0o700, dir_fd=parent)
        created = True
    except FileExistsError:
        if exclusive:
            raise
    try:
        fd = _open_directory(parent, name)
    except BaseException:
        if created:
            os.rmdir(name, dir_fd=parent)
        raise
    stack.callback(os.close, fd)
    try:
        os.fchmod(fd, 0o700)
    except BaseException:
        if created:
            _same_entry(parent, name, fd)
            os.rmdir(name, dir_fd=parent)
        raise
    return fd


def _same_entry(parent, name, fd):
    metadata = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISDIR(metadata.st_mode) or _identity(metadata) != _identity(os.fstat(fd)):
        raise ValueError('bundle directory identity changed during staging')


def _exists(parent, name):
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def _clear_directory(fd):
    """Delete only entries under an owned unpublished directory, never following a link."""
    for name in os.listdir(fd):
        metadata = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(metadata.st_mode):
            child = _open_directory(fd, name)
            try:
                if _identity(metadata) != _identity(os.fstat(child)):
                    raise ValueError('cleanup child directory identity changed during open')
                _clear_directory(child)
                _same_entry(fd, name, child)
                os.rmdir(name, dir_fd=fd)
            finally:
                os.close(child)
        else:
            os.unlink(name, dir_fd=fd)


def clear_directory(fd):
    """Reclaim contents through a retained, caller-verified owned directory descriptor; keep its entry."""
    _clear_directory(fd)


def _copy_regular(source, destination, executable, remaining):
    parent, name = destination
    source = Path(os.path.abspath(source))
    with ExitStack() as stack:
        source_parent, _ = _open_chain(source.parent, stack)
        before = os.stat(source.name, dir_fd=source_parent, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError('bundle sources must be regular files, not symlinks')
        fd = os.open(source.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source_parent)
        with os.fdopen(fd, 'rb') as incoming:
            opened = os.fstat(incoming.fileno())
            if not stat.S_ISREG(opened.st_mode) or _identity(opened) != _identity(before):
                raise ValueError('bundle source changed during open')
            if opened.st_size > min(MAX_FILE_BYTES, remaining):
                raise ValueError('bundle byte limit exceeded')
            size, digest = 0, hashlib.sha256()
            out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            with os.fdopen(out, 'wb') as outgoing:
                os.fchmod(outgoing.fileno(), 0o700 if executable else 0o600)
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
                identity = _identity(os.fstat(outgoing.fileno()))
            return {'sha256': digest.hexdigest(), 'size': size, 'executable': executable, '_identity': identity}


def stage_bundle(root, nonce, files, executables=(), *, metadata=None, purpose=None):
    """Stage exact bytes; v3 fresh launches have a distinct sealed purpose from v2 restore."""
    if purpose is not None and (purpose != 'installed-launch' or metadata is None):
        raise ValueError('invalid bundle purpose')
    if metadata is not None:
        if not isinstance(metadata, dict) or len(metadata) > 16 or set(metadata) & {'v', 'nonce', 'files', 'purpose'}:
            raise ValueError('invalid reserved bundle metadata')
        encoded_metadata = json.dumps(metadata, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')
        if len(encoded_metadata) > MAX_MANIFEST_BYTES:
            raise ValueError('bundle metadata exceeds bound')
        metadata = json.loads(encoded_metadata)  # immutable-for-this-operation plain data snapshot
    if not _secure_supported():
        raise NotImplementedError('secure POSIX directory-descriptor staging is unavailable')
    root = Path(root)
    if not root.is_absolute() or '..' in root.parts:
        raise ValueError('an exact absolute core state directory is required')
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
    with ExitStack() as stack:
        root_fd, links = _open_chain(root, stack)
        tier1 = _mkdir_open(root_fd, 'tier1', stack)
        bundles = _mkdir_open(tier1, 'bundles', stack)
        links += [(root_fd, 'tier1', tier1), (tier1, 'bundles', bundles)]
        reservation_name = '.' + nonce + '.lock'
        reservation = _mkdir_open(bundles, reservation_name, stack, exclusive=True)
        temporary_name, temporary = None, None
        try:
            if _exists(bundles, nonce):
                raise FileExistsError('bundle nonce already exists')
            temporary_name = '.' + nonce + '-' + uuid.uuid4().hex
            temporary = _mkdir_open(bundles, temporary_name, stack, exclusive=True)
            records, identities, total = [], {}, 0
            for name in names:
                with ExitStack() as parents:
                    parent = temporary
                    parts = name.split('/')
                    for part in parts[:-1]:
                        parent = _mkdir_open(parent, part, parents)
                    record = _copy_regular(Path(files[name]), (parent, parts[-1]), name in executable_names,
                                           MAX_TOTAL_BYTES - total)
                identities[name] = record.pop('_identity')
                records.append({'path': name, **record})
                total += record['size']
            manifest = {'v': 3 if purpose == 'installed-launch' else 1 if metadata is None else 2, 'nonce': nonce, 'files': records}
            if purpose is not None:
                manifest['purpose'] = purpose
            if metadata is not None:
                manifest.update(metadata)
            encoded = (json.dumps(manifest, sort_keys=True,
                                  separators=(',', ':')) + '\n').encode('utf-8')
            if len(encoded) > MAX_MANIFEST_BYTES:
                raise ValueError('bundle manifest byte limit exceeded')
            fd = os.open(MANIFEST, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=temporary)
            with os.fdopen(fd, 'wb') as output:
                os.fchmod(output.fileno(), 0o600)
                output.write(encoded)
                output.flush()
                os.fsync(output.fileno())
                manifest_identity = _identity(os.fstat(output.fileno()))
            for parent, name, child in links:
                _same_entry(parent, name, child)
            for name in names:
                with ExitStack() as parents:
                    parent = temporary
                    parts = name.split('/')
                    for part in parts[:-1]:
                        parent = _open_directory(parent, part)
                        parents.callback(os.close, parent)
                    metadata = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
                    if not stat.S_ISREG(metadata.st_mode) or _identity(metadata) != identities[name]:
                        raise ValueError('bundle file identity changed during staging')
            metadata = os.stat(MANIFEST, dir_fd=temporary, follow_symlinks=False)
            if not stat.S_ISREG(metadata.st_mode) or _identity(metadata) != manifest_identity:
                raise ValueError('bundle manifest identity changed during staging')
            _same_entry(bundles, temporary_name, temporary)
            if _exists(bundles, nonce):
                raise FileExistsError('bundle nonce already exists')
            os.rename(temporary_name, nonce, src_dir_fd=bundles, dst_dir_fd=bundles)
            temporary_name = None  # never clean a published bundle
            final = root / 'tier1' / 'bundles' / nonce
            return {'root': final, 'manifest': final / MANIFEST, 'manifest_sha256': hashlib.sha256(encoded).hexdigest(),
                    'paths': {name: final / name for name in names}, 'nonce': nonce}
        finally:
            try:
                if temporary_name is not None and temporary is not None:
                    _clear_directory(temporary)
                    _same_entry(bundles, temporary_name, temporary)
                    os.rmdir(temporary_name, dir_fd=bundles)
            finally:
                _same_entry(bundles, reservation_name, reservation)
                os.rmdir(reservation_name, dir_fd=bundles)
