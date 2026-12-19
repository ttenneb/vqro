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

    def test_inventory_is_retained_ahead_of_history_and_loss_revokes_readiness(self):
        c = self.conversation(count=1)
        self.snapshot(c, [])
        c.data(line({'op': 'put', 'seq': 1, 'kind': '_inventory', 'id': 'native', 'rev': 1,
                     'value': {'commands': []}}))
        self.put(c, 'history', message(1), 2)
        self.assertIn(('_inventory', 'native'), c.view.entities)
        self.assertTrue(c.view.inventory_complete)
        c.data(line({'op': 'put', 'seq': 3, 'kind': '_inventory', 'id': 'another', 'rev': 1, 'value': {}}))
        self.assertFalse(c.view.inventory_complete)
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

    def test_tiny_bounds_can_keep_no_entities_without_freezing(self):
        c = self.conversation(count=1, size=1)
        self.snapshot(c, [('big', message(1))])
        self.put(c, 'new', message(2), 1)
        self.assertEqual((c.view.snapshots, c.view.seq, c.view.entity_bytes, c.rejections), (1, 1, 0, 0))
        self.assertEqual(c.view.dropped, 2)


if __name__ == '__main__':
    unittest.main()
