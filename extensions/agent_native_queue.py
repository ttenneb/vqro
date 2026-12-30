"""Bounded queue presentation. Correlation supplies display attribution only.

The generated row keys are disposable presentation keys, never native item identities.
Nothing here edits, advances, or replays a delivery.
"""
import copy
import hashlib
import json
import time

from vqro_display import plain, sender_text
from agent_wording import status_icon
from agent_transcript import Names, sender_label, when
import agent_send_attribution as attribution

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
    eligible = attribution.eligible(resource, facts, records)
    items = {}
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
        preview = item.get('preview')
        # The qualified Pi bridge clips at 256 UTF-8 bytes (queue.rs).
        # A clipped UTF-8 codepoint can leave 1–3 unused bytes. Treat 253–256
        # bytes as ambiguous; unknown adapters need an explicit completeness fact.
        complete = item.get('preview_complete') is True or (
            item.get('preview_complete') is None and (resource.get('status') or {}).get('app') == 'pi'
            and isinstance(preview, str) and len(preview.encode('utf-8')) < PREVIEW_BYTES - 3)
        items[index] = {'delivery': delivery, 'text': preview, 'complete': complete,
                        'mode': item.get('mode'), 'at_ms': observed}
    return attribution.mutual(attribution.candidates(items, eligible))


def rows(resource, facts, pager, can_clear=False, matched=None, owner=None, max_items=PAGE_ITEMS, resources=None):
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
    if queue_incomplete or stale or not isinstance(queue, list) or len(queue) > MAX_ITEMS:
        return [{'id': 'send-native-queue', 'pin': 'bottom', 'style': 'dim', '_unobserved': name,
                 'text': 'Queue unknown', 'hint': 'Queue not reported. See History.', 'expanded': False,
                 'children': []}]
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
    names = Names(resources or {}, resource['id'], owner)
    details = {'text': 'Details', 'command': 'agents.send_queue',
               'args': {'resource': resource['id'], 'native_details': True}}
    items = []
    for index, (mode, preview) in enumerate(observations):
        body = preview
        first, separator, rest = preview.partition('\n')
        claim = plain(first[len('Message from '):]).strip() if first.startswith('Message from ') else ''
        if claim:
            body = rest.lstrip('\n') if separator else ''
        record = matched.get(index)
        who, role, hint, at = 'unknown sender', 'dim', 'Sender not reported.', ''
        if record:
            principal = record.get('principal')
            if principal and principal == owner:
                who, role, hint = 'you', 'you', None
            elif principal and principal not in ('undeclared', 'owner-unset'):
                holder = names.by_principal(principal)
                label = sender_label(holder[1], holder[0]) if holder else None
                if label:
                    who, role, hint = label, 'other_agent', None
            at = when(record.get('dispatched_ms') or record.get('created_ms')) or ''
        if hint and claim:
            who, hint = claim, 'Name from text; not verified.'
        elif claim and claim.casefold() not in (who.casefold(), 'you'):
            # A different inner textual claim does not change the outer matched sender.
            who += ' · quoting ' + claim
            hint = 'Quoted name not verified.'
        short = plain(body).replace('\n', ' ').replace('\t', ' ') or '(empty)'
        marked = who + ('?' if hint else '')
        text = ' '.join(part for part in (at, marked + ':', short) if part)
        state = {'boundary': 'after tool', 'settle': 'after turn'}.get(mode, 'queued')
        row = {'id': f'native-item:{stamp}:{index}', 'type': 'item', 'focusable': True,
               'text': text, 'icon': status_icon('queued'), 'icon_style': 'muted', 'wrap': False, 'expanded': False,
               'columns': [at, who, short], 'column_styles': ['dim', role, None],
               'badges': [{'text': state, 'style': 'muted', 'priority': 'status', 'icon': status_icon('queued')}],
               'children': [{'type': 'text', 'text': plain(body) or '(empty)', 'wrap': True},
                            {'type': 'item', 'text': '', 'actions': [dict(details)],
                             'menu': [dict(details, label='Details')], 'requires': ['actions'],
                             'fallback': {'type': 'chips', 'chips': [dict(details)],
                                          'menu': [dict(details, label='Details')]}}],
               'menu': [dict(details, label='Details')]}
        if hint:
            fallback = copy.deepcopy(row)
            for key in ('columns', 'column_styles'):
                fallback.pop(key, None)
            row.update(column_hints=[None, hint, None], requires=['column_hints'], fallback=fallback)
        items.append(row)
    key = 'send-native-queue'
    if max_items is None:
        children = items
    else:
        state = pager.state.setdefault(key, {'anchor': None})
        if state.get('snapshot') != stamp:
            state.update(snapshot=stamp, anchor=items[min(max_items, len(items)) - 1]['id'])
        children = pager.window(key, items, PAGE_BYTES, 'items', max_items=max_items)
    return [{'id': key, 'pin': 'bottom', 'text': f'Queue {len(queue)}', 'expanded': False,
             **({'menu': [{'label': "Clear agent's queue", 'command': 'agents.clear_queue',
                          'args': {'resource': resource['id']}}]} if can_clear else {}), 'children': children}]


def details(resource, facts):
    """Read-only CURRENT queue diagnostics; no occurrence selector, mutation or replay authority."""
    queue = facts.get('queue')
    items = [{'type': 'text', 'style': 'dim',
              'text': 'Current reported queue snapshot; previews are bounded and do not prove delivery.'}]
    if not isinstance(queue, list) or len(queue) > MAX_ITEMS or 'queue' in (facts.get('incomplete') or []):
        items.append({'type': 'text', 'text': 'Queue not reported.'})
    else:
        for index, item in enumerate(queue):
            item = item if isinstance(item, dict) else {}
            items.extend([{'type': 'text', 'style': 'dim', 'text': f"{index + 1} · mode: " + sender_text(str(item.get('mode') or 'unknown'))},
                          {'type': 'text', 'wrap': True, 'text': bounded(str(item.get('preview') or ''), PREVIEW_BYTES)}])
    return {'title': 'Queue details · ' + sender_text(str(resource.get('name') or resource['id'])), 'items': items}
