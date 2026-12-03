"""Inert Codex 0.170 package descriptors, not an installer or admission check.

A owns validated profiles, feature policy, quoting, merge/ownership and writes.
C owns admitted snapshots, assets, native qualification, binding and restore.
This module does no IO and never interprets native trust as approved. Its policy
result covers prerequisite interpretation only, NOT complete layout grammar,
installed bytes, a qualified feature, activity, or permission to run a hook.
"""
import json
import math
import tomllib

MAX_SNAPSHOT = 1024 * 1024
MAX_COMMAND = 8192
FEATURES = frozenset(('identity_restore', 'state', 'inbox', 'testing', 'accounts', 'shared_tasks'))
IDENTITY_EVENTS = ('SessionStart', 'SessionEnd')
STATE_EVENTS = (*IDENTITY_EVENTS, 'UserPromptSubmit', 'PermissionRequest', 'Stop', 'Interrupt')


def build_hooks(validated_profile, requests, command_descriptor):
    """Return owned fragments for the existing merge planner, never native writes.

    command_descriptor.command is A's measured, platform-finalized command with
    C's feature/profile binding already included. This function does not quote
    or assemble shell text. Unsupported feature requests register NOTHING; A's
    projections/UI retain their unavailable reasons. No Codex inbox is offered.
    """
    if (not isinstance(validated_profile, dict)
            or validated_profile.get('runtime') != 'codex'
            or validated_profile.get('family') != 'codex'):
        raise ValueError('codex_profile_required')
    if (not isinstance(requests, dict) or requests.keys() - FEATURES
            or any(type(value) is not bool for value in requests.values())):
        raise ValueError('codex_requests_invalid')
    events = STATE_EVENTS if requests.get('state') else IDENTITY_EVENTS if requests.get('identity_restore') else ()
    if not events:
        return {}
    command = command_descriptor.get('command') if isinstance(command_descriptor, dict) else None
    try:
        valid = (isinstance(command, str) and 0 < len(command.encode('utf-8')) <= MAX_COMMAND
                 and not any(ord(char) < 32 or ord(char) == 127 for char in command))
    except UnicodeError:
        valid = False
    if not valid:
        raise ValueError('codex_command_invalid')
    return {event: {'matcher': '*', 'hooks': [
        {'type': 'command', 'command': command, 'timeout': 1}]} for event in events}


def _result(reason=None, *, hooks_enabled=None):
    return {'supported': reason is None, 'hooks_enabled': hooks_enabled,
            'native_trust': 'required', 'reasons': [reason] if reason else []}


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate_key')
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError('nonfinite_json')


def _bounded_json(value):
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        if depth > 64:
            return False
        if isinstance(item, dict):
            pending.extend((child, depth + 1) for child in item.values())
            pending.extend((key, depth + 1) for key in item)
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
        elif isinstance(item, str):
            item.encode('utf-8')  # Reject escaped lone surrogates, as native JSON does.
        elif isinstance(item, float) and not math.isfinite(item):
            return False
    return True


def native_policy(admitted_named_snapshots):
    """Interpret caller-admitted config.toml/hooks.json bytes or explicit absence.

    Both names MUST be present; None means caller-confirmed absence, not an
    unavailable read. The caller retains source/CAS/path custody. Unknown or
    malformed prerequisite fields refuse with fixed codes, without input echo.
    Native review is required even for a supported result. No trust file/hash,
    feature write, owner credential or runtime execution is produced here.
    """
    if (not isinstance(admitted_named_snapshots, dict)
            or set(admitted_named_snapshots) != {'config.toml', 'hooks.json'}
            or any(value is not None and not isinstance(value, bytes)
                   for value in admitted_named_snapshots.values())):
        return _result('codex_snapshots_invalid')
    if any(value is not None and len(value) > MAX_SNAPSHOT
           for value in admitted_named_snapshots.values()):
        return _result('codex_snapshot_oversize')
    raw = admitted_named_snapshots['config.toml']
    try:
        config = tomllib.loads(raw.decode('utf-8')) if raw is not None else {}
        features = config.get('features', {})
        if (not isinstance(features, dict)
                or type(features.get('hooks', True)) is not bool
                or type(config.get('allow_managed_hooks_only', False)) is not bool):
            return _result('codex_config_invalid')
    except (ValueError, UnicodeError, RecursionError):
        return _result('codex_config_invalid')
    enabled = features.get('hooks', True)  # Exact Codex 0.170 default, not a write.
    raw = admitted_named_snapshots['hooks.json']
    try:
        hooks = (json.loads(raw.decode('utf-8'), object_pairs_hook=_object,
                            parse_constant=_invalid_constant) if raw is not None else {})
        if (not isinstance(hooks, dict) or not _bounded_json(hooks)
                or not isinstance(hooks.get('hooks', {}), dict)
                or any(type(hooks.get(key, False)) is not bool
                       for key in ('disableAllHooks', 'allowManagedHooksOnly'))):
            return _result('codex_hooks_invalid', hooks_enabled=enabled)
    except (ValueError, UnicodeError, RecursionError):
        return _result('codex_hooks_invalid', hooks_enabled=enabled)
    if config.get('allow_managed_hooks_only') or hooks.get('allowManagedHooksOnly'):
        return _result('codex_hooks_managed_only', hooks_enabled=enabled)
    if hooks.get('disableAllHooks'):
        return _result('codex_hooks_disabled', hooks_enabled=enabled)
    if not enabled:
        return _result('codex_hooks_manual_enable_required', hooks_enabled=False)
    return _result(hooks_enabled=True)
