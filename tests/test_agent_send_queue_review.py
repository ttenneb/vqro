"""Independent-review regressions for the public queue/dispatch contract. No processes or sleeps."""
import copy
import unittest
from unittest.mock import patch
from unittest import mock

import test_agent_send_queue as queue_tests
from vqro_ext import VqroError


class QueueReview(queue_tests.SendQueueTests):
    def test_alias_rebinding_with_equal_native_pins_never_retargets_literal_or_slash(self):
        for slash in (False, True):
            for refresh in ((1,) if slash else (1, 2)):
                with self.subTest(slash=slash, refresh=refresh):
                    self.setUp()
                    self.core.resources['r8'] = copy.deepcopy(self.resource)
                    self.core.resources['r8']['id'] = 'r8'
                    if slash:
                        import test_agent_pane as pane
                        self.resource['data']['agent']['commands'] = [{'name': 'review'}]
                        self.core.resources['r8']['data']['agent']['commands'] = [{'name': 'review'}]
                        self.feed(pane.snapshot({('startup', 'current'): {'commands': [{'name': 'review'}]}}))
                    self.agents.conversations['r8'] = self.agents.conversations['r2']
                    self.core.entries['view/alias'] = {'version': 1, 'value': {
                        'owner': 'agents', 'kind': 'panel', 'agent_binding': True, 'resource': 'r2'}}
                    args = self.args('/review' if slash else 'same pins', context={'view': 'alias', 'resource': 'r2', 'resource_kind': 'agent'})
                    calls = [0]
                    def rebind():
                        calls[0] += 1
                        if calls[0] == refresh:
                            self.core.entries['view/alias']['value']['resource'] = 'r8'
                    self.core.calls.clear()
                    with mock.patch.object(self.core, 'fresh', side_effect=rebind):
                        with self.assertRaises(VqroError):
                            self.agents.compose(args)
                    self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
                    self.assertIn('agent changed', self.queue()[0]['text'])

    def test_unknown_retry_and_queue_history_popups_are_declared(self):
        for suffix in ('retry', 'send-queue'):
            view = self.core.value('view/agents-' + suffix + '-r2')
            self.assertIsNotNone(view)
            self.assertEqual(view['kind'], 'panel')
        record = self.agents.send_queue.admit(self.resource, 'unknown retry', 'start')
        self.agents.send_queue.update(record, 'unknown')
        reply = self.agents.send_retry({'resource': 'r2', 'delivery': record['delivery']})
        action = self.core.live[reply['client']['popup']['view']]['items'][-1]
        self.assertEqual(action['args']['selected_resource'], 'r2')

    def test_panel_overflow_reserves_its_warning_and_keeps_disclosures_and_input(self):
        from agent_panel_limit import encoded, fill
        import agent_transcript
        notice = {'type': 'text', 'style': 'dim', 'text': 'Showing the recent history this agent reported.'}
        for overflow in (1, 4096):
            with self.subTest(overflow=overflow):
                bottom = self.agents.bottom_rows(self.resource)
                with patch.object(self.agents, 'conversation_rows', return_value=[notice]), \
                        patch.object(self.agents, 'bottom_rows', return_value=bottom):
                    bound = agent_transcript.BUDGET + 32768
                    fill(bottom, bound - encoded(self.agents.panel(self.resource)))
                    if overflow == 1:
                        bottom[-1]['text'] += 'x'
                    else:
                        fill(bottom, overflow)
                    panel = self.agents.panel(self.resource)
                    self.assertLessEqual(encoded(panel), bound)
                    self.assertEqual(panel['items'][0]['text'], 'Bounded agent panel: some provider output omitted.')
                    self.assertTrue(any(row.get('type') == 'composer' for row in panel['items']))
                    self.assertTrue(any(row.get('text') == notice['text'] for row in panel['items']))
                    self.assertTrue(any(row.get('id') == 'send-history-gap' for row in panel['items']))

    def test_acknowledged_command_with_unknown_state_evidence_is_not_reported_handled(self):
        record = self.agents.send_queue.admit(self.resource, '/new_session', 'start')
        self.agents.send_queue.set_operation(record, 'command-fixture')
        entities = {('_control', 'command-fixture'): (1, {'command': 'new_session', 'native_success': True,
                    'source_epoch': 'e1', 'outcome': 'unknown', 'value_evidence': 'unknown'})}
        self.agents.send_queue.reconcile(self.resource, entities, True)
        self.assertEqual(record['stage'], 'unknown')

    def test_stale_actions_preserve_an_old_uncertain_delivery(self):
        for action in ('send_retry', 'send_edit', 'send_choose', 'send_cancel'):
            for target in ('epoch', 'rebind', 'unbound', 'retired'):
                for stage in ('unknown', 'admitted', 'queued'):
                    with self.subTest(action=action, target=target, stage=stage):
                        self.setUp()
                        reply = self.agents.compose(self.args())
                        record = self.agents.send_queue.records[reply['delivery']]
                        self.agents.send_queue.update(record, stage)
                        args = {'resource': 'r2', 'delivery': reply['delivery'], 'mode': 'boundary', 'caps_rev': 7}
                        if target in ('rebind', 'unbound'):
                            self.core.resources['r8'] = copy.deepcopy(self.resource)
                            self.core.resources['r8']['id'] = 'r8'
                            self.core.entries['view/alias'] = {'version': 1, 'value': {
                                'owner': 'agents', 'kind': 'panel', 'agent_binding': True,
                                'resource': 'r8' if target == 'rebind' else None}}
                            args['context'] = {'view': 'alias', 'resource': 'r8', 'resource_kind': 'agent'}
                        elif target == 'retired':
                            del self.core.resources['r2']
                        else:
                            self.resource['data']['agent']['epoch'] = 'e2'
                        before = copy.deepcopy(record)
                        self.core.calls.clear()
                        if action == 'send_retry' and (stage in ('admitted', 'queued') or
                                record.get('native_outcome') in ('accepted', 'observed')):
                            status = self.core.handlers['agents.' + action](args)
                            self.assertEqual((status['delivery'], status['stage']), (record['delivery'], stage))
                        else:
                            with self.assertRaises(VqroError) as error:
                                self.core.handlers['agents.' + action](args)
                            self.assertEqual(error.exception.kind, 'stale')
                            self.assertEqual(str(error.exception), 'this entry changed; nothing was sent or changed')
                        self.assertEqual(record, before)
                        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_consumed_mode_and_cancel_actions_refuse_without_rewriting_the_entry(self):
        self.resource['data']['agent']['state'] = 'running'
        self.agents.compose(self.args())
        choice = next(action['args'] for action in self.queue()[0]['actions'] if action.get('args', {}).get('mode') == 'boundary')
        record = self.agents.send_queue.records[choice['delivery']]
        self.agents.send_queue.update(record, 'admitted')
        before = copy.deepcopy(record)
        for command in ('send_choose', 'send_cancel'):
            with self.assertRaises(VqroError) as error:
                self.core.handlers['agents.' + command](choice)
            self.assertEqual(str(error.exception), 'this entry changed; nothing was sent or changed')
            self.assertEqual(record, before)

    def test_stale_mode_consent_cannot_send_and_republishes_current_choices(self):
        self.resource['data']['agent']['state'] = 'running'
        self.agents.compose(self.args())
        row = self.queue()[0]
        choose = next(a for a in row['actions'] if a.get('args', {}).get('mode') == 'boundary')
        self.resource['data']['agent']['caps']['rev'] += 1
        with self.assertRaises(VqroError):
            self.agents.send_choose(choose['args'])
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        current = next(a for a in self.queue()[0]['actions'] if a.get('args', {}).get('mode') == 'boundary')
        self.assertEqual(current['args']['caps_rev'], self.resource['data']['agent']['caps']['rev'])

    def test_settled_rows_do_not_pin_and_unresolved_presentation_is_bounded(self):
        for _ in range(12):
            reply = self.agents.compose(self.args())
            record = self.agents.send_queue.records[reply['delivery']]
            self.agents.send_queue.update(record, 'inserted')
        for _ in range(8):
            self.agents.compose(self.args())
        panel = self.agents.panel(self.resource)
        settled = [r for r in panel['items'] if r.get('id', '').startswith('send:') and 'Delivered' in r['text']]
        self.assertEqual(len(settled), 12)
        self.assertFalse(any(r.get('pin') == 'bottom' for r in settled))
        pinned = [r for r in panel['items'] if r.get('id', '').startswith('send:') and r.get('pin') == 'bottom']
        self.assertLessEqual(len(pinned), 2)
        self.assertTrue(any('more queued' in r.get('text', '') for r in panel['items']))

    def test_record_growth_and_pruning_metadata_stay_within_the_byte_budget(self):
        from agent_send_queue import SendQueue, MAX_BYTES
        queue = SendQueue({}, {})
        while True:
            try:
                queue.admit(self.resource, 'x' * 60000, 'start')
            except VqroError:
                break
        for record in list(queue.records.values()):
            queue.set_operation(record, 'é' * 10000)
            queue.update(record, 'unknown', '\\"界' * 300)
        self.assertLessEqual(queue.storage_bytes(), MAX_BYTES)
        self.assertTrue(any('clipped' in r.get('error', '') or 'operation' in r.get('error', '') for r in queue.records.values()))

    def test_disconnect_removes_live_publications_restart_discloses_gap_without_replay(self):
        self.agents.compose(self.args())
        self.core.live.clear()  # Actual core connection teardown removes live publications.
        self.core.calls.clear()
        from agents import Agents
        replacement = Agents(self.core)
        panel = replacement.panel(self.resource)
        self.assertTrue(any(r.get('text') == 'earlier sends before the restart are not shown' for r in panel['items']))
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        self.assertFalse(any(r.get('id', '').startswith('send:') for r in panel['items']))


if __name__ == '__main__':
    unittest.main()
