"""Read-only bounded context joins. Placement never proves caller identity."""
import json
import time

from agent_inbox import HELP as INBOX_HELP

MAX_RESULT_BYTES = 64 * 1024
MAX_RESOURCES, MAX_VIEWS, MAX_LOCATIONS = 64, 128, 256  # global result-list caps


def mapping(value):
    return value if isinstance(value, dict) else {}


def text(value):
    # Do not shorten opaque identifiers into a different identity; an over-bound fact stays unknown.
    return value if isinstance(value, str) and value and len(value.encode()) <= 256 else None


def multiplicity(count, uncertain=False):
    return 'ambiguous' if count > 1 else 'unique' if count == 1 and not uncertain else 'unknown'


def omitted(count, noun):
    return f'truncated: {count} more {noun}' if count else None


def locations(node, path=()):
    """Every genuine view occurrence, or (None, path) for an unknown subtree. Leaf extras are opaque."""
    if not isinstance(node, dict) or len(path) > 192:  # store depth is bounded; guard unknown future shapes too
        yield None, list(path)
        return
    if isinstance(node.get('view'), str):
        yield node['view'], list(path)
        return  # Core admits leaves without validating unused children/tabs extras.
    known = False
    for field in ('children', 'tabs'):
        if field not in node:
            continue
        children = node[field]
        if not isinstance(children, list):
            yield None, list(path)
            continue
        known = True
        for index, child in enumerate(children):
            child_path = (*path, field, index)
            if field == 'tabs':
                child, child_path = mapping(child).get('node'), (*child_path, 'node')
            yield from locations(child, child_path)
    if not known:
        yield None, list(path)


def query(ext):
    # Do NOT hello on the extension connection and call that the invoker's identity.
    caller = dict(ext.caller() or {})  # SDK callback: original core-bound hello fields, including forwarding.
    snapshot = ext.vqro.call('workspace.snapshot', {})
    identity = {key: caller.get(key) for key in ('principal', 'actor', 'initiator')}
    identity.update(actual_author=caller.get('author'), source='core command callback (hello-bound invoker)')
    principal = identity['principal']
    entries = snapshot['entries']
    owner = mapping(entries.get('doc/principals/owner')).get('value')
    known = isinstance(principal, str) and principal not in ('', 'undeclared', 'owner-unset')
    # Charge each bounded row BEFORE appending. The other half reserves the fixed envelope, JSON nesting,
    # counters and completeness labels (also bounded by the list caps). No full expanded result is built first.
    remaining = MAX_RESULT_BYTES // 2
    def fits(row):
        nonlocal remaining
        size = len(json.dumps(row, ensure_ascii=True).encode()) + 2
        if size > remaining:
            return False
        remaining -= size
        return True

    resources, total_resources = {}, 0
    for resource in sorted(snapshot['resources'], key=lambda r: r['id']):
        facts = mapping(mapping(resource.get('data')).get('agent'))
        tag = resource.get('principal') or facts.get('principal')  # same precedence as wave-1 agents.send
        if not known or tag != principal:
            continue
        total_resources += 1
        session_id = text(mapping(facts.get('session')).get('id'))
        row = {'resource': resource['id'], 'kind': text(resource.get('kind')),
               'incarnation': text(resource.get('incarnation')),
               'available': resource.get('available') if type(resource.get('available')) is bool else None,
               'session': {'id': session_id} if session_id else None, 'agent_epoch': text(facts.get('epoch')),
               'binding_source': 'resource.principal' if resource.get('principal') else 'resource.data.agent.principal',
               'binding_age_ms': None, 'views': [], 'views_more': 0, 'location': 'unknown', 'truncated': None}
        if len(resources) < MAX_RESOURCES and fits(row):
            resources[resource['id']] = row

    views, location_counts = {}, {rid: 0 for rid in resources}
    for key, entry in sorted(entries.items()):
        if not key.startswith('view/'):
            continue
        rid = mapping(entry.get('value')).get('resource')
        if not isinstance(rid, str) or rid not in resources:
            continue
        row = {'view': text(key[5:]), 'version': entry.get('version'), 'locations': [],
               'location': 'unknown', 'locations_more': 0, 'truncated': None}
        if row['view'] and len(views) < MAX_VIEWS and fits(row):
            resources[rid]['views'].append(row)
            views[key[5:]] = (row, rid, 0)
        else:
            resources[rid]['views_more'] += 1

    unknown, kept_locations = 0, 0
    for key, entry in sorted(entries.items()):
        if not key.startswith('layout/'):
            continue
        for view, path in locations(entry.get('value')):
            if view is None:
                unknown += 1
                continue
            rid = mapping(mapping(entries.get('view/' + view)).get('value')).get('resource')
            if not isinstance(rid, str) or rid not in resources:
                continue
            location_counts[rid] += 1  # includes occurrences of views omitted from the result
            if view not in views:
                continue
            row, rid, count = views[view]
            views[view] = row, rid, count + 1
            location = {'layout': text(key), 'version': entry.get('version'), 'path': path}
            if location['layout'] and kept_locations < MAX_LOCATIONS and fits(location):
                row['locations'].append(location)
                kept_locations += 1
            else:
                row['locations_more'] += 1
    for row, _, count in views.values():
        row['location'] = multiplicity(count, unknown > 0)
        row['truncated'] = omitted(row['locations_more'], 'locations')
    for rid, row in resources.items():
        row['location'] = multiplicity(location_counts[rid], unknown > 0)
        row['truncated'] = omitted(row['views_more'], 'views')
    more = total_resources - len(resources)
    notice_binding = {'state':'unknown','reason':'protected notice resolver unavailable'}
    try:
        resolved = ext.invoke('coordination.notice.parent', {})
        if (isinstance(resolved, dict) and resolved.get('state') in ('bound','held','owner','unbound','ambiguous','unsupported','unknown')
                and len(json.dumps(resolved, ensure_ascii=True).encode()) <= 4096):
            notice_binding = resolved
    except Exception:
        pass  # generic snapshot associations remain useful without the optional notice resolver
    return {'inbox_help': INBOX_HELP, 'identity': identity, 'binding': multiplicity(total_resources), 'notice_binding':notice_binding, 'resources': list(resources.values()),
            'resources_more': more, 'truncated': omitted(more, 'resources'), 'qualification': 'unknown',
            'owner_principal': principal == owner if known else None,
            'observation': {'epoch': snapshot['epoch'], 'seq': snapshot['seq'], 'at_ms': time.time_ns() // 1_000_000,
                            'source': 'workspace.snapshot', 'binding_age_ms': None, 'layout_parts_unknown': unknown},
            'notice': 'Snapshot associations only; native binding age unknown. notice_binding separately reports protected parent-notice eligibility. Verify session/incarnation with the launcher receipt. '
                      'Owner inheritance and delegation are not endpoint identity proof. '
                      'View/layout paths and workspace/active never prove identity.'}
