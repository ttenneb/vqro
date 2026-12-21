"""Protect a shared Cargo target from artifacts built by another checkout.

Only prepare's read/clean/write is serialized here. Whole-gate exclusion
requires the external gate-slot + flock <target>.lock wrapper used by gate
callers. A direct unwrapped check.sh is prepare-safe, not artifact-use-safe.
The short internal prepare lock never requests the external lock.
"""
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def prepare(checkout, target):
    target = Path(target).resolve()
    target.mkdir(parents=True, exist_ok=True)
    # Different from the external whole-gate <target>.lock: fixed external ->
    # prepare order, with no reverse acquisition and no supervisor/recovery role.
    with (target/'.vqro-check-prepare.lock').open('a+b') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f'check: waiting for preparation lock {target}', flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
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
    prepare(*sys.argv[1:])
