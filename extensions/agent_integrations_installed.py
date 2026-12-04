"""Read-only package snapshot using A's canonical planner; no probe, repair or authority.

A byte-verified snapshot is NOT native loading/activity or a grant. The common caller
still owns current registry/record cuts and backend re-verification before effects.
"""
import copy
from contextlib import ExitStack
from pathlib import Path

from agent_integrations_json import Document, remove_hooks
from agent_integrations_files import digest
from vqro_plugin import parse_registry, installed_facts, feature_projection, binding_for, FEATURES
from vqro_plugin_plan import package_manifest, package_bundle, render_native_entry, reporter_command


def _same_profile(left, right):
    return {key: value for key, value in left.items() if key != 'enabled'} == {
        key: value for key, value in right.items() if key != 'enabled'}


def launch_metadata(snapshot, testing_context=None):
    """Sealed fresh-launch data only; never a saved-file/identity-restore proof."""
    from plugin_installed_backend import descriptor
    features = {name: snapshot['features'][name]['admitted'] is True for name in ('testing', 'accounts', 'inbox')}
    for name in ('testing', 'accounts'):
        if snapshot['profile']['features'][name] and not features[name]:
            raise ValueError('client_feature_unqualified')
    if features['testing'] != (testing_context is not None):
        raise ValueError('testing_backend_context_unavailable')
    return {'plugin_contract': 1, 'integration': 'vqro-plugin', 'plugin_binding': copy.deepcopy(snapshot['binding']),
            'native_guard': {'runtime': snapshot['profile']['runtime'],
                             'prefix': list(snapshot['profile']['executable_argv']),
                             'executable_identity': copy.deepcopy(snapshot['native_tuple']['executable_identity'])},
            'installed_package': descriptor(snapshot), 'client_features': features,
            'testing_context': copy.deepcopy(testing_context)}


def restore_metadata(snapshot):
    """Data for the hashed private bundle; common claim/cuts still precede dispatch."""
    from plugin_installed_backend import descriptor
    identity = snapshot.get('features', {}).get('identity_restore', {})
    qualification = identity.get('qualification', {})
    if (not identity.get('admitted') or not qualification.get('lifecycle_qualified')
            or not qualification.get('resume_qualified')):
        raise ValueError('native_resume_unqualified')
    return {'plugin_contract': 1, 'integration': 'identity-only', 'plugin_binding': copy.deepcopy(snapshot['binding']),
            'native_guard': {'runtime': snapshot['profile']['runtime'],
                             'prefix': list(snapshot['profile']['executable_argv']),
                             'executable_identity': copy.deepcopy(snapshot['native_tuple']['executable_identity'])},
            'installed_package': descriptor(snapshot)}


def verify_package(assets, value, store, *, require_resume=False):
    with ExitStack() as stack:
        return _verify_package(assets, value, store, stack, require_resume=require_resume)


def _verify_package(assets, value, store, stack, *, require_resume=False):
    """Return complete exact descriptors only after current owned bytes/receipt/policy agree.

    No catalogue-first version selection, default root, path wildcard or basename substitution.
    Source bytes are confined to the v2 finite manifest's exact package-relative names.
    """
    parsed = parse_registry({'v': 2, 'profiles': [value]})['profiles'][value['id']]
    if parsed['legacy'] or not parsed['enabled']:
        raise ValueError('package_disabled_or_legacy')
    if parsed['family'] == 'pi':
        from plugin_installed_backend import retain_pi_entry_directory
        retain_pi_entry_directory(parsed['config_dir'], stack)
    facts = installed_facts(parsed)
    catalogue = assets._catalogue()
    projections = {feature: feature_projection(parsed, feature, catalogue, facts) for feature in FEATURES}
    identity = projections['identity_restore']
    if require_resume and (not identity['admitted'] or not identity['qualification']['lifecycle_qualified']
                           or not identity['qualification']['resume_qualified']):
        raise ValueError('native_resume_unqualified')
    manifest = package_manifest(parsed, catalogue)
    declaration = catalogue['runtimes'][parsed['runtime']]
    prefix, query = parsed['executable_argv'], declaration.get('version_query_argv')
    if not (len(prefix) == 1 and query == ['{executable}', '--version']
            or len(prefix) == 2 and query == ['{executable}', '{script}', '--version']
            and prefix in declaration.get('qualified_prefixes', [])):
        raise ValueError('approved_executable_prefix_unqualified')
    receipt_snapshot, receipt = store._json(store.receipt(value), with_snapshot=True)
    if (not isinstance(receipt, dict) or type(receipt.get('v')) is not int or receipt['v'] != 1
            or receipt.get('state') not in ('installed-unobserved', 'installed; awaiting native trust')
            or not isinstance(receipt.get('profile'), dict)
            or receipt.get('installed_native_tuple') != value.get('installed_native_tuple')):
        raise ValueError('owned_package_receipt_unavailable')
    private = parse_registry({'v': 2, 'profiles': [receipt['profile']]})['profiles'].get(parsed['id'])
    if (private is None or not _same_profile(private['descriptor'], parsed['descriptor'])
            or installed_facts(private) != facts):
        raise ValueError('owned_package_receipt_stale')
    sources, source_bytes = [], {}
    for asset in manifest['assets']:
        path = assets.root / asset['path']
        snapshot = assets.files.read(path)
        data = assets.files.bytes(snapshot)
        limit = 128 * 1024 * 1024 if asset['role'] == 'reporter' else 128 * 1024
        if data is None or not 0 < len(data) <= limit or digest(data) != asset['sha256']:
            raise ValueError('package_source_changed')
        source_bytes[asset['path']] = data
        sources.append({'path': str(path), 'snapshot': {key: item for key, item in snapshot.items() if key != 'data'}, 'content': False})
    # Store.root adds integrations; the planner explicitly takes the CORE state root.
    bundle = package_bundle(parsed, catalogue, source_bytes, str(store.root.parent))
    expected = {write['path']: {'path': write['path'], 'sha256': write['sha256'], 'size': len(write['data']),
                               'mode': write['mode'], 'role': 'asset', 'relative_path': write['relative_path']}
                for write in bundle['writes']}
    policies, entry, fragments = [], None, {}
    if parsed['family'] == 'pi':
        policies = assets.installed_autoload(value)
        # Pi resolves child package entries before the conventional index.ts.
        # No child manifest belongs to the canonical layout; presence can redirect
        # native loading while leaving all owned package/entry bytes unchanged.
        from plugin_installed_backend import policy_paths
        captured = {row['path'] for row in policies}
        for path in policy_paths(parsed['runtime'], parsed['config_dir']):
            if str(path) in captured:
                continue
            snapshot = assets.files.read(path, content=False)
            if snapshot['exists']:
                raise ValueError('installed_entry_discovery_conflict')
            policies.append({'path': str(path), 'snapshot': snapshot})
        entry_path = str(Path(parsed['config_dir']) / 'extensions/vqro/index.ts')
        entry_bytes = render_native_entry(parsed, bundle)
        entry = {'path': entry_path, 'sha256': digest(entry_bytes), 'size': len(entry_bytes), 'mode': 0o600, 'role': 'asset'}
        expected[entry_path] = entry
    else:
        # The runtime-owned pure interpreter is shared with A's writer, never reimplemented here.
        if parsed['family'] == 'codex':
            from codex_plugin import build_hooks, native_policy
            names, config_name = ('config.toml', 'hooks.json'), 'hooks.json'
        else:
            from claude_plugin import build_hooks, native_policy
            names, config_name = ('settings.json',), 'settings.json'
        named = {}
        config_snapshot = None
        for name in names:
            path = Path(parsed['config_dir']) / name
            snapshot = assets.files.read(path)
            named[name] = assets.files.bytes(snapshot)
            policies.append({'path': str(path), 'snapshot': {key: item for key, item in snapshot.items() if key != 'data'}})
            if name == config_name:
                config_snapshot = snapshot
        policy = native_policy(named)
        if not policy.get('supported') or policy.get('hooks_enabled') is not True:
            raise ValueError('native_hook_prerequisite_unavailable')
        fragments = build_hooks(parsed, parsed['features'], {'command': reporter_command(parsed, bundle)})
        if not fragments or config_snapshot is None:
            raise ValueError('native_hook_registration_unavailable')
        hooks = Document(named[config_name]).value.get('hooks', {})
        if not isinstance(hooks, dict) or any(not isinstance(hooks.get(event), list)
                or hooks[event].count(fragment) != 1 for event, fragment in fragments.items()):
            raise ValueError('owned_native_hooks_missing_or_changed')
        remove_hooks(named[config_name], fragments)  # semantic moved/edited duplicate checks, NO write
        entry_path = str(Path(parsed['config_dir']) / config_name)
        entry = {'path': entry_path, 'sha256': config_snapshot['sha256'], 'size': config_snapshot['size'],
                 'mode': config_snapshot['mode'], 'role': 'config'}
        expected[entry_path] = entry
        if receipt.get('fragments') != fragments:
            raise ValueError('owned_native_hook_receipt_changed')
    owned = receipt.get('files')
    if (not isinstance(owned, list) or len(owned) != len(expected)
            or any(not isinstance(row, dict) or row.get('path') not in expected for row in owned)
            or len({row['path'] for row in owned}) != len(expected)):
        raise ValueError('owned_package_asset_set_changed')
    descriptors = []
    for row in owned:
        want = expected[row['path']]
        if row.get('after_sha256') != want['sha256'] or row.get('mode') != want['mode'] or row.get('role') != want['role']:
            raise ValueError('owned_package_asset_receipt_changed')
        snapshot = assets.files.read(row['path'], content=False)
        if (not snapshot.get('exists') or snapshot.get('sha256') != want['sha256']
                or snapshot.get('size') != want['size'] or snapshot.get('mode') != want['mode']):
            raise ValueError('installed_package_asset_changed')
        descriptors.append(copy.deepcopy(want))
    return {'v': 2, 'kind': 'installed-package', 'profile': copy.deepcopy(parsed['descriptor']),
            'binding': binding_for(parsed, 'installed'), 'native_tuple': facts, 'features': projections,
            'version': facts['version_stdout'], 'version_provenance': 'installed-config',
            'bundle': {'root': bundle['root'], 'manifest': bundle['manifest']}, 'assets': descriptors,
            'entry': entry, 'autoload': policies, 'sources': sources,
            'receipt': {'path': str(store.receipt(value)), 'snapshot': {key: item for key, item in receipt_snapshot.items() if key != 'data'}},
            'bytes_verified': True, 'native_loaded': False}
