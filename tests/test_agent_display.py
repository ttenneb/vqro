"""Encoded display admission: 128 rich sources, aliases, complete questions, no sleeps."""
import copy
from pathlib import Path
import sys
import threading
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import agent_display as display
from vqro_ext import VqroError


class Core:
    def __init__(self):
        self.live, self.trace = {}, []
        self.cache_lock = threading.RLock()
        self.fail_after_write = False
        self.reads = 0

    def publish(self, view, content):
        before = display.charge(view, self.live.get(view))
        after = display.charge(view, content)
        total = sum(display.charge(key, value) for key, value in self.live.items()) - before + after
        if after > display.VALUE_BYTES or total > display.LIVE_BYTES:
            raise AssertionError('publisher overflowed core admission')
        if content is None:
            self.live.pop(view, None)
        else:
            self.live[view] = content
        self.trace.append((view, after - before, total))
        if self.fail_after_write:
            self.fail_after_write = False
            raise VqroError('publication reply lost', 'timeout')

    def fresh(self):
        self.reads += 1


def panel(body):
    return {'title': 'Agent', 'items': [
        {'id': 'coverage', 'type': 'text', 'group': display.agent_transcript.COVERAGE_GROUP, 'text': 'Reported recent history only.'},
        {'id': 'output', 'type': 'text', 'text': body, 'copy': body, 'group': 'output',
         'menu': [{'label': 'Copy source', 'command': 'client.copy'}]},
        {'id': 'warning', 'style': 'warn', 'essential': True, 'text': 'Unresolved warning'},
        {'id': 'compose', 'type': 'composer', 'essential': True, 'pin': 'bottom', 'text': 'Message Agent',
         'command': 'agents.compose', 'args': {'resource': 'exact', 'caps_rev': 7, 'inventory_epoch': 'e1'},
         'controls': [{'type': 'select', 'arg': 'mode', 'value': 'boundary', 'options': [{'value': 'boundary'}]}]}]}


class DisplayBudget(unittest.TestCase):
    def setUp(self):
        self.core, self.targets = Core(), set()
        self.changed = {}
        self.publisher = display.Publisher(self.core, lambda: self.targets,
                                           lambda view, content: self.changed.update({view: content}))
        self.body = ('escaped "\\ unicode 🧪\n' * 4000) + 'NEWEST OUTPUT'

    def total(self):
        return sum(display.charge(key, value) for key, value in self.publisher.values.items())

    def test_128_rich_sources_keep_complete_context_and_actual_encoded_sum_bounded(self):
        self.targets.update('agent-' + str(index) for index in range(128))
        source = panel(self.body)
        original = copy.deepcopy(source)
        for target in sorted(self.targets):
            admitted = self.publisher.publish(target, source, ordinary=True)
            self.assertLessEqual(display.charge(target, admitted), display.VALUE_BYTES)
            for wanted in source['items']:
                if display.necessary(wanted):
                    self.assertIn(wanted, admitted['items'])
            self.assertIn(display.GAP, admitted['items'])
            self.assertIn('NEWEST OUTPUT', str(admitted))
            self.assertEqual(sum(row.get('id') == display.GAP['id'] for row in admitted['items']), 1)
        self.assertEqual(source, original, 'publication never changes retained/native source data')
        self.assertLessEqual(self.total(), display.DISPLAY_BYTES)
        self.assertEqual(len(self.publisher.values), 128)
        self.assertTrue(all(total <= display.LIVE_BYTES for _, _, total in self.core.trace))

    def test_membership_growth_shrinks_old_values_before_new_growth(self):
        self.targets.add('agent-0')
        self.publisher.publish('agent-0', panel(self.body), ordinary=True)
        self.targets.update('agent-' + str(index) for index in range(128))
        self.core.trace.clear()
        self.publisher.publish('agent-1', panel(self.body), ordinary=True)
        self.assertEqual(self.core.trace[0][0], 'agent-0')
        self.assertLess(self.core.trace[0][1], 0)
        self.assertEqual(self.core.trace[-1][0], 'agent-1')
        self.assertGreater(self.core.trace[-1][1], 0)
        self.assertIs(self.changed['agent-0'], self.publisher.values['agent-0'], 'same bounded cache, not a full/compact pair')

    def test_complete_question_claims_capacity_before_optional_output_and_is_never_cut(self):
        self.targets.update('agent-' + str(index) for index in range(128))
        for target in sorted(self.targets):
            self.publisher.publish(target, panel(self.body), ordinary=True)
        question = {'items': [{'type': 'text', 'style': 'warn', 'text': 'Full question ' + ('x' * 700000)},
                              {'text': 'Answer', 'command': 'agents.respond', 'args': {'request': 'exact', 'revision': 7}}]}
        self.core.trace.clear()
        self.publisher.publish('question', question)
        self.assertEqual(self.core.live['question'], question)
        self.assertEqual(self.core.trace[-1][0], 'question')
        self.assertTrue(all(delta < 0 for _, delta, _ in self.core.trace[:-1]))
        self.assertLessEqual(self.total(), display.DISPLAY_BYTES)
        before = copy.deepcopy(self.core.live)
        with self.assertRaises(VqroError):
            self.publisher.publish('impossible', {'items': [{'text': 'x' * display.DISPLAY_BYTES}]})
        self.assertEqual(self.core.live, before, 'no partial question or controls replace the previous publication')

    def test_external_usage_and_view_wrappers_are_charged(self):
        for index in range(3):
            self.core.publish('external-' + str(index), {'text': 'x' * 900000})
        self.targets.update('agent-' + str(index) for index in range(128))
        for target in sorted(self.targets):
            self.publisher.publish(target, panel(self.body), ordinary=True)
        other = sum(display.charge(key, value) for key, value in self.core.live.items() if key.startswith('external-'))
        self.assertLessEqual(self.total() + other + display.RACE_HEADROOM, display.LIVE_BYTES)
        self.assertGreater(display.charge('view-with-a-name', {'text': '🧪"\\'}), display.encoded_size({'text': '🧪"\\'}))

    def test_no_duplicate_gap_after_successive_rebalances_and_clear_frees_charge(self):
        self.targets.add('agent-0')
        source = panel(self.body * 8)
        self.publisher.publish('agent-0', source, ordinary=True)
        for count in (8, 24, 128):
            self.targets.update('agent-' + str(index) for index in range(count))
            self.publisher.publish('agent-' + str(count - 1), source, ordinary=True)
            current = self.core.live['agent-0']
            self.assertEqual(sum(row.get('id') == display.GAP['id'] for row in current['items']), 1)
        self.publisher.publish('agent-0', None)
        self.assertNotIn('agent-0', self.publisher.values)
        self.assertNotIn('agent-0', self.publisher.flexible)

    def fill_external_capacity(self):
        remaining = display.LIVE_BYTES - sum(display.charge(key, value) for key, value in self.core.live.items())
        index = 0
        while remaining > 100:
            key = 'external-' + str(index)
            wrapper = display.charge(key, {'text': ''})
            count = min(display.VALUE_BYTES - wrapper, remaining - wrapper)
            if count < 0:
                break
            self.core.publish(key, {'text': 'x' * count})
            remaining = display.LIVE_BYTES - sum(display.charge(key, value) for key, value in self.core.live.items())
            index += 1

    def test_equal_smaller_and_growing_refresh_use_the_previously_admitted_charge_near_cap(self):
        self.targets.add('agent')
        self.publisher.publish('agent', panel('first' * 200), ordinary=True)
        accepted = self.publisher.sizes['agent']
        self.fill_external_capacity()
        self.publisher.publish('agent', panel('later' * 200), ordinary=True)
        self.assertIn('later', str(self.core.live['agent']))
        self.assertEqual(self.publisher.sizes['agent'], accepted)
        self.publisher.publish('agent', panel('small' * 100), ordinary=True)
        smaller = self.publisher.sizes['agent']
        self.assertLess(smaller, accepted)
        self.fill_external_capacity()
        self.publisher.publish('agent', panel('LATEST ' + 'large ' * 10000), ordinary=True)
        self.assertLessEqual(self.publisher.sizes['agent'], smaller)
        self.assertIn(display.GAP, self.core.live['agent']['items'])
        self.assertIn('large', str(self.core.live['agent']))
        with self.assertRaises(VqroError):
            self.publisher.publish('new-unadmitted', panel('new'), ordinary=True)

    def test_filtered_live_cache_growth_refusal_uses_latest_accepted_size_fallback(self):
        outer = self
        rejected = []

        class Filtered:
            cache_lock = outer.core.cache_lock

            @property
            def live(self):
                return {key: value for key, value in outer.core.live.items() if not key.startswith('external-')}

            def publish(self, view, content):
                try:
                    outer.core.publish(view, content)
                except AssertionError:
                    rejected.append(view)
                    raise VqroError('known core pre-admission refusal', 'too_large')

            def fresh(self):
                outer.core.fresh()

        publisher = display.Publisher(Filtered(), lambda: {'agent'}, lambda *_: None)
        publisher.publish('agent', panel('first' * 200), ordinary=True)
        accepted = publisher.sizes['agent']
        self.fill_external_capacity()
        publisher.publish('agent', panel(('large ' * 10000) + 'LATEST'), ordinary=True)
        self.assertEqual(rejected, ['agent'])
        self.assertLessEqual(publisher.sizes['agent'], accepted)
        self.assertIn('LATEST', str(self.core.live['agent']))
        self.assertIn(display.GAP, self.core.live['agent']['items'])
        self.assertFalse(publisher.uncertain, 'a known admission refusal is not an unknown write')

    def test_uncertain_publication_is_read_before_the_next_write_not_replayed(self):
        self.targets.add('agent')
        self.core.fail_after_write = True
        with self.assertRaises(VqroError):
            self.publisher.publish('agent', panel('first'), ordinary=True)
        self.assertEqual(len(self.core.trace), 1)
        self.publisher.publish('agent', panel('second'), ordinary=True)
        self.assertEqual(self.core.reads, 1)
        self.assertEqual(len(self.core.trace), 2)
        self.assertIn('second', str(self.core.live['agent']))


if __name__ == '__main__':
    unittest.main()
