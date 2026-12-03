"""Pure shared vqro-plugin schema/policy. No I/O, discovery, grants or installation.

Projection admission is policy only: callers still prove bytes/native provenance,
current registry cuts and real permissions. Never feed caller qualification flags here.
"""
import copy
import json
from pathlib import PurePosixPath, PureWindowsPath
import re
import unicodedata

FEATURES = ('identity_restore', 'state', 'inbox', 'testing', 'accounts', 'shared_tasks')
PACKAGES = {'pi': ('pi', 'vqro.pi'), 'pi1': ('pi', 'vqro.pi1'),
            'claude': ('claude-code', 'vqro.claude-code'), 'codex': ('codex', 'vqro.codex')}
MAX_REVISION = 2**53 - 1
SAFE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z')
SHA256 = re.compile(r'[0-9a-f]{64}\Z')


class PluginPolicyError(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)  # fixed reason only; never echo raw native/config values


def _require(condition, reason):
    if not condition:
        raise PluginPolicyError(reason)


def _text(value, limit=4096, *, empty=False):
    if not isinstance(value, str) or (not empty and not value):
        return False
    try:
        return len(value.encode('utf-8')) <= limit and not any(ord(c) < 32 or 127 <= ord(c) < 160 for c in value)
    except UnicodeError:
        return False


def _revision(value):
    return type(value) is int and 1 <= value <= MAX_REVISION


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _reference(value):
    return (_text(value) and ':' not in value and not PurePosixPath(value).is_absolute()
            and not PureWindowsPath(value).is_absolute() and '\\' not in value
            and '..' not in PurePosixPath(value).parts)


def _package(value, runtime, *, empty_version=True):
    _require(runtime in PACKAGES and isinstance(value, dict), 'package_invalid')
    _require(value.get('id') == PACKAGES[runtime][1] and _text(value.get('version'), 128, empty=empty_version),
             'package_invalid')
    return {'id': value['id'], 'version': value['version']}


def _profile(value):
    _require(isinstance(value, dict) and type(value.get('v')) is int and value['v'] in (1, 2), 'profile_schema_invalid')
    legacy = value['v'] == 1
    _require(value.get('integration') == ('identity-only' if legacy else 'vqro-plugin'), 'profile_schema_invalid')
    _require(isinstance(value.get('id'), str) and SAFE_ID.fullmatch(value['id']), 'profile_id_invalid')
    _require(_revision(value.get('revision')), 'profile_revision_invalid')
    family, runtime = value.get('family'), value.get('runtime')
    _require(family in ('pi', 'claude-code', 'codex') and _text(runtime, 128), 'runtime_invalid')
    if not legacy:
        _require(runtime in PACKAGES and PACKAGES[runtime][0] == family, 'runtime_invalid')
    argv = value.get('executable_argv')
    _require(isinstance(argv, list) and 1 <= len(argv) <= 2
             and all(_text(word) and not word.startswith('-') for word in argv), 'argv_invalid')
    if len(argv) == 2:
        _require(all(PurePosixPath(word).is_absolute() or PureWindowsPath(word).is_absolute() for word in argv),
                 'argv_invalid')
    directory = value.get('config_dir')
    _require(_text(directory) and (PurePosixPath(directory).is_absolute() or PureWindowsPath(directory).is_absolute()),
             'config_directory_invalid')
    if family == 'claude-code':
        _require(directory.isascii() and unicodedata.normalize('NFC', directory) == directory
                 and '//' not in directory and not any(part in ('.', '..') for part in directory.split('/')),
                 'config_directory_unqualified')
    _require(type(value.get('enabled')) is bool, 'enabled_invalid')
    asset = value.get('installed_asset_revision')
    _require(_text(asset, 256, empty=True) and (asset or not value['enabled']), 'asset_revision_invalid')
    mode = value.get('native_mode', 'unqualified')
    _require(_text(mode, 64) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', mode), 'native_mode_invalid')
    _require(type(value.get('lifecycle_qualified', False)) is bool
             and type(value.get('preferred_resume', False)) is bool, 'profile_flag_invalid')
    if legacy:
        requests = {feature: feature == 'identity_restore' and value['enabled'] for feature in FEATURES}
        package = None
    else:
        package = _package(value.get('package'), runtime)
        _require(not value['enabled'] or package['version'], 'package_invalid')
        raw = value.get('features')
        _require(isinstance(raw, dict) and len(raw) <= 32 and all(_text(k, 64) for k in raw), 'features_invalid')
        _require(all(type(raw.get(feature, False)) is bool for feature in FEATURES), 'features_invalid')
        requests = {feature: raw.get(feature, False) for feature in FEATURES}
    # Keep a bounded plain-JSON descriptor: no normalization is consent to rewrite a native file.
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
        _require(len(encoded) <= 128 * 1024, 'profile_size_invalid')
        descriptor = json.loads(encoded)
    except (TypeError, ValueError, RecursionError, UnicodeError):
        raise PluginPolicyError('profile_data_invalid') from None
    return {'v': value['v'], 'legacy': legacy, 'descriptor': descriptor, 'id': value['id'],
            'revision': value['revision'], 'family': family, 'runtime': runtime, 'native_mode': mode,
            'executable_argv': list(argv), 'config_dir': directory, 'enabled': value['enabled'],
            'installed_asset_revision': asset, 'package': package, 'features': requests,
            'preferred_resume': value.get('preferred_resume', False)}


def parse_registry(value):
    if value is None:
        return {'v': 2, 'profiles': {}}
    _require(isinstance(value, dict) and type(value.get('v')) is int and value['v'] in (1, 2), 'registry_schema_invalid')
    rows = value.get('profiles')
    _require(isinstance(rows, list) and len(rows) <= 32, 'registry_profiles_invalid')
    profiles = {}
    for row in rows:
        parsed = _profile(row)
        _require(value['v'] == 2 or parsed['legacy'], 'registry_schema_invalid')
        _require(parsed['id'] not in profiles, 'duplicate_profile')
        profiles[parsed['id']] = parsed
    return {'v': value['v'], 'profiles': profiles}


def parse_binding(value):
    _require(isinstance(value, dict) and type(value.get('v')) is int and value['v'] == 1, 'binding_invalid')
    if value.get('kind') == 'legacy':
        _require(set(value) == {'v', 'kind'}, 'binding_invalid')
    else:
        _require(set(value) == {'v', 'kind', 'profile', 'profile_revision', 'package_id', 'asset_revision', 'selection'}
                 and value.get('kind') == 'package', 'binding_invalid')
        _require(isinstance(value.get('profile'), str) and SAFE_ID.fullmatch(value['profile'])
                 and _revision(value.get('profile_revision')) and value.get('package_id') in {p[1] for p in PACKAGES.values()}
                 and _text(value.get('asset_revision'), 256, empty=True)
                 and value.get('selection') in ('installed', 'injected'), 'binding_invalid')
    return copy.deepcopy(value)


def binding_for(profile, selection):
    if profile['legacy']:
        return {'v': 1, 'kind': 'legacy'}
    return parse_binding({'v': 1, 'kind': 'package', 'profile': profile['id'],
                          'profile_revision': profile['revision'], 'package_id': profile['package']['id'],
                          'asset_revision': profile['installed_asset_revision'], 'selection': selection})


def _native_evidence(row, facts, asset, *, legacy=False):
    if not isinstance(row, dict) or row.get('qualified') is not True or row.get('native_execution') != 'private-native':
        return False
    if any(not _text(facts.get(key), 128) or row.get(key) != facts[key]
           for key in ('version_stdout', 'platform', 'native_mode')):
        return False
    if facts['native_mode'] == 'unqualified' or row.get('asset_revision') != asset:
        return False
    if row.get('activation_source', 'installed' if legacy else None) != facts.get('activation_source'):
        return False
    source, events, trust = row.get('source'), row.get('events'), row.get('native_trust')
    if not (isinstance(source, dict) and _reference(source.get('path'))
            and isinstance(source.get('sha256'), str) and SHA256.fullmatch(source['sha256'])
            and isinstance(events, dict) and 1 <= len(events) <= 128
            and all(_text(event, 128) and _reference(ref) for event, ref in events.items())
            and _reference(row.get('tests')) and _reference(row.get('gate'))
            and isinstance(row.get('reviews'), list) and 1 <= len(row['reviews']) <= 16
            and all(_reference(ref) for ref in row['reviews']) and isinstance(trust, dict)
            and trust.get('state') in ('not-applicable', 'observed') and isinstance(trust.get('evidence'), list)
            and len(trust['evidence']) <= 16 and all(_reference(ref) for ref in trust['evidence'])
            and (trust['state'] != 'observed' or trust['evidence'])):
        return False
    return facts.get('event') is None or facts['event'] in events


def feature_projection(profile, feature, catalogue, facts):
    """Policy only; facts/catalogue must come from the caller's admitted source, never user flags."""
    package = profile['package'] or {}
    result = {'profile': profile['id'], 'profile_revision': profile['revision'], 'runtime': profile['runtime'],
              'family': profile['family'], 'native_mode': profile['native_mode'], 'package_id': package.get('id'),
              'asset_revision': profile['installed_asset_revision'], 'feature': feature,
              'requested': profile['features'].get(feature, False), 'supported': False, 'qualified': False,
              'admitted': False, 'reasons': [],
              'qualification': {'lifecycle_qualified': False, 'resume_qualified': False, 'evidence': []}}
    if feature not in FEATURES:
        result['reasons'] = ['feature_unknown']; return result
    if not isinstance(facts, dict) or facts.get('runtime') != profile['runtime'] or facts.get('native_mode') != profile['native_mode']:
        result['reasons'] = ['native_tuple_unknown']; return result
    if feature == 'shared_tasks':
        result['reasons'] = ['feature_locked_off']; return result
    if feature == 'accounts' and (profile['runtime'] != 'pi1' or facts.get('version_stdout') != '1.5.2'):
        result['reasons'] = ['accounts_version_unavailable']; return result
    if feature == 'inbox' and profile['family'] == 'codex':
        result['reasons'] = ['codex_inbox_unavailable']; return result
    if not isinstance(catalogue, dict):
        result['reasons'] = ['catalogue_unknown']; return result
    if profile['legacy']:
        if feature != 'identity_restore':
            result['reasons'] = ['legacy_identity_only']; return result
        old = catalogue.get('legacy_identity', catalogue)
        row = _mapping(_mapping(old).get('runtimes')).get(profile['runtime'], {}) if type(_mapping(old).get('v')) is int and old['v'] == 1 else {}
        row = _mapping(row)
        result['supported'] = (row.get('qualified') is True and isinstance(row.get('versions'), list)
                               and facts.get('version_stdout') in row['versions']
                               and row.get('asset_revision') == profile['installed_asset_revision'])
        raw = row.get('evidence')
        candidates = [dict(e, qualified=True, asset_revision=row.get('asset_revision'),
                           lifecycle_qualified=row.get('lifecycle_qualified') is True) for e in raw
                      if isinstance(e, dict)] if result['supported'] and isinstance(raw, list) and len(raw) <= 64 else []
    else:
        row = _mapping(_mapping(catalogue.get('runtimes')).get(profile['runtime'])) if type(catalogue.get('v')) is int and catalogue['v'] == 2 else {}
        definition = _mapping(row.get('features')).get(feature, {})
        declared = row.get('package', {})
        result['supported'] = (isinstance(definition, dict) and definition.get('support') in ('candidate', 'supported')
                               and isinstance(declared, dict) and declared.get('id') == package.get('id')
                               and declared.get('version') == package.get('version')
                               and declared.get('asset_revision') == profile['installed_asset_revision']
                               and row.get('family', profile['family']) == profile['family'])
        candidates = definition.get('qualification', []) if result['supported'] else []
    if not isinstance(candidates, list) or len(candidates) > 64:
        candidates = []
    evidence = [row for row in candidates if _native_evidence(row, facts, profile['installed_asset_revision'], legacy=profile['legacy'])]
    result['qualified'] = bool(evidence)
    result['qualification'] = {'lifecycle_qualified': any(row.get('lifecycle_qualified') is True for row in evidence),
                               'resume_qualified': any(row.get('resume') == 'qualified' and row.get('lifecycle_qualified') is True for row in evidence),
                               'evidence': copy.deepcopy(evidence)}
    if not profile['enabled']: result['reasons'].append('package_disabled')
    if not result['requested']: result['reasons'].append('feature_off')
    if not result['supported']: result['reasons'].append('feature_unsupported')
    if not result['qualified']: result['reasons'].append('native_unqualified')
    result['admitted'] = not result['reasons']
    # State/inbox evidence never supplies lifecycle/resume eligibility even if a malformed catalogue says so.
    if feature != 'identity_restore':
        result['qualification']['lifecycle_qualified'] = False
        result['qualification']['resume_qualified'] = False
    return result


def identity_projection(profile, catalogue, facts):
    return feature_projection(profile, 'identity_restore', catalogue, facts)


def state_projection(profile, catalogue, facts):
    return feature_projection(profile, 'state', catalogue, facts)


def migrate_registry(value, identifier, package):
    """Produce a disabled upgrade candidate for explicit consent; never apply it or auto-expand flags."""
    parsed = parse_registry(value)
    _require(identifier in parsed['profiles'], 'profile_missing')
    old = parsed['profiles'][identifier]
    _require(old['legacy'] and old['revision'] < MAX_REVISION, 'migration_not_legacy')
    chosen = _package(package, old['runtime'], empty_version=False)
    upgraded = copy.deepcopy(old['descriptor'])
    upgraded.update(v=2, revision=old['revision'] + 1, integration='vqro-plugin', enabled=False,
                    installed_asset_revision='', package=chosen,
                    features={feature: feature == 'identity_restore' and old['enabled'] for feature in FEATURES})
    upgraded.pop('lifecycle_qualified', None)  # new package must independently earn every subclaim
    _profile(upgraded)
    result = copy.deepcopy(value)
    result.update(v=2, profiles=[upgraded if row['id'] == identifier else row for row in result['profiles']])
    return result
