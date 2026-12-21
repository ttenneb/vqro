"""Protect a shared Cargo target from artifacts built by another checkout.

check.sh holds the target-local lock for the whole workload, after service
bootstrap; standalone preparation takes the same lock. Inherited descriptors
are reused without unlocking the caller's open-file description. Legacy outer
<target>.lock wrappers may nest: external first, internal second; internal
holders never acquire the external lock. The marker is not itself a lock.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def inherited_lock(target):
    """Find an inherited descriptor for our lock, without trusting an env flag."""
    path = Path(target).resolve() / '.vqro-check.lock'
    try:
        expected = path.stat()
    except FileNotFoundError:
        return None
    for directory in ('/dev/fd', '/proc/self/fd'):
        try:
            descriptors = os.listdir(directory)
            break
        except OSError:
            continue
    else:
        raise RuntimeError('cannot inspect inherited target lock descriptors')
    for name in descriptors:
        if not name.isdigit():
            continue
        fd = int(name)
        try:
            actual = os.fstat(fd)
            if (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
                continue
            # Shared open-file descriptions reenter successfully. A separate
            # descriptor blocked by another holder is not proof of ownership.
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            continue
    return None


@contextmanager
def target_lock(target):
    target = Path(target).resolve()
    target.mkdir(parents=True, exist_ok=True)
    borrowed = inherited_lock(target)
    if borrowed is not None:
        yield borrowed
        return  # Never unlock the parent's shared open-file description.
    path = target / '.vqro-check.lock'
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f'check: waiting for target lock {path}', flush=True)
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def prepare(checkout, target):
    with target_lock(target):
        prepare_locked(checkout, target)


def prepare_locked(checkout, target):
    checkout, target = Path(checkout).resolve(strict=True), Path(target).resolve()
    target.mkdir(parents=True, exist_ok=True)
    marker = target / '.vqro-check-source.json'
    head = subprocess.check_output(['git', '-C', str(checkout), 'rev-parse', 'HEAD'], text=True).strip()
    previous = None
    try:
        with marker.open() as source:
            raw = source.read(16385)
        if len(raw) <= 16384:
            value = json.loads(raw)
            if (isinstance(value, dict) and type(value.get('version')) is int and value['version'] == 1
                    and isinstance(value.get('checkout'), str) and Path(value['checkout']).is_absolute()
                    and isinstance(value.get('head'), str) and re.fullmatch(r'[0-9a-f]{40,64}', value['head'])):
                previous = value
    except (OSError, ValueError):
        pass  # Missing, unreadable or corrupt provenance is never evidence of freshness.
    if previous is None or previous['checkout'] != str(checkout):
        cargo_env = dict(os.environ, CARGO_TARGET_DIR=str(target))
        metadata = json.loads(subprocess.check_output(
            ['cargo', 'metadata', '--locked', '--offline', '--no-deps', '--format-version', '1'],
            cwd=checkout, env=cargo_env, text=True))
        members = set(metadata['workspace_members'])
        packages = [package['name'] for package in metadata['packages'] if package['id'] in members]
        if not packages or 'vqro' not in packages:
            raise ValueError('target guard: workspace must include vqro')
        command = ['cargo', 'clean']
        for package in packages:
            command += ['-p', package]
        print('check: target checkout changed or unproven; cleaning workspace packages', flush=True)
        # Package-scoped Cargo cleaning defaults to debug: release executables
        # otherwise survive a checkout switch and can still be falsely fresh.
        for profile in ([], ['--release']):
            subprocess.run(command + profile, cwd=checkout, env=cargo_env, check=True)
    # Publish only after a successful clean (or a verified same-checkout warm build).
    # A failed marker write fails the build step; it must not silently disable the guard.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=target, prefix='.vqro-check-source-', delete=False) as out:
            temporary = Path(out.name)
            json.dump({'version': 1, 'checkout': str(checkout), 'head': head}, out)
            out.write('\n')
        os.replace(temporary, marker)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == '__main__':
    args = sys.argv[1:]
    if args[0] == '--lock-held':
        raise SystemExit(0 if inherited_lock(args[1]) is not None else 1)
    if args[0] == '--lock-run':
        with target_lock(args[1]) as fd:
            os.set_inheritable(fd, True)
            os.execv(args[2], args[2:])
    else:
        prepare(*args)
