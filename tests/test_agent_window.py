"""Display retention, independently of the strict, loss-detecting SDK viewer."""
import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions'))
from agents import Conversation


def line(value):
    return (json.dumps(value, ensure_ascii=False, separators=(',', ':')) + '\n').encode()


def message(position, body='hello'):
    # The Pi bridge's projected message_value envelope, including native metadata.
    return {'position': position, 'role': 'assistant', 'content': [{'type': 'text', 'text': body}],
            'final': True, 'native': {'timestamp': 1763600000000 + position, 'usage': {'cost': {'total': 0.000001}}}}


class AgentWindowTests(unittest.TestCase):
    def conversation(self, count=4, size=2048):
        return Conversation('r2', lambda *a, **k: None, {'max_entities': count, 'max_entity_bytes': size})

    def snapshot(self, c, values, epoch='e1', seq=0):
        c.data(line({'op': 'snapshot', 'phase': 'begin', 'epoch': epoch, 'coverage': 'all_retained'}))
        for eid, value in values:
            c.data(line({'op': 'put', 'kind': 'message', 'id': eid, 'rev': 1, 'value': value}))
        c.data(line({'op': 'snapshot', 'phase': 'end', 'seq': seq}))

    def put(self, c, eid, value, seq):
        c.data(line({'op': 'put', 'kind': 'message', 'id': eid, 'rev': 1, 'seq': seq, 'value': value}))

    def test_long_snapshot_and_live_tail_stay_bounded_and_never_reattach(self):
        c = self.conversation()
        self.snapshot(c, ((str(i), message(i)) for i in range(3000)))
        self.assertEqual(c.view.snapshots, 1)
        self.assertEqual(c.view.dropped, 2996)
        self.assertEqual([v['position'] for _, v in c.view.entities.values()], list(range(2996, 3000)))
        for seq in range(1, 101):
            self.put(c, f'live{seq}', message(3000 + seq), seq)
        self.assertEqual(c.view.seq, 100)
        self.assertEqual(c.view.dropped, 3096)
        self.assertLessEqual(c.view.entity_bytes, c.view.max_entity_bytes)
        self.assertEqual((c.rejections, c.incompatible, c.view.broken), (0, None, False))

    def test_snapshot_retains_newest_positions_not_lexicographic_wire_order(self):
        c = self.conversation(count=2)
        self.snapshot(c, [('m1', message(1)), ('m10', message(10)), ('m2', message(2)), ('m9', message(9))])
        self.assertEqual(sorted(v['position'] for _, v in c.view.entities.values()), [9, 10])
        self.assertEqual(c.view.dropped, 2)

    def test_byte_limit_evicts_history_and_one_oversized_body_becomes_a_note(self):
        c = self.conversation(count=20, size=600)
        self.snapshot(c, [(str(i), message(i, 'é' * 60)) for i in range(30)])
        self.assertLessEqual(c.view.entity_bytes, 600)
        self.assertGreater(c.view.dropped, 0)
        self.put(c, 'huge', message(31, 'é' * 10000), 1)
        self.assertIn('too long to show in full', json.dumps(list(c.view.entities.values())))
        self.assertLessEqual(c.view.entity_bytes, 600)
        c.data(line({'op': 'append', 'kind': 'message', 'id': 'huge', 'seq': 2, 'base': 1, 'rev': 2,
                     'field': '/content/0/text', 'text': 'still producing'}))
        self.put(c, 'latest', message(32, 'latest live output'), 3)
        self.assertEqual((c.view.seq, c.rejections, c.view.broken), (3, 0, False))

    def test_live_append_growth_evicts_old_history_then_clips_only_its_body(self):
        c = self.conversation(count=10, size=600)
        self.snapshot(c, [('old', message(1)), ('live', message(2))])
        c.data(line({'op': 'append', 'kind': 'message', 'id': 'live', 'seq': 1, 'base': 1, 'rev': 2,
                     'field': '/content/0/text', 'text': 'x' * 350}))
        self.assertEqual((c.view.seq, c.view.dropped), (1, 1))
        self.assertIn('x' * 350, c.view.entities['message', 'live'][1]['content'][0]['text'])
        c.data(line({'op': 'append', 'kind': 'message', 'id': 'live', 'seq': 2, 'base': 2, 'rev': 3,
                     'field': '/content/0/text', 'text': 'x' * 800}))
        self.assertEqual((c.view.seq, c.rejections), (2, 0))
        self.assertIn('too long to show in full', c.view.entities['message', 'live'][1]['content'][0]['text'])
        self.assertLessEqual(c.view.entity_bytes, 600)

    def test_appends_and_removes_for_evicted_history_keep_following(self):
        c = self.conversation(count=1)
        self.snapshot(c, [('old', message(1)), ('new', message(2))])
        c.data(line({'op': 'append', 'kind': 'message', 'id': 'old', 'seq': 1, 'base': 1, 'rev': 2,
                     'field': '/content/0/text', 'text': 'older update'}))
        c.data(line({'op': 'remove', 'kind': 'message', 'id': 'old', 'seq': 2, 'rev': 3}))
        self.put(c, 'latest', message(3), 3)
        self.assertEqual((c.view.seq, c.rejections, c.view.broken), (3, 0, False))

    def test_window_does_not_hide_bad_records_unknown_ops_or_sequence_gaps(self):
        for record in ({'op': 'x.future', 'seq': 1, 'kind': 'message', 'id': 'old', 'rev': 2},
                       {'op': 'append', 'seq': 1, 'kind': 'message', 'id': 'old', 'rev': 2, 'base': 1,
                        'field': '/content/0/text', 'text': None},
                       {'op': 'put', 'seq': 1, 'kind': 'message'},
                       {'op': 'remove', 'seq': 3, 'kind': 'message', 'id': 'old', 'rev': 3}):
            c = self.conversation(count=1)
            self.snapshot(c, [('old', message(1)), ('new', message(2))])
            c.data(line(record))
            self.assertTrue(c.view.broken, record)
            self.assertEqual(c.view.seq, 0)

    def test_partial_snapshot_does_not_change_installed_window_or_disclosure(self):
        c = self.conversation(count=1)
        self.snapshot(c, [('old', message(1)), ('new', message(2))])
        c.data(line({'op': 'snapshot', 'phase': 'begin', 'epoch': 'e2', 'coverage': 'all_retained'}))
        for i in range(5):
            c.data(line({'op': 'put', 'kind': 'message', 'id': str(i), 'rev': 1, 'value': message(i)}))
        self.assertEqual((c.view.epoch, c.view.dropped), ('e1', 1))
        c.ended('closed', {})
        self.assertEqual((c.view.epoch, c.view.dropped), ('e1', 1))
        self.snapshot(c, [('fresh', message(1))], epoch='e3')
        self.assertEqual((c.view.epoch, c.view.dropped), ('e3', 0))

    def test_removed_clipped_entities_do_not_leave_an_unbounded_ledger(self):
        c = self.conversation(count=2, size=600)
        self.snapshot(c, [])
        for i in range(100):
            self.put(c, str(i), message(i, 'x' * 2000), 2 * i + 1)
            c.data(line({'op': 'remove', 'seq': 2 * i + 2, 'kind': 'message', 'id': str(i), 'rev': 2}))
        self.assertEqual((c.view.seq, c.view.entities, c.view.window['clipped']), (200, {}, set()))
        self.assertFalse(c.view.broken)

    def test_state_has_its_own_cap_and_loss_revokes_readiness_not_live_output(self):
        c = self.conversation(count=2)
        self.snapshot(c, [])
        c.data(line({'op': 'put', 'seq': 1, 'kind': '_inventory', 'id': 'native', 'rev': 1,
                     'value': {'commands': []}}))
        self.put(c, 'history', message(1), 2)
        self.assertIn(('_inventory', 'native'), c.view.entities)
        self.assertTrue(c.view.inventory_complete)
        c.data(line({'op': 'put', 'seq': 3, 'kind': '_inventory', 'id': 'another', 'rev': 1, 'value': {}}))
        self.assertFalse(c.view.inventory_complete)
        self.assertEqual(c.view.state_dropped, 1)
        self.put(c, 'latest', message(2, 'Still following'), 4)
        self.assertIn(('message', 'latest'), c.view.entities)
        self.assertFalse(c.view.broken)

    def test_unknown_non_timeline_append_after_windowing_cannot_witness_inventory(self):
        c = self.conversation(count=1)
        self.snapshot(c, [('old', message(1)), ('new', message(2))])
        self.assertTrue(c.view.inventory_complete)
        c.data(line({'op': 'append', 'kind': '_inventory', 'id': 'not-retained', 'seq': 1,
                     'base': 1, 'rev': 2, 'field': '/commands', 'text': 'not reconstructed'}))
        self.assertEqual(c.view.seq, 1)
        self.assertFalse(c.view.inventory_complete)
        self.assertFalse(c.view.broken)

    def test_review_state_count_and_byte_pressure_never_starve_new_live_output(self):
        for count, size in ((2, 4000), (20, 600)):
            c = self.conversation(count=count, size=size)
            self.snapshot(c, [])
            for i in range(10):
                c.data(line({'op': 'put', 'seq': i + 1, 'kind': '_inventory', 'id': str(i), 'rev': 1,
                             'value': {'text': 'state' * 50}}))
            for i in range(10):
                self.put(c, f'live{i}', message(100 + i, f'LIVE {i}'), 11 + i)
                self.assertIn(('message', f'live{i}'), c.view.entities)
            self.assertGreater(c.view.state_dropped, 0)
            self.assertFalse(c.view.inventory_complete)
            self.assertEqual((c.view.seq, c.view.broken, c.rejections), (20, False, 0))

    def test_review_live_eviction_does_not_scan_retained_dictionary(self):
        class NoScan(dict):
            def __iter__(self):
                raise AssertionError('full retained dictionary scan during live eviction')
        c = self.conversation(count=4, size=4000)
        self.snapshot(c, [(str(i), message(i)) for i in range(4)])
        c.view.entities = NoScan(c.view.entities)
        for i in range(4, 100):
            self.put(c, str(i), message(i), i - 3)
        self.assertEqual(c.view.seq, 96)

    def test_review_clipped_child_message_and_tool_keep_scope_and_visible_notes(self):
        import agent_transcript
        import agent_work
        for kind in ('message', 'tool'):
            c = self.conversation(count=4, size=600)
            self.snapshot(c, [])
            value = dict(message(1, 'x' * 3000), child='c1', origin={'kind': 'agent', 'principal': 'child-owner'})
            if kind == 'tool':
                value.update(title='bash', status='completed')
            c.data(line({'op': 'put', 'seq': 1, 'kind': kind, 'id': 'scoped', 'rev': 1, 'value': value}))
            self.assertEqual(c.view.entities[kind, 'scoped'][1]['child'], 'c1')
            self.assertNotIn((kind, 'scoped'), agent_work.transcript_entities(c.view.entities))
            child = agent_work.transcript_entities(c.view.entities, 'c1')
            self.assertIn((kind, 'scoped'), child)
            rows = agent_transcript.rows(child, agent_transcript.Names({'r2': {'name': 'Pi'}}, 'r2'))
            self.assertEqual(sum('too long to show in full' in row.get('text', '') for row in rows), 1)

    def test_review_oversized_tool_note_is_visible_without_opening_details(self):
        import agent_transcript
        c = self.conversation(count=4, size=600)
        self.snapshot(c, [])
        c.data(line({'op': 'put', 'seq': 1, 'kind': 'tool', 'id': 'large', 'rev': 1,
                     'value': {'position': 1, 'title': 'bash', 'status': 'completed',
                               'content': [{'type': 'text', 'text': 'x' * 3000}]}}))
        for mode in ('summary', 'show', 'hide'):
            rows = agent_transcript.rows(c.view.entities, agent_transcript.Names({'r2': {'name': 'Pi'}}, 'r2'),
                                         view=agent_transcript.view_settings({'tools': mode}))
            self.assertEqual(sum('too long to show in full' in row.get('text', '') for row in rows), 1, mode)

    def test_review_unpositioned_notices_and_receipt_labels_are_display_history(self):
        import agent_transcript
        c = self.conversation(count=3)
        c.data(line({'op': 'snapshot', 'phase': 'begin', 'epoch': 'e1', 'coverage': 'all_retained'}))
        for kind, eid, value in [('notice', 'restore', {'text': 'Earlier messages are loading'}),
                                 ('receipt', 'delivery', {'delivery': 'delivery', 'stage': 'queued'}),
                                 ('message', 'user', dict(message(10, 'queued input'), role='user', delivery='delivery'))]:
            c.data(line({'op': 'put', 'kind': kind, 'id': eid, 'rev': 1, 'value': value}))
        c.data(line({'op': 'snapshot', 'phase': 'end', 'seq': 0}))
        self.assertEqual(c.view.state_dropped, 0)
        self.assertTrue(c.view.inventory_complete)
        self.assertIn(('notice', 'restore'), c.view.window['timeline'])
        self.assertIn(('receipt', 'delivery'), c.view.window['timeline'])
        rows = agent_transcript.rows(c.view.entities, agent_transcript.Names({'r2': {'name': 'Pi'}}, 'r2'))
        shown = json.dumps(rows)
        self.assertIn('Earlier messages are loading', shown)
        self.assertIn('queued', shown)

    def test_review_live_unpositioned_notice_survives_a_full_window(self):
        c = self.conversation(count=2)
        self.snapshot(c, [('old', message(10)), ('new', message(11))])
        c.data(line({'op': 'put', 'seq': 1, 'kind': 'notice', 'id': 'warning', 'rev': 1,
                     'value': {'text': 'fresh native warning'}}))
        self.assertIn(('notice', 'warning'), c.view.entities)
        self.assertEqual(c.view.state_dropped, 0)
        self.assertTrue(c.view.inventory_complete)
        self.assertFalse(c.view.broken)

    def test_tiny_bounds_can_keep_no_entities_without_freezing(self):
        c = self.conversation(count=1, size=1)
        self.snapshot(c, [('big', message(1))])
        self.put(c, 'new', message(2), 1)
        self.assertEqual((c.view.snapshots, c.view.seq, c.view.entity_bytes, c.rejections), (1, 1, 0, 0))
        self.assertEqual(c.view.window['unshown'], 2)


if __name__ == '__main__':
    unittest.main()
