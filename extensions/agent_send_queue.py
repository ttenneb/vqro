"""Bounded live reporting for composer input, never an executable outbox or a native queue.

Core teardown removes live publications. Every activation therefore starts a new ledger and discloses the
history gap, rather than reconstructing executable work or promising publication recovery.
"""
import copy
import json
import time
import uuid

from vqro_display import plain, sender_text
from vqro_ext import VqroError
from agent_wording import QUEUE_PREVIEW_PREFIX, delivery_label, queue_mode_words, send_words, status_icon
from agent_transcript import Names, TablePager, clip, when, complete_user_text, sender_label
import agent_send_attribution as attribution

MAX_ENTRIES = 32
MAX_BYTES = 256 * 1024
MUTABLE_RESERVE = 4096  # stage/mode, <=128-byte operation, <=300-character error, choice revision, echo flag
MAX_PRUNED_BYTES = 4096
QUEUE_TABLE_BYTES = 16 * 1024
COMMAND_PIN_NS = 600 * 1_000_000_000
# State is sized per publication to the widest caption actually shown (relay-105 follow-up):
# never truncating a plain state word, never wider than it needs, so the message keeps the room.
QUEUE_COLUMNS = [{'width': 16, 'sortable': True}, {'width': 'fill', 'min_width': 8, 'sortable': True},
                 {'width': 7, 'priority': 1, 'sortable': True}]
CONCISE_COLUMNS = [{'width': 5, 'priority': 1, 'min_width': 5}, {}, {'width': 'fill', 'min_width': 12}]
RETENTION_NOTE = (f'vqro keeps delivery status for the last {MAX_ENTRIES} messages per agent; older ones leave this list. '
                  f'Nothing was resent. Active sends and waiting choices remain tracked; total reporting memory is bounded at '
                  f'{MAX_BYTES // 1024} KiB across agents. Restart clears this live history.')
# Live local work is protected; reporting/history eviction is NOT Clear or resend authority.
LIVE = frozenset(('recorded', 'dispatched', 'running', 'choosing'))
SETTLED = frozenset(('inserted', 'read', 'completed', 'handled', 'supplied', 'rejected', 'cancelled'))
DISMISS_DEFAULT_STATES = ('failed', 'not_sent', 'unconfirmed')
DISMISS_STATES = {'failed': frozenset(('rejected',)), 'not_sent': frozenset(('rejected', 'cancelled')),
                  'unconfirmed': frozenset(('unknown',)), 'settled': SETTLED}
CAPTIONS = {'recorded': 'Queued', 'dispatched': 'Sending', 'running': 'Running',
            'admitted': 'Accepted', 'accepted': 'Accepted',
            'inserted': 'Delivered', 'read': 'Delivered', 'completed': 'Delivered', 'handled': 'Handled by command',
            'supplied': 'Provided as context', 'unknown': 'Not confirmed',
            'rejected': 'Failed', 'choosing': 'Waiting', 'cancelled': 'Cancelled'}
def queue_columns(rows):
    """QUEUE_COLUMNS with State as wide as its widest shown caption (at least the "State" label)."""
    if any(any(b.get('priority') == 'status' for b in row.get('badges', [])) for row in rows):
        return copy.deepcopy(CONCISE_COLUMNS)
    captions = [row['columns'][0] for row in rows if isinstance(row.get('columns'), list) and row['columns']]
    columns = copy.deepcopy(QUEUE_COLUMNS)
    columns[0]['width'] = max([len('State'), *map(len, captions)])
    return columns


MUTABLE = frozenset(('stage', 'mode', 'error', 'error_kind', 'error_outcome', 'operation', 'echoed', 'choice_caps_rev', 'notification', 'native_outcome', 'revision',
                     'command', 'command_final', 'command_phase', 'reporting_deadline', 'settled_mono', 'pin_retired', 'command_cleared', 'dispatched_ms'))


def size(value):
    return len(json.dumps(value, ensure_ascii=False).encode())


def control_stage(value):
    # An operation ACK can coexist with failed state readback; it does not prove the requested change.
    if value.get('outcome') in ('unknown', 'indeterminate') or value.get('value_evidence') == 'unknown':
        return 'unknown'
    return ('handled' if value.get('native_success') is True else
            'rejected' if value.get('native_success') is False or value.get('outcome') == 'rejected' else
            'running' if value.get('phase') in ('running', 'finishing') else
            'dispatched' if value.get('phase') == 'dispatched' else 'unknown')


class SendQueue:
    def __init__(self, live, entries, *, resources=None):
        self.records, self.pruned = {}, {}
        self.resources = resources  # current authoritative cache, never a saved copy of its dictionary
        self.transcript_candidates = {}  # retained deliveries only, at most two ambiguity witnesses each
        self.history_gap = True
        self.pruned_resources = set()  # drained by admitting caller; bounded by retained gap counters

    @staticmethod
    def touch(record):
        revision = record.get('revision', 0)
        record['revision'] = revision + 1 if type(revision) is int and 0 <= revision < 2 ** 64 - 1 else 2 ** 64

    @staticmethod
    def revision(record):
        revision = record.get('revision', 0)
        if type(revision) is not int or not 0 <= revision < 2 ** 64:
            raise VqroError('Not cleared: row revision is unavailable — next: reopen the queue.', 'stale')
        return str(revision)  # opaque decimal string, exact in every JSON client

    def storage_bytes(self):
        return size({'records': self.records, 'pruned': self.pruned, 'history_gap': self.history_gap})

    def admission_bytes(self, record, replace=None):
        records = [*(value for value in self.records.values() if value is not replace), record]
        # Reserve worst-case mutable growth, not only the currently short stage/error. Include dictionary keys.
        return sum(size({k: v for k, v in value.items() if k not in MUTABLE})
                   + len(value['delivery'].encode()) + 4 + MUTABLE_RESERVE for value in records) + size(self.pruned) + 128

    def admit(self, resource, text, mode, panel=None, composer='compose', principal=None, replace=None):
        if not isinstance(text, str) or not text.strip() or len(text.encode()) > 65536:
            raise VqroError('message must be nonempty and at most 64 KiB; nothing queued', 'invalid')
        if mode is not None and (not isinstance(mode, str) or mode not in ('auto', 'start', 'boundary', 'settle', 'admit')):
            raise VqroError('unknown delivery mode; nothing queued or sent', 'invalid')
        facts = (resource.get('data') or {}).get('agent') or {}
        revision = (facts.get('caps') or {}).get('rev')
        record = {'resource': resource['id'], 'delivery': 'd:' + uuid.uuid4().hex, 'text': text, 'principal': principal,
                  'mode': mode or 'auto', 'epoch': facts.get('epoch'),
                  'session': (facts.get('session') or {}).get('id'), 'incarnation': resource.get('incarnation'),
                  'caps_rev': revision if type(revision) is int and 0 <= revision < 2 ** 64 else None, 'revision': 0,
                  'panel': panel or 'agents-' + resource['id'], 'composer': composer, 'stage': 'recorded',
                  'created_ms': time.time_ns() // 1_000_000}
        if replace is not None:
            if self.records.get(replace['delivery']) is not replace:
                raise VqroError('this entry changed; nothing sent', 'stale')
            record['row_id'] = replace.get('row_id', replace['delivery'])
        # Gone-agent history goes first, but NEVER discard a still-live row or
        # choice merely because its resource disappeared from the inventory.
        if self.resources is not None:
            current = self.resources()
            for key, old in list(self.records.items()):
                if old is not replace and old['resource'] not in current and self.prunable(old):
                    self.evict(key)
        while sum(value['resource'] == resource['id'] and value is not replace
                  for value in self.records.values()) >= MAX_ENTRIES:
            old = next((key for key, value in self.records.items() if value is not replace
                        and value['resource'] == resource['id'] and self.prunable(value)), None)
            if old is None:
                raise VqroError(f'Not sent: {MAX_ENTRIES} earlier messages to this agent are still in progress or waiting for your choice '
                               '— next: wait or answer a waiting choice, then send it again', 'overloaded')
            self.evict(old)
        while self.admission_bytes(record, replace) > MAX_BYTES:
            old = next((key for key, value in self.records.items() if value is not replace and self.prunable(value)), None)
            if old is None:
                raise VqroError('Not sent: too many messages are still in progress across your agents '
                               '— next: wait for some to finish, then send it again', 'overloaded')
            self.evict(old)
        # Explicit replacement retires the earlier lookup, never asserts it was cancelled or not delivered.
        if replace is not None:
            del self.records[replace['delivery']]
        self.records[record['delivery']] = record
        # A new admitted submission retires earlier OK command reports in this pane only.
        for old in self.records.values():
            if old is not record and old.get('panel') == record['panel'] and self.command_ok(old) and not old.get('pin_retired'):
                old['pin_retired'] = True
                self.touch(old)
        return record

    def evict(self, delivery):
        """Count lost reporting only; never run/cancel/retry an operation."""
        rid = self.records.pop(delivery)['resource']
        self.transcript_candidates.pop(delivery, None)
        self.pruned[rid] = min(2 ** 53, self.pruned.get(rid, 0) + 1)
        self.pruned_resources.add(rid)
        while size(self.pruned) > MAX_PRUNED_BYTES:
            self.pruned_resources.discard(next(iter(self.pruned)))
            del self.pruned[next(iter(self.pruned))]

    def retire_resource(self, rid):
        for key, record in list(self.records.items()):
            if record['resource'] == rid and self.prunable(record):
                self.evict(key)

    def gap_row(self, rid):
        count = self.pruned.get(rid, 0)
        if not count:
            return None
        message = ('1 older message no longer tracked — it may have arrived' if count == 1 else
                   f'{count} older messages no longer tracked — they may have arrived')
        return {'id': 'send-gap', 'type': 'text', 'style': 'dim', 'text': message, 'wrap': True,
                'description': f'vqro keeps delivery status for the last {MAX_ENTRIES} messages per agent; '
                               'older ones leave this list. Nothing was resent.'}

    def get(self, rid, delivery):
        record = self.records.get(delivery)
        if record is None or record['resource'] != rid:
            raise VqroError('delivery status is unknown or no longer retained; do not resend blindly', 'not_found',
                            data={'outcome': 'indeterminate'})
        return record

    @staticmethod
    def status(record):
        stage = record['stage']
        outcome = ('observed' if stage in ('inserted', 'read', 'completed', 'handled', 'supplied') else
                   'accepted' if stage in ('admitted', 'accepted', 'queued', 'running') else
                   'rejected' if stage in ('rejected', 'cancelled') else
                   'recorded' if stage in ('recorded', 'choosing') else
                   'dispatched' if stage == 'dispatched' else 'indeterminate')
        if record.get('native_outcome') in ('accepted', 'observed') or (
                stage == 'unknown' and record.get('native_outcome') == 'dispatched'):
            outcome = record['native_outcome']  # losing placement evidence cannot erase a known ACK
        return {'delivery': record['delivery'], 'resource': record['resource'], 'stage': stage,
                'outcome': outcome, **({'notification': dict(record['notification'])} if 'notification' in record else {})}

    @staticmethod
    def no_change(record):
        # Exact Pi 1.5.2 reasons, preserved verbatim in Details; not a guessed successful compact.
        return record.get('command') == 'compact' and record['stage'] == 'rejected' and record.get('error') in (
            'Already compacted', 'Nothing to compact (session too small)')

    @staticmethod
    def command_ok(record):
        return bool(record.get('command')) and (record['stage'] == 'handled' or SendQueue.no_change(record))

    @staticmethod
    def command_settled(record):
        return bool(record.get('command')) and record['stage'] in SETTLED

    @staticmethod
    def prunable(record):
        # This is reporting retention, independent of user Clear permissions.
        # ACKed-but-unmatched, uncertain and finished reports can leave history;
        # local pre-dispatch, in-flight, running and unresolved-choice work cannot.
        return record['stage'] not in LIVE

    def retire_due(self):
        now, resources = time.monotonic_ns(), set()
        for record in self.records.values():
            if (self.command_ok(record) and not record.get('pin_retired') and 'settled_mono' in record
                    and now - record['settled_mono'] >= COMMAND_PIN_NS):
                record['pin_retired'] = True
                self.touch(record)
                resources.add(record['resource'])
        return resources

    def next_retirement(self):
        due = [record['settled_mono'] + COMMAND_PIN_NS for record in self.records.values()
               if self.command_ok(record) and not record.get('pin_retired') and 'settled_mono' in record]
        return min(due) if due else None

    @staticmethod
    def retryable(record):
        return not record.get('reporting_deadline') and not SendQueue.no_change(record) and record['stage'] in ('rejected', 'unknown') and record.get('native_outcome') not in ('accepted', 'observed')

    @classmethod
    def editable(cls, record):
        return not record.get('command') and (record['stage'] == 'choosing' or cls.retryable(record))

    @staticmethod
    def dismissible(record):
        if record.get('echoed'):
            return False
        if record.get('command'):
            return not record.get('command_cleared') and (SendQueue.command_settled(record) or record['stage'] == 'unknown')
        return (record['stage'] in ('rejected', 'cancelled', 'unknown')
                and record.get('native_outcome') not in ('accepted', 'observed'))

    def dismiss_command(self, record):
        # Keep unresolved correlation: a late native result becomes history, never a new pinned report or retry.
        record['command_cleared'] = record['pin_retired'] = True
        self.touch(record)

    def dismiss_action(self, rid):
        failed = [record for record in self.records.values() if record['resource'] == rid
                  and record['stage'] == 'rejected' and self.dismissible(record) and not self.command_ok(record)]
        if len(failed) >= 2:
            return {'text': 'Clear failed', 'command': 'agents.queue_dismiss',
                    'args': {'resource': rid, 'selected_resource': rid, 'states': ['failed'],
                             'selection': [{'delivery': record['delivery'], 'revision': self.revision(record)}
                                           for record in failed]}}
        return None

    def dismiss_row_action(self, record):
        if not self.dismissible(record) or self.command_ok(record):
            return None
        state = {'rejected': 'failed', 'cancelled': 'not_sent', 'unknown': 'unconfirmed'}.get(record['stage'])
        if state is None:
            return None
        return {'text': 'Dismiss', 'command': 'agents.queue_dismiss',
                'args': {'resource': record['resource'], 'delivery': record['delivery'], 'states': [state],
                         'selection': [{'delivery': record['delivery'], 'revision': self.revision(record)}]}}

    def row_actions(self, record, modes):
        args = {'resource': record['resource'], 'delivery': record['delivery']}
        actions = [{'text': 'Edit', 'command': 'agents.send_edit', 'args': args}] if self.editable(record) else []
        if self.retryable(record):
            actions.insert(0, self.retry_action(record))
        choices = []
        if record['stage'] == 'choosing':
            choices = [{'text': delivery_label(name, modes.get(name, {}) if isinstance(modes, dict) else {}),
                        'command': 'agents.send_choose',
                        'args': dict(args, mode=name, caps_rev=record.get('choice_caps_rev'))} for name in modes]
            actions.append({'text': 'Cancel', 'command': 'agents.send_cancel', 'args': args})
        dismiss = self.dismiss_row_action(record)
        if dismiss:
            actions.append(dismiss)
        return actions, choices

    def message_panel(self, rid, delivery, modes, name):
        """One retained public delivery, complete behind Details; not a second outbox."""
        record = self.get(rid, delivery)
        wording = send_words(record, name)
        caption = ('delivery not confirmed' if record['stage'] == 'unknown' else
                   'not sent' if record['stage'] == 'rejected' and not record.get('command') else
                   'sent earlier' if self.earlier_report(record) else
                   CAPTIONS.get(record['stage'], 'Not confirmed').lower())
        technical = list(wording['technical'])
        if not record.get('command'):
            descriptor = modes.get(record['mode'], {}) if isinstance(modes, dict) else {}
            mode = queue_mode_words(record['mode'], descriptor)
            technical.append({'type': 'text', 'style': 'dim', 'wrap': True, 'text': mode['summary']})
            technical.extend(mode['technical'])
            guidance = ('Edit opens this locally held message.' if record['stage'] == 'choosing' else
                        'Edit opens this row. This attempt was not sent.' if record['stage'] == 'rejected' else
                        'Edit opens this row; sending again may duplicate an earlier attempt.') if self.editable(record) else (
                        'Waiting to confirm it arrived.' if record['stage'] in ('recorded', 'dispatched') else None)
            if guidance:
                technical.append({'type': 'text', 'style': 'dim', 'wrap': True, 'text': guidance})
        if when(record.get('created_ms')):
            technical.append({'type': 'text', 'style': 'dim',
                              'text': 'Queued at ' + when(record['created_ms']) + ' (local time).'})
        actions, choices = self.row_actions(record, modes)
        return {'title': 'Message to ' + name + ' · ' + caption + '  ' + (when(record.get('created_ms')) or '—'),
                'items': [{'id': 'send:' + record.get('row_id', delivery), 'type': 'text', 'wrap': True,
                           'text': plain(record['text'])},
                          {'type': 'text', 'wrap': True, 'text': wording['summary']},
                          *([{'type': 'chips', 'chips': actions}] if actions else []),
                          *([{'type': 'chips', 'text': 'Send option', 'chips': choices}] if choices else []),
                          *technical,
                          {'text': 'All messages', 'command': 'agents.send_queue',
                           'args': {'resource': rid, 'all': True}}]}

    @staticmethod
    def retry_action(record):
        preview = clip(plain(record['text']).replace('\n', ' '), 120)
        rejected = record['stage'] == 'rejected'
        return {'text': 'Retry…' if rejected else 'Send again…', 'command': 'agents.send_retry',
                'args': {'resource': record['resource'], 'delivery': record['delivery']}, 'value': False,
                'options_title': ('Retry “' if rejected else 'Send again “') + preview + '”?',
                'options_description': ('This attempt was not sent. Retry sends this message as a new attempt.' if rejected else
                                        'It may already have arrived. Sending again may run it twice.'),
                'options': [{'label': "Don't retry" if rejected else "Don't send again", 'value': False},
                            {'label': 'Retry' if rejected else 'Send again anyway (may duplicate)', 'value': True}]}

    @staticmethod
    def note_outcome(record, outcome):
        # Both synchronous replies and asynchronous receipts contribute evidence. Neither a
        # timeout nor a weaker, late invocation reply may erase a positive native admission.
        if record.get('native_outcome') == 'observed' or (
                record.get('native_outcome') == 'accepted' and outcome != 'observed'):
            return
        value = outcome if outcome in ('accepted', 'observed', 'dispatched', 'rejected') else 'indeterminate'
        if record.get('native_outcome') != value:
            record['native_outcome'] = value
            SendQueue.touch(record)

    @staticmethod
    def matches(record, resource):
        facts = (resource.get('data') or {}).get('agent') or {}
        return record['resource'] == resource['id'] and all(expected is None or expected == actual for expected, actual in (
            (record.get('incarnation'), resource.get('incarnation')), (record.get('epoch'), facts.get('epoch')),
            (record.get('session'), (facts.get('session') or {}).get('id'))))

    def set_operation(self, record, operation):
        if not isinstance(operation, str) or len(operation.encode()) > 128:
            self.update(record, 'unknown', 'operation identifier clipped; delivery correlation unavailable')
            return False
        if record.get('operation') != operation:
            record['operation'] = operation
            self.touch(record)
        return True

    def update(self, record, stage, error=None, *, error_kind=None, error_outcome=None):
        fields = ('stage', 'error', 'error_kind', 'error_outcome', 'native_outcome')
        before = tuple(record.get(key) for key in fields)
        if stage in ('inserted', 'read', 'completed', 'handled', 'supplied'):
            self.note_outcome(record, 'observed')
        elif stage in ('admitted', 'accepted', 'queued', 'running'):
            self.note_outcome(record, 'accepted')
        if record['stage'] in ('inserted', 'read', 'completed', 'handled', 'supplied'):
            return
        if stage in ('recorded', 'dispatched') and record['stage'] in ('unknown', 'admitted', 'accepted', 'queued', 'rejected', 'running'):
            return
        if stage in ('admitted', 'accepted') and record['stage'] == 'queued':
            return
        if stage == 'dispatched':
            record.setdefault('dispatched_ms', time.time_ns() // 1_000_000)
        record['stage'] = stage if stage in CAPTIONS or stage == 'queued' else 'unknown'
        for key in ('error', 'error_kind', 'error_outcome'):
            record.pop(key, None)
        if error_outcome in ('rejected', 'indeterminate', 'accepted', 'observed', 'dispatched'):
            record['error_outcome'] = error_outcome
        if error:
            detail = plain(str(error))
            record['error'] = detail if len(detail) <= 300 else detail[:280] + '… (detail clipped)'
            if isinstance(error_kind, str):
                record['error_kind'] = plain(error_kind)[:64]
        if self.command_ok(record):
            record.setdefault('settled_mono', time.monotonic_ns())
        # The admission reservation covers every mutable field. Keep a defensive byte check at the mutation seam.
        if self.storage_bytes() > MAX_BYTES:
            for key in ('error', 'error_kind', 'error_outcome', 'operation'):
                record.pop(key, None)
            record['stage'] = 'unknown'
            record['error'] = 'delivery detail clipped to the queue limit'
        if before != tuple(record.get(key) for key in fields):
            self.touch(record)
        assert self.storage_bytes() <= MAX_BYTES

    def command_result(self, record, control):
        """Correlated native command reporting, not a retry instruction or permission."""
        stage = control_stage(control)
        if record.get('command_final') and stage not in ('handled', 'rejected'):
            return
        fields = ('command', 'command_final', 'command_phase', 'reporting_deadline')
        before = tuple(record.get(key) for key in fields)
        name = control.get('command')
        if isinstance(name, str) and name and len(name.encode()) <= 128:
            record['command'] = plain(name)
        if control.get('reporting_deadline') is True:
            record['reporting_deadline'] = True
        elif type(control.get('native_success')) is bool:
            record.pop('reporting_deadline', None)
        if control.get('phase') in ('dispatched', 'running', 'finishing'):
            record['command_phase'] = control['phase']
        error = control.get('error')
        detail = error.get('message') if isinstance(error, dict) else error if isinstance(error, str) else None
        if stage == 'rejected' and not detail:
            detail = record.get('error') or 'Pi reported that the command failed.'
        if record.get('command') and type(control.get('native_success')) is bool:
            record['command_final'] = True
        self.update(record, stage, detail, error_kind=error.get('kind')
                    if isinstance(error, dict) and control.get('outcome') == 'rejected' else None,
                    error_outcome=control.get('outcome'))
        if before != tuple(record.get(key) for key in fields):
            self.touch(record)  # exact-revision Clear previews include command-only reporting changes

    def resource_gone(self, rid):
        """Loss of the resource is uncertainty, never proof that native work did not run."""
        for record in list(self.records.values()):
            if record['resource'] == rid and record['stage'] not in SETTLED and record['stage'] != 'choosing':
                self.update(record, 'unknown')

    def reconcile(self, resource, entities, ready, *, receipts_current=False):
        for record in list(self.records.values()):
            if record['resource'] != resource['id']:
                continue
            operation = record.get('operation')
            if not ready and record.get('command') and record['stage'] == 'running' and not record.get('command_final'):
                self.update(record, 'unknown', 'The live command stream is not current. It may have run; check Pi before trying again.')
            control = entities.get(('_control', operation), (None, None))[1] if operation else None
            if isinstance(control, dict) and 'source_epoch' in control and control['source_epoch'] != record.get('epoch'):
                control = None
            if (isinstance(control, dict) and isinstance(record.get('epoch'), str)
                    and control.get('source_epoch') == record['epoch']
                    and record.get('incarnation') in (None, resource.get('incarnation'))
                    and (ready or type(control.get('native_success')) is bool or control.get('outcome') == 'rejected')):
                self.command_result(record, control)
            if not self.matches(record, resource) or resource.get('available') is False:
                if record['stage'] == 'choosing' and not self.matches(record, resource):
                    self.update(record, 'cancelled', 'target session changed; nothing sent')
                elif record['stage'] not in SETTLED and record['stage'] != 'choosing':
                    self.update(record, 'unknown')
                continue
            if not ready and not receipts_current:
                continue
            receipt = entities.get(('receipt', record['delivery']), (None, None))[1]
            if isinstance(receipt, dict) and receipt.get('delivery', record['delivery']) == record['delivery']:
                error = receipt.get('error')
                if receipt.get('stage') == 'rejected' and isinstance(error, dict) and isinstance(error.get('message'), str):
                    self.update(record, 'rejected', error['message'], error_kind=error.get('kind'))
                else:
                    self.update(record, receipt.get('stage'))
            if not ready:
                continue  # exact retained receipts do not restore inventory or transcript/echo readiness
            # Keep a witnessed match even when the bounded native history later drops that message.
            echoed = record.get('echoed', False) or any(
                kind == 'message' and isinstance(value, dict) and value.get('role') == 'user'
                and value.get('final') is True and value.get('delivery') == record['delivery']
                for (kind, _), (_, value) in entities.items())
            if record.get('echoed') != echoed:
                record['echoed'] = echoed
                self.touch(record)
            if record.get('echoed'):
                self.update(record, 'inserted')  # Exact adapter-proved linkage, never text resemblance.
            if isinstance(control, dict):
                self.command_result(record, control)

    def transcript_attribution(self, resource, entities):
        """Display correlation only. Text matches never echo, settle, retire or advance a send."""
        facts = (resource.get('data') or {}).get('agent') or {}
        if not isinstance(facts.get('epoch'), str):
            return {}
        records = attribution.eligible(resource, facts, self.records.values(), include_echoed=True)
        items = {eid: {'delivery': value.get('delivery') or value.get('submission_id'),
                       'text': complete_user_text(value), 'complete': complete_user_text(value) is not None,
                       'at_ms': value.get('at_ms')}
                 for (kind, eid), (_, value) in entities.items() if kind == 'message'
                 and isinstance(value, dict) and value.get('role') == 'user' and not value.get('child')}
        graph = attribution.candidates(items, records)
        self.transcript_candidates = {key: value for key, value in self.transcript_candidates.items() if key in self.records}
        for eid, candidates in graph.items():
            if items[eid]['delivery']:
                continue
            for record in candidates:
                seen = self.transcript_candidates.setdefault(record['delivery'], set())
                if len(seen) < 2:
                    seen.add(eid)
                    if len(candidates) > 1 and len(seen) < 2:
                        seen.add(None)  # a retired competing report cannot make an old ambiguous row proof
                # Two witnesses permanently block text-only guesses, even after rows/reports disappear.
        return {eid: record for eid, record in attribution.mutual(graph).items()
                if items[eid]['delivery'] or len(self.transcript_candidates.get(record['delivery'], ())) == 1}

    def export(self, rid):
        return [copy.deepcopy(value) for value in self.records.values() if value['resource'] == rid]

    def runtime_label(self, rid):
        resource = (self.resources() if self.resources else {}).get(rid, {})
        return 'Pi' if (resource.get('status') or {}).get('app') == 'pi' or resource.get('name') == 'Pi' else 'agent'

    def presentation(self, record):
        """Display states only; neither a native occurrence nor new delivery evidence."""
        stage = record['stage']
        if stage == 'rejected':
            return 'not sent', 'error', 'error'
        if stage == 'cancelled':
            return 'not sent', 'error', 'dim'
        if stage == 'supplied':
            return 'provided', 'sending', 'muted'
        if self.earlier_report(record):
            return 'with ' + self.runtime_label(record['resource']), 'sending', 'muted'
        if stage == 'unknown':
            return 'unconfirmed', 'unconfirmed', 'warn'
        if stage == 'choosing':
            return 'choose', 'blocked', 'warn'  # an actual pending human choice, not a send warning
        return 'sending', 'sending', 'info' if stage in ('dispatched', 'running') else 'dim'

    def status_rows(self, rid):
        """Per-send handoff/unknown reports; an aggregate native count never supplies waiting evidence."""
        action = {'text': 'Open queue', 'label': 'Open queue', 'style': 'control', 'command': 'agents.send_queue', 'args': {'resource': rid}}
        groups = {}
        for record in self.records.values():
            if (record['resource'] != rid or record.get('echoed') or record.get('command')
                    or record['stage'] in ('cancelled', 'handled', 'supplied')):
                continue
            word, icon, style = self.presentation(record)
            if word == 'sending' or word == 'choose':
                continue
            groups.setdefault((word, icon, style), []).append(record)
        rows = []
        for (word, icon, style), matching in groups.items():
            count = len(matching)
            text = f'{count} {word}'
            if word == 'not sent' and count == 1 and matching[0].get('error_kind') == 'starting':
                text = matching[0].get('error') or text  # preserve actionable refusal/— next: text
            rows.append({'id': f'agents:{rid}:send-{icon}', 'type': 'text', 'focusable': True, 'display_hint': 'status',
                         'text': text, 'short': 'Not sent' if word == 'not sent' and count == 1 and matching[0].get('error_kind') == 'starting' else text,
                         'style': style, 'icon': status_icon(icon), 'icon_style': style,
                         'command': action['command'], 'args': action['args'], 'actions': [dict(action)],
                         'expanded': False})
        return rows

    def message_row(self, record, modes, owner=None, names=None):
        """One stable line and one bounded body; complete diagnostics remain in the existing popup."""
        rid, delivery = record['resource'], record['delivery']
        principal = record.get('principal')
        who, sender_style, hint = 'unknown sender', 'dim', 'Sender not reported.'
        if principal and principal == owner:
            who, sender_style, hint = 'you', 'you', None
        elif principal and principal not in ('undeclared', 'owner-unset'):
            holder = (names or Names(self.resources() if self.resources else {}, rid, owner)).by_principal(principal)
            label = sender_label(holder[1], holder[0]) if holder else None
            if label:
                who, sender_style, hint = label, 'other_agent', None
        word, icon, style = self.presentation(record)
        time_text = when(record.get('created_ms')) or ''
        preview = plain(record['text']).replace('\n', ' ').replace('\t', ' ')
        preview = clip(preview, 300)
        marked = who + ('?' if hint else '')
        text = ' '.join(part for part in (time_text, marked + ':', preview) if part)
        actions, choices = self.row_actions(record, modes)
        inline = ([] if record['stage'] == 'unknown' else
                  [action for action in actions if action['command'] != 'agents.queue_dismiss']
                  if record['stage'] in ('rejected', 'cancelled') else actions)
        details = {'text': 'Details', 'command': 'agents.send_queue', 'args': {'resource': rid, 'delivery': delivery}}
        body = plain(record['text'])
        shown = clip(body, 4096)  # preserve existing queue-publication budget and exact full access in Details
        if shown != body:
            shown += '\n… more in Details'
        row = {'type': 'item', 'id': 'send:' + record.get('row_id', delivery), 'wrap': False, 'focusable': True,
                'text': text, 'icon': status_icon(icon), 'icon_style': style,
                'columns': [time_text, who, preview], 'column_styles': ['dim', sender_style, None],
                'column_hints': [None, hint, None], 'badges': [{'text': word, 'style': style, 'priority': 'status', 'icon': status_icon(icon)}],
                'actions': inline, 'menu': [{'label': action['text'], **action} for action in actions + choices + [details]],
                'expanded': False, 'children': [{'type': 'text', 'wrap': True, 'text': shown},
                                               {'type': 'item', 'text': '', 'actions': [details],
                                                'menu': [dict(details, label='Details')], 'requires': ['actions'],
                                                'fallback': {'type': 'chips', 'chips': [dict(details)],
                                                             'menu': [dict(details, label='Details')]}}]}
        if choices:
            row['children'].append({'type': 'chips', 'chips': copy.deepcopy(choices)})
        if actions:
            row['children'].append({'type': 'chips', 'chips': copy.deepcopy(actions if record['stage'] == 'unknown' else inline),
                                    **({} if record['stage'] == 'unknown' else {'requires_absent': ['actions']})})
        if not hint:
            row.pop('column_hints', None)
        if hint:
            fallback = copy.deepcopy(row)
            for key in ('columns', 'column_styles', 'column_hints'):
                fallback.pop(key, None)
            row.update(requires=['column_hints'], fallback=fallback)
        return row

    @staticmethod
    def earlier_report(record):
        """Local handoff evidence, never an association with a native queue occurrence."""
        return (not record.get('command') and
                (record.get('native_outcome') in ('accepted', 'observed') or
                 record['stage'] in ('admitted', 'accepted', 'queued', 'inserted', 'read', 'completed')))

    def rows(self, rid, modes, section='all', pager=None, manage_pager=True, native_items_visible=False, matched_deliveries=(), owner=None):
        # Receipt delivery stays visible until exact native linkage supplies the conversation row.
        records = [r for r in self.records.values() if r['resource'] == rid and not r.get('echoed')
                   and not (section == 'pinned' and r['delivery'] in matched_deliveries)
                   and not (r.get('command_cleared') and not self.command_settled(r))]
        rows, reports = [], []
        names = Names(self.resources() if self.resources else {}, rid, owner)
        if section in ('all', 'settled'):
            gap = self.gap_row(rid)
            if gap:
                rows.append(gap)
        if section == 'settled':
            records = [r for r in records if r['stage'] in SETTLED]
        elif section == 'feedback':
            # Completion is feedback/history, never another waiting item. Keep the
            # existing OK-report retirement policy, without a Queue wrapper or pin.
            records = [r for r in records if self.command_settled(r) and not r.get('command_cleared')
                       and not (self.command_ok(r) and (r.get('pin_retired') or
                           ('settled_mono' in r and time.monotonic_ns() - r['settled_mono'] >= COMMAND_PIN_NS)))]
        elif section == 'pinned':
            records = [r for r in records if not r.get('command_cleared')
                       and not self.command_settled(r)
                       and r['stage'] not in ('cancelled', 'handled', 'supplied')]
        for record in records:
            stage, delivery = record['stage'], record['delivery']
            caption = CAPTIONS.get(stage, 'Waiting' if stage == 'queued' else 'Not confirmed')
            earlier = self.earlier_report(record)
            if earlier and stage == 'queued':
                caption = 'Accepted'  # a retained ACK report, not another native waiting item
            command = record.get('command')
            if not command:
                row = self.message_row(record, modes, owner, names)
                (reports if earlier and section == 'pinned' else rows).append(row)
                continue
            no_change = self.no_change(record)
            if command:
                caption = ('Not sent' if stage == 'rejected' and record.get('error_kind') == 'starting' else
                           'No change' if no_change else 'No answer' if stage == 'unknown' and record.get('reporting_deadline') else 'Finishing…' if stage == 'running' and record.get('command_phase') == 'finishing' else
                           'Compacting…' if command == 'compact' and stage == 'running' else
                           'Compacted' if command == 'compact' and stage == 'handled' else
                           'Done' if stage == 'handled' else 'Requested' if stage == 'dispatched' else caption)
            mode = None if command else {'start': 'Prompt', 'boundary': 'Steer', 'settle': 'Queue', 'admit': 'Admit'}.get(record['mode'])
            args = {'resource': rid, 'delivery': delivery}
            # Keep Send again first for narrow clients; all surfaces use the same actions.
            actions, choices = self.row_actions(record, modes)
            preview = plain(record['text']).replace('\n', ' ')[:300]
            if no_change:
                preview = '/compact'
            elif command and stage in ('rejected', 'unknown'):
                preview = '/' + command + ': ' + send_words(record, 'Pi')['summary']
            elif not command and record['mode'] == 'settle':
                preview = QUEUE_PREVIEW_PREFIX + preview  # Keep the native mode visible without widening State.
            style = ('dim' if no_change else 'ok' if stage in ('inserted', 'read', 'completed', 'handled') else
                     'error' if stage == 'rejected' else 'warn' if stage == 'unknown' else 'dim')
            wording = send_words(record, 'Pi' if command else 'The agent')
            if wording.get('notice'):
                preview = wording['summary']  # The headline already names /compact.
            technical = wording['technical']
            descriptor = modes.get(record['mode'], {}) if isinstance(modes, dict) else {}
            mode_words = queue_mode_words(record['mode'], descriptor) if mode else None
            if mode_words:
                technical.extend(mode_words['technical'])
            if when(record.get('created_ms')):
                technical.append({'type': 'text', 'style': 'dim', 'text': 'Queued at ' + when(record['created_ms']) + ' (local time).'})
            message = plain(record['text'])
            message = message[:300] + ('… (preview clipped)' if len(message) > 300 else '')
            detail = [{'type': 'text', 'style': 'dim', 'wrap': True, 'text': wording['summary']},
                      {'text': 'Message preview', 'expanded': False,
                       'children': [{'type': 'text', 'style': 'dim', 'wrap': True, 'text': message}]},
                      {'text': 'Full message…', 'command': 'agents.send_queue', 'args': args},
                      {'text': 'Technical details', 'expanded': False, 'children': technical}]
            if self.editable(record):
                detail.insert(1, {'type': 'text', 'style': 'dim', 'wrap': True,
                                  'text': 'Edit opens this locally held message.' if stage == 'choosing' else
                                          'Edit opens this row; sending again may duplicate an earlier attempt.'})
            elif not command and stage in ('recorded', 'dispatched', 'admitted', 'accepted', 'queued', 'running', 'unknown'):
                detail.insert(1, {'type': 'text', 'style': 'dim', 'wrap': True,
                                  'text': 'Waiting to confirm it arrived.'})
            if mode_words:
                detail.append({'type': 'text', 'style': 'dim', 'text': mode_words['summary']})
            if choices:
                detail.append({'type': 'chips', 'text': 'Send option', 'chips': choices})
            if actions:
                detail.append({'id': 'send-controls:' + delivery, 'type': 'chips', 'text': 'Message controls',
                               'requires_absent': ['actions'], 'chips': copy.deepcopy(actions)})
            if command:
                detail = [{'text': 'Details', 'expanded': False, 'children': detail}]
                if wording.get('notice'):
                    detail = [{'type': 'text', 'wrap': True, 'text': wording['guidance']},
                              {'type': 'text', 'style': 'dim', 'wrap': True, 'text': wording['notice']}, *detail]
            if earlier:
                detail = [{'text': 'Details', 'expanded': False, 'children': [
                    {'type': 'text', 'style': 'dim', 'text': 'May also appear above'},
                    {'type': 'text', 'style': 'dim', 'wrap': True,
                     'text': 'Independent earlier send report; it is not a native queue occurrence or a second delivery.'},
                    {'type': 'text', 'style': 'dim', 'text': 'Reported stage: ' + stage}, *detail]}]
            row = {'type': 'item', 'id': 'send:' + record.get('row_id', delivery), 'wrap': False, 'focusable': True,
                         'text': caption + ' · ' + preview,
                         'columns': [caption, preview, when(record.get('created_ms')) or '—'],
                         'column_styles': [style, None, 'dim'],
                         'column_sort': [caption, preview, record.get('created_ms')],
                         'style': style, 'actions': actions,
                         'menu': [{'label': action['text'], **action} for action in actions + choices],
                         'expanded': False, 'children': detail}
            if section == 'pinned' and not earlier:
                # Source of this row, never a guess about where an uncertain send landed.
                source = 'in vqro' if stage == 'choosing' else 'vqro report'
                row['columns'][1] = source + ' · ' + preview
                if not command:
                    principal = record.get('principal')
                    sender = ('From you' if principal and principal == owner else
                              'From ' + sender_text(principal) if principal and principal != 'undeclared' else
                              'From this pane')
                    row['text'] = ' · '.join(part for part in (sender, when(record.get('created_ms')),
                                              caption + (' in vqro' if stage == 'choosing' else ''), preview) if part)
                else:
                    row['text'] = caption + ' · ' + source + ' · ' + preview
            if section == 'feedback':
                if self.command_ok(record):
                    row['style'] = row['column_styles'][0] = 'dim'
                elif self.dismissible(record):
                    clear = self.dismiss_action(rid)
                    if clear:
                        row['actions'].append(clear)
                        row['menu'].append(dict(clear, label=clear['text']))
                if row['actions']:
                    row['children'].append({'id': 'send-controls:' + delivery, 'type': 'chips',
                                            'requires_absent': ['actions'], 'chips': copy.deepcopy(row['actions'])})
            (reports if earlier and section == 'pinned' else rows).append(row)
        if section == 'feedback':
            if pager:
                rows = pager.window('send-command-feedback', rows, QUEUE_TABLE_BYTES, 'results', max_items=2)
                for index, row in enumerate(rows):
                    row.setdefault('id', 'send-command-feedback-notice:' + str(index))
            return rows
        if section != 'pinned':
            return rows
        pager = pager or TablePager(rid)
        if manage_pager:
            pager.begin()
        def group(key, title, data, clear=None):
            children = (pager.window(key, data, QUEUE_TABLE_BYTES, 'local entries', max_items=2)
                        if manage_pager else data)
            has_actions = any(row.get('actions') for row in children)
            header = {'id': key + '-header', 'type': 'text', 'text': 'State · Message · Time' + (' · Action' if has_actions else ''),
                      'columns': ['State', 'Message', 'Time'], 'style': 'heading', 'focusable': False, 'table_header': True}
            if has_actions:
                header['detail'] = 'Action'
            return {'id': key, 'pin': 'bottom', 'text': title, 'expanded': False,
                    **({'actions': [clear], 'menu': [dict(clear, label=clear['text'])]} if clear else {}),
                    **({'child_table': {'columns': queue_columns(children), 'max_width': 128}} if len(data) > 1 else {}),
                    'children': ([header] if len(data) > 1 else []) + ([{'id': key + '-clear', 'type': 'chips', 'requires_absent': ['actions'], 'chips': [clear]}] if clear else []) + children}
        groups = []
        if rows:
            unconfirmed = sum(r['stage'] == 'unknown' and not self.earlier_report(r) for r in records)
            title = f'Queue · {len(rows)}' + (f' · {unconfirmed} not confirmed' if unconfirmed else '')
            waiting = group('send-queue', title, rows, self.dismiss_action(rid))
            waiting['_waiting_count'] = len(rows)  # consumed by the one-section pane composition
            groups.append(waiting)
        if reports:
            # Speculative aggregate copy is not an association: every native occurrence and local
            # report remains independent. Actual report rows are available only in sent history.
            title = (f'{len(reports)} earlier message' + ('s' if len(reports) != 1 else '') + ' may be in this list'
                     if native_items_visible else f'{len(reports)} sent earlier')
            groups.append({'id': 'send-reports', 'type': 'text', 'pin': 'bottom', 'style': 'dim',
                           'text': title, 'wrap': True, 'focusable': True,
                           'command': 'agents.send_queue', 'args': {'resource': rid}})
        if manage_pager:
            pager.finish()
        return groups
