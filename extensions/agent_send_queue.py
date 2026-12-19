"""Bounded, live presentation ledger for composer submissions. Never executes or replays input.

The agents extension owns this state and publishes it with its panels. Native queue membership remains a
separate provider observation. Recovered publications are display records, never pending executable work.
"""
import copy
import json
import uuid

from vqro_display import plain
from vqro_ext import VqroError

MAX_ENTRIES = 32
MAX_BYTES = 256 * 1024
SETTLED = frozenset(('inserted', 'read', 'handled', 'supplied', 'rejected', 'edited', 'cancelled'))
CAPTIONS = {'recorded': 'Queued / sending', 'dispatched': 'Sending — not yet confirmed',
            'admitted': 'Accepted by agent — placement unconfirmed', 'accepted': 'Accepted by agent — placement unconfirmed',
            'inserted': 'Delivered', 'read': 'Delivered', 'handled': 'Handled by command',
            'supplied': 'Provided as context', 'unknown': 'Outcome unknown — not resent',
            'rejected': 'Failed', 'choosing': 'Choose how to send', 'edited': 'Copied to input',
            'cancelled': 'Cancelled — not sent'}


def size(value):
    return len(json.dumps(value, ensure_ascii=False).encode())


class SendQueue:
    def __init__(self, live, entries):
        self.records, self.pruned = {}, {}
        # Only our canonical publications; aliases are projections of the same records.
        for key, content in list(live.items()):
            if not key.startswith('agents-r') or not isinstance(content, dict):
                continue
            rid = key[len('agents-'):]
            declaration = entries.get('view/' + key, {}).get('value') or {}
            if declaration.get('owner') != 'agents':
                continue
            count = content.get('send_queue_pruned')
            if type(count) is int and 0 < count <= 2 ** 53:
                self.pruned[rid] = count
            values = content.get('send_queue')
            if not isinstance(values, list):
                continue
            for record in values[:MAX_ENTRIES]:
                if (not isinstance(record, dict) or record.get('resource') != rid
                        or not isinstance(record.get('delivery'), str) or len(record['delivery']) > 128
                        or not isinstance(record.get('text'), str) or len(record['text'].encode()) > 65536
                        or record.get('mode') not in ('auto', 'start', 'boundary', 'settle', 'admit')
                        or record.get('stage') not in CAPTIONS and record.get('stage') != 'queued'):
                    continue
                saved = {k: copy.deepcopy(record[k]) for k in
                         ('resource', 'delivery', 'text', 'mode', 'epoch', 'session', 'incarnation', 'stage', 'operation') if k in record}
                if saved['stage'] not in SETTLED:
                    saved['stage'] = 'unknown'
                if len(self.records) < MAX_ENTRIES and size([*self.records.values(), saved]) <= MAX_BYTES:
                    self.records.setdefault(saved['delivery'], saved)

    def admit(self, resource, text, mode):
        if not isinstance(text, str) or not text.strip() or len(text.encode()) > 65536:
            raise VqroError('message must be nonempty and at most 64 KiB; nothing queued', 'invalid')
        if mode is not None and (not isinstance(mode, str) or mode not in ('auto', 'start', 'boundary', 'settle', 'admit')):
            raise VqroError('unknown delivery mode; nothing queued or sent', 'invalid')
        facts = (resource.get('data') or {}).get('agent') or {}
        record = {'resource': resource['id'], 'delivery': 'd:' + uuid.uuid4().hex, 'text': text,
                  'mode': mode or 'auto', 'epoch': facts.get('epoch'),
                  'session': (facts.get('session') or {}).get('id'), 'incarnation': resource.get('incarnation'),
                  'stage': 'recorded'}
        while len(self.records) >= MAX_ENTRIES or size([*self.records.values(), record]) > MAX_BYTES:
            old = next((key for key, value in self.records.items() if value['stage'] in SETTLED), None)
            if old is None:
                raise VqroError('message queue is full; nothing queued or sent', 'overloaded')
            rid = self.records.pop(old)['resource']
            self.pruned[rid] = min(2 ** 53, self.pruned.get(rid, 0) + 1)
        self.records[record['delivery']] = record
        return record

    def get(self, rid, delivery):
        record = self.records.get(delivery)
        if record is None or record['resource'] != rid:
            raise VqroError('submission is no longer retained; nothing sent', 'not_found')
        return record

    @staticmethod
    def matches(record, resource):
        facts = (resource.get('data') or {}).get('agent') or {}
        return all(expected is None or expected == actual for expected, actual in (
            (record.get('incarnation'), resource.get('incarnation')), (record.get('epoch'), facts.get('epoch')),
            (record.get('session'), (facts.get('session') or {}).get('id'))))

    def update(self, record, stage, error=None):
        # A later failure/dispatch never erases positively evidenced insertion/handling.
        if record['stage'] in ('inserted', 'read', 'handled', 'supplied'):
            return
        if stage in ('recorded', 'dispatched') and record['stage'] in ('unknown', 'admitted', 'accepted', 'queued', 'rejected'):
            return
        if stage in ('admitted', 'accepted') and record['stage'] == 'queued':
            return
        record['stage'] = stage if stage in CAPTIONS or stage == 'queued' else 'unknown'
        record.pop('error', None)
        if error:
            record['error'] = plain(str(error))[:300]

    def reconcile(self, resource, entities, ready):
        for record in list(self.records.values()):
            if record['resource'] != resource['id']:
                continue
            if not self.matches(record, resource) or resource.get('available') is False:
                if record['stage'] == 'choosing' and not self.matches(record, resource):
                    self.update(record, 'cancelled', 'target session changed; nothing sent')
                elif record['stage'] not in SETTLED and record['stage'] != 'choosing':
                    self.update(record, 'unknown')
                continue
            if not ready:
                continue
            receipt = entities.get(('receipt', record['delivery']), (None, None))[1]
            if isinstance(receipt, dict) and receipt.get('delivery', record['delivery']) == record['delivery']:
                self.update(record, receipt.get('stage'))
            record['echoed'] = any(kind == 'message' and isinstance(value, dict) and value.get('role') == 'user'
                                   and value.get('final') is True and value.get('delivery') == record['delivery']
                                   for (kind, _), (_, value) in entities.items())
            if record['echoed']:
                # Exact adapter-proved delivery linkage on a native conversation item is insertion evidence.
                # Text resemblance, an unlinked user message or a run start is never enough.
                self.update(record, 'inserted')
            operation = record.get('operation')
            result = entities.get(('_control', operation), (None, None))[1] if operation else None
            if isinstance(result, dict):
                self.update(record, 'handled' if result.get('native_success') is True else
                            'rejected' if result.get('native_success') is False else 'unknown')

    def export(self, rid):
        return [copy.deepcopy(value) for value in self.records.values() if value['resource'] == rid]

    def rows(self, rid, modes):
        rows = ([{'id': 'send-queue-history', 'type': 'text', 'pin': 'bottom', 'style': 'dim',
                  'text': 'Earlier settled send statuses no longer shown: ' + str(self.pruned[rid])}]
                if self.pruned.get(rid) else [])
        for record in self.records.values():
            if record['resource'] != rid:
                continue
            stage, delivery = record['stage'], record['delivery']
            caption = CAPTIONS.get(stage, 'Waiting at boundary' if record['mode'] == 'boundary' else
                                    'Waiting for the current turn' if record['mode'] == 'settle' else 'Queued by agent')
            args = {'resource': rid, 'delivery': delivery}
            actions = []
            if stage == 'choosing':
                actions += [{'text': name.capitalize(), 'command': 'agents.send_choose', 'args': dict(args, mode=name)}
                            for name in modes]
                actions.append({'text': 'Cancel', 'command': 'agents.send_cancel', 'args': args})
            if stage in ('rejected', 'unknown'):
                actions.append({'text': 'Retry', 'command': 'agents.send_retry', 'args': args})
            if stage in ('choosing', 'rejected', 'unknown', 'cancelled'):
                actions.append({'text': 'Edit', 'command': 'agents.send_edit', 'args': args})
            preview = '' if record.get('echoed') else plain(record['text']).replace('\n', ' ')[:300]
            rows.append({'type': 'text', 'id': 'send:' + delivery, 'pin': 'bottom',
                         'text': caption + (': ' + record['error'] if record.get('error') else '') + (' · ' + preview if preview else ''),
                         'style': 'ok' if stage in ('inserted', 'read', 'handled') else
                                  'error' if stage == 'rejected' else 'warn' if stage == 'unknown' else 'dim',
                         'actions': actions})
        return rows
