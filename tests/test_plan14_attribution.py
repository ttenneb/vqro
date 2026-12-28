"""Display-only own-send attribution: full mutual uniqueness, never delivery authority."""
import copy
import unittest

import test_agent_pane as pane


def walk(rows):
    for row in rows:
        yield row
        yield from walk(row.get('children', []))


class TranscriptAttribution(unittest.TestCase):
    setUp = pane.AgentPane.setUp
    feed = pane.AgentPane.feed
    make_v0 = pane.AgentPane.make_v0

    def prepare(self):
        self.make_v0(queue=[], session={'id': 's-plan14'})
        self.resource = self.core.resources['r2']
        self.resource['status'] = {'app': 'pi'}
        self.resource['data']['agent']['caps']['agent.send']['origin'] = [
            {'as': 'attributed_user', 'role': 'user', 'frame': 'sender_header'}]

    def send(self, text, at=100000, principal='owner'):
        record = self.agents.send_queue.admit(self.resource, text, 'settle', principal=principal)
        self.agents.send_queue.update(record, 'dispatched')
        record['dispatched_ms'] = at
        self.agents.send_queue.update(record, 'queued')
        return record

    def message(self, text, at=110000, **extra):
        return {'position': 1, 'role': 'user', 'final': True, 'at_ms': at,
                'origin': {'kind': 'participant', 'principal': 'undeclared'},
                'content': pane.text(text), **extra}

    def show(self, entities):
        self.feed(pane.snapshot(entities))
        canonical = copy.deepcopy(self.agents.conversations['r2'].view.entities)
        ledger = copy.deepcopy(self.agents.send_queue.records)
        self.core.calls.clear()
        self.agents.publish_panel(self.resource)
        self.assertEqual(self.agents.conversations['r2'].view.entities, canonical)
        self.assertEqual(self.agents.send_queue.records, ledger)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        return self.core.live['agents-r2']['items']

    def header(self, rows, eid='m1'):
        row = next(row for row in walk(rows) if row.get('id') == 'm:' + eid)
        return row.get('title', row.get('text', ''))

    def assert_quiet(self, rows, eid='m1'):
        caption = self.header(rows, eid)
        self.assertFalse(caption.startswith('· '), caption)
        self.assertNotIn('You', caption)
        self.assertNotIn('unknown sender', caption)

    def test_originless_caption_is_quiet_time_only_with_explanation_in_details(self):
        self.prepare()
        value = self.message('unattributed native text')
        value.pop('origin')
        rows = self.show({('message', 'm1'): value})
        self.assertEqual(self.header(rows), pane.agent_transcript.when(value['at_ms']))
        row = next(row for row in rows if row.get('id') == 'm:m1')
        self.assertEqual(row['style'], 'you', 'ordinary user-turn styling, not a warning')
        details = next(row for row in rows if row.get('id') == 'sender:m1')
        self.assertFalse(details['expanded'])
        self.assertIn('Sender not recorded (typed in the Pi pane or from before vqro recorded senders).',
                      [child.get('text') for child in walk(details['children'])])

    def test_time_only_publication_matches_shared_render_fixture(self):
        import json
        from pathlib import Path
        from agent_view_fixture import quiet_time_caption
        fixture = Path(__file__).parent / 'fixtures/client/agent-quiet-time.json'
        self.assertEqual(quiet_time_caption(), json.loads(fixture.read_text()))

    def test_originless_unknown_runtime_details_never_guess_pi(self):
        self.prepare()
        self.resource.pop('status')
        value = self.message('native text')
        value.pop('origin')
        rows = self.show({('message', 'm1'): value})
        details = next(row for row in rows if row.get('id') == 'sender:m1')
        self.assertIn('Sender not recorded (typed in the agent pane or from before vqro recorded senders).',
                      [child.get('text') for child in walk(details['children'])])

    def test_originless_without_reported_time_never_invents_a_caption(self):
        self.prepare()
        value = self.message('old history', at=None)
        value.pop('origin')
        rows = self.show({('message', 'm1'): value})
        self.assertEqual(self.header(rows), '')

    def test_exact_delivery_supplies_real_sender_without_changing_native_origin(self):
        self.prepare()
        record = self.send('own complete message')
        value = self.message(record['text'], delivery=record['delivery'])
        rows = self.show({('message', 'm1'): value})
        self.assertTrue(self.header(rows).startswith('You · '), self.header(rows))
        self.assertEqual(value['origin']['principal'], 'undeclared')

    def test_complete_exact_text_in_window_is_display_only_not_insertion(self):
        self.prepare()
        record = self.send('exact full native text')
        rows = self.show({('message', 'm1'): self.message(record['text'])})
        self.assertTrue(self.header(rows).startswith('You · '), self.header(rows))
        self.assertFalse(record.get('echoed'))
        self.assertEqual(record['stage'], 'queued')

    def test_asymmetric_candidates_never_give_a_singleton_row_false_attribution(self):
        self.prepare()
        self.send('same', 100000)
        self.send('same', 120000)
        rows = self.show({('message', 'm1'): self.message('same', 110000),
                          ('message', 'm2'): self.message('same', 130000, position=2)})
        for eid in ('m1', 'm2'):
            self.assert_quiet(rows, eid)
            self.assertNotIn('unknown sender', self.header(rows, eid))

    def test_two_occurrences_of_one_send_remain_unattributed(self):
        self.prepare()
        self.send('duplicate')
        rows = self.show({('message', 'm1'): self.message('duplicate'),
                          ('message', 'm2'): self.message('duplicate', position=2)})
        for eid in ('m1', 'm2'):
            self.assert_quiet(rows, eid)

    def test_edited_clipped_incomplete_outside_window_and_stale_target_do_not_match(self):
        for change in ('edited', 'clipped', 'incomplete', 'outside', 'stale'):
            with self.subTest(change=change):
                self.prepare()
                self.agents.send_queue.records.clear()
                record = self.send('complete text')
                value = self.message(record['text'])
                if change == 'edited':
                    value['content'] = pane.text('edited text')
                elif change == 'clipped':
                    value['content'][0].update(_preview_bytes=300, _preview_shown=len(record['text']), _display_note=True)
                elif change == 'incomplete':
                    value['final'] = False
                elif change == 'outside':
                    value['at_ms'] = 170001
                else:
                    record['epoch'] = 'different-epoch'
                rows = self.show({('message', 'm1'): value})
                self.assert_quiet(rows)

    def test_receipt_proved_bridge_preface_is_hidden_but_original_copy_stays(self):
        self.prepare()
        prefix = 'Message from unknown sender (unverified)\n\n'
        origin = {'kind': 'participant', 'principal': 'owner', 'actor': 'owner'}
        value = self.message(prefix + 'actual body', delivery='d:raw-owned', origin=origin)
        rows = self.show({('message', 'm1'): value, ('receipt', 'd:raw-owned'): {
            'delivery': 'd:raw-owned', 'stage': 'inserted', 'rendering': 'attributed_user', 'origin': origin}})
        row = next(row for row in rows if row.get('id') == 'm:m1')
        self.assertEqual(row['body'], 'actual body')
        self.assertEqual(row['copy'], prefix + 'actual body')
        self.assertEqual(value['content'][0]['text'], prefix + 'actual body')
        details = next(row for row in rows if row.get('id') == 'sender:m1')
        self.assertFalse(details['expanded'])
        self.assertTrue(any(row.get('copy') == prefix for row in walk(details['children'])))

    def test_originless_unique_text_shows_sender_and_exact_matching_basis(self):
        self.prepare()
        record = self.send('complete original text')
        value = self.message(record['text'], at=155000)  # different minute: basis names the actual send time
        value.pop('origin')
        rows = self.show({('message', 'm1'): value})
        self.assertTrue(self.header(rows).startswith('You · '))
        details = [row for row in rows if row.get('id') == 'sender:m1']
        self.assertEqual(len(details), 1, 'inferred attribution must disclose its basis')
        self.assertFalse(details[0]['expanded'])
        self.assertIn('Matched to your send at ' + pane.agent_transcript.when(record['dispatched_ms'])
                      + ' by its exact text (no delivery id recorded).',
                      [row.get('text') for row in walk(details[0]['children'])])

    def test_originless_agent_match_names_the_actual_bound_sender_in_details(self):
        self.prepare()
        self.core.resources['r7'] = {'id': 'r7', 'kind': 'agent', 'name': 'core', 'principal': 'p:core'}
        record = self.send('agent text', principal='p:core')
        value = self.message(record['text'])
        value.pop('origin')
        rows = self.show({('message', 'm1'): value})
        self.assertIn('core', self.header(rows))
        details = [row for row in rows if row.get('id') == 'sender:m1']
        self.assertEqual(len(details), 1)
        self.assertIn("Matched to core's send at " + pane.agent_transcript.when(record['dispatched_ms'])
                      + ' by its exact text (no delivery id recorded).',
                      [row.get('text') for row in walk(details[0]['children'])])

    def test_recorded_owner_is_authoritative_without_spurious_inferred_basis(self):
        self.prepare()
        record = self.send('known sender')
        rows = self.show({('message', 'm1'): self.message(record['text'], origin={'kind': 'human', 'principal': 'owner'})})
        self.assertTrue(self.header(rows).startswith('You · '))
        details = next(row for row in rows if row.get('id') == 'sender:m1')
        self.assertFalse(any(row.get('text', '').startswith('Matched to ') for row in walk(details['children'])))
        self.assertFalse(any(row.get('text', '').startswith('Sender not recorded') for row in walk(details['children'])))

    def test_any_ambiguous_unattributed_input_has_quiet_caption_and_details(self):
        for origin in (None, {'kind': 'participant', 'principal': 'undeclared'}):
            with self.subTest(origin=origin):
                self.prepare()
                self.agents.send_queue.records.clear()
                self.send('same')
                self.send('same')
                value = self.message('same', origin=origin)
                rows = self.show({('message', 'm1'): value})
                self.assertEqual(self.header(rows), pane.agent_transcript.when(value['at_ms']))
                details = [row for row in rows if row.get('id') == 'sender:m1']
                self.assertEqual(len(details), 1)
                self.assertTrue(any(row.get('text', '').startswith('Sender not recorded (')
                                    for row in walk(details[0]['children'])))

    def test_disappearing_duplicate_never_makes_an_ambiguous_match_unique(self):
        self.prepare()
        self.send('same')
        self.show({('message', 'm1'): self.message('same'), ('message', 'm2'): self.message('same', position=2)})
        rows = self.show({('message', 'm2'): self.message('same', position=2)})
        self.assert_quiet(rows, 'm2')

    def test_retired_ambiguous_report_never_turns_a_past_guess_into_proof(self):
        self.prepare()
        self.send('same')
        other = self.send('same')
        rows = self.show({('message', 'm1'): self.message('same')})
        self.assert_quiet(rows)
        # Model bounded history retirement; losing evidence is not new evidence.
        self.agents.send_queue.records.pop(other['delivery'])
        rows = self.show({('message', 'm1'): self.message('same')})
        self.assert_quiet(rows)

    def test_new_occurrence_cannot_reuse_a_disappeared_text_witness(self):
        self.prepare()
        self.send('same')
        rows = self.show({('message', 'm1'): self.message('same')})
        self.assertTrue(self.header(rows).startswith('You · '))
        rows = self.show({('message', 'm2'): self.message('same', at=110001)})
        self.assert_quiet(rows, 'm2')

    def test_echoed_send_is_not_reused_for_a_later_unidentified_occurrence(self):
        self.prepare()
        record = self.send('same')
        self.show({('message', 'm1'): self.message('same', delivery=record['delivery'])})
        self.assertTrue(record['echoed'])
        rows = self.show({('message', 'm2'): self.message('same', at=110001)})
        self.assert_quiet(rows, 'm2')

    def test_exact_identity_can_resolve_prior_text_ambiguity(self):
        self.prepare()
        record = self.send('same')
        self.send('same')
        rows = self.show({('message', 'm1'): self.message('same')})
        self.assert_quiet(rows)
        rows = self.show({('message', 'm1'): self.message('same', delivery=record['delivery'])})
        self.assertTrue(self.header(rows).startswith('You · '))
        self.assertTrue(all(len(seen) <= 2 for seen in self.agents.send_queue.transcript_candidates.values()))

    def test_present_but_different_delivery_id_never_falls_back_to_equal_text(self):
        self.prepare()
        self.send('same')
        rows = self.show({('message', 'm1'): self.message('same', delivery='d:other')})
        self.assert_quiet(rows)

    def test_missing_native_time_or_stale_session_incarnation_never_guesses(self):
        for condition in ('missing_time', 'session', 'incarnation'):
            with self.subTest(condition=condition):
                self.prepare()
                self.agents.send_queue.records.clear()
                record = self.send('same')
                value = self.message('same', origin=None)
                if condition == 'missing_time':
                    value['at_ms'] = None
                else:
                    record[condition] = 'different'
                rows = self.show({('message', 'm1'): value})
                expected = pane.agent_transcript.when(value['at_ms']) if value['at_ms'] else ''
                self.assertEqual(self.header(rows), expected)

    def test_trusted_native_sender_is_not_downgraded_by_ambiguous_local_reports(self):
        self.prepare()
        self.core.resources['r7'] = {'id': 'r7', 'kind': 'agent', 'name': 'Peer', 'principal': 'p:peer'}
        self.send('same')
        self.send('same')
        rows = self.show({('message', 'm1'): self.message('same', origin={'kind': 'agent', 'principal': 'p:peer'})})
        self.assertIn('Message from Peer [r7]', self.header(rows))

    def test_unknown_framing_wrong_receipt_and_owner_renderings_preserve_literal_preface(self):
        for condition in ('unknown_frame', 'wrong_delivery', 'wrong_origin', 'plain_user'):
            with self.subTest(condition=condition):
                self.prepare()
                text = 'Message from unknown sender (unverified)\n\nliteral body'
                origin = {'kind': 'participant', 'principal': 'owner'}
                receipt = {'delivery': 'd:proof', 'stage': 'inserted', 'rendering': 'attributed_user', 'origin': origin}
                if condition == 'unknown_frame':
                    self.resource['data']['agent']['caps']['agent.send']['origin'][0]['frame'] = 'custom'
                elif condition == 'wrong_delivery':
                    receipt['delivery'] = 'd:different'
                elif condition == 'wrong_origin':
                    receipt['origin'] = {'kind': 'participant', 'principal': 'other'}
                else:
                    receipt['rendering'] = 'user'
                rows = self.show({('message', 'm1'): self.message(text, delivery='d:proof', origin=origin),
                                  ('receipt', 'd:proof'): receipt})
                row = next(row for row in rows if row.get('id') == 'm:m1')
                self.assertEqual(row['body'], text)
                self.assertEqual(row['copy'], text)

    def test_only_the_proved_outer_preface_moves_to_details(self):
        self.prepare()
        prefix = 'Message from unknown sender (unverified)\n\n'
        origin = {'kind': 'participant', 'principal': 'owner'}
        rows = self.show({('message', 'm1'): self.message(prefix * 2 + 'literal inner text', delivery='d:proof', origin=origin),
                          ('receipt', 'd:proof'): {'delivery': 'd:proof', 'stage': 'inserted', 'rendering': 'attributed_user', 'origin': origin}})
        row = next(row for row in rows if row.get('id') == 'm:m1')
        self.assertEqual(row['body'], prefix + 'literal inner text')
        self.assertEqual(row['copy'], prefix * 2 + 'literal inner text')

    def test_literal_prefix_and_owner_human_receipt_are_never_rewritten(self):
        self.prepare()
        text = 'Message from unknown sender (unverified)\n\nmy literal text'
        for receipt in (None, {'delivery': 'd:literal', 'stage': 'inserted', 'rendering': 'attributed_user',
                               'origin': {'kind': 'human', 'principal': 'owner'}}):
            value = self.message(text, delivery='d:literal', origin={'kind': 'human', 'principal': 'owner'})
            entities = {('message', 'm1'): value}
            if receipt:
                entities[('receipt', 'd:literal')] = receipt
            rows = self.show(entities)
            row = next(row for row in rows if row.get('id') == 'm:m1')
            self.assertEqual(row['body'], text)
            self.assertEqual(row['copy'], text)


class QueueCopy(unittest.TestCase):
    def test_unmatched_queue_line_has_who_when_and_short_state(self):
        import test_agent_native_queue as native
        fixture = native.NativeQueueRows()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        rows = fixture.bottom([{'mode': 'settle', 'preview': 'earlier message'}])
        self.assertEqual(fixture.native_items(rows)[0]['text'],
                         'From this pane · earlier · waiting for Pi · earlier message')

    def test_matched_queue_line_uses_short_waiting_state(self):
        import test_agent_native_queue as native
        fixture = native.NativeQueueRows()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.make_v0(queue=[])
        record = fixture.report(text='own queued message')
        rows = fixture.bottom([{'delivery': record['delivery'], 'mode': 'settle', 'preview': record['text']}])
        self.assertIn(' · waiting for Pi · own queued message', fixture.native_items(rows)[0]['text'])


if __name__ == '__main__':
    unittest.main()
