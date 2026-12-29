"""Reporting pressure must not become a global native-send admission gate."""
import copy
import unittest
from unittest.mock import patch

from agent_send_queue import SendQueue, MAX_ENTRIES, MAX_BYTES
import test_agent_send_queue as fixture
from vqro_ext import VqroError


class ReportingRetention(unittest.TestCase):
    def setUp(self):
        self.base = fixture.SendQueueTests(); self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.agents, self.core, self.resource = self.base.agents, self.base.core, self.base.resource

    def test_acked_unmatched_33rd_send_still_reaches_native_once(self):
        call = self.core.call
        effects = []
        def acknowledged(method, args):
            if method == 'resource.invoke' and args.get('op') == 'agent.send':
                effects.append(copy.deepcopy(args))
                return {'outcome':'accepted', 'data':{'receipt':{'delivery':args['args']['delivery'], 'stage':'admitted'}}}
            return call(method, args)
        with patch.object(self.core, 'call', side_effect=acknowledged):
            replies = [self.agents.compose(self.base.args('message ' + str(i))) for i in range(MAX_ENTRIES + 3)]
        self.assertEqual(len(effects), MAX_ENTRIES + 3)
        self.assertEqual(len({reply['delivery'] for reply in replies}), MAX_ENTRIES + 3)
        self.assertEqual(len(self.agents.send_queue.records), MAX_ENTRIES)
        self.assertEqual(self.agents.send_queue.pruned['r2'], 3)
        self.assertIn('3 older messages no longer tracked — they may have arrived',
                      str(self.agents.send_queue.rows('r2', [], section='all')))
        self.assertNotIn('send-gap', str(self.core.live['agents-r2']), 'gap alone does not create a Queue')
        with self.assertRaises(VqroError) as gone:
            self.agents.send_queue.get('r2', replies[0]['delivery'])
        self.assertEqual(gone.exception.data['outcome'], 'indeterminate')

    def test_more_than_32_agents_have_independent_reporting_caps(self):
        queue = SendQueue({}, {})
        for n in range(MAX_ENTRIES + 3):
            resource = dict(copy.deepcopy(self.resource), id='r' + str(100+n))
            row = queue.admit(resource, 'message', 'start', principal='owner')
            queue.update(row, 'admitted')
        self.assertEqual(len(queue.records), MAX_ENTRIES + 3)
        self.assertFalse(queue.pruned)
        self.assertLessEqual(queue.storage_bytes(), MAX_BYTES)

    def test_uncertain_eviction_does_not_change_surviving_sender_evidence(self):
        queue = SendQueue({}, {})
        survivor = queue.admit(self.resource, 'surviving exact message', 'start', principal='p:sender')
        queue.update(survivor, 'dispatched')
        before = copy.deepcopy(survivor)
        for n in range(MAX_ENTRIES + 2):
            row = queue.admit(self.resource, 'unknown ' + str(n), 'start', principal='p:other')
            queue.update(row, 'unknown')
        self.assertIs(queue.get('r2', survivor['delivery']), survivor)
        self.assertEqual(survivor, before)
        self.assertEqual(queue.pruned['r2'], 3)

    def test_known_gone_agents_are_counted_before_retained_live_history(self):
        queue = self.agents.send_queue
        old = queue.admit(self.resource, 'closed agent history', 'start', principal='owner')
        queue.update(old, 'admitted')
        other = dict(copy.deepcopy(self.resource), id='r99')
        self.core.resources[other['id']] = other
        kept = queue.admit(other, 'still connected history', 'start', principal='p:sender')
        queue.update(kept, 'admitted')
        before = copy.deepcopy(kept)
        self.core.resources.pop('r2')
        self.agents.publish_gone('r2')
        self.assertNotIn(old['delivery'], queue.records)
        self.assertEqual(queue.pruned['r2'], 1)
        self.assertEqual(queue.get('r99', kept['delivery']), before)
        self.assertEqual(queue.gap_row('r2')['text'], '1 older message no longer tracked — it may have arrived')

    def test_live_only_per_agent_refuses_without_mutation_or_native_effect(self):
        queue = self.agents.send_queue
        for i in range(MAX_ENTRIES):
            row = queue.admit(self.resource, 'active ' + str(i), 'start')
            queue.update(row, ('recorded', 'dispatched', 'running', 'choosing')[i % 4])
        before = copy.deepcopy(queue.records)
        calls = len(self.core.calls)
        with self.assertRaisesRegex(VqroError, 'Not sent: 32 earlier messages') as refused:
            self.agents.compose(self.base.args('keep this draft'))
        self.assertEqual(refused.exception.kind, 'overloaded')
        self.assertEqual(queue.records, before)
        self.assertFalse(any(name == 'resource.invoke' for name,args in self.core.calls[calls:]))

    def test_only_protected_global_bytes_refuse_but_one_eligible_row_frees_space(self):
        queue = SendQueue({}, {})
        rows = []
        for n in range(4):
            resource = dict(copy.deepcopy(self.resource), id='r' + str(300+n))
            rows.append(queue.admit(resource, 'x' * 60000, 'start', principal='p:sender'))
        before = copy.deepcopy(queue.records)
        with self.assertRaisesRegex(VqroError, 'Not sent: too many messages'):
            queue.admit(self.resource, 'x' * 60000, 'start')
        self.assertEqual(queue.records, before)
        queue.update(rows[0], 'unknown')
        survivors = copy.deepcopy({r['delivery']:r for r in rows[1:]})
        admitted = queue.admit(self.resource, 'x' * 60000, 'start')
        self.assertIn(admitted['delivery'], queue.records)
        self.assertEqual({key:queue.records[key] for key in survivors}, survivors)
        self.assertNotIn(rows[0]['delivery'], queue.records)
        self.assertEqual(sum(queue.pruned.values()), 1)

    def test_gap_hint_does_not_count_or_enter_the_five_item_fold(self):
        queue = self.agents.send_queue
        for n in range(MAX_ENTRIES + 2):
            row = queue.admit(self.resource, 'uncertain ' + str(n), 'start')
            queue.update(row, 'unknown')
        self.agents.publish_panel(self.resource)
        group = next(row for row in self.core.live['agents-r2']['items'] if row.get('id') == 'send-queue')
        self.assertEqual(group['text'], 'Queue unknown')
        self.assertFalse(any(row.get('id') == 'send-gap' for row in group['children']), 'older-untracked counts are History-only')
        history = queue.rows(self.resource['id'], self.agents.modes(self.resource))
        gap = next(row for row in history if row.get('id') == 'send-gap')
        self.assertEqual(gap['text'], '2 older messages no longer tracked — they may have arrived')
        self.assertTrue(gap['wrap'])
        folded = next(row for row in group['children'] if row.get('id') == 'send-queue-more')
        self.assertNotIn('send-gap', str(folded))

    def test_gone_does_not_discard_a_protected_local_choice(self):
        queue = self.agents.send_queue
        row = queue.admit(self.resource, 'waiting choice', 'start')
        queue.update(row, 'choosing')
        before = copy.deepcopy(row)
        self.core.resources.pop('r2')
        self.agents.publish_gone('r2')
        self.assertEqual(queue.get('r2', row['delivery']), before)
        self.assertFalse(queue.pruned)

    def test_global_byte_pressure_prunes_reporting_not_live_work(self):
        queue = SendQueue({}, {})
        live = queue.admit(self.resource, 'active', 'start', principal='p:sender')
        before = copy.deepcopy(live)
        for n in range(16):
            resource = dict(copy.deepcopy(self.resource), id='r' + str(200+n))
            row = queue.admit(resource, str(n) + 'x' * 60000, 'start', principal='owner')
            queue.update(row, 'admitted')
        self.assertEqual(queue.get('r2', live['delivery']), before)
        self.assertLessEqual(queue.storage_bytes(), MAX_BYTES)
        self.assertGreater(sum(queue.pruned.values()), 0)


if __name__ == '__main__':
    unittest.main()
