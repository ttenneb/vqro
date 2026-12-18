"""Read-only context joins. Placement is presentation, never evidence of caller identity."""
import time


def multiplicity(values):
    return 'unknown' if not values else 'unique' if len(values) == 1 else 'ambiguous'


def locations(node, path=()):
    """Every view occurrence, with an exact JSON path within the layout value."""
    if not isinstance(node, dict):
        return
    if isinstance(node.get('view'), str):
        yield node['view'], list(path)
    for index, child in enumerate(node.get('children', [])):
        yield from locations(child, (*path, 'children', index))
    for index, tab in enumerate(node.get('tabs', [])):
        yield from locations(tab.get('node'), (*path, 'tabs', index, 'node'))


def query(ext):
    # Do NOT hello on the extension connection and call that the invoker's identity.
    # The SDK callback exposes the original core-bound hello fields, including forwarding.
    caller = dict(ext.caller() or {})
    snapshot = ext.vqro.call('workspace.snapshot', {})
    at_ms = time.time_ns() // 1_000_000
    identity = {key: caller.get(key) for key in ('principal', 'actor', 'initiator')}
    identity.update(actual_author=caller.get('author'), source='core command callback (hello-bound invoker)')
    principal = identity['principal']
    entries = snapshot['entries']
    owner = entries.get('doc/principals/owner', {}).get('value')
    known = isinstance(principal, str) and principal not in ('', 'undeclared', 'owner-unset')
    placed = {}
    for key, entry in sorted(entries.items()):
        if key.startswith('layout/'):
            for view, path in locations(entry['value']):
                placed.setdefault(view, []).append({'layout': key, 'version': entry['version'], 'path': path})
    resources = []
    for resource in sorted(snapshot['resources'], key=lambda r: r['id']):
        facts = (resource.get('data') or {}).get('agent') or {}
        # Same explicit principal precedence as agents.send's wave-1 classification.
        tag = resource.get('principal') or facts.get('principal')
        if not known or tag != principal:
            continue
        views = []
        for key, entry in sorted(entries.items()):
            value = entry['value']
            if key.startswith('view/') and isinstance(value, dict) and value.get('resource') == resource['id']:
                paths = placed.get(key[5:], [])
                views.append({'view': key[5:], 'version': entry['version'], 'locations': paths,
                              'location': multiplicity(paths)})
        resources.append({'resource': resource['id'], 'kind': resource.get('kind'),
                          'incarnation': resource.get('incarnation'), 'available': resource.get('available'),
                          'session': facts.get('session'), 'agent_epoch': facts.get('epoch'),
                          'binding_source': 'resource.principal' if resource.get('principal') else 'resource.data.agent.principal',
                          'binding_age_ms': None, 'views': views,
                          'location': multiplicity([p for view in views for p in view['locations']])})
    return {'identity': identity, 'binding': multiplicity(resources), 'resources': resources,
            # Resource association cannot certify an inherited owner, delegated tool or native session binding.
            'qualification': 'unknown',
            'owner_principal': principal == owner if known else None,
            'observation': {'epoch': snapshot['epoch'], 'seq': snapshot['seq'], 'at_ms': at_ms,
                            'source': 'workspace.snapshot', 'binding_age_ms': None},
            'notice': 'Snapshot associations only; native binding age unknown. Verify session/incarnation with the launcher receipt. '
                      'Owner inheritance and delegation are not endpoint identity proof. '
                      'View/layout paths and workspace/active never prove identity.'}
