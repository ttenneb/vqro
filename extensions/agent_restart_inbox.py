"""Public successor handover composition. Never used under a dead owner proof."""
import copy
import uuid

from vqro_ext import VqroError


def resource(ext, rid):
    rows = ext.vqro.call('resource.list', {'id': rid}).get('resources', [])
    if len(rows) != 1: raise VqroError('Restart endpoint identity is no longer observable.', 'unavailable')
    return rows[0]


def native(row):
    return (row.get('data') or {}).get('agent') or {}


def capture(ext, rid):
    source = resource(ext, rid)
    scope = ext.invoke('coord.scope', {'action': 'inspect', 'scope': 'agent:' + rid})
    ext.fresh()
    names = {key: copy.deepcopy(entry) for key, entry in ext.entries.items() if key.startswith('doc/agents/names/')
             and isinstance(entry.get('value'), dict) and entry['value'].get('agent') == rid}
    if len(names) > 16:
        raise VqroError('More than 16 inbox names need rebinding; inspect and move them explicitly before restart.', 'too_large')
    return {'source': rid, 'incarnation': source.get('incarnation', ''),
            'session': (native(source).get('session') or {}).get('id'),
            'principal': native(source).get('tool_principal') or source.get('principal'),
            'open': ((scope.get('gates') or {}).get(rid) or {}).get('open') is True,
            'gate': copy.deepcopy((scope.get('gates') or {}).get(rid) or {}),
            'names': names, 'member': ext.value('doc/agents/members/' + rid),
            'route': ext.vqro.call('workspace.get', {'key': 'doc/agents/request-routes/' + rid})}


def pending(ext, rid):
    # Target resolution rejects an ended agent. List the bounded ledger instead;
    # filter exact endpoint/state here, then let handover recheck them atomically.
    result, page = [], None
    for _ in range(64):
        reply = ext.invoke('coord.inbox.list', {'page': page} if page else {})
        if reply.get('read_only') or reply.get('stale'):
            raise VqroError('Inbox owner is unavailable; pending count is unknown.', 'unavailable')
        for row in reply.get('items', []):
            if (row.get('to') or {}).get('agent') == rid and row.get('state') in ('recorded', 'held'):
                # List rows do not carry each protected record's CAS revision.
                # Pin the authoritative get result, not an invented list version.
                current = ext.invoke('coord.inbox.get', {'delivery': row['delivery']})
                if ((current.get('to') or {}).get('agent') == rid and current.get('state') in ('recorded', 'held')
                        and current.get('launch_notice') is None):
                    # Typed fixed notices use the protected continuity path;
                    # ordinary owner handover must not race or widen that path.
                    result.append(copy.deepcopy(current))
        page = reply.get('next')
        if not page: return result
    raise VqroError('Inbox inspection exceeds 4096 records; inspect manually, nothing replayed.', 'too_large')


def finish(ext, binding):
    """Called only in the current owner's callback; existing coordination checks all rights."""
    progress = {'selected': len(binding['pending']), 'attempted': False, 'held': 0, 'completed': 0, 'plans': []}
    try:
        return _finish(ext, binding, progress)
    except Exception as error:
        raise VqroError(str(error), getattr(error, 'kind', 'unknown'), data={'handover': progress}) from error


def _finish(ext, binding, progress):
    rows = ext.vqro.call('resource.list', {'id': binding['source']}).get('resources', [])
    if len(rows) > 1: raise VqroError('Predecessor identity is ambiguous; no inbox move.', 'conflict')
    # Retention may remove the ended core row before this owner clicks. Do not
    # invent an exit witness: existing coord.handover must prove its protected
    # predecessor tombstone ended/retired before it can move anything.
    source = rows[0] if rows else {'id': binding['source'], 'incarnation': binding['incarnation']}
    destination = resource(ext, binding['destination'])
    old, new = native(source), native(destination)
    if (source.get('incarnation', '') != binding['incarnation'] or rows and old.get('lifecycle') != 'ended'
            or destination.get('available') is not True or new.get('lifecycle') == 'ended'
            or (new.get('session') or {}).get('id') != binding['session']
            or (new.get('tool_principal') or destination.get('principal')) != binding['principal']):
        raise VqroError('Exact ended predecessor/same-session successor binding changed; no inbox handover.', 'conflict')
    for expected in binding['pending']:
        current = ext.invoke('coord.inbox.get', {'delivery': expected['delivery']})
        if current.get('state') not in ('recorded', 'held') or current.get('revision') != expected.get('revision') \
                or current.get('to') != expected.get('to'):
            raise VqroError('Inspected pending inbox items changed; nothing moved by this action.', 'conflict')
    member = ext.vqro.call('workspace.get', {'key': 'doc/agents/members/' + source['id']})
    if (member or {}).get('value') != binding.get('member'):
        raise VqroError('Reporting membership changed before inbox handover; inspect it explicitly.', 'conflict')
    if ext.vqro.call('workspace.get', {'key': 'doc/agents/request-routes/' + source['id']}) != binding.get('route'):
        raise VqroError('Request route changed before inbox handover; inspect it explicitly.', 'conflict')
    reopen = False
    if binding.get('open'):
        source_scope = ext.invoke('coord.scope', {'action': 'inspect', 'scope': 'agent:' + source['id']})
        reopen = (source_scope.get('gates') or {}).get(source['id']) == binding.get('gate')
    stages = []
    for key, expected in binding['names'].items():
        if ext.vqro.call('workspace.get', {'key': key}) != expected:
            raise VqroError('Inbox name binding changed; no handover.', 'conflict')
        stages.append({'handle': key[len('doc/agents/names/'):], 'agent': destination['id'],
                       'expect': expected['version'], 'endpoint_principal': expected['value'].get('principal')})
    epoch = ext.invoke('coord.inbox.window', {})['epoch']
    def op(): return epoch + ':restart-handover:' + uuid.uuid4().hex
    deliveries = [row['delivery'] for row in binding['pending']]
    moved, plans = 0, []
    # Each exact-list batch uses the existing 58-record bound, never partial
    # native input. A failure preserves earlier real plans for inspection.
    if not deliveries:
        # With no pending intent there is no protected message move. Names are
        # ordinary owner-authorized CAS configuration, including after retention
        # removes a never-messaged predecessor with no inbox tombstone.
        for stage in stages:
            progress['attempted'] = True
            rebound = ext.invoke('coord.names', dict(stage, op=op()))
            if rebound.get('state') != 'accepted':
                raise VqroError('Inbox name rebind is unconfirmed; inspect it explicitly.', 'indeterminate')
    for start in range(0, len(deliveries), 58):
        part = deliveries[start:start + 58]
        progress['attempted'] = True
        reply = ext.invoke('coord.handover', {'op': op(),
            'from': {'agent': source['id'], 'incarnation': binding['incarnation']},
            'to': {'agent': destination['id'], 'incarnation': destination.get('incarnation', '')},
            'deliveries': part, 'bind': stages if start == 0 else []})
        if reply.get('state') != 'held' or not reply.get('plan'):
            raise VqroError('Inbox handover outcome is unconfirmed; inspect coordination, never replay.', 'indeterminate')
        plan = reply['plan']
        plans.append(plan)
        progress['plans'] = list(plans)
        progress['held'] += len(part)
        for index in range(len(stages) if start == 0 else 0):
            stage = ext.invoke('coord.handover', {'op': op(), 'action': 'stage', 'plan': plan, 'stage': index})
            if stage.get('state') != 'accepted':
                raise VqroError('Inbox name handover stage is unconfirmed; inspect plan ' + plan, 'indeterminate')
        completed = ext.invoke('coord.handover', {'op': op(), 'action': 'complete', 'plan': plan})
        if completed.get('state') != 'completed':
            raise VqroError('Inbox handover completion is unconfirmed; inspect plan ' + plan, 'indeterminate')
        moved += len(part) - len(completed.get('skipped', []))
        progress['completed'] = moved
    # These are ordinary configuration operations, not notice receipt transfer.
    if binding.get('member'):
        status = ext.invoke('coord.status', {})
        membership = ext.invoke('coord.membership.set', {'action': 'rekey', 'op': op(),
            'moves': [{'from': source['id'], 'to': destination['id']}], 'references': [],
            'membership_revision': (status.get('configuration') or {}).get('membership_revision')})
        if membership.get('state') != 'accepted':
            raise VqroError('Inbox messages moved; reporting membership rekey is unconfirmed.', 'indeterminate')
    route = binding.get('route')
    if route is not None:
        if ext.vqro.call('workspace.get', {'key': 'doc/agents/request-routes/' + source['id']}) != route:
            raise VqroError('Inbox messages moved; request route changed concurrently.', 'conflict')
        desired = (route.get('value') or {}).get('route')
        current = ext.vqro.call('workspace.get', {'key': 'doc/agents/request-routes/' + destination['id']})
        result = ext.invoke('coord.request_route', {'op': op(), 'action': 'set', 'agent': destination['id'],
                           'route': desired, 'expect': (current or {}).get('version', 0)})
        if result.get('state') != 'accepted':
            raise VqroError('Inbox messages moved; request route binding is unconfirmed.', 'indeterminate')
    if reopen:
        preview = ext.invoke('coord.scope', {'action': 'inspect', 'scope': 'agent:' + destination['id']})
        opened = ext.invoke('coord.scope', {'action': 'resume', 'op': op(), 'scope': 'agent:' + destination['id'], 'expect': preview['expect']})
        if opened.get('state') != 'accepted':
            raise VqroError('Inbox messages moved but remain paused; resume explicitly.', 'indeterminate')
    return {'state': 'moved', 'moved': moved, 'plans': plans, 'inbox_open': bool(reopen)}
