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
        self.assertEqual(row['text'], 'Usage updated just now.')
        self.assertFalse(row['expanded'])
        technical = str(row['children'])
        self.assertIn('last observed 1970-01-01T00:01:40Z', technical)
        self.assertIn('25s ago at render', technical)
        self.assertIn('pi.get_session_stats', technical)
        self.assertNotIn('pi.get_session_stats', row['text'])
        self.assertIn('may update after the turn', technical)
        self.assertEqual(row['id'], 'usage-sample')
        self.assertNotIn('pin', row, 'provenance belongs in pane options, not a pinned diagnostic')

    def test_absent_unknown_future_and_bad_times_never_invent_age_or_source(self):
        for stamp in (None, True, -1, '1000', 126_000, 2**63):
            row = self.note({'at_ms': stamp, 'tokens': {'input': 0, 'output': 0}})
            self.assertEqual(row['text'], 'Usage update time not reported.')
            self.assertIn('age unknown', str(row['children']))
            self.assertIn('source unknown', str(row['children']))
        self.assertIsNone(agent_transcript.usage_note({}))
        self.assertIsNone(agent_transcript.usage_note({'usage': None}))

    def test_source_is_control_safe_bounded_and_tier1_preserves_reported_source(self):
        row = self.note({'source': '\x1b[31m' + 'x' * 5000})
        self.assertNotIn('\x1b', str(row))
        self.assertLess(len(str(row).encode()), 2048)
        self.assertEqual(tier1_facts({'usage': {'source': 'native-hook', 'at_ms': 10}})['usage'],
                         {'source': 'native-hook', 'at_ms': 10})


class PanelUsageTests(unittest.TestCase):
    setUp = test_agents.AgentV0Tests.setUp

    def test_generic_nonstream_and_embedded_panels_keep_sample_details_in_pane_options(self):
        resource = self.core.resources['r2']
        for usage in ({'context': {'window': 200_000}},
                      {'at_ms': 100_000, 'source': 'native.stats', 'tokens': {'input': 0, 'output': 0}}):
            resource['data']['agent']['usage'] = usage
            for sources in (None, ['native-view']):
                with self.subTest(usage=usage, sources=sources):
                    resource['data'].pop('views', None)
                    if sources is not None:
                        resource['data']['views'] = sources
                    content = self.agents.panel(resource)
                    self.assertFalse(any(row.get('id') == 'usage-sample' for row in content['items']))
                    self.assertNotIn('Usage last observed', str(content))
                    self.core.handlers['agents.pane']({'resource': 'r2'})
                    options = self.core.live['agents-pane-r2']
                    section = next(row for row in options['items'] if row.get('id') == 'usage-details')
                    self.assertFalse(section['expanded'])
                    self.assertFalse(any(row.get('id') == 'usage-sample' for row in options['items']))
                    notes = [row for row in section['children'] if row.get('id') == 'usage-sample']
                    self.assertEqual(len(notes), 1)
                    self.assertIn('source ' + usage.get('source', 'unknown'), str(notes[0]['children']))
                    self.assertIn('Usage is not an activity indicator.', str(notes[0]['children']))
                    self.assertNotIn('source ', notes[0]['text'])
                    self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))


class ActivityUsageTests(unittest.TestCase):
    setUp, feed = test_agent_pane.AgentPane.setUp, test_agent_pane.AgentPane.feed

    def test_zero_usage_does_not_hide_evidenced_working_or_running_tool(self):
        facts = {'v': 0, 'state': 'running', 'lifecycle': 'live', 'epoch': 'e1',
                 'usage': {'at_ms': 100_000, 'source': 'native.stats', 'tokens': {'input': 0, 'output': 0}}}
        self.core.resources['r2']['data']['agent'] = facts
        self.feed(test_agent_pane.snapshot(test_agent_pane.CONVERSATION))
        content = self.agents.panel(self.core.resources['r2'])
        self.assertFalse(any(row.get('id') == 'usage-sample' for row in content['items']))
        # Runtime state, not token count, drives the separate bottom activity row.
        text = str(content)
        activity = [row for row in content['items'] if row.get('spinner')]
        self.assertEqual(len(activity), 1)
        self.assertTrue(activity[0]['id'].startswith('working:'))
        self.assertEqual(activity[0]['text'], 'Writing')
        self.assertFalse(activity[0].get('essential'))
        self.assertNotIn('pin', activity[0])
        self.assertIn('↑0 ↓0', text)
        base_text = str(test_agent_pane.base(content['items']))
        self.assertNotIn('last observed', base_text)
        self.assertIn('spinner', base_text)
        self.assertNotIn('may update after the turn', base_text)
        options = self.agents.gear_panel(self.core.resources['r2'])
        self.assertIn('last observed', str(options))
        self.assertIn('may update after the turn', str(options))
        entities = {('tool', 'tool'): (1, {'position': 1, 'title': 'read', 'status': 'running', 'input': {'path': 'fixture'}})}
        names = agent_transcript.Names({'r2': self.core.resources['r2']}, 'r2')
        rendered = agent_transcript.rows(entities, names)
        self.assertIn('read', str(rendered))
        self.assertIn('spinner', str(rendered))
        facts['state'] = 'unknown'
        self.assertNotIn('Working', str(agent_transcript.rows({}, names)))
