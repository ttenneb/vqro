"""Pure package custody planning shared by explicit Preview and read-only verification.

This authenticates a finite code set, not native qualification, permission or activity.
Callers supply guarded source bytes and retain their CAS snapshots; no IO lives here.
Native registration templates/argv remain runtime-owned, never guessed from basenames.
"""
import hashlib
import json
from pathlib import PurePosixPath

from vqro_plugin import PACKAGES, PluginPolicyError, SHA256, _require, _text

PI_ASSETS = frozenset(('integrations/pi/vqro-plugin.ts',
                       'integrations/pi/vqro-plugin-metadata.ts', 'extensions/vqro-session.ts'))
REPORTER = 'observer-bin/vqro-session-report'
ALLOWED_ASSETS = {'pi': PI_ASSETS, 'pi1': PI_ASSETS,
                  'claude': frozenset((REPORTER,)), 'codex': frozenset((REPORTER,))}


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def package_manifest(profile, catalogue):
    """Validate the ONE measured package descriptor; never select a runtime/version candidate."""
    _require(not profile['legacy'] and profile['runtime'] in PACKAGES, 'package_profile_required')
    _require(isinstance(catalogue, dict) and type(catalogue.get('v')) is int and catalogue['v'] == 2,
             'package_catalogue_invalid')
    rows = catalogue.get('runtimes')
    row = rows.get(profile['runtime']) if isinstance(rows, dict) else None
    _require(isinstance(row, dict) and row.get('family') == profile['family'], 'package_descriptor_invalid')
    package = row.get('package')
    _require(isinstance(package, dict) and package.get('id') == profile['package']['id']
             and _text(package.get('version'), 128) and _text(package.get('asset_revision'), 256),
             'package_descriptor_invalid')
    _require(profile['package']['version'] == package['version']
             and profile['installed_asset_revision'] == package['asset_revision'], 'package_descriptor_stale')
    raw = row.get('assets')
    _require(isinstance(raw, list) and 1 <= len(raw) <= 32, 'package_assets_invalid')
    assets, names = [], set()
    for asset in raw:
        _require(isinstance(asset, dict) and not set(asset) - {'path', 'sha256', 'role', 'mode'},
                 'package_asset_invalid')
        name = asset.get('path')
        _require(isinstance(name, str) and name in ALLOWED_ASSETS[profile['runtime']]
                 and name not in names, 'package_asset_path_invalid')
        names.add(name)
        reporter = name == REPORTER
        _require(asset.get('role') == ('reporter' if reporter else 'module')
                 and isinstance(asset.get('sha256'), str) and SHA256.fullmatch(asset['sha256']),
                 'package_asset_invalid')
        mode = asset.get('mode', 0o700 if reporter else 0o600)
        _require(type(mode) is int and mode == (0o700 if reporter else 0o600), 'package_asset_mode_invalid')
        assets.append({'path': name, 'sha256': asset['sha256'], 'role': asset['role'], 'mode': mode})
    _require(names == ALLOWED_ASSETS[profile['runtime']], 'package_asset_closure_incomplete')
    assets.sort(key=lambda asset: asset['path'])
    result = {'package': {key: package[key] for key in ('id', 'version', 'asset_revision')}, 'assets': assets}
    result['bundle_digest'] = hashlib.sha256(canonical(result)).hexdigest()
    return result


def package_bundle(profile, catalogue, source_bytes, state_root):
    """Return exact immutable asset writes and complete verifier set; no native registration yet.

    state_root is the approved vqro state directory, NOT Store.root (which adds integrations).
    Opaque asset revisions never become filesystem components; B is a canonical manifest digest.
    """
    manifest = package_manifest(profile, catalogue)
    _require(isinstance(state_root, str) and _text(state_root) and PurePosixPath(state_root).is_absolute()
             and str(PurePosixPath(state_root)) == state_root
             and '..' not in PurePosixPath(state_root).parts, 'package_state_root_invalid')
    _require(isinstance(source_bytes, dict)
             and set(source_bytes) == {asset['path'] for asset in manifest['assets']}, 'package_sources_invalid')
    root = PurePosixPath(state_root) / 'integrations/packages' / manifest['package']['id'] / manifest['bundle_digest']
    writes = []
    for asset in manifest['assets']:
        data = source_bytes[asset['path']]
        binary = asset['role'] == 'reporter'
        _require(isinstance(data, bytes) and 0 < len(data) <= (128 * 1024 * 1024 if binary else 128 * 1024)
                 and hashlib.sha256(data).hexdigest() == asset['sha256'], 'package_source_changed')
        writes.append({'path': str(root / asset['path']), 'relative_path': asset['path'], 'data': data,
                       'mode': asset['mode'], 'role': 'asset', 'shared': True, 'binary': binary,
                       'sha256': asset['sha256']})
    return {'manifest': manifest, 'root': str(root), 'writes': writes,
            'assets': [{key: write[key] for key in ('path', 'relative_path', 'mode', 'sha256')} for write in writes]}
