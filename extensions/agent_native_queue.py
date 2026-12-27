"""Bounded queue presentation. Correlation supplies display attribution only.

The generated row keys are disposable presentation keys, never native item identities.
Nothing here edits, advances, or replays a delivery.
"""
import hashlib
import json
import time

from vqro_display import plain, sender_text
from agent_transcript import when

MAX_ITEMS = 32
PREVIEW_BYTES = 256
PAGE_ITEMS = 2
PAGE_BYTES = 16 * 1024
MAX_OBSERVATIONS = 256  # fixed-size hashes/times per observed target; saturation disables new text matches


def bounded(value, limit):
    return value.encode('utf-8', errors='replace')[:limit].decode('utf-8', errors='ignore')


def matches(resource, facts, records, observation=None):
    """Unique, same-target matches only; truncated previews never establish equality."""
    queue = facts.get('queue')
    if (not isinstance(queue, list) or len(queue) > MAX_ITEMS or resource.get('stale')
            or resource.get('available') is False or facts.get('lifecycle') == 'ended'
            or 'queue' in (facts.get('incomplete') or []) or not isinstance(facts.get('epoch'), str)):
        return {}  # Unknown observations never refresh the age of previously seen text.
    observation = observation if observation is not None else {}
    target = [resource.get('incarnation'), facts['epoch']]
    if observation.get('target') != target:
        observation.clear()
        observation.update(target=target, first_seen={})
    first_seen = observation['first_seen']
    now = time.time_ns() // 1_000_000
    eligible = [record for record in records if record.get('resource') == resource['id']
                and not record.get('command') and not record.get('echoed')
                and record.get('epoch') == facts.get('epoch')
                and record.get('session') == (facts.get('session') or {}).get('id')
                and record.get('incarnation') == resource.get('incarnation')
                and (record.get('native_outcome') in ('dispatched', 'accepted', 'observed')
                     or record.get('stage') == 'dispatched')]
    candidates = {}
    for index, item in enumerate(queue):
        if not isinstance(item, dict):
            continue
        delivery = item.get('delivery') or item.get('submission_id')
        signature = hashlib.sha256(json.dumps([item.get('mode'), item.get('preview')]).encode()).hexdigest()
        if signature not in first_seen and len(first_seen) < MAX_OBSERVATIONS:
            first_seen[signature] = now
        # Retain the earliest sighting across list mutations, reorder, gaps and reappearance.
        # Pi has no occurrence IDs; seen text must never become new causal evidence for a later send.
        observed = item.get('observed_at_ms', first_seen.get(signature))
        possible = []
        for record in eligible:
            if delivery:
                equal = delivery == record['delivery']
            else:
                dispatched = record.get('dispatched_ms')
                preview = item.get('preview')
                # The qualified Pi bridge clips at 256 UTF-8 bytes (queue.rs).
                # A clipped UTF-8 codepoint can leave 1–3 unused bytes. Treat 253–256
                # bytes as ambiguous; unknown adapters need an explicit completeness fact.
                complete = item.get('preview_complete') is True or (
                    item.get('preview_complete') is None and (resource.get('status') or {}).get('app') == 'pi'
                    and isinstance(preview, str) and len(preview.encode('utf-8')) < PREVIEW_BYTES - 3)
                equal = (complete and preview == record['text']
                         and item.get('mode') == record.get('mode')
                         and type(dispatched) is int and type(observed) is int
                         and 0 <= observed - dispatched <= 60_000)
            if equal:
                possible.append(record)
        candidates[index] = possible
    # Both degrees come from the FULL candidate graph, including ambiguous items.
    return {index: possible[0] for index, possible in candidates.items() if len(possible) == 1
            and sum(any(record['delivery'] == possible[0]['delivery'] for record in others)
                    for others in candidates.values()) == 1}


def rows(resource, facts, pager, can_clear=False, matched=None, owner=None, max_items=PAGE_ITEMS):
    matched = matched or {}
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
        record = matched.get(index)
        at = None
        if record:
            principal = record.get('principal')
            sender = ('From you' if principal and principal == owner else
                      'From ' + sender_text(principal) if principal and principal != 'undeclared' else
                      'sent from this pane earlier')
            at = when(record.get('dispatched_ms') or record.get('created_ms'))
        else:
            sender = 'sent from this pane earlier'
        label = {'boundary': 'waiting for the next tool break', 'settle': 'waiting until ' + name + ' finishes'}.get(mode,
                    'waiting in ' + name)
        short = plain(body).replace('\n', ' ').replace('\t', ' ') or 'Preview not reported'
        details = [{'type': 'text', 'style': 'dim', 'wrap': True,
                    'text': 'Sender wording is reported native text, not authenticated attribution. Native scheduling belongs to the runtime.'},
                   {'type': 'text', 'style': 'dim', 'wrap': True, 'text': 'Reported mode: ' + (sender_text(mode) or 'unknown')},
                   {'type': 'text', 'style': 'dim', 'wrap': True,
                    'text': 'Bounded native preview: ' + (plain(preview) or 'not reported')},
                   {'type': 'text', 'style': 'dim', 'wrap': True,
                    'text': 'Native item identity, queued-at time and attachments are not reported here. This observation is independent of earlier send reports.'}]
        if record:
            details[0]['text'] = 'Sender and send time come from the matched vqro submission. This does not prove insertion.'
            details[-1]['text'] = 'Matched submission: ' + record['delivery']
        text = ' · '.join(part for part in (sender, at, label, short) if part)
        items.append({'id': f'native-item:{stamp}:{index}', 'type': 'text', 'focusable': True,
                      'text': text, 'wrap': False, 'expanded': False,
                      'children': [{'type': 'text', 'style': 'dim', 'text': f"In {name}'s queue · " + short, 'wrap': False},
                                   {'text': 'Details', 'expanded': False, 'children': details}]})
    key = 'send-native-queue'
    if max_items is None:
        children = items  # The combined pane applies its own five-line fold after merging local rows.
    else:
        state = pager.state.setdefault(key, {'anchor': None})
        if state.get('snapshot') != stamp:
            state.update(snapshot=stamp, anchor=items[min(max_items, len(items)) - 1]['id'])
        children = pager.window(key, items, PAGE_BYTES, 'items', max_items=max_items)
    return [{'id': key, 'pin': 'bottom', 'text': f'Queue · {name} reports {len(queue)}', 'expanded': True,
             **({'menu': [{'label': "Clear agent's queue", 'command': 'agents.clear_queue',
                          'args': {'resource': resource['id']}}]} if can_clear else {}), 'children': children}]
