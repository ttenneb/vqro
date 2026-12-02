"""Pure, bounded identity-observation policy. No filesystem, input, grants or runtime effects.

The caller supplies ONLY core-origin terminal.observation data, never a document/client pane assertion.
Arrival order is not native event order; incomplete/conflicting evidence cannot pick a winner.
"""
import copy
import json

STREAM = 'agent-session'
MAX_CANDIDATES = 16
MAX_WRITERS = 128
MAX_PACKETS = 128
FAMILIES = ('claude-code', 'pi', 'codex')
ORIGIN = ('resource', 'provider', 'terminal_incarnation', 'context_id')


def text(value, limit=1024):
    if not isinstance(value, str) or not value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        return False
    try:
        return len(value.encode('utf-8')) <= limit
    except UnicodeError:
        return False


def integer(value):
    return type(value) is int and 0 < value < 2 ** 64


def profile_map(registry):
    rows = registry.get('profiles', []) if isinstance(registry, dict) and registry.get('v') == 1 else []
    if not isinstance(rows, list):
        return {}
    result = {}
    for row in rows:
        if isinstance(row, dict) and text(row.get('id'), 64):
            if row['id'] in result:
                return {}  # duplicate registry identities are not a preference rule
            result[row['id']] = copy.deepcopy(row)
    return result


def valid_profile(profile, family, revision):
    return (isinstance(profile, dict) and profile.get('enabled') is True
            and profile.get('integration') == 'identity-only' and profile.get('family') == family
            and integer(revision) and integer(profile.get('revision')) and profile.get('revision') == revision)


def issue(state, code):
    if code not in state['issues'] and len(state['issues']) < 16:
        state['issues'].append(code)


def selection(state, profiles):
    live = []
    for candidate in state['candidates'].values():
        candidate.pop('end_observed', None)  # coverage is volatile verified-packet evidence, never a stored flag
        profile = profiles.get(candidate['profile'])
        if not valid_profile(profile, candidate['family'], candidate['profile_revision']):
            issue(state, 'profile_changed_or_revoked')
        elif profile.get('lifecycle_qualified') is not True:
            issue(state, 'end_not_qualified')
        if candidate['family'] == 'pi' and (not isinstance(profile, dict)
                or candidate.get('native_mode') not in ('tui', 'rpc', 'print')
                or candidate.get('native_mode') != profile.get('native_mode')):
            issue(state, 'native_mode_unqualified')
        if candidate['lifecycle'] == 'live':
            live.append(candidate)
    if state['issues'] or len(live) > 1:
        state['status'], state['selection'] = 'ambiguous', None
    elif len(live) == 1:
        state['status'] = 'unique'
        state['selection'] = {key: copy.deepcopy(live[0][key]) for key in ('family', 'profile', 'profile_revision', 'session', 'native_mode')}
        if live[0].get('artifacts'):
            state['selection']['artifacts'] = copy.deepcopy(live[0]['artifacts'])
    else:
        state['status'] = 'ended' if state['candidates'] else 'unknown'
        state['selection'] = None
    return state


def reconcile_profiles(previous, profiles):
    if not valid_state(previous):
        return None
    return selection(copy.deepcopy(previous), profiles)


def native_session(value, *, start):
    if not isinstance(value, dict) or not text(value.get('id')):
        return None
    result = {'id': value['id']}
    for key in ('cwd', 'file'):
        if key in value and value[key] is not None:
            if not text(value[key], 4096):
                return None
            result[key] = value[key]
    return None if start and 'cwd' not in result else result


def valid_state(value):
    if (not isinstance(value, dict) or type(value.get('v')) is not int or value['v'] != 1
            or not isinstance(value.get('binding'), dict) or not all(text(value['binding'].get(k), 256) for k in ORIGIN)
            or not text(value.get('epoch'), 256) or type(value.get('core_seq')) is not int or value['core_seq'] < 0):
        return False
    for key, bound, size in (('packets', MAX_PACKETS, 128), ('issues', 16, 64)):
        if not isinstance(value.get(key), list) or len(value[key]) > bound or not all(text(x, size) for x in value[key]):
            return False
    seen = value.get('seen_profiles')
    if (not isinstance(seen, dict) or len(seen) > MAX_CANDIDATES
            or any(not text(k, 64) or not integer(v) for k, v in seen.items())):
        return False
    writers, candidates = value.get('writers'), value.get('candidates')
    if (not isinstance(writers, dict) or len(writers) > MAX_WRITERS
            or any(not text(k, 128) or (v is not None and not integer(v)) for k, v in writers.items())
            or not isinstance(candidates, dict) or len(candidates) > MAX_CANDIDATES):
        return False
    for key, candidate in candidates.items():
        if (not text(key, 8192) or not isinstance(candidate, dict) or candidate.get('family') not in FAMILIES
                or not text(candidate.get('profile'), 64) or not integer(candidate.get('profile_revision'))
                or not text(candidate.get('start_writer'), 128) or not integer(candidate.get('start_count'))
                or not isinstance(candidate.get('retired_writers'), list) or len(candidate['retired_writers']) > MAX_WRITERS
                or not all(text(writer, 128) for writer in candidate['retired_writers'])
                or candidate.get('lifecycle') not in ('live', 'ended')
                or candidate.get('native_mode') not in ('tui', 'rpc', 'print', 'not-reported', 'unknown')
                or native_session(candidate.get('session'), start=True) is None):
            return False
        if key != json.dumps([candidate['family'], candidate['session']['id']], ensure_ascii=True, separators=(',', ':')):
            return False
    return True


def artifact(value):
    if (isinstance(value, dict) and type(value.get('v')) is int and value['v'] == 1
            and text(value.get('launch'), 128) and isinstance(value.get('bundle_sha256'), str)
            and len(value['bundle_sha256']) == 64 and all(c in '0123456789abcdef' for c in value['bundle_sha256'])):
        return {key: value[key] for key in ('v', 'launch', 'bundle_sha256')}
    return None


def apply_observation(previous, data, profiles, epoch):
    """Return a fresh state or unchanged previous for foreign/stale origin or inactive profile.

    Core origin verification and active terminal snapshot checks belong to the event adapter; payload IDs
    cannot select a record. This function never claims restore capability from a unique observation.
    """
    if (not isinstance(data, dict) or data.get('v') != 1 or type(data.get('v')) is not int
            or data.get('stream') != STREAM or data.get('epoch') != epoch or not text(epoch, 256)
            or not all(text(data.get(key), 256) for key in ORIGIN) or not integer(data.get('seq'))
            or not text(data.get('packet_id'), 128)):
        return copy.deepcopy(previous)
    binding = {key: data[key] for key in ORIGIN}
    if valid_state(previous) and previous['binding'] != binding:
        # Only a newer core-proven replacement for this resource withdraws the old scope.
        if (previous['binding']['resource'] != binding['resource']
                or (previous['epoch'] == epoch and data['seq'] <= previous['core_seq'])):
            return copy.deepcopy(previous)
        state = copy.deepcopy(previous)
        state['replacement_binding'] = binding
        state['epoch'], state['core_seq'] = epoch, data['seq']
        issue(state, 'binding_replaced')
        return selection(state, profiles)
    payload = data.get('payload')
    if not isinstance(payload, dict):
        return copy.deepcopy(previous)
    family, profile_id, revision = payload.get('family'), payload.get('profile'), payload.get('profile_revision')
    profile = profiles.get(profile_id) if text(profile_id, 64) else None
    expected_family = profile.get('family') if isinstance(profile, dict) else None
    if expected_family not in FAMILIES or not valid_profile(profile, expected_family, revision):
        return reconcile_profiles(previous, profiles)
    invalid_family = family != expected_family
    if previous is None or not valid_state(previous):
        state = {'v': 1, 'binding': binding, 'epoch': epoch, 'core_seq': 0, 'packets': [],
                 'writers': {}, 'candidates': {}, 'seen_profiles': {}, 'issues': [], 'status': 'unknown', 'selection': None}
        if previous is not None:
            issue(state, 'corrupt_history')
    else:
        state = copy.deepcopy(previous)
        if state['epoch'] != epoch:
            state['epoch'], state['core_seq'] = epoch, 0
            issue(state, 'observation_epoch_gap')
    if data['seq'] <= state['core_seq']:
        return state
    state['core_seq'] = data['seq']
    if data['packet_id'] in state['packets']:
        return selection(state, profiles)
    state['packets'] = (state['packets'] + [data['packet_id']])[-MAX_PACKETS:]
    if profile_id in state['seen_profiles'] or len(state['seen_profiles']) < MAX_CANDIDATES:
        state['seen_profiles'][profile_id] = revision
    else:
        issue(state, 'profile_capacity')
    if profile.get('lifecycle_qualified') is not True:
        issue(state, 'end_not_qualified')
    mode = payload.get('native_mode', 'not-reported' if family != 'pi' else 'unknown')
    if not isinstance(mode, str) or mode not in ('tui', 'rpc', 'print', 'not-reported', 'unknown'):
        mode = 'unknown'
    if ((family == 'pi' and (mode not in ('tui', 'rpc', 'print') or mode != profile.get('native_mode')))
            or (family != 'pi' and mode != 'not-reported')):
        issue(state, 'native_mode_unqualified')
    if invalid_family or type(payload.get('v')) is not int or payload['v'] != 1 or 'resource' in payload:
        issue(state, 'invalid_report')
        return selection(state, profiles)
    writer = payload.get('writer')
    if not isinstance(writer, dict) or not text(writer.get('id'), 128):
        issue(state, 'unknown_writer')
        return selection(state, profiles)
    sequence = writer.get('seq')
    if sequence is not None and not integer(sequence):
        issue(state, 'invalid_writer_sequence')
        return selection(state, profiles)
    old_sequence = state['writers'].get(writer['id'])
    ordered = integer(sequence) and integer(old_sequence) and sequence > old_sequence
    if integer(sequence) and integer(old_sequence) and sequence <= old_sequence:
        return selection(state, profiles)
    if writer['id'] not in state['writers'] and len(state['writers']) >= MAX_WRITERS:
        issue(state, 'writer_capacity')
        return selection(state, profiles)
    if integer(sequence) and sequence != (old_sequence + 1 if integer(old_sequence) else 1):
        issue(state, 'writer_sequence_gap')
    if sequence is None:
        issue(state, 'writer_sequence_unknown')
    state['writers'][writer['id']] = sequence
    if payload.get('root') == 'native-child':
        return selection(state, profiles)
    event = payload.get('event')
    if event == 'unknown' or payload.get('root') != 'native-root':
        issue(state, 'native_identity_unknown')
        return selection(state, profiles)
    if event not in ('start', 'end', 'transition'):
        issue(state, 'unsupported_native_event')
        return selection(state, profiles)
    session = native_session(payload.get('session'), start=event == 'start')
    if session is None:
        issue(state, 'missing_native_identity')
        return selection(state, profiles)
    key = json.dumps([family, session['id']], ensure_ascii=True, separators=(',', ':'))
    candidate = state['candidates'].get(key)
    if candidate is not None and writer['id'] in candidate.get('retired_writers', []):
        return selection(state, profiles)
    if event == 'transition':
        # A shutdown reload/new/fork reason is not a matching end. The subsequent native start may
        # carry an exact predecessor relation; no relation or expiry is invented here.
        if candidate is None:
            issue(state, 'transition_without_start')
        return selection(state, profiles)
    if event == 'end':
        if candidate is None:
            issue(state, 'end_without_start')
        elif candidate['profile'] != profile_id or candidate['profile_revision'] != revision:
            issue(state, 'profile_conflict')
        elif candidate.get('start_writer') != writer['id'] and (family == 'pi' or candidate.get('start_count', 1) > 1):
            issue(state, 'unsequenced_end')
        else:
            candidate['lifecycle'] = 'ended'
        return selection(state, profiles)
    previous_ref = payload.get('previous')
    predecessors = []
    if previous_ref is not None:
        if (not isinstance(previous_ref, dict) or not any(k in previous_ref for k in ('id', 'file'))
                or any(k in previous_ref and not text(previous_ref[k], 4096) for k in ('id', 'file'))):
            issue(state, 'invalid_previous_relation')
        else:
            predecessors = [row for row in state['candidates'].values() if row['family'] == family
                and row['lifecycle'] == 'live' and all(previous_ref.get(k) == row['session'].get(k)
                    for k in ('id', 'file') if text(previous_ref.get(k), 4096))]
            if len(predecessors) != 1:
                issue(state, 'unknown_previous_relation')
    if candidate is not None:
        if candidate['profile'] != profile_id or candidate['profile_revision'] != revision:
            issue(state, 'profile_conflict')
        if (writer['id'] != candidate.get('start_writer') and not predecessors
                and payload.get('source') not in ('reload', 'compact')):
            issue(state, 'writer_replacement_unknown')
        if candidate['lifecycle'] == 'ended' and not predecessors:
            issue(state, 'unsequenced_reopen')
        if candidate['session'] != session and not ordered:
            issue(state, 'unordered_session_change')
        if not state['issues']:
            if payload.get('source') not in ('reload', 'compact'):
                candidate['start_count'] = candidate.get('start_count', 1) + 1
            if candidate['start_writer'] != writer['id']:
                retired = candidate.setdefault('retired_writers', [])
                if len(retired) >= MAX_WRITERS:
                    issue(state, 'retired_writer_capacity')
                else:
                    retired.append(candidate['start_writer'])
            candidate['start_writer'] = writer['id']
            candidate['session'], candidate['lifecycle'], candidate['native_mode'] = session, 'live', mode
            if artifact(payload.get('artifacts')):
                candidate['artifacts'] = artifact(payload['artifacts'])
    elif len(state['candidates']) >= MAX_CANDIDATES:
        issue(state, 'candidate_capacity')
    else:
        candidate = {'family': family, 'profile': profile_id, 'profile_revision': revision,
                     'session': session, 'lifecycle': 'live', 'native_mode': mode,
                     'start_writer': writer['id'], 'start_count': 1, 'retired_writers': []}
        if artifact(payload.get('artifacts')):
            candidate['artifacts'] = artifact(payload['artifacts'])
        state['candidates'][key] = candidate
    if len(predecessors) == 1 and candidate is not None and not state['issues']:
        if predecessors[0] is not candidate:
            predecessors[0]['lifecycle'] = 'ended'
    return selection(state, profiles)


def mark_gap(previous, profiles, code='observation_gap'):
    if not valid_state(previous):
        return None
    state = copy.deepcopy(previous)
    issue(state, code)
    return selection(state, profiles)
