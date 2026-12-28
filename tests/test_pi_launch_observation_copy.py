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

    def test_actual_agent_display_name_is_used_when_reported(self):
        answer, notices = self.observe({'model': 'model-a'}, model='model-b', name='Pilot')
        self.assertEqual(notices, [('Pilot started with model-b, not model-a', 'warn')])


if __name__ == '__main__': unittest.main()
