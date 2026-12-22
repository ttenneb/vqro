"""Pure package custody planning shared by explicit Preview and read-only verification.

This authenticates a finite code set, not native qualification, permission or activity.
Callers supply guarded source bytes and retain their CAS snapshots; no IO lives here.
Native registration templates/argv remain runtime-owned, never guessed from basenames.
"""
import hashlib
import json
from pathlib import PurePosixPath
import re
import shlex

from vqro_plugin import FEATURES, PACKAGES, SHA256, PluginPolicyError, _require, _text, binding_for

PI_ENTRY = 'integrations/pi/vqro-plugin-entry.ts'
CONFIG_SENTINEL = b'/* VQRO_PLUGIN_CONFIG */ null'
ROOT_SENTINEL = b'/* VQRO_PLUGIN_PACKAGE_ROOT */ null'
PI_ASSETS = frozenset(('integrations/pi/vqro-plugin.ts', PI_ENTRY,
                       'integrations/pi/vqro-plugin-metadata.ts', 'extensions/vqro-session.ts',
                       'integrations/pi/vqro-pull.ts', 'integrations/pi/vqro-testing.ts',
                       'extensions/pi_accounts/index.mjs', 'extensions/pi_accounts/provider.mjs', 'extensions/pi_accounts/session.mjs'))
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
        _require(asset.get('role') == ('reporter' if reporter else 'entry' if name == PI_ENTRY else 'module')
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


def entry_config(profile):
    """Baked producer requests, NOT projections, grants or a running-version assertion.

    Client-only testing/accounts keep this loaded set until the next agent start.
    Settings re-renders on change and says applies when the agent restarts. Inbox
    remains fresh server-enforced; observations remain consumer-gated. Never read
    registry files or infer qualification in native callbacks from this config.
    """
    requested = {feature: profile['features'][feature] for feature in FEATURES}
    requested['shared_tasks'] = False
    if profile['runtime'] != 'pi1': requested['accounts'] = False
    if profile['family'] == 'codex': requested['inbox'] = False
    return {'v': 1, 'binding': binding_for(profile, 'installed'),
            'runtime': profile['runtime'], 'requested': requested}


def _bundle_asset(profile, bundle, name):
    manifest = bundle['manifest']
    _require(manifest['package']['id'] == profile['package']['id']
             and manifest['package']['version'] == profile['package']['version']
             and manifest['package']['asset_revision'] == profile['installed_asset_revision'], 'package_descriptor_stale')
    unsigned = {key: manifest[key] for key in ('package', 'assets')}
    key = hashlib.sha256(canonical(unsigned)).hexdigest()
    _require(key == manifest['bundle_digest'] and _text(bundle.get('root'))
             and PurePosixPath(bundle['root']).is_absolute()
             and str(PurePosixPath(bundle['root'])) == bundle['root']
             and '..' not in PurePosixPath(bundle['root']).parts
             and bundle['root'].endswith('/integrations/packages/' + profile['package']['id'] + '/' + key),
             'package_bundle_invalid')
    declared = [row for row in manifest['assets'] if row['path'] == name]
    candidates = [row for row in bundle['writes'] if row['relative_path'] == name]
    _require(len(declared) == len(candidates) == 1, 'package_entry_missing')
    asset = candidates[0]
    _require(isinstance(asset.get('data'), bytes) and len(asset['data']) <= (128 * 1024 * 1024 if name == REPORTER else 128 * 1024)
             and hashlib.sha256(asset['data']).hexdigest() == declared[0]['sha256']
             and asset['path'] == bundle['root'] + '/' + name, 'package_source_changed')
    return asset


def render_native_entry(profile, bundle):
    """Exact Pi thin-entry bytes from its measured runtime-owned template.

    Template registration/import semantics belong to B. The two expression markers
    each occur ONCE. No code is invented here and no native factory is executed.
    Callers retain these expected bytes in the receipt/verifier, not public views.
    """
    _require(profile['family'] == 'pi', 'pi_entry_required')
    template = _bundle_asset(profile, bundle, PI_ENTRY)['data']
    _require(template.count(CONFIG_SENTINEL) == 1 and template.count(ROOT_SENTINEL) == 1,
             'package_entry_template_invalid')
    try: template.decode('utf-8', 'strict')
    except UnicodeError: raise PluginPolicyError('package_entry_template_invalid') from None
    replacements = {CONFIG_SENTINEL: canonical(entry_config(profile)), ROOT_SENTINEL: canonical(bundle['root'])}
    # Substitute original source spans once; an opaque value may itself contain a marker.
    return re.sub(b'|'.join(re.escape(marker) for marker in replacements),
                  lambda match: replacements[match.group()], template)


def reporter_argv(profile, bundle):
    """Plugin-config-v1 reporter ABI; native support/qualification remains C's proof."""
    _require(profile['family'] in ('claude-code', 'codex'), 'hook_entry_required')
    reporter = _bundle_asset(profile, bundle, REPORTER)
    return [reporter['path'], '--plugin-config', canonical(entry_config(profile)).decode()]


def reporter_command(profile, bundle):
    """Linux/macOS shell quoting only; never execute or accept a raw user command."""
    return shlex.join(reporter_argv(profile, bundle))


def native_plan(profile, bundle, named_snapshots, update=False):
    """Compile caller-admitted native snapshots; no reads/probes/grants/qualification.

    Snapshot custody, Pi directory membership and source CAS remain with the caller.
    Updates ask Store to derive owned spans, never overwrite a whole private file.
    """
    from agent_integrations_files import Files
    from agent_integrations_json import merge_hooks
    _require(type(update) is bool and isinstance(named_snapshots, dict), 'native_snapshots_invalid')
    pi = profile['family'] == 'pi'
    names = {'index.ts'} if pi else {'config.toml', 'hooks.json'} if profile['family'] == 'codex' else {'settings.json'}
    _require(set(named_snapshots) == names, 'native_snapshots_invalid')
    data = {}
    for name, snapshot in named_snapshots.items():
        _require(isinstance(snapshot, dict) and type(snapshot.get('exists')) is bool, 'native_snapshots_invalid')
        try: data[name] = Files.bytes(snapshot)
        except (KeyError, TypeError, ValueError): raise PluginPolicyError('native_snapshots_invalid') from None
        _require(data[name] is None or isinstance(data[name], bytes), 'native_snapshots_invalid')
        if snapshot['exists']:
            _require(type(snapshot.get('mode')) is int and 0 <= snapshot['mode'] <= 0o777, 'native_snapshot_mode_invalid')
    writes, fragments = list(bundle['writes']), {}
    if pi:
        writes.append({'path': str(PurePosixPath(profile['config_dir']) / 'extensions/vqro/index.ts'),
                       'role': 'asset', 'mode': 0o600, 'data': render_native_entry(profile, bundle)})
        policy = {'supported': True, 'hooks_enabled': None, 'native_trust': 'not-applicable', 'reasons': []}
    else:
        if profile['family'] == 'codex':
            from codex_plugin import build_hooks, native_policy
            config = 'hooks.json'
        else:
            from claude_plugin import build_hooks, native_policy
            config = 'settings.json'
        policy = native_policy(data)
        _require(policy.get('supported') is True and policy.get('hooks_enabled') is True, 'native_policy_refused')
        fragments = build_hooks(profile, profile['features'], {'command': reporter_command(profile, bundle)})
        if fragments or update:
            snapshot = named_snapshots[config]
            mode = snapshot['mode'] if snapshot['exists'] else 0o600
            entry = {'path': str(PurePosixPath(profile['config_dir']) / config), 'role': 'config', 'mode': mode}
            if update: entry['derive_config'] = True
            else: entry['data'] = merge_hooks(data[config], fragments)
            writes.append(entry)
    return {'writes': writes, 'fragments': fragments, 'owner_command': None, 'native_policy': policy}
