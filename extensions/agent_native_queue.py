"""Bounded native queue presentation, independent of the local send ledger.

Pi reports no occurrence IDs. Nothing here associates, merges, edits or advances a delivery.
The generated row keys are disposable presentation keys, never native item identities.
"""
import hashlib
import json

from vqro_display import plain, sender_text

MAX_ITEMS = 32
PREVIEW_BYTES = 256
PAGE_ITEMS = 2
PAGE_BYTES = 16 * 1024


def bounded(value, limit):
    return value.encode('utf-8', errors='replace')[:limit].decode('utf-8', errors='ignore')


def rows(resource, facts, pager, can_clear=False):
    name = sender_text(bounded(str(resource.get('name') or resource['id']), 80))
    queue = facts.get('queue')
    caps = facts.get('caps') if isinstance(facts.get('caps'), dict) else {}
    capability = caps.get('agent.queue') if isinstance(caps.get('agent.queue'), dict) else {}
    declared = capability.get('actions') if isinstance(capability.get('actions'), list) else []
    incomplete = facts.get('incomplete')
    queue_incomplete = isinstance(incomplete, list) and 'queue' in incomplete
    if queue is None and 'list' not in declared and not queue_incomplete:
        return []
    stale = (resource.get('available') is False or resource.get('stale') is True
             or facts.get('lifecycle') == 'ended')
    if queue is None and not queue_incomplete and not stale:
        # Input invalidates queue knowledge; an idle settlement need not emit a
        # queue_update. The caller hides this ordinary absence without local
        # context. Never turn it into an empty queue fact or a recovery action.
        return [{'id': 'send-native-queue', 'pin': 'bottom', 'style': 'dim', 'wrap': True,
                 '_unobserved': name, 'text': f"{name}'s queue isn't visible right now", 'expanded': True,
                 'children': [{'id': 'native-queue-observation-details', 'text': 'Details', 'expanded': False,
                               'children': [{'type': 'text', 'style': 'dim', 'wrap': True,
                                             'text': 'A current native queue observation is unavailable; this does not mean the queue is empty.'}]}]}]
    if queue_incomplete or stale or not isinstance(queue, list) or len(queue) > MAX_ITEMS:
        return [{'id': 'send-native-queue', 'pin': 'bottom', 'text': f'Queue · {name} details unavailable',
                 'expanded': False, 'children': [{'text': 'Details', 'expanded': False, 'children': [
                     {'type': 'text', 'style': 'dim', 'wrap': True,
                      'text': 'A current bounded native queue observation is unavailable; this does not mean the queue is empty.'}]}]}]
    if not queue:
        return []
    observations = []
    for item in queue:
        item = item if isinstance(item, dict) else {}
        preview = bounded(item['preview'], PREVIEW_BYTES) if isinstance(item.get('preview'), str) else ''
        mode = bounded(item['mode'], 64) if isinstance(item.get('mode'), str) else ''
        observations.append((mode, preview))
    # Snapshot-scoped display keys preserve duplicate occurrences, not occurrence identity or linkage.
    epoch = bounded(facts['epoch'], 128) if isinstance(facts.get('epoch'), str) else None
    stamp = hashlib.sha256(json.dumps([epoch, observations], ensure_ascii=False).encode()).hexdigest()[:24]
    items = []
    for index, (mode, preview) in enumerate(observations):
        sender, body = 'Sender not reported', preview
        first, separator, rest = preview.partition('\n')
        if first.startswith('Message from ') and first[len('Message from '):]:
            sender = sender_text(first[len('Message from '):])
            body = rest.lstrip('\n') if separator else ''
        label = {'boundary': 'Steer', 'settle': 'Follow-up'}.get(mode,
                    'Mode: ' + sender_text(mode) if mode else 'Mode not reported')
        short = plain(body).replace('\n', ' ').replace('\t', ' ') or 'Preview not reported'
        details = [{'type': 'text', 'style': 'dim', 'wrap': True,
                    'text': 'Sender wording is reported native text, not authenticated attribution. Native scheduling belongs to the runtime.'},
                   {'type': 'text', 'style': 'dim', 'wrap': True, 'text': 'Reported mode: ' + (sender_text(mode) or 'unknown')},
                   {'type': 'text', 'style': 'dim', 'wrap': True,
                    'text': 'Bounded native preview: ' + (plain(preview) or 'not reported')},
                   {'type': 'text', 'style': 'dim', 'wrap': True,
                    'text': 'Native item identity, queued-at time and attachments are not reported here. This observation is independent of earlier send reports.'}]
        items.append({'id': f'native-item:{stamp}:{index}', 'type': 'text', 'focusable': True,
                      'text': 'in ' + name + ' · ' + sender + ' · ' + label + ' · ' + short, 'wrap': False, 'expanded': False,
                      'columns': [label if mode in ('boundary', 'settle') else 'Unknown',
                                  'in ' + name + ' · ' + sender + ' · ' + short, '—'],
                      'column_styles': ['dim', None, 'dim'], 'column_sort': [mode, preview, None],
                      'children': [{'type': 'text', 'style': 'dim', 'text': f"In {name}'s queue · " + short, 'wrap': False},
                                   {'text': 'Details', 'expanded': False, 'children': details}]})
    key = 'send-native-queue'
    state = pager.state.setdefault(key, {'anchor': None})
    if state.get('snapshot') != stamp:
        # Native lists start at the front, unlike transcript history's default latest page.
        state.update(snapshot=stamp, anchor=items[min(PAGE_ITEMS, len(items)) - 1]['id'])
    children = pager.window(key, items, PAGE_BYTES, 'items', max_items=PAGE_ITEMS)
    return [{'id': key, 'pin': 'bottom', 'text': f'Queue · {name} reports {len(queue)}', 'expanded': True,
             **({'menu': [{'label': "Clear agent's queue", 'command': 'agents.clear_queue',
                          'args': {'resource': resource['id']}}]} if can_clear else {}), 'children': children}]
