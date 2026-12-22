"""Exact-source restart presentation cut. No native effects or replay authority."""
import copy
import hashlib
import json
from vqro_ext import VqroError, is_stack, views_in

PREFIX = 'doc/agent-restore/views/'


def shown(entries, selected=None):
    """Placement, not a generated declaration, makes a pane an alias.

    The explicit selected pane also remains in scope when it is unplaced.
    """
    views = {view for key, row in entries.items() if key.startswith('layout/')
             for view in views_in(row.get('value') or {})}
    if selected is not None:
        views.add(selected)
    return views


def capture(ext, source, *, selected=None):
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
    visible = shown(entries, selected)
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
    if capture(ext, plan['source'], selected=plan.get('view')) != pinned:
        raise VqroError('Agent panes or saved bindings changed; no panes reconnected. Reopen restart.', 'stale')


def operations(ext, plan, record, presentation):
    """One CAS batch includes aliases and only the affected ended/gone hints."""
    validate(ext, plan)
    view = plan['view']
    bindings = plan.get('bindings') or {view: {'view': plan['entries']['view/' + view],
                                             'record': plan['entries'][PREFIX + view]}}
    ops, preconditions = [], []
    for target, saved in bindings.items():
        original = saved['view']
        value = dict(original['value'], resource=record['resource'], agent_binding=True,
                     agent_notice=copy.deepcopy(presentation['agent_notice']))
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
    for proof in expected:
        current = ext.vqro.call('workspace.get', {'key': proof['key']})
        if current is None or digest(current.get('value')) != proof['digest']:
            return False
    return all(((ext.vqro.call('workspace.get', {'key': fence['key']}) or {}).get('version', 0) == fence['expect'])
               for fence in plan.get('binding_preconditions', []))


def remaining(ext, source, *, fresh=True, selected=None):
    """Disclose post-cut additions; observation is not a binding-set lock."""
    if fresh:
        ext.fresh()
    with ext.cache_lock:
        visible = shown(ext.entries, selected)
        return sorted(key[5:] for key, row in ext.entries.items() if key.startswith('view/') and key[5:] in visible
                      and isinstance(row.get('value'), dict) and row['value'].get('resource') == source['id'])
