"""Session facts are local presentation, never native input or filesystem discovery."""
import copy
import json
import pathlib
import sys
import unittest

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / 'extensions'), str(pathlib.Path(__file__).parent)]
from agent_fixture import FakeCore
from agents import Agents
from vqro_ext import VqroError

SID = '00000000-0000-4000-8000-000000000110'
OTHER = '00000000-0000-4000-8000-000000000199'
FILE = 'C:\\saved conversations\\2026-12-21_' + OTHER + '.jsonl'


def walk(rows):
    for row in rows:
        yield row
        yield from walk(row.get('children', []))


class SessionPanel(unittest.TestCase):
    def setUp(self):
        self.core = FakeCore()
        self.core.resources['r2'] = {'id': 'r2', 'kind': 'agent', 'provider': 'other', 'name': 'Pi',
            'state': 'live', 'available': True, 'status': {'state': 'idle', 'app': 'pi'},
            'data': {'agent': {'v': 0, 'state': 'idle', 'session': {
                'id': SID, 'title': 'My conversation', 'native': {'file': FILE}}}}}
        self.agents = Agents(self.core)
        self.r = self.core.resources['r2']

    def open(self, **args):
        handler = self.core.handlers.get('agents.session')
        self.assertIsNotNone(handler, 'Session has a public local popup command')
        reply = handler({'resource': 'r2', **args})
        return self.core.live[reply['client']['popup']['view']]

    def test_session_only_release_omits_open_and_says_so(self):
        for state in ('live', 'finished'):
            self.r['state'] = state
            panel = self.open()
            self.assertFalse(any(str(row.get('command', '')).startswith('pi.session.open') for row in walk(panel['items'])))
            self.assertIn('Open in Pi is not offered', str(panel))
            self.assertFalse(any(method in ('resource.spawn', 'resource.invoke') for method, _ in self.core.calls))

    def test_saved_copy_remains_read_only_after_removal_and_agents_restart(self):
        self.core.entries['doc/agent-restore/views/agents-r2'] = {'version': 10, 'value': {
            'runtime': 'pi', 'resource': 'r2', 'session': copy.deepcopy(self.r['data']['agent']['session']), 'title': 'Saved Pi'}}
        self.core.entries['layout/main'] = {'version': 1, 'value': {'tabs': [{'node': {'view': 'agents-r2'}}]}}
        self.core.resources.pop('r2')
        self.agents.event('resource.removed', {'id': 'r2'})
        self.assertIn('agents.session', str(self.core.live['agents-r2']))
        self.assertEqual(self.core.value('view/agents-session-r2')['kind'], 'panel')
        for restart in (False, True):
            if restart: self.agents = Agents(self.core)
            panel = self.open()
            copy_path = next(row for row in walk(panel['items']) if row.get('text') == 'Copy path')
            self.assertEqual(copy_path['args'], {'text': FILE})
            self.assertIn('Open in Pi is not offered', str(panel))
            self.assertFalse(any(str(row.get('command', '')).startswith('pi.session.open') for row in walk(panel['items'])))

    def test_session_popup_is_declared_before_a_click(self):
        declaration = self.core.value('view/agents-session-r2')
        self.assertIsNotNone(declaration, 'clients need a known view before a popup reply')
        self.assertEqual(declaration['kind'], 'panel')

    def test_ended_gear_keeps_session_inspection_reachable(self):
        self.r.update(state='finished', available=False)
        self.r['data']['agent']['lifecycle'] = 'ended'
        rows = [r for r in self.agents.gear_panel(self.r)['items'] if r.get('command') == 'agents.session']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['text'], 'Session: My conversation')

    def test_session_only_agent_has_one_settings_row(self):
        self.assertTrue(self.agents.has_settings(self.r))
        rows = [r for r in self.agents.settings_panel(self.r)['items'] if r.get('command') == 'agents.session']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['text'], 'Session: My conversation')
        self.assertEqual(rows[0]['args']['resource'], 'r2')

    def test_exact_separate_id_and_path_with_collapsed_details_and_copy(self):
        panel = self.open()
        details = next(r for r in panel['items'] if r.get('text') == 'Details')
        self.assertIs(details['expanded'], False)
        rows = list(walk(details['children']))
        self.assertIn('Session id: ' + SID, [r.get('text') for r in rows])
        self.assertIn('File: ' + FILE, [r.get('text') for r in rows])
        copy_path = next(r for r in rows if r.get('text') == 'Copy path')
        self.assertEqual((copy_path['command'], copy_path['args']), ('client.copy', {'text': FILE}))
        self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))

    def test_filename_mismatch_is_explicit_not_identity_substitution(self):
        panel = self.open()
        self.assertIn("File name doesn't match the session id (forked or continued session)",
                      [r.get('text') for r in panel['items']])
        self.assertIn(SID, json.dumps(panel))
        self.assertIn(OTHER, json.dumps(panel))

    def test_matching_basename_and_unknown_filename_do_not_guess_mismatch(self):
        for file in ('/native/' + SID + '.jsonl', '/native/day_' + SID + '.jsonl', '/native/arbitrary.jsonl'):
            self.r['data']['agent']['session']['native']['file'] = file
            self.assertNotIn("doesn't match", json.dumps(self.open()))

    def test_generic_id_only_session_does_not_invent_a_path(self):
        self.r['name'] = 'Claude'
        self.r.pop('status')
        self.r['data']['agent']['session'] = {'id': SID}
        panel = self.open()
        self.assertIn('File: not reported', [r.get('text') for r in walk(panel['items'])])
        self.assertFalse(any(r.get('text') == 'Copy path' for r in walk(panel['items'])))
        self.assertNotIn('Open in Pi', [r.get('text') for r in walk(panel['items'])])

    def test_malformed_native_file_is_unreported_not_stringified(self):
        self.r['data']['agent']['session']['native'] = {'file': {'path': '/not/a/string'}}
        panel = self.open()
        self.assertFalse(any(r.get('text') == 'Copy path' for r in walk(panel['items'])))
        self.assertNotIn('/not/a/string', json.dumps(panel))

    def test_local_pi_session_wins_over_native_command_inventory_in_every_mode(self):
        self.r['data']['agent']['commands'] = [{'name': 'session'}]
        self.r['data']['agent']['state'] = 'running'
        for mode in ('auto', 'start', 'settle', 'admit', None):
            before = copy.deepcopy(self.agents.send_queue.records)
            self.core.calls.clear()
            reply = self.agents.compose({'resource': 'r2', 'text': '/session', 'mode': mode})
            self.assertEqual(reply['client']['popup']['view'], 'agents-session-r2')
            self.assertEqual(self.agents.send_queue.records, before)
            self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))

    def test_local_session_is_inspection_even_when_pi_unavailable(self):
        self.r['available'] = False
        reply = self.agents.compose({'resource': 'r2', 'text': '/session', 'mode': 'auto'})
        self.assertEqual(reply['client']['popup']['view'], 'agents-session-r2')
        self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))

    def test_session_arguments_refuse_locally_without_recording_or_sending(self):
        self.core.calls.clear()
        with self.assertRaises(VqroError):
            self.agents.compose({'resource': 'r2', 'text': '/session unexpected', 'mode': 'auto'})
        self.assertFalse(self.agents.send_queue.records)
        self.assertFalse(any(m == 'resource.invoke' for m, _ in self.core.calls))

    def test_session_popup_follows_current_binding_and_resource_updates(self):
        other = copy.deepcopy(self.r)
        other['id'] = 'r3'
        other['data']['agent']['session']['id'] = OTHER
        self.core.resources['r3'] = other
        self.core.entries['view/agents-r2'] = {'version': 2, 'value': {
            'owner': 'agents', 'kind': 'panel', 'resource': 'r3', 'items': []}}
        panel = self.open(context={'view': 'agents-r2', 'resource': 'r2', 'resource_kind': 'agent'})
        self.assertIn('Session id: ' + OTHER, [r.get('text') for r in walk(panel['items'])])
        other['data']['agent']['session']['native']['file'] = '/latest saved.jsonl'
        self.agents.event('resource', {'id': 'r3'})
        panel = self.core.live['agents-session-r3']
        self.assertIn('File: /latest saved.jsonl', [r.get('text') for r in walk(panel['items'])])


if __name__ == '__main__':
    unittest.main()
