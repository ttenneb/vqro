"""Consumer projections over A's ONE validator; no IO, grants or native execution.

Installation tuples describe configured versions, not running-version attestation.
Legacy identity policy is retained; new package eligibility uses measured catalogue projections.
"""
import copy
import json

from vqro_plugin import (parse_registry, installed_facts, identity_projection, state_projection, PluginPolicyError)
from session_observer_policy import ORIGIN, integer, text, native_session

STATE_STREAM = 'agent-state'


def load_catalogue(path):
    """Packaged source only, via existing bounded no-follow descriptor reader. Never repair/probe."""
    from agent_integrations_files import Files
    try:
        files = Files()
        raw = files.bytes(files.read(path))
        return json.loads(raw.decode('utf-8')) if raw is not None else None
    except (OSError, ValueError, TypeError, NotImplementedError, UnicodeError, RecursionError):
        return None  # missing/unreadable source leaves new package features unverified


def profiles(registry):
    try:
        return parse_registry(registry)['profiles']
    except (PluginPolicyError, TypeError, KeyError):
        return {}


def projection(profile, catalogue, feature, payload=None):
    """Only registry install provenance + native mode/version, never a packet's qualification flags."""
    try:
        kwargs = {}
        if payload is not None:
            kwargs = {'event': payload.get('event'), 'reported_mode': payload.get('native_mode')}
            if profile['family'] == 'pi':
                kwargs['reported_version'] = payload.get('native_version')
        facts = installed_facts(profile, **kwargs)
        project = identity_projection if feature == 'identity_restore' else state_projection
        return project(profile, catalogue, facts)
    except (PluginPolicyError, TypeError, KeyError, AttributeError) as error:
        return {'admitted': False, 'reasons': [getattr(error, 'reason', 'native_tuple_unknown')],
                'qualification': {'lifecycle_qualified': False, 'resume_qualified': False}}


def identity_profiles(registry, catalogue, payload=None):
    result = {}
    for ident, profile in profiles(registry).items():
        if profile['legacy']:
            # Preserve the shipped legacy consent/lifecycle semantics, without inventing a version
            # from catalogue enumeration or upgrading it to another plugin feature.
            result[ident] = copy.deepcopy(profile['descriptor'])
            continue
        packet = payload if isinstance(payload, dict) and payload.get('profile') == ident else None
        policy = projection(profile, catalogue, 'identity_restore', packet)
        result[ident] = {'id': ident, 'v': 1, 'revision': profile['revision'], 'runtime': profile['runtime'],
                         'family': profile['family'], 'native_mode': profile['native_mode'],
                         'integration': 'identity-only', 'enabled': policy['admitted'],
                         'lifecycle_qualified': policy['qualification']['lifecycle_qualified']}
    return result


def state_fact(registry, catalogue, data, epoch):
    """Narrow volatile last-received facts, never current-state/lifecycle/restore authority.

    Caller additionally proves current resource kind/provider from core's resource cache.
    Returning None refuses this packet; no raw payload/diagnostic is retained or echoed.
    """
    if (not isinstance(data, dict) or type(data.get('v')) is not int or data['v'] != 1 or data.get('stream') != STATE_STREAM
            or data.get('epoch') != epoch or not all(text(data.get(key), 256) for key in ORIGIN)
            or not integer(data.get('seq')) or not text(data.get('packet_id'), 128)):
        return None
    payload = data.get('payload')
    if not isinstance(payload, dict):
        return None
    try:
        if len(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')) > 16 * 1024:
            return None
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return None
    profile = profiles(registry).get(payload.get('profile')) if isinstance(payload.get('profile'), str) else None
    if (profile is None or profile['legacy'] or type(payload.get('v')) is not int or payload['v'] != 1
            or payload.get('profile_revision') != profile['revision'] or type(payload.get('profile_revision')) is not int
            or payload.get('family') != profile['family'] or payload.get('coverage') != 'partial'
            or not text(payload.get('event'), 128) or payload.get('root') not in ('native-root', 'unknown')):
        return None
    policy = projection(profile, catalogue, 'state', payload)
    if not policy['admitted']:
        return None
    writer = payload.get('writer')
    if (not isinstance(writer, dict) or not text(writer.get('id'), 128) or not integer(writer.get('seq'))
            or writer.get('ordering') not in ('unreported', 'callback')):
        return None
    session = native_session(payload.get('session'), start=False)
    state = payload.get('state') if payload.get('state') in ('running', 'requires_action', 'idle', 'unknown') else 'unknown'
    if session is None or payload['root'] != 'native-root':
        state = 'unknown'
    return {'profile': profile['id'], 'profile_revision': profile['revision'], 'family': profile['family'], 'resource': data['resource'],
            'binding': {key: data[key] for key in ORIGIN}, 'epoch': epoch, 'core_seq': data['seq'],
            'event': payload['event'], 'state': state, 'coverage': 'partial', 'root': payload['root'],
            'native_mode': payload['native_mode'], 'session': session,
            'native_version': payload.get('native_version') if profile['family'] == 'pi' else None,
            'version_as_installed': profile['descriptor']['installed_native_tuple']['version_stdout'],
            'writer': {key: writer[key] for key in ('id', 'seq', 'ordering')}}


def packet_for(fact):
    """Revalidate cached safe facts on registry changes; never reuse a raw/native payload."""
    return {'v': 1, 'stream': STATE_STREAM, **fact['binding'], 'epoch': fact['epoch'], 'seq': fact['core_seq'],
            'packet_id': 'cached-state', 'payload': {key: copy.deepcopy(fact[key]) for key in
                ('profile', 'profile_revision', 'family', 'native_mode', 'native_version', 'event', 'state', 'coverage', 'root', 'session', 'writer')}
            | {'v': 1}}
