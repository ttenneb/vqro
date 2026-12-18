"""Observed usage is a sample, never an activity indicator. No native process/core/model."""
import unittest
from unittest import mock

import test_agent_pane
import test_agents
import agent_transcript
from agents import tier1_facts


class UsageProvenanceTests(unittest.TestCase):
    def note(self, usage, now=125):
        with mock.patch.object(agent_transcript.time, 'time', return_value=now):
            return agent_transcript.usage_note({'usage': usage})

    def test_source_absolute_time_and_age_are_qualified_as_observation_not_live_usage(self):
        row = self.note({'at_ms': 100_000, 'source': 'pi.get_session_stats', 'tokens': {'input': 0, 'output': 0}})
        self.assertIn('last observed 1970-01-01T00:01:40Z', row['text'])
        self.assertIn('25s ago at render', row['text'])
        self.assertIn('pi.get_session_stats', row['text'])
        self.assertIn('may update after the turn', row['text'])
        self.assertEqual(row['id'], 'usage-sample')
        self.assertEqual(row['pin'], 'bottom')

    def test_absent_unknown_future_and_bad_times_never_invent_age_or_source(self):
        for stamp in (None, True, -1, '1000', 126_000, 2**63):
            row = self.note({'at_ms': stamp, 'tokens': {'input': 0, 'output': 0}})
            self.assertIn('age unknown', row['text'])
            self.assertIn('source unknown', row['text'])
        self.assertIsNone(agent_transcript.usage_note({}))
        self.assertIsNone(agent_transcript.usage_note({'usage': None}))

    def test_source_is_control_safe_bounded_and_tier1_preserves_reported_source(self):
        row = self.note({'source': '\x1b[31m' + 'x' * 5000})
        self.assertNotIn('\x1b', row['text'])
        self.assertLess(len(row['text'].encode()), 1024)
        self.assertEqual(tier1_facts({'usage': {'source': 'native-hook', 'at_ms': 10}})['usage'],
                         {'source': 'native-hook', 'at_ms': 10})


class PanelUsageTests(unittest.TestCase):
    setUp = test_agents.AgentV0Tests.setUp

    def test_generic_nonstream_and_embedded_panels_include_the_sample_note(self):
        resource = self.core.resources['r2']
        resource['data']['agent']['usage'] = {'at_ms': 100_000, 'source': 'native.stats', 'tokens': {'input': 0, 'output': 0}}
        for sources in (None, ['native-view']):
            if sources is not None:
                resource['data']['views'] = sources
            content = self.agents.panel(resource)
            notes = [row for row in content['items'] if row.get('id') == 'usage-sample']
            self.assertEqual(len(notes), 1)
            self.assertIn('native.stats', notes[0]['text'])


class ActivityUsageTests(unittest.TestCase):
    setUp, feed = test_agent_pane.AgentPane.setUp, test_agent_pane.AgentPane.feed

    def test_zero_usage_does_not_hide_evidenced_working_or_running_tool(self):
        facts = {'v': 0, 'state': 'running', 'lifecycle': 'live', 'epoch': 'e1',
                 'usage': {'at_ms': 100_000, 'source': 'native.stats', 'tokens': {'input': 0, 'output': 0}}}
        self.core.resources['r2']['data']['agent'] = facts
        self.feed(test_agent_pane.snapshot(test_agent_pane.CONVERSATION))
        content = self.agents.panel(self.core.resources['r2'])
        self.assertTrue(any(row.get('id') == 'usage-sample' for row in content['items']))
        # Runtime state, not token count, drives Working. Native tool entities render independently.
        text = str(content)
        self.assertIn('Working', text)
        self.assertIn('↑0 ↓0', text)
        base_text = str(test_agent_pane.base(content['items']))
        self.assertIn('last observed', base_text)
        self.assertIn('Working', base_text)
        self.assertIn('may update after the turn', base_text)
        entities = {('tool', 'tool'): (1, {'position': 1, 'title': 'read', 'status': 'running', 'input': {'path': 'fixture'}})}
        names = agent_transcript.Names({'r2': self.core.resources['r2']}, 'r2')
        rendered = agent_transcript.rows(entities, names)
        self.assertIn('read', str(rendered))
        self.assertIn('spinner', str(rendered))
        facts['state'] = 'unknown'
        self.assertNotIn('Working', str(agent_transcript.rows({}, names)))
