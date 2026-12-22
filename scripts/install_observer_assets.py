#!/usr/bin/env python3
"""Stage measured plugin sources and retained legacy observer evidence.

Never run a runtime or edit a native profile. New-package layout provenance is
source/fixture-only; every native feature qualification remains empty.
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


def legacy_contents(root, binary, platform):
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


PI_ASSETS = (
    'integrations/pi/vqro-plugin-entry.ts', 'integrations/pi/vqro-plugin.ts',
    'integrations/pi/vqro-plugin-metadata.ts', 'extensions/vqro-session.ts',
    'integrations/pi/vqro-pull.ts', 'integrations/pi/vqro-testing.ts',
    'extensions/pi_accounts/index.mjs', 'extensions/pi_accounts/provider.mjs', 'extensions/pi_accounts/session.mjs',
)
PACKAGE_ROWS = {'pi': ('pi', 'vqro.pi', '0.87.0'), 'pi1': ('pi', 'vqro.pi1', '1.5.2'),
                'claude': ('claude-code', 'vqro.claude-code', '2.1.329'),
                'codex': ('codex', 'vqro.codex', 'codex-cli 0.170.0')}
FEATURES = ('identity_restore', 'state', 'inbox', 'testing', 'accounts', 'shared_tasks')


def source_bytes(root, name, limit=128 * 1024):
    with plain(root / name).open('rb') as stream:
        data = stream.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError(f'package source missing/oversize: {name}')
    return data


def contents(root, binary, platform):
    """Stage the exact v2 tree, retaining the independently measured v1 projection.

    Layout records describe source/fixture-tested WRITES only. They are deliberately
    separate from every feature's empty native qualification list.
    """
    files = legacy_contents(root, binary, platform)
    legacy = json.loads(files.pop('agent-integrations-assets.json')[0])
    for row in legacy['runtimes'].values():
        used = row['plugin'] if row['family'] == 'pi' else row['reporter']
        row['asset_revision'] = 'observer-v1-' + used['sha256']
    reporter = 'observer-bin/vqro-session-report'
    old_reporter = reporter + ('.exe' if platform == 'win32' else '')
    files[reporter] = files[old_reporter]
    for name in PI_ASSETS:
        files[name] = (source_bytes(root, name), 0o644)
    entry = files[PI_ASSETS[0]][0]
    if any(entry.count(marker) != 1 for marker in
           (b'/* VQRO_PLUGIN_CONFIG */ null', b'/* VQRO_PLUGIN_PACKAGE_ROOT */ null')):
        raise ValueError('package entry sentinel changed')
    # Ship inspectable layout provenance, not references into an unstaged source tree.
    evidence = 'plugin-evidence/install-layouts.json'
    grammar = {}
    for name in ('vqro_plugin_plan.py', 'claude_plugin.py', 'codex_plugin.py'):
        path = 'plugin-evidence/' + name
        data = source_bytes(root, 'extensions/' + name)
        files[path] = (data, 0o644)
        grammar[path] = digest(data)
    references = {}
    for kind, name in (('controls', 'tests/test_plugin_staging.py'), ('gate_source', 'scripts/check.sh'),
                       ('contract', 'docs/spec/vqro-plugin-v0.md')):
        path = 'plugin-evidence/' + Path(name).name
        data = source_bytes(root, name)
        files[path] = (data, 0o644)
        references[kind] = {'path': path, 'sha256': digest(data)}
    proof = json.dumps({'v': 1, 'scope': 'source/fixture write layouts ONLY; no native events, feature, lifecycle, resume or loader qualification',
                        'grammar_sha256': grammar, 'source_references': references,
                        'results': 'source oracles only; actual scoped review and gate receipts are separate',
                        'platform_labels': ['linux', 'macos'],
                        'native_execution': 'fixture-only', 'resume': 'unqualified'}, sort_keys=True).encode() + b'\n'
    files[evidence] = (proof, 0o644)
    revision = 'vqro-plugin-v0-' + digest(json.dumps(
        {name: digest(data) for name, (data, _) in sorted(files.items())}, sort_keys=True).encode())
    rows = {}
    for runtime, (family, package_id, version) in PACKAGE_ROWS.items():
        names = PI_ASSETS if family == 'pi' else (reporter,)
        assets = [{'path': name, 'sha256': digest(files[name][0]),
                   'role': 'reporter' if name == reporter else 'entry' if name == PI_ASSETS[0] else 'module',
                   'mode': 0o700 if name == reporter else 0o600} for name in names]
        features = {feature: {'default': feature in ('identity_restore', 'state', 'inbox'),
                              'support': 'locked_off' if feature == 'shared_tasks' else 'unavailable'
                              if (feature == 'accounts' and runtime != 'pi1' or feature == 'inbox' and runtime == 'codex')
                              else 'candidate', 'qualification': []} for feature in FEATURES}
        layouts = []
        if platform in ('linux', 'macos'):
            layouts.append({'runtime': runtime, 'version_stdout': version, 'platform': platform,
                            'native_mode': 'tui', 'asset_revision': revision,
                            'source': {'path': 'plugin-evidence/vqro_plugin_plan.py',
                                       'sha256': grammar['plugin-evidence/vqro_plugin_plan.py']},
                            'events': dict.fromkeys(('start', 'end', 'unknown'), evidence),
                            'tests': evidence, 'gate': evidence, 'reviews': [evidence],
                            'native_trust': {'state': 'awaiting-human' if runtime == 'codex' else 'not-applicable', 'evidence': []},
                            'native_execution': 'fixture-only', 'resume': 'unqualified'})
        rows[runtime] = {'family': family, 'package': {'id': package_id, 'version': '0.1.0', 'asset_revision': revision},
                         'version_query_argv': ['{executable}', '--version'], 'qualified_prefixes': [],
                         'assets': assets, 'install_layouts': layouts, 'features': features}
    catalogue = {'v': 2, 'runtimes': rows, 'legacy_identity': legacy}
    files['agent-integrations-assets.json'] = (json.dumps(catalogue, indent=2).encode() + b'\n', 0o644)
    return files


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
