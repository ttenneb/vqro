"""Non-executing native-image capture/compare for explicit install and guarded restore.

Not an observer import. No process, version query, config writer, native store scan or
credential access. Uses the existing guarded descriptor layer; unsupported platforms refuse.
A fingerprint reports the inspected bytes, not a lifetime/atomic-exec guarantee.
"""
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import time

import tier1_assets as guards

MAX_IMAGE_BYTES = 512 * 1024 * 1024  # total, including interpreter + script; never truncate a hash
DEADLINE_SECONDS = 10


class NativeIdentityError(ValueError):
    def __init__(self, reason='runtime_changed'):
        self.reason = reason
        super().__init__(reason)


def _text(value):
    try:
        return isinstance(value, str) and 0 < len(value.encode('utf-8')) <= 4096 and value.isprintable()
    except UnicodeError:
        return False


def _prefix(value):
    if (not isinstance(value, (list, tuple)) or not 1 <= len(value) <= 2
            or any(not _text(word) or word.startswith('-') for word in value)
            or len(value) == 2 and any(not Path(word).is_absolute() for word in value)):
        raise NativeIdentityError('runtime_identity_invalid')
    return value


def _expected(value, count):
    if not isinstance(value, list) or len(value) != count:
        raise NativeIdentityError('runtime_identity_invalid')
    for image in value:
        if (not isinstance(image, dict) or set(image) != {'canonical_path', 'size', 'mtime_ns', 'sha256'}
                or not _text(image['canonical_path']) or not Path(image['canonical_path']).is_absolute()
                or type(image['size']) is not int or not 0 < image['size'] <= MAX_IMAGE_BYTES
                or not isinstance(image['mtime_ns'], str) or re.fullmatch(r'-?[0-9]{1,20}', image['mtime_ns']) is None
                or not isinstance(image['sha256'], str) or re.fullmatch(r'[0-9a-f]{64}', image['sha256']) is None):
            raise NativeIdentityError('runtime_identity_invalid')
    if sum(image['size'] for image in value) > MAX_IMAGE_BYTES:
        raise NativeIdentityError('runtime_identity_invalid')
    return value


def _same(left, right):
    return (left.st_dev, left.st_ino, left.st_size, left.st_mtime_ns) == (right.st_dev, right.st_ino, right.st_size, right.st_mtime_ns)


def capture(prefix, *, env=None, expected=None):
    """Explicit approved prefix only. `expected` rejects redirected paths BEFORE file reads.

    Installation callers capture after owner-approved native-layout/version Preview. Restore
    callers MUST pass the admitted expected images; they never adopt freshly changed bytes.
    Canonical resolution/inspection is bounded to these literal words, never a store scan.
    """
    prefix = _prefix(prefix)
    if not guards._secure_supported():
        raise NativeIdentityError('runtime_identity_unavailable')
    if expected is not None:
        _expected(expected, len(prefix))
    deadline = time.monotonic() + DEADLINE_SECONDS
    search_path = (os.environ if env is None else env).get('PATH', os.defpath)
    try:
        paths = []
        for index, word in enumerate(prefix):
            if index == 0 and not Path(word).is_absolute():
                word = shutil.which(word, path=search_path)
                if not word:
                    raise NativeIdentityError()
            path = Path(word).resolve(strict=True)
            if expected is not None and str(path) != expected[index]['canonical_path']:
                raise NativeIdentityError()
            paths.append(path)
        images, total = [], 0
        for index, path in enumerate(paths):
            with ExitStack() as stack:
                parent, links = guards._open_chain(path.parent, stack)
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                stack.callback(os.close, fd)
                before = os.fstat(fd)
                total += before.st_size
                if (not stat.S_ISREG(before.st_mode) or before.st_size <= 0 or total > MAX_IMAGE_BYTES
                        or time.monotonic() >= deadline):
                    raise NativeIdentityError()
                if expected is not None and (before.st_size != expected[index]['size']
                                             or str(before.st_mtime_ns) != expected[index]['mtime_ns']):
                    raise NativeIdentityError()
                digest, remaining = hashlib.sha256(), before.st_size
                while remaining:
                    if time.monotonic() >= deadline:
                        raise NativeIdentityError()
                    data = os.read(fd, min(1024 * 1024, remaining))
                    if not data:
                        raise NativeIdentityError()
                    digest.update(data)
                    remaining -= len(data)
                if os.read(fd, 1) or not _same(before, os.fstat(fd)):
                    raise NativeIdentityError()
                for ancestor, name, child in links:
                    guards._same_entry(ancestor, name, child)
                if not _same(before, os.stat(path.name, dir_fd=parent, follow_symlinks=False)):
                    raise NativeIdentityError()
                images.append({'canonical_path': str(path), 'size': before.st_size,
                               'mtime_ns': str(before.st_mtime_ns), 'sha256': digest.hexdigest()})
        # Recheck resolution too: an observed link retarget is not permission to execute the old path.
        for index, word in enumerate(prefix):
            if index == 0 and not Path(word).is_absolute():
                word = shutil.which(word, path=search_path)
            if word is None or Path(word).resolve(strict=True) != paths[index]:
                raise NativeIdentityError()
        if expected is not None and images != expected:
            raise NativeIdentityError()
        return images
    except NativeIdentityError:
        raise
    except (OSError, ValueError, TypeError, RuntimeError):
        raise NativeIdentityError() from None


def validate(prefix, expected):
    """Pure descriptor validation for a sealed plan, not a filesystem verification."""
    _expected(expected, len(_prefix(prefix)))


def verify(prefix, expected, *, env=None):
    validate(prefix, expected)
    capture(prefix, env=env, expected=expected)
