"""POSIX descriptor-confined integration files. No config discovery or runtime execution.

Reuse the restore artifact directory guards. Every replacement is individually atomic;
a multi-file install is explicitly journaled by the caller, never called atomic as a whole.
"""
from contextlib import ExitStack, contextmanager
try:
    import fcntl
except ImportError:
    fcntl = None
import base64
import hashlib
import os
from pathlib import Path
import stat
import uuid

import tier1_assets as guards

MAX_BYTES = 192 * 1024 * 1024  # private original envelopes; a shared reporter itself is capped at 128 MiB


def digest(data):
    return hashlib.sha256(data).hexdigest()


def absolute(path):
    path = Path(path)
    if (not path.is_absolute() or '..' in path.parts or len(str(path).encode()) > 4096
            or any(ord(char) < 32 or 127 <= ord(char) < 160 for char in str(path))):
        raise ValueError('an explicit absolute path without parent traversal is required')
    return path


class Files:
    """Hold parent descriptors through read/CAS/write and revalidate their names.

    Missing ancestors are observed, not created, during preview. Newly created directories
    are private and individually flushed only after explicit install consent.
    """
    def __init__(self):
        if fcntl is None or not guards._secure_supported():
            raise NotImplementedError('secure POSIX integration files unavailable on this platform')

    def _parent(self, path, stack, create=False):
        path = absolute(path)
        fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, fd)
        links = []
        for name in path.parent.parts[1:]:
            try:
                child = guards._open_directory(fd, name)
            except FileNotFoundError:
                if not create:
                    return None, links
                os.mkdir(name, 0o700, dir_fd=fd)
                os.fsync(fd)
                child = guards._open_directory(fd, name)
            stack.callback(os.close, child)
            metadata = os.fstat(child)
            # Root/system ancestors are allowed; a target's owned ancestors may not be shared-writable.
            sticky_system = metadata.st_uid == 0 and metadata.st_mode & stat.S_ISVTX
            if metadata.st_uid not in (0, os.getuid()) or (metadata.st_mode & 0o022 and not sticky_system):
                raise ValueError('integration parent ownership or writable permissions are unsafe')
            links.append((fd, name, child))
            fd = child
        return fd, links

    @staticmethod
    def _verify(links):
        for parent, name, child in links:
            guards._same_entry(parent, name, child)

    def _read(self, parent, name, content=True):
        try:
            before = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return {'exists': False}
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid() or before.st_nlink != 1
                or before.st_mode & 0o022):
            raise ValueError('integration target must be an owned single-link regular file')
        if before.st_size > MAX_BYTES:
            raise ValueError('integration file exceeds bounded read')
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as source:
            opened = os.fstat(source.fileno())
            if guards._identity(before) != guards._identity(opened):
                raise ValueError('integration target changed while opening')
            data, hasher, size = bytearray() if content else None, hashlib.sha256(), 0
            while True:
                chunk = source.read(65536)
                if not chunk: break
                size += len(chunk)
                if size > MAX_BYTES: raise ValueError('integration file exceeds bounded read')
                hasher.update(chunk)
                if content: data.extend(chunk)
            after = os.fstat(source.fileno())
            if size != opened.st_size or (opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError('integration target changed while reading')
        result = {'exists': True, 'sha256': hasher.hexdigest(), 'mode': stat.S_IMODE(opened.st_mode),
                  'identity': [opened.st_dev, opened.st_ino], 'size': size}
        if content: result['data'] = base64.b64encode(data).decode('ascii')
        return result

    def read(self, path, *, content=True):
        path = absolute(path)
        with ExitStack() as stack:
            parent, links = self._parent(path, stack)
            value = self._read(parent, path.name, content) if parent is not None else {'exists': False}
            self._verify(links)
            value['parents'] = [[str(name), *guards._identity(os.fstat(fd))] for _, name, fd in links]
            return value

    @staticmethod
    def bytes(snapshot):
        return base64.b64decode(snapshot['data']) if snapshot['exists'] else None

    @contextmanager
    def lock(self, path):
        path = absolute(path)
        with ExitStack() as stack:
            parent, links = self._parent(path, stack, create=True)
            fd = os.open(path.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
            stack.callback(os.close, fd)
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_nlink != 1 or stat.S_IMODE(metadata.st_mode) != 0o600:
                raise ValueError('unsafe integration lock')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._verify(links)
            yield
            self._verify(links)

    def replace(self, path, expected, data, mode=0o600):
        """CAS immediately before adjacent atomic replacement; no implicit retry on uncertainty."""
        path = absolute(path)
        if data is not None and (not isinstance(data, bytes) or len(data) > MAX_BYTES):
            raise ValueError('integration write exceeds bound')
        if mode & ~0o777 or mode & 0o022:
            raise ValueError('unsafe integration mode')
        with ExitStack() as stack:
            parent, links = self._parent(path, stack, create=True)
            now = self._read(parent, path.name, False)
            if any(now.get(key) != expected.get(key) for key in ('exists', 'sha256', 'identity', 'mode')):
                raise ValueError('preview drift: file identity, digest or permissions changed')
            old_parents = expected.get('parents', [])
            current_parents = [[str(name), *guards._identity(os.fstat(fd))] for _, name, fd in links]
            if current_parents[:len(old_parents)] != old_parents:
                raise ValueError('preview drift: parent directory identity changed')
            self._verify(links)
            if data is None:
                if now['exists']:
                    os.unlink(path.name, dir_fd=parent)
                    os.fsync(parent)
                return
            temporary = '.' + path.name + '.vqro-' + uuid.uuid4().hex
            created = False
            try:
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                created = True
                with os.fdopen(fd, 'wb') as output:
                    os.fchmod(output.fileno(), mode)
                    output.write(data)
                    output.flush()
                    os.fsync(output.fileno())
                self._verify(links)
                fresh = self._read(parent, path.name, False)
                if any(fresh.get(key) != now.get(key) for key in ('exists', 'sha256', 'identity', 'mode')):
                    raise ValueError('concurrent edit before replacement; fresh preview required')
                os.rename(temporary, path.name, src_dir_fd=parent, dst_dir_fd=parent)
                created = False
                os.fsync(parent)
                self._verify(links)
                result = self._read(parent, path.name, False)
                if result.get('sha256') != digest(data) or result.get('mode') != mode:
                    raise ValueError('replacement verification failed; inspect journal, never replay')
                result['parents'] = current_parents
                return result  # retained, verified owned snapshot for a later consent-bound CAS; never reread drift as authority
            finally:
                if created:
                    os.unlink(temporary, dir_fd=parent)
