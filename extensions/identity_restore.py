"""Identity-only restore decisions. No native launch, discovery, grants or config writes."""
import copy
from pathlib import Path

from agent_integrations_assets import Assets
from agent_integrations_store import Store, REGISTRY, profile
from session_observer_policy import native_session
from vqro_ext import VqroError

FIELDS = ('v', 'id', 'revision', 'runtime', 'family', 'executable_argv', 'config_dir', 'integration',
          'enabled', 'installed_asset_revision', 'native_mode', 'lifecycle_qualified')
PACKAGE_FIELDS = tuple(key for key in FIELDS if key != 'lifecycle_qualified') + (
    'package', 'features', 'installed_native_tuple')


def runtime_registry():
    """Explicit restore-setup registration only; no discovery or effect/eligibility change.

    The common installed/proof/claim path must admit a runtime before using its template.
    Registration alone never replaces the existing Pi-only installed/dispatch guards.
    """
    from identity_restore_runtime import RuntimeRegistry
    from codex_identity_restore import register as register_codex
    from identity_restore_builtin import register as register_builtin
    registry = RuntimeRegistry()
    register_builtin(registry)
    register_codex(registry)
    return registry


def marked_record(value):
    """Negative authority classification uses marker presence, never admission parsing."""
    if not isinstance(value, dict):
        return False
    markers = ('integration', 'plugin_contract', 'plugin_binding', 'plugin_native_tuple', 'package_binding')
    if any(key in value for key in markers):
        return True
    reference = value.get('profile')
    return isinstance(reference, dict) and (
        any(key in reference for key in markers + ('package', 'features', 'installed_native_tuple'))
        or 'v' in reference and (type(reference['v']) is not int or reference['v'] != 1))


def identity_record(value):
    return isinstance(value, dict) and value.get('integration') == 'identity-only'


def launch_record(resource, cut):
    selected, value = cut['selection'], cut['profile']
    runtime = {'claude-code': 'claude'}.get(value['family'], value['family'])
    result = {'resource': resource['id'], 'host': resource['id'], 'runtime': 'tier1-' + runtime,
            'integration': 'identity-only', 'profile': copy.deepcopy(value), 'argv': copy.deepcopy(value['executable_argv']),
            'session': copy.deepcopy(selected['session']), 'cwd': selected['session'].get('cwd') or resource.get('cwd'),
            'provider': resource.get('provider'), 'principal': None,
            'title': resource.get('name') or value['runtime']}
    if cut.get('v') == 2:
        result.update(runtime='tier1-' + value['runtime'], plugin_contract=1,
                      plugin_binding=copy.deepcopy(cut['plugin_binding']),
                      plugin_native_tuple=copy.deepcopy(value['installed_native_tuple']))
    return result


def adopt_views(ext):
    """Only the restore path imports this module. Cache is a hint, never identity authority."""
    import sys
    from urllib.parse import quote
    from agent_restore import PREFIX, put_record, mapping
    if sys.platform == 'win32':
        return
    for key, entry in list(ext.entries.items()):
        value = mapping(entry.get('value'))
        if not key.startswith('view/') or value.get('kind') != 'terminal':
            continue
        view, rid = key[5:], value.get('resource')
        resource = ext.resources.get(rid, {})
        if (PREFIX + view in ext.entries or resource.get('kind') != 'terminal' or resource.get('state') != 'live'
                or resource.get('available') is not True
                or not ext.value('doc/agent-integrations/observations/' + quote(str(rid), safe=''))
                or mapping(ext.value('doc/agents/terminals/' + str(rid))).get('pull')):
            continue
        try:
            cut = decision(ext, rid)
            existing = ext.vqro.call('workspace.get', {'key': PREFIX + view})
            if existing is None:
                put_record(ext, view, launch_record(resource, cut), create=True)
        except VqroError:
            continue


def decision(ext, resource, *, assets=None, store=None, require_resume=False, saved_files=None):
    """Read both authoritative versions; a raw unique document is never sufficient."""
    provides = (getattr(ext, 'info', {}) or {}).get('provides')
    if not isinstance(provides, list) or 'ability/vqro.terminal-observation@1' not in provides:
        raise VqroError('core observation binding is unavailable', 'restore_pre_spawn_refused')
    observed = ext.invoke('agent-integrations.observation.inspect', {'resource': resource})
    selection = observed.get('selection') if isinstance(observed, dict) else None
    binding = observed.get('binding') if isinstance(observed, dict) else None
    cursor = observed.get('cursor') if isinstance(observed, dict) else None
    if (not isinstance(observed, dict) or observed.get('status') != 'unique' or not isinstance(selection, dict)
            or not isinstance(binding, dict) or binding.get('resource') != resource
            or not isinstance(cursor, dict) or cursor.get('epoch') != ext.epoch
            or type(observed.get('record_version')) is not int or observed['record_version'] < 1
            or type(observed.get('profile_registry_version')) is not int or observed['profile_registry_version'] < 1
            or native_session(selection.get('session'), start=True) is None):
        raise VqroError('native session identity is unknown or ambiguous', 'restore_pre_spawn_refused')
    registry = ext.vqro.call('workspace.get', {'key': REGISTRY})
    if (not isinstance(registry, dict) or type(registry.get('version')) is not int or registry['version'] < 1
            or registry['version'] != observed.get('profile_registry_version')):
        raise VqroError('integration registry changed while selecting the native session', 'restore_pre_spawn_refused')
    contents = registry.get('value')
    rows = contents.get('profiles') if isinstance(contents, dict) and contents.get('v') in (1, 2) else None
    if not isinstance(rows, list):
        raise VqroError('integration registry is malformed', 'restore_pre_spawn_refused')
    selected = [row for row in rows if isinstance(row, dict) and row.get('id') == selection.get('profile')]
    if len(selected) != 1:
        raise VqroError('approved native profile is unavailable', 'restore_pre_spawn_refused')
    try:
        value = profile(selected[0])
        if (value['revision'] != selection.get('profile_revision') or value['family'] != selection.get('family')
                or selection.get('native_mode') != value['native_mode']):
            raise ValueError('observed profile binding changed')
        verified = (assets or Assets(Path(__file__).resolve().parent)).installed(
            value, store or Store((getattr(ext, 'info', {}) or {}).get('state_dir')), require_resume=require_resume)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        raise VqroError(str(error), 'restore_pre_spawn_refused') from None
    if value.get('v') == 2:
        from vqro_plugin import parse_registry, binding_for
        try:
            parsed = parse_registry(contents)['profiles'][value['id']]
            identity = verified['features']['identity_restore']
            if (parsed['legacy'] or not identity.get('admitted') or verified.get('bytes_verified') is not True
                    or verified.get('native_loaded') is not False
                    or verified.get('binding') != binding_for(parsed, 'installed')
                    or require_resume and (not identity.get('qualification', {}).get('lifecycle_qualified')
                                           or not identity.get('qualification', {}).get('resume_qualified'))):
                raise ValueError('installed package identity lane is unavailable')
            saved_file = None
            if require_resume:
                from identity_saved_file import capture
                saved_file = capture(value, selection['session'], files=saved_files)
            return {'v': 2, 'resource': resource, 'registry_version': registry['version'],
                    'observation_version': observed['record_version'], 'binding': copy.deepcopy(observed['binding']),
                    'selection': copy.deepcopy(selection), 'profile': {key: copy.deepcopy(value[key]) for key in PACKAGE_FIELDS},
                    'plugin_contract': 1, 'plugin_binding': copy.deepcopy(verified['binding']),
                    'installed': copy.deepcopy(verified), 'native_saved_file': copy.deepcopy(saved_file)}
        except (ValueError, KeyError, TypeError) as error:
            raise VqroError(str(error), 'restore_pre_spawn_refused') from None
    return {'v': 1, 'resource': resource, 'registry_version': registry['version'],
            'observation_version': observed['record_version'], 'binding': copy.deepcopy(observed['binding']),
            'selection': copy.deepcopy(selection), 'profile': {key: copy.deepcopy(value[key]) for key in FIELDS},
            'asset': verified['asset'], 'autoload': copy.deepcopy(verified.get('autoload', []))}


def unchanged(ext, prior, **kwargs):
    """After claim, reread BOTH cuts; no identical-set writes or promise after this instant."""
    current = decision(ext, prior['resource'], **kwargs)
    if current != prior:
        raise VqroError('native profile or observation changed after restore claim', 'restore_pre_spawn_refused')
    return current
