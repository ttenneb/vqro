"""Pure Claude metadata hook fragments and prerequisite interpretation.

A owns the measured/quoted command, native merge/ownership and consented writes.
No filesystem, version query, native trust assertion, inbox handler or qualification.
"""
from agent_integrations_json import Document

MAX_COMMAND = 8192
MAX_SNAPSHOT = 256 * 1024
FEATURES = frozenset(('identity_restore', 'state', 'inbox', 'testing', 'accounts', 'shared_tasks'))
IDENTITY_EVENTS = ('SessionStart', 'SessionEnd')
STATE_EVENTS = (*IDENTITY_EVENTS, 'UserPromptSubmit', 'PreToolUse', 'PermissionRequest',
                'PostToolBatch', 'Stop', 'StopFailure', 'Notification')


def build_hooks(validated_profile, requests, command_descriptor):
    """One metadata command per selected native event; no shell rendering here.

    State owns its start/end correlation even with identity OFF. Other requested
    features do not create handlers: notably this does not implement Claude inbox.
    """
    if (not isinstance(validated_profile, dict) or validated_profile.get('runtime') != 'claude'
            or validated_profile.get('family') != 'claude-code'):
        raise ValueError('claude_profile_required')
    if (not isinstance(requests, dict) or requests.keys() - FEATURES
            or any(type(value) is not bool for value in requests.values())):
        raise ValueError('claude_requests_invalid')
    events = STATE_EVENTS if requests.get('state') else IDENTITY_EVENTS if requests.get('identity_restore') else ()
    if not events:
        return {}
    command = command_descriptor.get('command') if isinstance(command_descriptor, dict) else None
    try:
        valid = (isinstance(command, str) and 0 < len(command.encode('utf-8')) <= MAX_COMMAND
                 and not any(ord(char) < 32 or 127 <= ord(char) < 160 for char in command))
    except UnicodeError:
        valid = False
    if not valid:
        raise ValueError('claude_command_invalid')
    return {event: {'matcher': 'idle_prompt' if event == 'Notification' else '*', 'hooks': [
        {'type': 'command', 'command': command, 'timeout': 1}]} for event in events}


def _result(reason=None):
    return {'supported': reason is None, 'hooks_enabled': reason is None,
            'native_trust': 'not-reported', 'reasons': [reason] if reason else []}


def native_policy(admitted_named_snapshots):
    """Interpret explicitly admitted settings bytes/absence, never native approval.

    A and C retain path/CAS/source custody. Malformed/unknown prerequisites refuse
    with fixed codes and never echo settings or change managed/disabled hooks.
    """
    if (not isinstance(admitted_named_snapshots, dict) or set(admitted_named_snapshots) != {'settings.json'}
            or admitted_named_snapshots['settings.json'] is not None
            and not isinstance(admitted_named_snapshots['settings.json'], bytes)):
        return _result('claude_snapshots_invalid')
    raw = admitted_named_snapshots['settings.json']
    if raw is not None and len(raw) > MAX_SNAPSHOT:
        return _result('claude_snapshot_oversize')
    try:
        settings = Document(raw, max_bytes=MAX_SNAPSHOT).value
        if (not isinstance(settings.get('hooks', {}), dict)
                or any(type(settings.get(key, False)) is not bool for key in ('disableAllHooks', 'allowManagedHooksOnly'))):
            return _result('claude_settings_invalid')
    except (ValueError, UnicodeError, RecursionError, IndexError):
        return _result('claude_settings_invalid')
    if settings.get('allowManagedHooksOnly'):
        return _result('claude_hooks_managed_only')
    if settings.get('disableAllHooks'):
        return _result('claude_hooks_disabled')
    return _result()
