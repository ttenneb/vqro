"""Explicit healthy-Pi subscription selection policy; no effects, AUTO or credentials."""
import copy
from account_credentials import snapshot, selection_problem, credential_identity, distinct_accounts
from agent_restart_watch import facts, idle
from agent_restore import account_observation
from vqro_ext import VqroError


def prepare(ext, source, source_record, target_id=None, revision=None):
    native = facts(source)
    model = native.get('session', {}).get('model') or {}
    metadata = model.get('native') or {}
    observed = native.get('account') or {}
    base = observed.get('provider') or metadata.get('provider')
    guarded = any(row.get('name') == 'vqro-restart-quiesce' for row in native.get('commands') or [] if isinstance(row, dict))
    potentially_idle = idle(source) or (source.get('available') is True and source.get('state') == 'live'
        and native.get('lifecycle') == 'live' and native.get('state') == 'idle'
        and native.get('requests') == [] and native.get('queue') is None)
    # The real Pi bridge publishes id/provider account metadata; its positive
    # native alias is in session.model. The already-validated source binding
    # supplies the matching opaque alias reference, not an invented field.
    source_alias = ((source_record.get('account') or {}).get('ref') or {}).get('native_provider')
    supported = (guarded and potentially_idle and isinstance(metadata.get('api'), str)
                 and metadata['api'] not in ('', 'pi-virtual')
                 and metadata.get('provider') in (base, observed.get('native_provider'), source_alias))
    try:
        rows, current_revision = snapshot(ext)
    except VqroError:
        if target_id is not None: raise
        return copy.deepcopy(source_record), {}, [], None
    source_id = (source_record.get('account') or {}).get('account')
    current = next((row for row in rows if row['id'] == source_id), None)
    current_identity = credential_identity(current) if current else None
    supported = supported and (current is None or current.get('provider') == base)
    candidates = distinct_accounts([row for row in rows if supported and row['runtime'] == 'pi'
        and row['kind'] == 'subscription' and selection_problem(row) is None and row.get('provider') == base
        and row.get('native_provider') != metadata.get('provider')
        and (current_identity is None or credential_identity(row) != current_identity)])
    choices = [{'value': row['id'], 'label': row['label']} for row in candidates]
    if target_id is None:
        return copy.deepcopy(source_record), {}, choices, current_revision
    if not supported or not idle(source):
        raise VqroError('Manual account restart requires an idle native-guarded Pi with known current API; nothing stopped.', 'unsupported')
    if type(revision) is not int or revision != current_revision:
        raise VqroError('Account choices changed; reopen restart and confirm the intended account.', 'stale')
    target = next((row for row in candidates if row['id'] == target_id), None)
    if target is None:
        raise VqroError('Choose a distinct registered Pi subscription alias for this current provider; no fallback.', 'unsupported')
    expected_model = copy.deepcopy(model)
    expected_model['native']['provider'] = target['native_provider']
    expected_account = account_observation({'data': {'agent': {'account': {
        'id': target['id'], 'provider': target['provider']}}}})
    record = copy.deepcopy(source_record)
    record.update(account={'account': target['id'], 'revision': current_revision,
                          'ref': {key: copy.deepcopy(target[key]) for key in ('native_provider','login_ref','secret_ref','host') if key in target}},
                  account_observation=expected_account, model=expected_model, resume_current_model=True)
    manual = {'manual_account': {'id': target['id'], 'label': target['label']},
              'expected_model': expected_model, 'expected_account_observation': expected_account}
    return record, manual, choices, current_revision
