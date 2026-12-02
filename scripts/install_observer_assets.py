#!/usr/bin/env python3
"""Package reviewed observers; never run a runtime or edit a native profile.

Like install_extension_tests.py, --check is read-only and publication uses individual
same-directory replacements. It is not a multi-file atomic installation.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MAX_REPORTER = 128 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def plain(path, *, directory=False):
    path = Path(os.path.abspath(path))
    for item in (path, *path.parents):
        if item.is_symlink():
            raise ValueError(f'linked observer package path: {item}')
        if item.exists() and (item.is_dir() if item != path or directory else item.is_file()) is not True:
            raise ValueError(f'wrong observer package path type: {item}')
    return path


def contents(root, binary, platform):
    binary = plain(binary)
    if not binary.is_file() or not 0 < binary.stat().st_size <= MAX_REPORTER:
        raise ValueError('missing/oversize observer reporter')
    if platform != 'win32' and not os.access(binary, os.X_OK):
        raise ValueError('observer reporter is not executable')
    with binary.open('rb') as stream:
        reporter = stream.read(MAX_REPORTER + 1)
    if not 0 < len(reporter) <= MAX_REPORTER:
        raise ValueError('observer reporter changed beyond size limit')
    plugin_path = plain(root / 'extensions/vqro-session.ts')
    with plugin_path.open('rb') as stream:
        plugin = stream.read(128 * 1024 + 1)
    if not 0 < len(plugin) <= 128 * 1024 or plugin.count(b'/* VQRO_SESSION_PROFILE */ null') != 1:
        raise ValueError('observer template sentinel/size changed')
    proof_path = plain(root / 'extensions/observer-qualifications.json')
    with proof_path.open('rb') as stream:
        proof = stream.read(64 * 1024 + 1)
    if len(proof) > 64 * 1024:
        raise ValueError('observer qualification exceeds limit')
    qualification = json.loads(proof)
    if qualification.get('v') != 1:
        raise ValueError('observer qualification format unsupported')
    reporter_name = 'vqro-session-report.exe' if platform == 'win32' else 'vqro-session-report'
    reporter_path = 'observer-bin/' + reporter_name
    revision = 'observer-v1-' + digest(reporter + plugin + proof)
    runtimes = {}
    for runtime, family in (('claude', 'claude-code'), ('codex', 'codex'), ('pi', 'pi'), ('pi1', 'pi')):
        row = {'family': family, 'qualified': False, 'lifecycle_qualified': False, 'versions': [],
               'platforms': [], 'asset_revision': revision, 'evidence': [],
               'version_query_argv': ['{executable}', '--version']}
        if family == 'pi':
            row['plugin'] = {'path': 'vqro-session.ts', 'sha256': digest(plugin)}
            approved = qualification.get('runtimes', {}).get(runtime)
            if (isinstance(approved, dict) and approved.get('observer_sha256') == digest(plugin)
                    and approved.get('platform') == platform and approved.get('native_mode') == 'tui'
                    and approved.get('native_execution') == 'private-native' and approved.get('lifecycle_qualified') is True):
                evidence = dict(approved['evidence'], version_stdout=approved['version_stdout'], platform=platform,
                                native_mode='tui', native_execution='private-native',
                                resume='qualified' if approved.get('saved_session_idle_resume_qualified') is True else 'unqualified',
                                source={'path': 'vqro-session.ts', 'sha256': digest(plugin)})
                row.update(qualified=True, lifecycle_qualified=True, versions=[approved['version_stdout']],
                           platforms=[platform], evidence=[evidence])
        else:
            row.update(reporter={'path': reporter_path, 'sha256': digest(reporter)}, reporter_runtime=runtime)
            if runtime == 'codex':
                row.update(native_trust='required', hooks_enabled_without_config_write=False)
        runtimes[runtime] = row
    catalogue = json.dumps({'v': 1, 'runtimes': runtimes}, indent=2).encode() + b'\n'
    return {reporter_path: (reporter, 0o755), 'vqro-session.ts': (plugin, 0o644),
            'observer-evidence/qualification.json': (proof, 0o644),
            'agent-integrations-assets.json': (catalogue, 0o644)}


def install(root, binary, destination, *, check=False, platform=None):
    import sys
    platform = platform or ('macos' if sys.platform == 'darwin' else sys.platform)
    files = contents(root, binary, platform)
    destination = plain(destination, directory=True)
    for name in files:
        plain(destination / name)
    if check:
        return
    # Catalogue publishes LAST, after every asset is present with its measured digest.
    for name, (data, mode) in files.items():
        target = plain(destination / name)
        target.parent.mkdir(parents=True, exist_ok=True)
        plain(target)
        fd, temporary = tempfile.mkstemp(prefix='.observer-', dir=target.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, mode)
            os.replace(temporary, target)
            if digest(target.read_bytes()) != digest(data):
                raise ValueError(f'observer copy verification failed: {target}')
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--binary', type=Path, required=True)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    install(ROOT, args.binary, args.destination, check=args.check)


if __name__ == '__main__':
    main()
