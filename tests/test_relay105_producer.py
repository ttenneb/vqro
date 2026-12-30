"""Relay-105 producer contracts; fake core only, no native effects."""
import unittest

import test_agent_pane as pane


class ProducerStatusTests(unittest.TestCase):
    def setUp(self):
        pane.AgentPane.setUp(self)
        self.core.entries['extension/test-unit'] = {'value': {'enabled': True}, 'version': 1}
        self.resource = self.core.resources['r2']
        self.core.providers['items']['capabilities'].update({'agent.send': {}})
        self.resource['data']['agent'] = {'v': 0, 'state': 'idle', 'lifecycle': 'live', 'epoch': 'e1',
            'caps': {'rev': 7, 'agent.send': {'modes': {'start': {}}}}}
        pane.AgentPane.feed(self, pane.snapshot({}))

    feed = pane.AgentPane.feed

    def test_testing_status_uses_structured_evidence_and_removes_old_reply_blocks(self):
        for state, headline, style in (('out_of_date', 'Tests out of date', 'warn'),
                                       ('unavailable', 'Tests unavailable: private testing evidence and receipt', 'warn'),
                                       ('failed', 'Tests failed', 'error')):
            self.feed(pane.snapshot({('notice', 'testing-status'): {'position': 1,
                'text': 'private testing evidence and receipt', 'vqro_status': {'id': 'testing', 'state': state}}}))
            rows = self.core.live['agents-r2']['items']
            statuses = [row for row in rows if row.get('display_hint') == 'status']
            self.assertEqual(len(statuses), 1)
            status = statuses[0]
            self.assertEqual((status['text'], status['style']), (headline, style))
            self.assertEqual(status['id'], 'agents:r2:testing')
            self.assertEqual(status['command'], 'test.unit.show')
            self.assertLessEqual(len(status['short']), 16)
            self.assertNotIn('requires', status)
            self.assertNotIn('essential', status)
            self.assertFalse(status['expanded'])
            self.assertIn('private testing evidence', str(status['children']))
            self.assertFalse(any('private testing evidence' in row.get('text', '') for row in rows
                                 if row.get('display_hint') != 'status'))
        self.feed(pane.snapshot({
            ('notice', 'old'): {'position': 1, 'text': 'private old error', 'vqro_status': {'id': 'testing', 'state': 'failed'}},
            ('notice', 'new'): {'position': 2, 'text': 'private current receipt', 'vqro_status': {'id': 'testing', 'state': 'ok'}}}))
        self.assertFalse(any(row.get('display_hint') == 'status' for row in self.core.live['agents-r2']['items']))
        self.assertFalse(any('private old error' in row.get('text', '') for row in self.core.live['agents-r2']['items']))

    def test_live_custom_testing_message_uses_the_same_status_without_system_reply(self):
        self.feed(pane.snapshot({('message', 'custom'): {'position': 1, 'role': 'system', 'final': True,
            'content': pane.text('private live testing detail'), 'vqro_status': {'id': 'testing', 'state': 'unavailable'}}}))
        rows = self.core.live['agents-r2']['items']
        status = next(row for row in rows if row.get('display_hint') == 'status')
        self.assertEqual(status['text'], 'Tests unavailable: private live testing detail')
        self.assertIn('private live testing detail', str(status['children']))
        self.assertFalse(any('private live testing detail' in row.get('text', '') for row in rows
                             if row.get('display_hint') != 'status'))
        self.assertFalse(any(row.get('id', '').startswith('sys:') for row in rows))

    def test_delivered_rows_linger_in_history_not_pinned_and_have_details_only(self):
        record = self.agents.send_queue.admit(self.resource, 'private delivered fixture', 'start')
        self.agents.send_queue.update(record, 'inserted')
        self.agents.publish_panel(self.resource)
        pinned = self.core.live['agents-r2']['items']
        self.assertFalse(any(row.get('id') == 'send-queue' for row in pinned))
        hint = next(row for row in pinned if row.get('display_hint') == 'status')
        self.assertEqual(hint['text'], '1 with Pi')
        self.assertEqual(hint['command'], 'agents.send_queue')
        row = next(row for row in self.agents.send_queue.rows('r2', self.agents.modes(self.resource))
                   if row.get('id') == 'send:' + record['delivery'])
        self.assertEqual(row['badges'][0]['text'], 'with Pi')
        self.assertEqual(row['actions'], [])
        self.assertTrue(any(a.get('label') == 'Details' for a in row['menu']))
        self.assertEqual(record['stage'], 'inserted')
        from vqro_ext import VqroError
        with self.assertRaises(VqroError):
            self.agents.send_edit({'resource': 'r2', 'delivery': record['delivery']})

    def test_unstructured_third_party_testing_words_are_never_classified(self):
        self.feed(pane.snapshot({('notice', 'third-party'): {'position': 1, 'text': '[vqro-testing] Tests failed'}}))
        rows = self.core.live['agents-r2']['items']
        self.assertFalse(any(row.get('display_hint') == 'status' for row in rows))
        self.assertTrue(any('[vqro-testing] Tests failed' in row.get('text', '') for row in rows))

    def test_unsettled_local_rows_are_folded_above_input_native_handoff_is_history_only(self):
        for stage in ('recorded', 'choosing', 'admitted', 'unknown', 'rejected'):
            record = self.agents.send_queue.admit(self.resource, 'private ' + stage, 'start')
            record['composer'] = self.agents.composer_row_id(self.resource, self.agents.invocation_inventory(self.resource)[3])
            self.agents.send_queue.update(record, stage)
        self.agents.publish_panel(self.resource)
        items = self.core.live['agents-r2']['items']
        groups = [row for row in items if row.get('id') == 'send-queue']
        self.assertEqual(len(groups), 1)
        group = groups[0]
        self.assertEqual(group['text'], 'Queue unknown')
        self.assertFalse(any(row.get('id') == 'send-reports' for row in group['children']))
        self.assertTrue(any(row.get('text') == '1 with Pi' for row in items if row.get('display_hint') == 'status'))
        history = self.agents.send_queue.rows('r2', self.agents.modes(self.resource))
        self.assertEqual(len([row for row in history if row.get('id', '').startswith('send:')]), 5,
                         'the native handoff body remains retained, not duplicated in the pin')
        self.assertTrue(group['expanded'])
        self.assertEqual(group['pin'], 'bottom')
        self.assertIn('child_table', group)
        self.assertLess(items.index(group), next(i for i, row in enumerate(items) if row.get('type') == 'composer'))
        self.assertFalse(any(row.get('table_header') for row in group['children']))
        self.assertFalse(any(row.get('id') == 'send-queue-clear' for row in group['children']),
                         'one failed row uses exact Dismiss; bulk Clear failed requires two eligible failures')
        rows = [row for row in group['children'] if row.get('id', '').startswith('send:')]
        self.assertLessEqual(len(rows), 5, 'the local strip is bounded to five lines')
        self.assertEqual(len(rows), 4, 'all still-local rows remain; a positive native handoff is history-only')
        for stage, row in zip(('recorded', 'choosing', 'unknown', 'rejected'), rows):
            self.assertEqual('Edit' in [action['text'] for action in row['menu']],
                             stage in ('choosing', 'unknown', 'rejected'), 'never offer Edit after handoff')
            self.assertFalse(row['expanded'])
            self.assertNotIn('private', row['columns'][0])
            self.assertRegex(row['columns'][0], r'^\d{2}:\d{2}$')
        self.assertEqual(rows[1]['badges'][0]['text'], 'choose')
        self.assertEqual([action['text'] for action in rows[-1]['actions']], ['Retry…', 'Edit'])
        dismiss = next(action for action in rows[-1]['menu'] if action['text'] == 'Dismiss')
        self.assertEqual(dismiss['args']['states'], ['failed'])
        self.assertEqual(dismiss['args']['selection'], [
            {'delivery': record['delivery'], 'revision': self.agents.send_queue.revision(record)}])
        for row in rows:
            action = next((action for action in row['menu'] if action.get('text') == 'Edit'), None)
            if action is None:
                continue
            edited = self.agents.send_edit(action['args'])
            self.assertEqual(edited['client']['composer']['action'], 'focus')
            popup = self.core.live[edited['client']['popup']['view']]
            editor = next(item for item in popup['items'] if item.get('type') == 'composer')
            self.assertEqual(editor['prefill'], row['columns'][2])
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_queue_fold_preserves_local_history_links_and_alias_projection(self):
        for index in range(24):
            record = self.agents.send_queue.admit(self.resource, f'private {index} ' + 'x' * 280, 'start')
            self.agents.send_queue.update(record, 'recorded')
        self.core.apply([{'op': 'set', 'key': 'view/queue-alias',
                          'value': {'owner': 'agents', 'kind': 'panel'}}], 'private queue alias')
        self.agents.bind({'view': 'queue-alias', 'resource': 'r2'})
        self.agents.publish_panel(self.resource)
        canonical = next(row for row in self.core.live['agents-r2']['items'] if row.get('id') == 'send-queue')
        group = next(row for row in self.core.live['queue-alias']['items'] if row.get('id') == 'send-queue')
        visible = [row for row in group['children'] if row.get('id', '').startswith('send:')]
        self.assertEqual(len(visible), 5)
        more = next(row for row in group['children'] if row.get('id') == 'send-queue-more')
        self.assertEqual(more['text'], '19 more queued')
        self.assertFalse(more['expanded'])
        self.assertEqual(len({row['id'] for row in visible + more['children']}), 24)
        for row in more['children']:
            self.assertEqual(row['command'], 'agents.send_queue')
            self.assertIn(row['args']['delivery'], self.agents.send_queue.records)
        self.assertEqual(canonical, next(row for row in self.core.live['agents-r2']['items'] if row.get('id') == 'send-queue'))
        self.core.entries['view/queue-alias']['value']['resource'] = 'other'
        from vqro_ext import VqroError
        with self.assertRaises(VqroError):
            self.agents.table_page({'resource': 'r2', 'view': 'queue-alias', 'group': 'send-queue', 'direction': 'latest'})
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_send_again_is_a_message_named_options_menu_with_do_not_send_default(self):
        for stage in ('unknown', 'rejected'):
            with self.subTest(stage=stage):
                record = self.agents.send_queue.admit(self.resource, 'private exact message ' + stage, 'start')
                self.agents.send_queue.update(record, stage)
                row = self.agents.send_queue.rows('r2', self.agents.modes(self.resource))[-1]
                action = next(action for action in row['menu'] if action.get('text') == ('Retry…' if stage == 'rejected' else 'Send again…'))
                if stage == 'unknown':
                    self.assertEqual(row['actions'], [], 'unconfirmed controls are opened-body/menu only')
                self.assertIn(record['text'], action['options_title'])
                if stage == 'unknown':
                    self.assertIn('may already have arrived', action['options_description'])
                else:
                    self.assertIn('not sent', action['options_description'])
                    self.assertNotIn('may already have arrived', action['options_description'])
                self.assertEqual(action['value'], False)
                self.assertEqual(action['options'], [
                    {'label': "Don't retry" if stage == 'rejected' else "Don't send again", 'value': False},
                    {'label': 'Retry' if stage == 'rejected' else 'Send again anyway (may duplicate)', 'value': True}])
                before = len(self.agents.send_queue.records)
                self.agents.send_retry(dict(action['args'], value=False))
                self.assertEqual(len(self.agents.send_queue.records), before)
                self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
                popup = self.agents.send_retry(action['args'])
                panel = self.core.live[popup['client']['popup']['view']]
                self.assertIn(record['text'], str(panel))
                self.assertEqual(len(self.agents.send_queue.records), before)
                self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_same_family_labels_preserve_mode_and_summary_choices(self):
        composer = next(row for row in self.agents.bottom_rows(self.resource) if row.get('type') == 'composer')
        control = composer['controls'][0]
        self.assertEqual(control['text'], 'Send option')
        self.assertEqual(control['value'], 'auto')
        self.assertEqual(control['options'][0], {'label': 'Auto', 'value': 'auto', 'hint': 'now, or after current work'})
        rows = self.agents.view_rows('r2', self.agents.view_of('r2'), {})
        summary = next(row for row in rows if row.get('args', {}).get('set') == 'summary')
        self.assertEqual(summary['text'], 'Summary…')
        self.assertEqual(summary['detail'], 'time, tokens, tools')
        self.assertEqual([option['value'] for option in summary['options']],
                         ['time', 'tokens', 'tools', 'lines', 'words', 'files'])

    def test_native_queue_and_local_counts_are_independent_without_merging_ledger(self):
        self.resource['data']['agent']['queue'] = [{'preview': 'private native one'}, {'preview': 'private native two'}]
        self.agents.send_queue.admit(self.resource, 'private local composer', 'start')
        items = self.agents.bottom_rows(self.resource)
        queues = [row for row in items if row.get('id') == 'send-queue']
        self.assertEqual(len(queues), 1)
        combined = queues[0]
        self.assertEqual(combined['text'], 'Queue 3', 'sum independent entries, never correlate/deduplicate them')
        self.assertEqual(len([row for row in combined['children'] if row.get('id', '').startswith('native-item:')]), 2)
        self.assertEqual(len([row for row in combined['children'] if row.get('id', '').startswith('send:')]), 1)
        self.assertFalse(any(row.get('id') == 'send-native-queue' for row in items))
        self.assertEqual(len(self.agents.send_queue.records), 1)
        self.assertFalse(any(row.get('id') == 'queue' for row in items))

    def test_native_only_queue_remains_visible_and_unknown_is_never_zero(self):
        self.resource['data']['agent']['queue'] = [{'preview': 'private native one'}, {'preview': 'private native two'}]
        group = next(row for row in self.agents.bottom_rows(self.resource) if row.get('id') == 'send-queue')
        self.assertEqual(group['text'], 'Queue 2')
        self.assertTrue(group['expanded'])
        native = [row for row in group['children'] if row.get('id', '').startswith('native-item:')]
        self.assertEqual(len(native), 2)
        self.assertTrue(all(not row['expanded'] for row in native), 'each native occurrence starts collapsed')
        self.resource['data']['agent']['caps']['agent.queue'] = {'actions': ['list']}
        self.resource['data']['agent']['queue'] = None
        unknown = [row for row in self.agents.bottom_rows(self.resource) if row.get('id') == 'send-native-queue']
        self.assertEqual(len(unknown), 1)
        self.assertEqual(unknown[0]['text'], 'Queue unknown')
        self.assertEqual(unknown[0]['hint'], 'Queue not reported. See History.')
        self.assertIsNone(self.resource['data']['agent']['queue'])
        self.resource['data']['agent']['queue'] = []
        self.assertFalse(any(row.get('id') == 'send-native-queue' for row in self.agents.bottom_rows(self.resource)))

    def test_single_queued_item_has_one_plain_line_without_table_chrome(self):
        self.agents.send_queue.admit(self.resource, 'private readable preview', 'start', principal='owner')
        group = next(row for row in self.agents.bottom_rows(self.resource) if row.get('id') == 'send-queue')
        self.assertIn('child_table', group)
        self.assertFalse(any(row.get('table_header') for row in group['children']))
        row = next(row for row in group['children'] if row.get('id', '').startswith('send:'))
        self.assertEqual(row['columns'][1], 'you')
        self.assertTrue(row['text'].endswith('you: private readable preview'))
        self.assertEqual(row['badges'][0]['text'], 'sending')
        self.assertFalse(row['expanded'])

    def test_send_problems_are_one_status_per_condition_with_counts_and_no_replay(self):
        for stage in ('unknown', 'unknown', 'rejected', 'admitted'):
            record = self.agents.send_queue.admit(self.resource, 'private send fixture', 'start')
            self.agents.send_queue.update(record, stage)
        self.agents.publish_panel(self.resource)
        rows = self.core.live['agents-r2']['items']
        statuses = [row for row in rows if row.get('display_hint') == 'status']
        self.assertEqual([row['text'] for row in statuses], ['2 unconfirmed', '1 not sent', '1 with Pi'])
        for row in statuses:
            self.assertLessEqual(len(row['short']), 16)
            self.assertEqual(row['command'], 'agents.send_queue')
            self.assertFalse(row['expanded'])
            self.assertNotIn('requires', row, 'old clients must render this ordinary item inline')
            self.assertNotIn('essential', row)
            self.assertEqual(row['actions'][0]['style'], 'control')
        ids = [row['id'] for row in statuses]
        for record in self.agents.send_queue.records.values():
            self.agents.send_queue.update(record, 'inserted')
        self.agents.publish_panel(self.resource)
        current = [row for row in self.core.live['agents-r2']['items'] if row.get('display_hint') == 'status']
        self.assertEqual([row['text'] for row in current], ['4 with Pi'])
        self.assertFalse(any(row.get('icon') in ({'name': 'unconfirmed', 'text': '◌'},
                                                {'name': 'error', 'text': '✗'}) for row in current))
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))


if __name__ == '__main__':
    unittest.main()
