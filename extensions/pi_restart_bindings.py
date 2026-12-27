"""Exact-source restart presentation cut. No native effects or replay authority."""
import copy
import hashlib
import json
from vqro_ext import VqroError, is_stack, views_in
from agent_restart_text import successor_notices

PREFIX = 'doc/agent-restore/views/'


def shown(entries):
    """Only actual layout placement makes a view a presentation alias."""
    views = {view for key, row in entries.items() if key.startswith('layout/')
             for view in views_in(row.get('value') or {})}
    return views


def capture(ext, source):
    """Resource ids are incarnation-qualified by the producer's pinned identity.

    Missing records are pinned absent, not manufactured from another pane.
    Explicit publication holds remain holds when their underlying binding moves.
    """
    ext.fresh()
    with ext.cache_lock:
        entries = copy.deepcopy(ext.entries)
        current = copy.deepcopy(ext.resources.get(source['id']))
    if current is not None and any(current.get(key) != source.get(key)
                                   for key in ('provider', 'instance', 'incarnation', 'host')):
        raise VqroError('Original agent incarnation changed; restart panes left unchanged.', 'stale')
    visible = shown(entries)
    bindings = {}
    for key, row in entries.items():
        value = row.get('value')
        if (not key.startswith('view/') or not isinstance(value, dict)
                or value.get('owner') != 'agents' or value.get('kind') != 'panel'
                or value.get('resource') != source['id']):
            continue
        view = key[5:]
        if view not in visible:
            continue
        saved = entries.get(PREFIX + view)
        record = (saved or {}).get('value') or {}
        if saved and (record.get('resource') != source['id']
                      or record.get('host') not in (None, source.get('host'))):
            raise VqroError('An agent pane has conflicting saved identity; restart refused.', 'stale')
        bindings[view] = {'view': copy.deepcopy(row), 'record': copy.deepcopy(saved)}
        if len(bindings) > 128:
            raise VqroError('More than 128 agent presentations; restart refused before rebinding.', 'too_large')
    return bindings


def guards(bindings):
    """Protected journal contains only keys/versions, never copied private metadata."""
    return {view: {'view': saved['view']['version'],
                   'record': (saved['record'] or {}).get('version', 0)}
            for view, saved in bindings.items()}


def recover(ext, pinned):
    bindings = {}
    for view, versions in pinned.items():
        binding = ext.vqro.call('workspace.get', {'key': 'view/' + view})
        record = ext.vqro.call('workspace.get', {'key': PREFIX + view})
        bindings[view] = {'view': {'version': versions['view'], 'value': (binding or {}).get('value', {})},
                          'record': {'version': versions['record'], 'value': (record or {}).get('value', {})}
                          if versions['record'] else None}
    return bindings


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def proofs(ops):
    return [{'key': op['key'], 'digest': digest(op['value'])} for op in ops]


def validate(ext, plan):
    pinned = plan.get('bindings')
    if pinned is None:  # protected pre-upgrade attempts retain their original one-pane scope
        return
    if capture(ext, plan['source']) != pinned:
        raise VqroError('Agent panes or saved bindings changed; no panes reconnected. Reopen restart.', 'stale')


def canonical_source_fence(ext, plan):
    """Verify the pre-stop configuration source; never bless recovery's current values."""
    proof = plan.get('canonical_source')
    view = plan.get('view')
    if (not isinstance(proof,dict) or not isinstance(view,str)
            or proof.get('key') != PREFIX+view
            or proof.get('expect') != (plan['entries'].get(PREFIX+view) or {}).get('version')):
        raise VqroError('Original restart configuration proof is unavailable; configuration was not carried.', 'stale')
    current = ext.vqro.call('workspace.get', {'key':proof['key']})
    if (not current or current.get('version') != proof['expect']
            or digest(current.get('value')) != proof.get('digest')):
        raise VqroError('Original restart configuration changed; configuration was not carried.', 'stale')
    return {'key':proof['key'], 'expect':proof['expect']}


def canonical_restore_operation(ext, verified):
    """Fill only verified launcher metadata, never a conflicting successor record."""
    from agent_restore import binding_conflicts
    # Same canonical name used by Agents.view and the shared launch fallback.
    key = PREFIX + 'agents-' + verified['resource']
    current = ext.vqro.call('workspace.get', {'key':key})
    value = copy.deepcopy(verified)
    if current is not None:
        saved = current.get('value')
        def refuse():
            raise VqroError('Running agent restore configuration changed; no panes or records reconnected.', 'stale')
        if not isinstance(saved, dict) or any(saved.get(field) != verified.get(field)
                for field in ('resource','host','principal','runtime','provider','cwd')):
            refuse()
        session, expected = saved.get('session'), verified.get('session')
        if (not isinstance(session, dict) or not isinstance(expected, dict)
                or not isinstance(session.get('native'),dict) or not isinstance(expected.get('native'),dict)
                or any(session.get(field) != expected.get(field) for field in ('id','cwd'))
                or session['native'].get('file') != expected['native'].get('file')):
            refuse()
        def model_pin(model):
            model = model if isinstance(model,dict) else {}
            native = model.get('native') if isinstance(model.get('native'),dict) else {}
            return (model.get('id'),model.get('effort'),native.get('provider'),native.get('api'))
        if model_pin(saved.get('model')) != model_pin(verified.get('model')):
            refuse()
        fields = ('configuration','testing_enabled','account')
        if any(saved.get(field) is not None and saved.get(field) != verified.get(field) for field in fields):
            refuse()
        missing = any(saved.get(field) is None and verified.get(field) is not None for field in fields)
        if missing and saved.get('adopted') is not True:
            refuse()
        observed = saved.get('account_observation')
        if observed is not None and (not isinstance(observed,dict)
                or not isinstance(observed.get('account'),dict) or not isinstance(observed.get('credential'),dict)
                or binding_conflicts(verified.get('account'), observed)):
            refuse()
        # Preserve existing title/annotations and observation labels. Only the
        # verified launcher selection and its current public binding fact move.
        value = copy.deepcopy(saved)
        for field in (*fields,'account_unknown','account_observation','resume_current_model'):
            if field in verified:value[field] = copy.deepcopy(verified[field])
    return {'op':'set','key':key,'expect':(current or {}).get('version',0),'value':value}


def operations(ext, plan, record, presentation, *, canonical_record=None, new_notices=()):
    """One CAS batch includes aliases and only the affected ended/gone hints."""
    validate(ext, plan)
    view = plan['view']
    bindings = plan.get('bindings')
    if bindings is None:  # protected pre-upgrade attempts retain their original scope
        bindings = {view: {'view': plan['entries']['view/' + view], 'record': plan['entries'][PREFIX + view]}}
    ops, preconditions = [], []
    if plan.get('paused_restore_recovery'):
        preconditions.append({'key': 'doc/principals/owner', 'expect': plan['owner']['version']})
    if plan.get('canonical_restore'):
        preconditions.append(canonical_source_fence(ext, plan))
        if canonical_record is None:
            raise VqroError('Verified successor restore metadata is unavailable; nothing reconnected.', 'unavailable')
        ops.append(canonical_restore_operation(ext, canonical_record))
    for target, saved in bindings.items():
        original = saved['view']
        value = dict(original['value'], resource=record['resource'], agent_binding=True,
                     agent_notice=successor_notices(original['value'].get('agent_notice'), new_notices))
        if target == view:
            value = presentation
        ops.append({'op': 'set', 'key': 'view/' + target, 'expect': original['version'], 'value': value})
        previous = saved['record']
        if previous is None:
            preconditions.append({'key': PREFIX + target, 'expect': 0})
        else:
            updated = copy.deepcopy(previous['value'])
            # Preserve per-view metadata (title, adopted/restore annotations),
            # but describe the actual replacement's native launch configuration.
            for key in ('runtime', 'configuration', 'provider', 'cwd', 'principal', 'account', 'account_unknown',
                        'testing_enabled', 'resource', 'host', 'session', 'model', 'account_observation',
                        'notice_parent', 'resume_current_model'):
                if key in record:
                    updated[key] = copy.deepcopy(record[key])
                else:
                    updated.pop(key, None)
            if target == view:
                updated = record
            ops.append({'op': 'set', 'key': PREFIX + target, 'expect': previous['version'], 'value': updated})
    # Layouts change legitimately between prepare and old native exit. Pin their
    # current versions at this binding cut; concurrent layout edits refuse ALL ops.
    targets = set(bindings)
    def clear(node):
        for child in node.get('children', []): clear(child)
        for tab in node.get('tabs', []):
            clear(tab['node'])
            if (not is_stack(node) and tab.get('state') in ('ended', 'gone')
                    and targets.intersection(views_in(tab['node']))):
                tab.pop('state')
    with ext.cache_lock:
        layouts = {key: copy.deepcopy(row) for key, row in ext.entries.items() if key.startswith('layout/')}
    for key, row in layouts.items():
        if key.startswith('layout/'):
            root = copy.deepcopy(row['value'])
            clear(root)
            if root != row['value']:
                ops.append({'op': 'set', 'key': key, 'expect': row['version'], 'value': root})
            elif targets.intersection(views_in(root)):
                preconditions.append({'key': key, 'expect': row['version']})
    return ops, preconditions


def readback(ext, plan):
    """Read the whole recorded dispatch, never redispatch an uncertain write."""
    expected = plan.get('binding_proofs')
    if not expected:
        return False
    if plan.get('canonical_restore'):
        try:
            canonical_source_fence(ext, plan)
        except VqroError:
            return False
    for proof in expected:
        current = ext.vqro.call('workspace.get', {'key': proof['key']})
        if current is None or digest(current.get('value')) != proof['digest']:
            return False
    return all(((ext.vqro.call('workspace.get', {'key': fence['key']}) or {}).get('version', 0) == fence['expect'])
               for fence in plan.get('binding_preconditions', []))


def remaining(ext, source, *, fresh=True):
    """Disclose post-cut additions; observation is not a binding-set lock."""
    if fresh:
        ext.fresh()
    with ext.cache_lock:
        visible = shown(ext.entries)
        return sorted(key[5:] for key, row in ext.entries.items() if key.startswith('view/') and key[5:] in visible
                      and isinstance(row.get('value'), dict) and row['value'].get('resource') == source['id'])
