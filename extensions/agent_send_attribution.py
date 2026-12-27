"""Display-only correlation, shared by queue and transcript producers.

No receipts, delivery stages, native identity or retry permission are changed.
"""
WINDOW_MS = 60_000


def eligible(resource, facts, records, *, include_echoed=False):
    session = facts.get('session') if isinstance(facts.get('session'), dict) else {}
    return [record for record in records if record.get('resource') == resource['id']
            and not record.get('command') and (include_echoed or not record.get('echoed'))
            and record.get('epoch') == facts.get('epoch')
            and record.get('session') == session.get('id')
            and record.get('incarnation') == resource.get('incarnation')
            and (record.get('native_outcome') in ('dispatched', 'accepted', 'observed')
                 or record.get('stage') == 'dispatched')]


def candidates(items, records):
    """Full candidate graph; never discard ambiguous rows before reverse counting."""
    graph = {}
    for key, item in items.items():
        delivery = item.get('delivery')
        possible = []
        for record in records:
            if delivery:
                equal = delivery == record['delivery']
            else:
                sent, observed = record.get('dispatched_ms'), item.get('at_ms')
                equal = (not record.get('echoed') and item.get('complete') is True
                         and item.get('text') == record['text']
                         and ('mode' not in item or item['mode'] == record.get('mode'))
                         and type(sent) is int and type(observed) is int
                         and 0 <= observed - sent <= WINDOW_MS)
            if equal:
                possible.append(record)
        graph[key] = possible
    return graph


def mutual(graph):
    """Both sides must have degree one in the FULL graph, not a greedy assignment."""
    reverse = {}
    for possible in graph.values():
        for record in possible:
            reverse[record['delivery']] = reverse.get(record['delivery'], 0) + 1
    return {key: possible[0] for key, possible in graph.items()
            if len(possible) == 1 and reverse[possible[0]['delivery']] == 1}
