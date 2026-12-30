"""Agreed concise producer contract: fake public Core only, no runtime or renderer claims."""
import copy
import json
import unittest

import test_agent_pane as pane


def walk(rows):
    for row in rows:
        yield row
        yield from walk(row.get('children', []))


def badge(row):
    return next((b for b in row.get('badges', []) if b.get('priority') == 'status'), {})


class ConciseProducerContract(unittest.TestCase):
    setUp = pane.AgentPane.setUp
    feed = pane.AgentPane.feed
    make_v0 = pane.AgentPane.make_v0

    def target(self):
        return self.core.resources['r2']

    def admit(self, stage='recorded', text='concise contract message'):
        self.make_v0(queue=[])
        record = self.agents.send_queue.admit(self.target(), text, 'settle', principal='owner')
        if stage != 'recorded':
            self.agents.send_queue.update(record, stage)
        return record

    def local_row(self, record):
        rows = self.agents.send_queue.rows('r2', self.agents.modes(self.target()), owner='owner')
        return next(row for row in walk(rows) if row.get('id') == 'send:' + record.get('row_id', record['delivery']))

    def native_row(self, preview):
        rows = self.make_v0(queue=[{'mode': 'settle', 'preview': preview}])
        return next(row for row in walk(rows) if row.get('id', '').startswith('native-item:'))

    def test_recorded_send_is_one_collapsed_sending_row_with_protected_state_chip(self):
        record = self.admit()
        before = copy.deepcopy(record)
        row = self.local_row(record)
        self.assertEqual(row.get('icon'), {'name': 'sending', 'text': '◷'})
        self.assertEqual(badge(row).get('icon'), {'name': 'sending', 'text': '◷'})
        self.assertEqual(badge(row).get('text'), 'sending')
        self.assertFalse(row.get('expanded'))
        self.assertEqual(len(row.get('columns', [])), 3)
        self.assertEqual(record, before, 'wording cannot change delivery evidence')

    def test_interactive_send_row_and_its_one_details_control_are_not_passive_text(self):
        row = self.local_row(self.admit('rejected'))
        self.assertIn(row.get('type', 'item'), ('item',))
        self.assertTrue(any(a.get('command') == 'agents.send_edit' for a in row['actions']))
        controls = [r for r in row['children'] if any(a.get('text') == 'Details' for a in r.get('actions', []))]
        self.assertEqual(len(controls), 1)
        self.assertIn(controls[0].get('type', 'item'), ('item',))
        self.assertTrue(all(not r.get('actions') for r in row['children'] if r.get('type') == 'text'))

    def test_native_details_control_and_row_follow_the_same_item_grammar(self):
        row = self.native_row('private native body')
        self.assertIn(row.get('type', 'item'), ('item',))
        controls = [r for r in row['children'] if any(a.get('text') == 'Details' for a in r.get('actions', []))]
        self.assertEqual(len(controls), 1)
        self.assertIn(controls[0].get('type', 'item'), ('item',))
        self.assertTrue(all(not r.get('actions') for r in row['children'] if r.get('type') == 'text'))

    def test_legacy_action_fallbacks_keep_identical_queue_and_details_arguments(self):
        local = self.local_row(self.admit('rejected'))
        legacy = next(r for r in local['children'] if r.get('requires_absent') == ['actions'])
        self.assertEqual(legacy['chips'], local['actions'])
        for row in (local, self.native_row('native body')):
            control = next(r for r in row['children'] if r.get('actions'))
            self.assertEqual(control['requires'], ['actions'])
            self.assertEqual(control['fallback']['type'], 'chips')
            self.assertEqual(control['fallback']['chips'], control['actions'])
            self.assertEqual(control['fallback']['menu'], control['menu'])

    def test_explicit_message_details_retains_mode_and_edit_safety_without_default_paragraphs(self):
        record = self.admit('rejected')
        row = self.local_row(record)
        before = copy.deepcopy(record)
        detail = next(a for a in row['menu'] if a.get('label') == 'Details')
        result = self.core.handlers[detail['command']](detail['args'])
        text = str(self.core.live[result['client']['popup']['view']])
        self.assertIn('Send option:', text)
        self.assertIn('Edit opens this row; sending again may duplicate an earlier attempt.', text)
        self.assertNotIn('Edit opens', str(row.get('children', [])))
        self.assertEqual(record, before)

    def test_dispatched_is_info_sending_not_native_waiting(self):
        row = self.local_row(self.admit('dispatched'))
        self.assertEqual(badge(row).get('text'), 'sending')
        self.assertEqual(row.get('icon_style'), 'info')
        self.assertNotIn('waiting', row.get('text', '').lower())

    def test_unlinked_positive_receipts_stay_in_neutral_summary_until_exact_echo(self):
        for stage in ('inserted', 'read', 'completed'):
            with self.subTest(stage=stage):
                self.agents.send_queue.records.clear()
                record = self.admit(stage)
                before = copy.deepcopy(record)
                rows = self.agents.send_queue.status_rows('r2')
                self.assertEqual([r['text'] for r in rows], ['1 with Pi'])
                self.assertEqual(record, before)
                record['echoed'] = True
                self.assertEqual(self.agents.send_queue.status_rows('r2'), [])

    def test_positive_handoff_report_says_with_pi_never_read_or_done(self):
        record = self.admit('queued')
        self.agents.send_queue.note_outcome(record, 'accepted')
        row = self.local_row(record)
        self.assertEqual(badge(row).get('text'), 'with Pi')
        self.assertEqual(row.get('icon'), {'name': 'sending', 'text': '◷'})
        self.assertNotIn('accepted', row.get('text', '').lower())
        self.assertNotEqual(row.get('icon'), {'name': 'done', 'text': '✓'})

    def test_unknown_remains_unconfirmed_without_nested_diagnostic_trees(self):
        row = self.local_row(self.admit('unknown'))
        self.assertEqual(badge(row).get('text'), 'unconfirmed')
        self.assertEqual(row.get('icon'), {'name': 'unconfirmed', 'text': '◌'})
        self.assertFalse(any(r.get('children') for r in row.get('children', [])), 'one body, Details is a popup action')
        self.assertTrue(any(a.get('text') == 'Details' for r in [row, *row.get('children', [])] for a in r.get('actions', [])))

    def test_accepted_stack_count_is_with_pi_not_guessed_waiting(self):
        record = self.admit('queued')
        self.agents.send_queue.note_outcome(record, 'accepted')
        rows = self.agents.send_queue.status_rows('r2')
        self.assertTrue(any('1 with Pi' in (r.get('short', '') + r.get('text', '')) for r in rows))
        self.assertFalse(any('waiting' in str(r) for r in rows))

    def test_aggregate_native_queue_cannot_upgrade_an_unknown_send(self):
        record = self.admit('unknown', text='a distinct unresolved send')
        self.make_v0(queue=[{'mode': 'settle', 'preview': 'unrelated native occurrence'}] * 3, state='running')
        before = copy.deepcopy(record)
        rows = self.agents.send_queue.status_rows('r2')
        self.assertTrue(any(r.get('style') == 'warn' for r in rows))
        self.assertFalse(any('waiting' in str(r) for r in rows))
        self.assertEqual(record, before)
        self.assertEqual(record['stage'], 'unknown')

    def test_claimed_native_sender_uses_plain_hint_cell_and_marked_fallback(self):
        row = self.native_row('Message from alice\nhello')
        self.assertIn('alice?', row.get('text', ''))
        self.assertEqual(row.get('columns', [None, None])[1], 'alice')
        hints = row.get('column_hints', [])
        self.assertEqual(sum(isinstance(h, str) and bool(h) for h in hints), 1)
        self.assertNotIn('earlier', row.get('text', ''))
        self.assertFalse(row.get('expanded'))

    def test_unmatched_native_sender_is_not_this_pane(self):
        row = self.native_row('hello without a sender preface')
        self.assertIn('unknown sender?', row.get('text', ''))
        self.assertNotIn('From this pane', row.get('text', ''))
        self.assertEqual(row.get('icon'), {'name': 'queued', 'text': '⋯'})
        self.assertEqual(badge(row).get('text'), 'after turn')

    def test_queue_overlap_header_has_one_count_and_history_hint_only(self):
        self.make_v0(queue=[])
        for n in range(3):
            record = self.agents.send_queue.admit(self.target(), 'earlier local ' + str(n), 'settle', principal='owner')
            self.agents.send_queue.note_outcome(record, 'accepted')
            self.agents.send_queue.update(record, 'queued')
        rows = self.make_v0(queue=[{'mode': 'settle', 'preview': 'native a'}, {'mode': 'settle', 'preview': 'native b'}])
        header = next(r for r in walk(rows) if r.get('id') == 'send-queue')
        self.assertEqual(header['text'], 'Queue 2')
        self.assertEqual(header.get('hint'), 'Some may repeat your earlier sends.')
        self.assertFalse(any('sent earlier' in r.get('text', '') for r in rows))

    def test_unknown_queue_has_short_history_hint_never_a_retention_promise(self):
        self.admit('dispatched')
        rows = self.make_v0(queue=None, state='running')
        headers = [r for r in walk(rows) if r.get('text') == 'Queue unknown']
        self.assertTrue(headers, 'unknown observation is not an empty queue')
        self.assertEqual(headers[0].get('hint'), 'Queue not reported. See History.')
        self.assertNotIn('nothing lost', str(rows).lower())
        self.assertNotIn('every send stays', str(rows).lower())

    def test_global_testing_off_hides_typed_testing_status_without_erasing_its_entity(self):
        self.make_v0(queue=[])
        self.core.entries['extension/test-unit'] = {'version': 1, 'value': {'enabled': False}}
        value = {'position': 1, 'text': 'testing status retained for Details',
                 'vqro_status': {'id': 'testing', 'state': 'unavailable'}}
        self.feed(pane.snapshot({('notice', 'testing-source'): value}))
        self.assertFalse(any(r.get('id') == 'agents:r2:testing' for r in walk(self.core.live['agents-r2']['items'])))
        self.assertIn(('notice', 'testing-source'), self.agents.conversations['r2'].view.entities)

    def test_row_identity_survives_a_stage_change(self):
        record = self.admit()
        first = self.local_row(record)['id']
        self.agents.send_queue.update(record, 'dispatched')
        self.assertEqual(self.local_row(record)['id'], first)


class ConciseSenderContract(unittest.TestCase):
    def render(self, origin=None, quoted=None):
        resources = {'r2': {'name': 'Pi', 'kind': 'agent'},
                     'r7': {'name': 'reviewer', 'kind': 'agent', 'principal': 'p:reviewer'}}
        names = pane.agent_transcript.Names(resources, 'r2', owner='p:owner')
        value = {'position': 1, 'role': 'user', 'final': True, 'content': [{'type': 'text', 'text': 'body stays complete'}]}
        if origin is not None:
            value['origin'] = origin
        if quoted is not None:
            value['quoted'] = {'label': quoted}
        return pane.agent_transcript.rows({('message', 'sender-fixture'): (1, value)}, names, 'all_retained')

    def test_matched_message_has_display_only_verification_and_no_default_sender_details_row(self):
        rows = self.render({'kind': 'agent', 'principal': 'p:reviewer'})
        messages = [r for r in walk(rows) if r.get('type') == 'message']
        self.assertTrue(messages)
        self.assertEqual(messages[0].get('sender'), {'verification': 'matched'})
        self.assertFalse(any(r.get('text') == 'Sender details' for r in walk(rows)))
        self.assertNotIn('"principal"', str([r.get('text') for r in walk(rows)]))

    def test_unknown_message_has_one_literal_marker_and_dim_verification_not_a_guessed_you(self):
        rows = self.render({'kind': 'human', 'principal': 'undeclared'})
        messages = [r for r in walk(rows) if r.get('type') == 'message']
        self.assertTrue(messages)
        self.assertIn('unknown sender?', messages[0].get('title', ''))
        self.assertEqual(messages[0].get('sender'), {'verification': 'unknown'})
        self.assertNotIn('hint', messages[0], 'message headers have literal marks, not a second generated marker')

    def test_quoted_claim_keeps_matched_outer_sender_and_one_question_mark(self):
        rows = self.render({'kind': 'agent', 'principal': 'p:reviewer'}, quoted='alice')
        message = next(r for r in walk(rows) if r.get('type') == 'message')
        self.assertEqual(message.get('sender'), {'verification': 'matched'})
        self.assertIn('quoting alice?', message.get('title', ''))
        self.assertEqual(message.get('title', '').count('?'), 1)
        self.assertNotIn('hint', message)


class SenderDetailsFallbackContract(unittest.TestCase):
    def test_originless_message_keeps_one_copy_details_action_and_recording_fact(self):
        transcript = pane.agent_transcript
        value = {'position': 1, 'role': 'user', 'final': True,
                 'content': [{'type': 'text', 'text': 'unattributed body stays complete'}]}
        original = json.loads(json.dumps(value))
        names = transcript.Names({'r2': {'name': 'Pi'}}, 'r2')
        root = transcript.rows({('message', 'originless'): (1, value)}, names)[0]
        fallback = next(row for row in root['fallback'] if row.get('id') == 'm:originless')
        for row in (root, fallback):
            actions = [a for a in row.get('menu', []) if a.get('label') == 'Copy details']
            self.assertEqual(len(actions), 1)
            self.assertEqual(actions[0]['command'], 'client.copy')
            self.assertEqual(json.loads(actions[0]['args']['text']), {'sender_status': 'Sender not recorded'})
            self.assertEqual(row['copy'], 'unattributed body stays complete')
            self.assertNotIn('Sender not recorded', row['text'])
            self.assertNotIn('hint', row)
        self.assertEqual(value, original, 'provenance fallback never rewrites native material')

    def test_copy_details_preserves_exact_metadata_on_message_and_plain_fallback(self):
        transcript = pane.agent_transcript
        origin = {'principal': 'p:unbound', 'actor': 'extension:agents', 'extra': 'name\u202eclaim'}
        value = {'position': 1, 'role': 'user', 'final': True, 'origin': origin,
                 'content': [{'type': 'text', 'text': 'private sender body'}]}
        names = transcript.Names({'r2': {'name': 'Pi'}}, 'r2')
        root = transcript.rows({('message', 'sender-menu'): (1, value)}, names)[0]
        fallback = next(row for row in root.get('fallback', []) if row.get('id') == 'm:sender-menu')
        for row in (root, fallback):
            actions = [a for a in row.get('menu', []) if a.get('label') == 'Copy details']
            self.assertEqual(len(actions), 1)
            self.assertEqual(actions[0]['command'], 'client.copy')
            self.assertEqual(json.loads(actions[0]['args']['text'])['origin'], origin)
            self.assertNotIn('\u202e', actions[0]['args']['text'])
        self.assertNotIn('Sender details', root['text'])


class ConciseSendOptionContract(unittest.TestCase):
    setUp = pane.AgentPane.setUp
    feed = pane.AgentPane.feed
    make_v0 = pane.AgentPane.make_v0

    def picker(self, modes):
        self.make_v0(queue=[])
        resource = self.core.resources['r2']
        resource['data']['agent']['caps']['agent.send']['modes'] = copy.deepcopy(modes)
        before = copy.deepcopy(resource)
        native = [call for call in self.core.calls if call[0] == 'resource.invoke']
        self.agents.publish_panel(resource)
        composer = next(row for row in self.core.live['agents-r2']['items'] if row.get('type') == 'composer')
        self.assertEqual(resource, before, 'presentation cannot rewrite native delivery declarations')
        self.assertEqual([call for call in self.core.calls if call[0] == 'resource.invoke'], native)
        self.assertEqual(composer['args']['resource'], 'r2')
        self.assertEqual(composer['controls'][0]['text'], 'Send option')
        return composer['controls'][0]

    def test_real_published_picker_uses_short_labels_and_per_option_hints_without_paragraph(self):
        picker = self.picker({'start': {}, 'boundary': {}, 'settle': {}})
        options = {option['value']: option for option in picker['options']}
        self.assertEqual(options, {
            'auto': {'label': 'Auto', 'value': 'auto', 'hint': 'now, or after current work'},
            'boundary': {'label': 'Steer', 'value': 'boundary', 'hint': 'timing not reported'},
            'settle': {'label': 'Queue', 'value': 'settle', 'hint': 'timing not reported'},
        })
        self.assertNotIn('options_description', picker)

    def test_known_and_future_timing_only_change_bounded_lowercase_option_hints(self):
        for mode, point, expected in (
                ('boundary', 'after_tool_calls', 'after current tool calls'),
                ('settle', 'would_stop', "when it's about to stop"),
                ('settle', 'settled', 'after current work finishes'),
                ('boundary', 'future', 'timing not reported'),
                ('settle', 'future', 'timing not reported')):
            with self.subTest(mode=mode, point=point):
                picker = self.picker({'start': {}, mode: {'point': point, 'idle': 'start'}})
                option = next(option for option in picker['options'] if option['value'] == mode)
                self.assertEqual(option.get('hint'), expected)
                self.assertEqual(option['label'], {'boundary': 'Steer', 'settle': 'Queue'}[mode])
                self.assertLessEqual(len(option['hint'].split()), 6)
                self.assertEqual(option['hint'], option['hint'].lower())
                self.assertNotIn('options_description', picker)

    def test_declared_nondefault_idle_behavior_is_hint_only_and_never_inferred(self):
        for idle, expected in (('reject', 'not sent if idle'), ('park', 'if idle, waits for work'),
                               ('future', 'timing not reported')):
            with self.subTest(idle=idle):
                picker = self.picker({'start': {}, 'settle': {'point': 'future', 'idle': idle}})
                option = next(option for option in picker['options'] if option['value'] == 'settle')
                self.assertEqual(option, {'label': 'Queue', 'value': 'settle', 'hint': expected})
                self.assertLessEqual(len(option['hint'].split()), 6)


class DryRenderProducerContract(unittest.TestCase):
    setUp = ConciseProducerContract.setUp
    make_v0 = ConciseProducerContract.make_v0
    feed = ConciseProducerContract.feed
    target = ConciseProducerContract.target
    admit = ConciseProducerContract.admit
    local_row = ConciseProducerContract.local_row
    native_row = ConciseProducerContract.native_row

    def test_local_and_native_rows_and_badges_use_named_icon_objects(self):
        row = self.local_row(self.admit('unknown'))
        expected = {'name': 'unconfirmed', 'text': '◌'}
        self.assertEqual(row['icon'], expected)
        self.assertEqual(badge(row)['icon'], expected)
        native = self.native_row('Native queued follow-up')
        self.assertEqual(native['icon'], {'name': 'queued', 'text': '⋯'})
        self.assertEqual(badge(native)['icon'], native['icon'])
        self.assertEqual(self.agents.send_queue.status_rows('r2')[0]['icon'], expected)

    def test_unconfirmed_actions_stay_in_open_body_and_menu_with_exact_arguments(self):
        record = self.admit('unknown')
        before = copy.deepcopy(record)
        row = self.local_row(record)
        self.assertEqual(row['actions'], [])
        self.assertFalse(row['expanded'])
        body = [child for child in row['children'] if child.get('type') == 'chips'
                and child.get('requires_absent') != ['actions']]
        self.assertEqual(len(body), 1)
        self.assertEqual({action['text'] for action in body[0]['chips']}, {'Send again…', 'Edit', 'Dismiss'})
        menu = {action['text']: action for action in row['menu'] if action.get('text') in {'Send again…', 'Edit', 'Dismiss'}}
        for action in body[0]['chips']:
            self.assertEqual(action['command'], menu[action['text']]['command'])
            self.assertEqual(action['args'], menu[action['text']]['args'])
        self.assertEqual(record, before, 'moving UI actions adds no retry or edit authority')

    def test_failed_row_keeps_existing_inline_actions(self):
        row = self.local_row(self.admit('rejected'))
        self.assertTrue(row['actions'])
        self.assertTrue(any(action['command'] == 'agents.send_edit' for action in row['actions']))
        self.assertTrue(any(action['command'] == 'agents.send_retry' for action in row['actions']))
        self.assertFalse(row['expanded'])

    def test_paused_card_has_named_icon_without_changing_its_recovery_actions(self):
        import test_agent_restore_recovery_card as recovery
        case = recovery.RecoveryCard(); case.setUp(); self.addCleanup(case.doCleanups)
        card = case.policy.card(case.view, case.record, 'Native resume was not confirmed')
        self.assertEqual(card['items'][0]['icon'], {'name': 'paused', 'text': '‖'})
        self.assertTrue(card['data']['paused'])
        self.assertTrue(any(action['command'] == 'agent-restore.close'
                            for action in card['items'][0]['actions']))
        self.assertFalse(case.launches)
        self.assertFalse(case.invokes)


class DryRestartProducerContract(unittest.TestCase):
    def test_done_headline_is_short_and_no_replay_disclosure_remains_in_details(self):
        import test_agent_restart as fixture
        case = fixture.Bulk(); case.setUp(); self.addCleanup(case.doCleanups)
        plan = case.flow.prepare({'resource': 'r1'})
        case.flow.confirm({'job': plan['job']})
        panel = case.ext.live['agents-restart-report']
        self.assertEqual(panel['items'][0]['text'], '✓ Restarted · same conversation')
        details = next(row for row in panel['items'] if row.get('text') == 'Details')
        self.assertFalse(details['expanded'])
        self.assertIn('nothing re-sent', str(details['children']))
        self.assertEqual(case.executed, ['r1'])

    def test_stale_chip_is_short_and_fix_preserves_existing_guarded_command_arguments(self):
        import test_pi_restart_aliases as fixture
        from agent_restart import AgentRestarts
        case = fixture.RestartAliases(); self.addCleanup(case.doCleanups)
        native = case.case(); original = native.ext.apply
        def concurrent(ops, note, **kwargs):
            if note.startswith('pi: exact-session restart'):
                native.ext.entries['view/late'] = copy.deepcopy(native.ext.entries['view/alias'])
                native.ext.entries['layout/late'] = {'version': 1, 'value': {'view': 'late'}}
            return original(ops, note, **kwargs)
        native.ext.apply = concurrent
        result = native.execute(native.prepare()['ticket'])
        driver = AgentRestarts(native.ext, asynchronous=False)
        driver.jobs['race'] = {'job': 'race', 'state': 'confirmed', 'agents': [dict(result, label='Original')]}
        before = copy.deepcopy(native.ext.entries)
        row = driver.pane_warning('new')[0]
        self.assertEqual(row['text'], '1 stale pane')
        self.assertEqual(row['short'], row['text'])
        self.assertFalse(row['expanded'])
        fix = row['actions'][0]
        self.assertEqual(fix['text'], 'Fix')
        self.assertEqual(fix['command'], row['children'][0]['command'])
        self.assertEqual(fix['args'], row['children'][0]['args'])
        self.assertIn('other pane still shows the old agent', str(row['children']))
        self.assertEqual(native.ext.entries, before, 'reading the status cannot repair or retarget a pane')


class ConciseStartupPopupPaging(unittest.TestCase):
    setUp = pane.AgentPane.setUp
    feed = pane.AgentPane.feed

    def test_every_validated_entry_remains_reachable_in_the_one_details_popup(self):
        value = {'runtime': {'name': 'Pi'}, 'incomplete': ['skills'], 'skills': [
            {'name': f'skill{i}', 'path': f'/skills/{i}', 'description': 'x' * 20} for i in range(100)]}
        self.core.providers['items']['capabilities']['items.stream']['entity_bytes'] = 1024 * 1024
        self.core.resources['r2']['data']['agent'] = {'epoch': 'e1'}
        self.agents.refresh_history({'resource': 'r2', 'selected_resource': 'r2'})
        self.agents.flush_conversations()
        self.assertEqual(self.agents.conversations['r2'].view.max_entity_bytes, 1024 * 1024)
        wire = pane.snapshot({('startup', 'current'): value})
        for offset in range(0, len(wire), 4096):
            self.feed(wire[offset:offset + 4096])
        self.assertIn(('startup', 'current'), self.agents.conversations['r2'].view.entities,
                      'the fixture must first retain its actual startup evidence')
        # Exercise existing declared aggregate capacity with individually bounded records;
        # no shared framing/viewer limit changes. These are valid JSON-pointer appends.
        for i in range(100):
            self.feed(pane.line({'op': 'append', 'seq': i + 1, 'kind': 'startup', 'id': 'current',
                                 'base': i + 1, 'rev': i + 2, 'field': f'/skills/{i}/path',
                                 'text': '/' + 'p' * 3000}))
        retained = self.agents.conversations['r2'].view.entities[('startup', 'current')][1]
        self.assertEqual(retained['skills'][-1]['path'], '/skills/99/' + 'p' * 3000)
        self.core.calls.clear()
        before = copy.deepcopy(self.agents.send_queue.records)
        popup = self.agents.startup({'resource': 'r2', 'selected_resource': 'r2', 'category': 'skills'})
        target = popup['client']['popup']['view']
        previous = next((a for a in self.core.live[target].get('toolbar', [])
                         if a.get('args', {}).get('direction') == 'prev'), None)
        if previous is not None:
            saved = copy.deepcopy(self.agents.table_pages[('r2', target)][1].state)
            with self.assertRaises(pane.VqroError):
                self.core.handlers[previous['command']](dict(previous['args'], view=target + '-wrong'))
            self.assertEqual(self.agents.table_pages[('r2', target)][1].state, saved)
        seen, pages = set(), 0
        for _ in range(200):
            content = self.core.live[target]
            self.assertLessEqual(len(json.dumps(content, ensure_ascii=False).encode()), pane.agent_transcript.BUDGET)
            seen.update(row['copy'] for row in content['items'] if row.get('copy', '').startswith('/skills/'))
            previous = next((a for a in content.get('toolbar', []) if a.get('args', {}).get('direction') == 'prev'), None)
            if previous is None:
                break
            self.core.handlers[previous['command']](previous['args'])
            pages += 1
        self.assertEqual(seen, {f'/skills/{i}/' + 'p' * 3000 for i in range(100)})
        self.assertGreater(pages, 0, 'the fixture must exercise actual popup navigation, not just a fitting single page')
        self.assertEqual(self.agents.send_queue.records, before)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))


class ConciseToolViewContract(unittest.TestCase):
    def tool(self):
        transcript = pane.agent_transcript
        value = {'position': 1, 'title': 'bash', 'status': 'completed',
                 'input': {'command': 'printf TOOL_MAIN_ARGUMENT'},
                 'content': [{'type': 'text', 'text': 'TOOL_BODY_OUTPUT\nsecond line'}]}
        names = transcript.Names({'r2': {'name': 'Pi', 'data': {'agent': {'epoch': 'e1'}}}}, 'r2')
        rows = transcript.rows({('tool', 'tool-view'): (1, value)}, names, 'all_retained',
                               transcript.view_settings({'tools': 'show'}), presentation=True, epoch='e1')
        return next(row for row in walk(rows) if row.get('id') == 't:tool-view')

    def test_tool_view_uses_ordinary_item_with_identical_fenced_menu_args(self):
        row = self.tool()
        self.assertIn(row.get('type', 'item'), ('item',))
        action = next(a for a in row.get('actions', []) if a.get('text') == 'View')
        menu = next(a for a in row.get('menu', []) if a.get('label') == 'View')
        expected = {'resource': 'r2', 'selected_resource': 'r2', 'tool': 'tool-view', 'epoch': 'e1'}
        self.assertEqual(action['command'], 'agents.tool_output')
        self.assertEqual(action['args'], expected)
        self.assertEqual((menu['command'], menu['args']), (action['command'], action['args']))

    def test_tool_show_preserves_wrapping_only_in_closed_openable_body(self):
        row = self.tool()
        self.assertNotIn('TOOL_BODY_OUTPUT', row['text'])
        self.assertNotIn('\n', row['text'])
        self.assertFalse(row.get('expanded'))
        self.assertTrue(any(child.get('wrap') is True and 'TOOL_BODY_OUTPUT' in child.get('text', '')
                            for child in walk(row.get('children', []))))
        self.assertTrue(any('printf TOOL_MAIN_ARGUMENT' in child.get('text', '')
                            for child in walk(row.get('children', []))))


class ConciseCompactionContract(unittest.TestCase):
    setUp = pane.AgentPane.setUp
    feed = pane.AgentPane.feed
    make_v0 = pane.AgentPane.make_v0

    def start(self):
        self.make_v0(queue=[], state='running', usage={'context': {'window': 10000}})
        r = self.core.resources['r2']
        record = self.agents.send_queue.admit(r, '/compact', 'admit', principal='owner')
        self.agents.send_queue.set_operation(record, 'compact-operation')
        return r, record

    def control(self, **fields):
        return {'command': 'compact', 'source_epoch': 'e1', **fields}

    def test_current_typed_compaction_changes_activity_and_frame_not_the_queue(self):
        r, record = self.start()
        value = {'position': 1, 'text': 'Compacting', 'display_hint': 'status',
                 'native': {'kind': 'compaction', 'type': 'compaction_start', 'reason': 'manual'}}
        self.feed(pane.snapshot({('notice', 'native-compaction'): value,
                                 ('_control', 'compact-operation'): self.control(phase='running')}))
        self.assertIn('Compacting', self.agents.frame(r)['title_right'])
        rows = self.core.live['agents-r2']['items']
        self.assertTrue(any(x.get('text') == 'Compacting' for x in walk(rows)))
        queue = next((x for x in walk(rows) if x.get('id') == 'send-queue'), {})
        self.assertFalse(any(x.get('id') == 'send:' + record['delivery'] for x in walk(queue.get('children', []))))
        self.assertFalse(queue, '/compact alone must not leave an empty Queue 0 wrapper')

    def test_historical_typed_start_cannot_claim_current_compaction(self):
        r, _record = self.start()
        value = {'position': 1, 'text': 'Compacting', 'display_hint': 'status', 'historical': True,
                 'native': {'kind': 'compaction', 'type': 'compaction_start', 'reason': 'manual'}}
        self.feed(pane.snapshot({('notice', 'native-compaction'): value}))
        self.assertNotIn('Compacting', self.agents.frame(r)['title_right'])

    def test_old_command_phase_alone_cannot_claim_current_compaction(self):
        r, _record = self.start()
        self.feed(pane.snapshot({('_control', 'compact-operation'): self.control(phase='running')}))
        self.assertNotIn('Compacting', self.agents.frame(r)['title_right'])

    def test_unlinked_native_end_withdraws_an_older_owned_command_estimate(self):
        r, _record = self.start()
        control = self.control(native_success=True, native={'result': {
            'summary': 'reported summary', 'firstKeptEntryId': 'entry', 'tokensBefore': 1000,
            'estimatedTokensAfter': 200}})
        self.feed(pane.snapshot({('_control', 'compact-operation'): control}))
        self.assertEqual(self.agents.compaction_presentation(r)['after'], 200)
        notice = {'text': 'Compacted', 'display_hint': 'status',
                  'native': {'kind': 'compaction', 'type': 'auto_compaction_end', 'aborted': False}}
        self.feed(pane.snapshot({('_control', 'compact-operation'): control, ('notice', 'native-compaction'): notice}))
        self.assertIsNone(self.agents.compaction_presentation(r)['after'],
                          'an unlinked current native end cannot revive an older owned-command estimate')

    def test_reported_after_estimate_is_shared_by_done_line_and_footer_until_real_usage(self):
        r, record = self.start()
        result = {'summary': 'reported summary', 'firstKeptEntryId': 'entry', 'tokensBefore': 1000,
                  'estimatedTokensAfter': 200}
        self.feed(pane.snapshot({('_control', 'compact-operation'): self.control(native_success=True, native={'result': result})}))
        panel = self.agents.panel(r)
        done = [x for x in walk(panel['items']) if x.get('id') == 'send:' + record['delivery']]
        self.assertEqual(len(done), 1)
        self.assertIn('Compacted', done[0].get('text', ''))
        self.assertIn('~200', done[0].get('text', ''))
        self.assertTrue(any(a.get('label') == 'Details' for a in done[0].get('menu', [])),
                        'the one Details action remains reachable when narrow clients hide inline actions')
        self.assertTrue(any('ctx ~200' in x.get('text', '') for x in walk(panel['items'])))
        r['data']['agent']['usage'] = {'context': {'used': 321, 'window': 10000}}
        panel = self.agents.panel(r)
        self.assertFalse(any('ctx ~200' in x.get('text', '') for x in walk(panel['items'])))
        self.assertTrue(any('321' in x.get('text', '') and 'ctx ' in x.get('text', '') for x in walk(panel['items'])))


class ConciseStartupContract(unittest.TestCase):
    def test_first_hidden_system_block_is_counted_once_when_its_heading_is_created(self):
        import test_agent_retry_notes as notes
        case = notes.RetryNotes(); case.setUp()
        rows = case.render([('a', notes.retry(1)), ('b', notes.retry(2))], system='hide')
        self.assertEqual([badge['text'] for row in rows for badge in row.get('badges', [])], ['2 hidden'])

    def test_reported_actual_context_without_window_still_replaces_compaction_estimate(self):
        footer = pane.agent_transcript.facts_footer({'usage': {'context': {'used': 321}}}, 'Pi', 200)
        self.assertIn('ctx 321', footer['text'])
        self.assertNotIn('~200', footer['text'])

    def test_startup_is_one_identity_row_with_existing_inventory_actions(self):
        import test_agent_startup_compact as startup
        rows = pane.agent_transcript.startup_rows(copy.deepcopy(startup.FACTS), resource='r2')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], 'startup:identity')
        self.assertIn('Pi 1.5.2', rows[0]['text'])
        categories = {a.get('args', {}).get('category') for a in rows[0].get('menu', [])}
        self.assertTrue({'skills', 'commands', 'extensions'} <= categories)
        self.assertFalse(rows[0].get('children'))

    def test_hidden_counts_are_not_a_standalone_explanatory_row(self):
        names = pane.agent_transcript.Names({'r2': {'name': 'Pi'}}, 'r2')
        rows = pane.agent_transcript.rows({k: (1, copy.deepcopy(v)) for k, v in pane.CONVERSATION.items()}, names,
                                          'all_retained', pane.agent_transcript.view_settings({'thinking': 'hide'}))
        self.assertFalse(any(r.get('text', '').startswith('· hidden:') for r in walk(rows)))


class ConciseFailureContract(unittest.TestCase):
    def test_native_failed_turn_reason_is_on_its_row_even_without_reply_text(self):
        names = pane.agent_transcript.Names({'r2': {'name': 'Pi', 'data': {'agent': {
            'state': 'idle', 'lifecycle': 'live'}}}}, 'r2')
        value = {'position': 1, 'role': 'assistant', 'final': True, 'content': [],
                 'native': {'stopReason': 'error', 'errorMessage': 'refused by provider'}}
        rows = pane.agent_transcript.rows({('message', 'failed-turn'): (1, value)}, names, 'all_retained')
        failures = [r for r in walk(rows) if 'turn failed' in r.get('text', '')]
        self.assertEqual(len(failures), 1)
        self.assertIn('refused by provider', failures[0]['text'])
        self.assertEqual(failures[0].get('icon'), {'name': 'error', 'text': '✗'})
        self.assertFalse(failures[0].get('expanded'))


class ConciseRestoreContract(unittest.TestCase):
    def fixture(self):
        import test_agent_restore_recovery_card as recovery
        case = recovery.RecoveryCard()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_paused_card_has_one_fact_line_and_one_details_action_not_paragraphs(self):
        case = self.fixture()
        card = case.policy.card(case.view, case.record, 'Native resume was not confirmed')
        self.assertEqual(card.get('data', {}).get('paused'), True)
        self.assertLessEqual(len(card['items']), 4)
        self.assertEqual(card['items'][0].get('text'), 'After vqro restarted')
        self.assertTrue(any('Saved' in r.get('text', '') for r in card['items']))
        self.assertTrue(any(a.get('text') == 'Details' for r in card['items'] for a in r.get('actions', [])))
        self.assertFalse(any(r.get('expanded') for r in card['items']))
        self.assertTrue(all(r.get('type', 'item') == 'item' for r in card['items'] if r.get('actions')),
                        'Unpause/Close/Details must be visible through the ordinary item action path')

    def test_legacy_restore_control_fallbacks_keep_identical_arguments(self):
        case = self.fixture()
        card = case.policy.card(case.view, case.record, 'Native resume was not confirmed')
        for row in card['items']:
            if row.get('actions'):
                self.assertEqual(row['requires'], ['actions'])
                self.assertEqual(row['fallback']['type'], 'chips')
                self.assertEqual(row['fallback']['chips'], row['actions'])
                self.assertEqual(row['fallback']['menu'], row['menu'])

    def test_restore_strip_keeps_testing_diagnostics_out_of_default_text(self):
        case = self.fixture()
        rows = case.policy.notice_items(case.view, {'linked': False})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['text'], 'Restored after restart')
        self.assertEqual(rows[0].get('hint'), 'Subagents unpause separately.')
        self.assertTrue(rows[0].get('chips'))
        self.assertTrue(all('hint' not in chip for chip in rows[0]['chips']),
                        'relay-172 clients draw only the chips row hint, not chips[i].hint')
        self.assertNotIn('testing', rows[0]['text'].lower())

    def test_global_testing_off_keeps_report_fact_without_a_pane_testing_notice(self):
        import test_pi_restart as restart
        case = restart.Restart()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.ext.entries['extension/test-unit']['value']['enabled'] = False
        prepared = case.prepare()
        result = case.execute(prepared['ticket'])
        self.assertIn('Testing is off; hooks not restored', result['notice'])
        notices = case.ext.value('view/pane').get('agent_notice') or []
        self.assertFalse(any(r.get('id') == 'agents-restart-testing' for r in notices))


if __name__ == '__main__':
    unittest.main()
