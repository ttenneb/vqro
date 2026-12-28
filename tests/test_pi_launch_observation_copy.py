"""P2-6: launch facts and approved plain copy; all native I/O is fake reads."""
import copy
from pathlib import Path
import sys
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions'), str(Path(__file__).resolve().parent)]
from agent_fixture import FakeCore
from agent_launch import pi_launch_observation


class LaunchObservationCopy(unittest.TestCase):
    def observe(self, requested, *, model=None, thinking=None, provider=None, name=None, terminal=False):
        core = FakeCore()
        facts = {}
        if model is not None: facts['id'] = model
        if thinking is not None: facts['effort'] = thinking
        if provider is not None: facts['native'] = {'provider': provider}
        session = {'id': 's1', 'model': facts}
        if terminal:
            core.entries['doc/agents/terminals/r2'] = {'version': 1, 'value': {'session': session}}
        else:
            core.resources['r2'] = {'id': 'r2', 'name': name, 'available': True,
                                    'data': {'agent': {'epoch': 'e1', 'session': session}}}
        before = copy.deepcopy((requested, core.resources, core.entries, core.transactions))
        answer = pi_launch_observation(core, 'r2', requested, terminal=terminal)
        self.assertEqual((requested, core.resources, core.entries, core.transactions), before)
        self.assertEqual(core.calls, [('workspace.get', {'key': 'doc/agents/terminals/r2'})] if terminal else
                         [('resource.list', {'id': 'r2'})])
        return answer, core.notices

    def test_model_mismatch_names_actual_and_requested(self):
        answer, notices = self.observe({'model': 'model-a'}, model='model-b')
        self.assertEqual(answer['state'], 'differs')
        self.assertEqual(notices, [('Pi started with model-b, not model-a', 'warn')])

    def test_thinking_mismatch_names_actual_and_requested(self):
        answer, notices = self.observe({'thinking': 'high'}, thinking='low')
        self.assertEqual(answer['state'], 'differs')
        self.assertEqual(notices, [('Pi started with low thinking, not high thinking', 'warn')])

    def test_both_mismatches_use_one_specific_line(self):
        answer, notices = self.observe({'model': 'model-a', 'thinking': 'high'}, model='model-b', thinking='low')
        self.assertEqual(answer['comparison'], {'model': 'differs', 'thinking': 'differs'})
        self.assertEqual(answer['state'], 'differs')
        self.assertEqual(notices, [('Pi started with model-b and low thinking, not model-a and high thinking', 'warn')])

    def test_only_known_different_fields_are_named(self):
        for thinking in (None, 'high'):
            with self.subTest(thinking=thinking):
                answer, notices = self.observe({'model': 'model-a', 'thinking': 'high'}, model='model-b', thinking=thinking)
                self.assertEqual(answer['state'], 'differs')
                self.assertEqual(notices, [('Pi started with model-b, not model-a', 'warn')])
        for model in (None, 'model-a'):
            with self.subTest(model=model):
                answer, notices = self.observe({'model': 'model-a', 'thinking': 'high'}, model=model, thinking='low')
                self.assertEqual(answer['state'], 'differs')
                self.assertEqual(notices, [('Pi started with low thinking, not high thinking', 'warn')])

    def test_unreported_or_empty_values_stay_unknown_and_silent(self):
        for facts in ({}, {'model': '', 'thinking': '', 'provider': ''}):
            with self.subTest(facts=facts):
                answer, notices = self.observe({'model': 'model-a', 'thinking': 'high'}, **facts)
                self.assertEqual(answer['state'], 'unconfirmed')
                self.assertEqual(answer['comparison'], {'model': 'unknown', 'thinking': 'unknown'})
                self.assertEqual(answer['observed'], {'model': '', 'provider': '', 'thinking': ''} if facts else {})
                self.assertEqual(notices, [])

    def test_partial_matching_facts_are_silent(self):
        answer, notices = self.observe({'model': 'model-a', 'thinking': 'high'}, model='model-a')
        self.assertEqual(answer['state'], 'partial')
        self.assertEqual(notices, [])

    def test_qualified_model_unknown_provider_does_not_claim_match_or_mismatch(self):
        answer, notices = self.observe({'model': 'anthropic/sonnet'}, model='sonnet')
        self.assertEqual(answer['state'], 'unconfirmed')
        self.assertEqual(answer['comparison'], {'model': 'unknown'})
        self.assertEqual(notices, [])

    def test_qualified_provider_mismatch_preserves_both_provider_names(self):
        answer, notices = self.observe({'model': 'anthropic/sonnet'}, model='sonnet', provider='openai')
        self.assertEqual(answer['state'], 'differs')
        self.assertEqual(notices, [('Pi started with openai/sonnet, not anthropic/sonnet', 'warn')])

    def test_matching_or_unrequested_settings_are_silent(self):
        for requested in ({'model': 'model-a', 'thinking': 'high'}, {}):
            with self.subTest(requested=requested):
                answer, notices = self.observe(requested, model='model-a', thinking='high')
                self.assertEqual(answer['state'], 'observed')
                self.assertEqual(notices, [])

    def test_terminal_session_uses_same_honest_copy(self):
        answer, notices = self.observe({'thinking': 'high'}, thinking='low', terminal=True)
        self.assertEqual(answer['state'], 'differs')
        self.assertEqual(answer['source'], 'terminal-session')
        self.assertEqual(notices, [('Pi started with low thinking, not high thinking', 'warn')])

    def test_off_is_worded_as_thinking_off_on_either_side(self):
        for wanted, actual, text in (('high', 'off', 'thinking off, not high thinking'),
                                     ('off', 'high', 'high thinking, not thinking off')):
            with self.subTest(wanted=wanted, actual=actual):
                answer, notices = self.observe({'thinking': wanted}, thinking=actual)
                self.assertEqual(answer['state'], 'differs')
                self.assertEqual(notices, [('Pi started with ' + text, 'warn')])

    def test_multiline_display_name_is_one_line(self):
        answer, notices = self.observe({'model': 'model-a'}, model='model-b', name='Pilot\nworker')
        self.assertEqual(notices, [('Pilot worker started with model-b, not model-a', 'warn')])

    def test_multiline_model_provider_and_thinking_are_one_line(self):
        cases = (({'model': 'model-a'}, {'model': 'model-b\nextra diagnostic'},
                  'Pi started with model-b extra diagnostic, not model-a'),
                 ({'model': 'anthropic/sonnet'}, {'model': 'sonnet', 'provider': 'openai\r\nendpoint'},
                  'Pi started with openai endpoint/sonnet, not anthropic/sonnet'),
                 ({'thinking': 'high'}, {'thinking': 'low\t\rextra'},
                  'Pi started with low extra thinking, not high thinking'))
        for requested, facts, text in cases:
            with self.subTest(facts=facts):
                answer, notices = self.observe(requested, **facts)
                self.assertEqual(answer['state'], 'differs')
                self.assertEqual(notices, [(text, 'warn')])

    def test_all_control_and_whitespace_segments_collapse_without_changing_raw_facts(self):
        controls = ''.join(chr(point) for point in (*range(32), *range(127, 160))) + '\u2028\u2029\u00a0'
        model, thinking = 'model-b' + controls + 'tail', 'low' + controls + 'tail'
        answer, notices = self.observe({'model': 'model-a', 'thinking': 'high'},
                                      model=model, thinking=thinking, name='Pilot' + controls + 'worker')
        self.assertEqual(answer['observed'], {'model': model, 'thinking': thinking})
        text, style = notices[0]
        self.assertEqual(text, 'Pilot worker started with model-b tail and low tail thinking, not model-a and high thinking')
        self.assertEqual(len(text.splitlines()), 1)
        self.assertFalse(any(ord(char) < 32 or 127 <= ord(char) < 160 for char in text))
        self.assertEqual(style, 'warn')

    def test_notice_values_are_bounded_while_structured_evidence_is_not_clipped(self):
        model, thinking, provider, name = ('é' * 10000, 'T' * 10000, 'P' * 10000, 'N' * 10000)
        answer, notices = self.observe({'model': 'anthropic/sonnet', 'thinking': 'high'},
                                      model=model, thinking=thinking, provider=provider, name=name)
        self.assertEqual(answer['observed'], {'model': model, 'provider': provider, 'thinking': thinking})
        text, style = notices[0]
        self.assertLessEqual(len(text.encode('utf-8')), 1400)
        self.assertIn('...', text)
        self.assertEqual(len(text.splitlines()), 1)
        self.assertEqual(style, 'warn')

    def test_actual_agent_display_name_is_used_when_reported(self):
        answer, notices = self.observe({'model': 'model-a'}, model='model-b', name='Pilot')
        self.assertEqual(notices, [('Pilot started with model-b, not model-a', 'warn')])


if __name__ == '__main__': unittest.main()
