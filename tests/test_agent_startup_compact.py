"""Compact startup uses existing table/detail/copy primitives, never native invocation."""
import copy
import json
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions'))
import agent_transcript as transcript
import test_agent_pane as pane


FACTS = {
    'runtime': {'name': 'Pi', 'version': '1.5.2', 'version_source': 'cli:--version'},
    'model': 'reported-model', 'cwd': '/fixture/user/project', 'skills_scope': 'available',
    'instructions': [{'path': '/fixture/project/AGENTS.md'}],
    'skills': [{'name': 'review', 'path': '/fixture/skills/review/SKILL.md', 'description': 'Review every change'}],
    'prompts': [{'name': 'plan', 'path': '/fixture/prompts/plan.md', 'description': 'Plan before editing'}],
    'commands': [{'name': 'search-config', 'kind': 'extension',
                  'path': '/fixture/user/node_modules/@scope/search-suite/src/index.ts', 'description': 'Configure search'}],
    'plugins': [{'name': 'native-plugin', 'version': '2.3', 'enabled': False, 'path': '/fixture/plugins/native'}],
    'mcp': [{'name': 'docs', 'status': 'native_future_status'}],
    'extensions': [{'name': 'vqro-testing', 'kind': 'extension', 'scope': 'user', 'state': 'loaded',
                    'path': '/fixture/extensions/vqro-testing.ts',
                    'description': 'vqro testing checks: adds setup-policy notes to instructions'},
                   {'name': 'rewrite', 'kind': 'hook', 'state': 'active', 'transforms': ['input', 'tool_calls', 'system_prompt']}],
    'sources': {'runtime': 'cli:--version', 'model': 'rpc:get_state', 'cwd': 'vqro:launch',
                'instructions': 'rpc:instructions', 'skills': 'rpc:skills', 'prompts': 'rpc:prompts',
                'commands': 'rpc:get_commands', 'plugins': 'rpc:plugin/installed',
                'mcp': 'rpc:mcp', 'extensions': 'rpc:get_commands'},
    'incomplete': ['extensions'], 'native': {'secret': 'never expose unrecognized extras'},
}


def encoded(value):
    return json.dumps(value, ensure_ascii=False)


class CompactStartup(unittest.TestCase):
    def rows(self, facts=FACTS):
        return transcript.startup_rows(copy.deepcopy(facts), resource='r2')

    def table(self, category, facts=FACTS):
        return transcript.startup_table(copy.deepcopy(facts), category, 'Start-up')

    def test_plain_identity_has_no_dropdown_and_categories_start_collapsed(self):
        with mock.patch.object(transcript.os.path, 'expanduser', return_value='/fixture/user'):
            rows = self.rows()
        identity = rows[0]
        self.assertEqual(identity['id'], 'startup:identity')
        self.assertEqual(identity['text'], 'Pi 1.5.2 · reported-model · ~/project')
        self.assertNotIn('children', identity)
        self.assertNotIn('expanded', identity)
        self.assertEqual(identity['style'], 'plain')
        self.assertEqual(len(rows), 1, 'catalogs do not create normal default rows')
        categories = {a['args']['category']: a for a in identity['menu']}
        for field, title in (('skills', 'Skills · 1'), ('commands', 'Extension commands · 1'), ('extensions', 'Extensions · 2')):
            action = categories[field]
            self.assertIn(title, action['label'])
            self.assertEqual(action['command'], 'agents.startup')
            self.assertEqual(action['args'], {'resource': 'r2', 'selected_resource': 'r2', 'category': field})

    def test_plain_identity_is_keyboard_selectable_without_a_dropdown(self):
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions' / 'clients'))
        import vqro_client_model as client
        identity = self.rows()[0]
        self.assertTrue(client.selectable(identity))
        self.assertNotIn('children', identity)
        self.assertEqual(identity['command'], 'agents.startup')
        self.assertEqual(identity['args']['category'], 'identity')

    def test_identity_is_feature_free_and_catalog_commands_survive_older_clients(self):
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions' / 'clients'))
        import vqro_client_model as client
        identity = self.rows()[0]
        self.assertNotIn('requires', identity)
        self.assertNotIn('child_table', identity)
        drawn = client.rows({'items': [identity]}, open={'startup:skills': True}, features=set(client.BASE_FEATURES) - {'child_table'})
        self.assertEqual(len(drawn), 1)
        shown = encoded(drawn)
        self.assertNotIn('unsupported', shown.lower())
        self.assertTrue(any(a.get('args', {}).get('category') == 'skills' for a in identity['menu']))
        table = encoded(self.table('skills'))
        self.assertIn('review', table)
        self.assertIn('/fixture/skills/review/SKILL.md', table)

    def test_all_existing_fields_sources_and_testing_facts_remain_reachable(self):
        expected = {
            'identity': ('Pi 1.5.2', 'reported-model', '/fixture/user/project', 'cli:--version', 'rpc:get_state', 'vqro:launch', 'Incomplete', 'extensions'),
            'instructions': ('/fixture/project/AGENTS.md', 'rpc:instructions'),
            'skills': ('Available skills', 'review', '/fixture/skills/review/SKILL.md', 'Review every change', 'rpc:skills'),
            'prompts': ('plan', '/fixture/prompts/plan.md', 'Plan before editing', 'rpc:prompts'),
            'commands': ('search-config', '/fixture/user/node_modules/@scope/search-suite/src/index.ts', 'Configure search', 'rpc:get_commands'),
            'plugins': ('native-plugin', '2.3', 'disabled', '/fixture/plugins/native', 'rpc:plugin/installed'),
            'mcp': ('docs', 'native_future_status', 'rpc:mcp'),
            'extensions': ('vqro-testing', 'loaded', 'user', 'setup-policy notes', '/fixture/extensions/vqro-testing.ts',
                           'rewrite', 'active', 'may change input', 'may change tool calls', 'may change system prompt', 'rpc:get_commands', 'partial'),
        }
        for category, facts in expected.items():
            with self.subTest(category=category):
                panel = self.table(category)
                shown = encoded(panel)
                for fact in facts:
                    self.assertIn(fact, shown)
                self.assertNotIn('never expose', shown)
                self.assertNotIn('links.open', shown)
                if category != 'identity':
                    self.assertEqual([c['label'] for c in panel['columns']], ['Name', 'From', 'Notes'])
                    self.assertTrue(panel['search'])

    def test_path_display_shortening_never_changes_copy_targets(self):
        table = self.table('commands')
        row = next(r for r in table['items'] if r.get('columns'))
        raw = FACTS['commands'][0]['path']
        self.assertEqual(row['columns'][1], '@scope/search-suite')
        self.assertEqual(row['copy'], raw)
        self.assertIn(raw, encoded(row['detail_panel']))
        self.assertTrue(any(m['command'] == 'client.copy' for m in row.get('menu', [])))
        for path, display in (('/fixture/user/project', '~/project'),
                              ('/fixture/node_modules/plain-package/index.js', 'plain-package'),
                              ('Z:\\native\\node_modules\\@scope\\pkg\\index.ts', '@scope/pkg'),
                              ('builtin:mcp', 'builtin:mcp')):
            with self.subTest(path=path), mock.patch.object(transcript.os.path, 'expanduser', return_value='/fixture/user'):
                self.assertEqual(transcript.startup_path_short(path), display)

    def test_unknown_empty_and_partial_counts_are_distinct(self):
        for facts, expected in (({'runtime': {'name': 'Pi'}}, {'skills': 'unknown', 'commands': 'unknown', 'extensions': 'unknown'}),
                                ({'skills': [], 'commands': [], 'extensions': []}, {'skills': '0', 'commands': '0', 'extensions': '0'}),
                                ({'skills': [], 'incomplete': ['skills']}, {'skills': 'unknown', 'commands': 'unknown', 'extensions': 'unknown'})):
            with self.subTest(facts=facts):
                actions = {a['args']['category']: a for a in self.rows(facts)[0]['menu']}
                for field, count in expected.items():
                    self.assertIn(' · ' + count, actions[field]['label'])
        partial = next(a for a in self.rows()[0]['menu'] if a['args']['category'] == 'extensions')
        self.assertIn('partial', partial['label'])

    def test_category_expansion_is_existing_client_state_not_a_saved_setting(self):
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions' / 'clients'))
        import vqro_client_model as client
        content = {'items': self.rows()}
        first = client.rows(content)
        self.assertEqual([r['item']['id'] for r in first], ['startup:identity'])
        opened = client.rows(content, open={'startup:skills': True, 'startup:identity': True})
        self.assertEqual([r['item']['id'] for r in opened], ['startup:identity'],
                         'old local expansion state cannot resurrect inline catalog bodies')
        self.assertEqual(client.rows(content), first)

    def test_every_existing_visible_fact_survives_new_table_budget_omissions(self):
        facts = {'skills_scope': 'available', 'skills': [
            {'name': f'UNIQUE-SKILL-{i}', 'path': f'/fixture/{i}/' + 'p' * 4000,
             'description': f'DESCRIPTION-{i} ' + 'd' * 1000} for i in range(256)]}
        previous = transcript.startup_row(facts, hint=False)
        reachable = encoded(self.rows(facts)) + encoded(self.table('identity', facts)) + encoded(self.table('skills', facts))
        for row in previous['children']:
            if row.get('type') != 'header' and 'pane limit' not in row.get('text', ''):
                with self.subTest(fact=row['text'][:40]):
                    self.assertIn(row['text'], reachable)
                    if row.get('copy'):
                        self.assertIn(row['copy'], reachable)

    def test_new_tables_keep_overbound_path_guards_and_native_command_kind(self):
        oversized = '/' + 'x' * 4096
        facts = {'runtime': {'name': 'Pi'}, 'cwd': oversized, 'commands': [
            {'name': 'builtin-command', 'kind': 'builtin', 'path': oversized}],
            'extensions': [{'name': 'commands-only', 'state': 'loaded'}]}
        table = self.table('commands', facts)
        self.assertIn('Commands', table['title'])
        self.assertNotIn('Extension commands', table['title'])
        self.assertNotIn('x' * 100, encoded(table))
        row = next(row for row in table['items'] if row.get('columns'))
        self.assertEqual(row['copy'], 'builtin-command')
        extension = encoded(self.table('extensions', facts))
        for unsupported in ('may change input', 'may change tool calls', 'may change system prompt'):
            self.assertNotIn(unsupported, extension)
        self.assertIn('Folder not reported', encoded(self.table('identity', facts)))

    def test_projection_is_readonly_and_startup_shares_the_recursive_panel_budget(self):
        original = copy.deepcopy(FACTS)
        self.rows(original)
        for category in ('identity', 'instructions', 'skills', 'prompts', 'commands', 'plugins', 'mcp', 'extensions'):
            self.table(category, original)
        self.assertEqual(original, FACTS)
        huge = dict(FACTS, skills=[{'name': f'skill-{i}', 'path': '/' + 'p' * 4095, 'description': 'd' * 1024} for i in range(256)])
        messages = {('message', 'latest'): (1, {'position': 1, 'role': 'assistant', 'content': pane.text('NEWEST MESSAGE')})}
        messages[('startup', 'current')] = (1, huge)
        rows = transcript.rows(messages, transcript.Names({'r2': {'name': 'Pi'}}, 'r2'))
        self.assertLessEqual(len(encoded(rows).encode()), transcript.BUDGET)
        self.assertIn('NEWEST MESSAGE', encoded(rows))
        for category in ('skills', 'commands', 'extensions'):
            self.assertTrue(any(a.get('args', {}).get('category') == category for row in rows for a in row.get('menu', [])),
                            'budget never removes a category access point')
        for category in ('skills', 'extensions'):
            panel = self.table(category, huge)
            self.assertLessEqual(len(encoded(panel).encode()), transcript.BUDGET)
            self.assertTrue(all(len(encoded(row).encode()) <= transcript.BUDGET for row in panel['items']))


class StartupPopup(unittest.TestCase):
    setUp = pane.AgentPane.setUp
    feed = pane.AgentPane.feed

    def test_popup_is_predeclared_readonly_and_keeps_its_displayed_resource(self):
        self.feed(pane.snapshot({('startup', 'current'): FACTS}))
        self.assertIn('view/agents-startup-skills-r2', self.core.entries)
        self.core.calls.clear()
        result = self.agents.startup({'resource': 'r2', 'selected_resource': 'r2', 'category': 'skills',
                                     'context': {'view': 'agents-r7', 'resource': 'r7', 'resource_kind': 'agent'}})
        self.assertEqual(result['client']['popup']['view'], 'agents-startup-skills-r2')
        shown = encoded(self.core.live['agents-startup-skills-r2'])
        self.assertIn('/fixture/skills/review/SKILL.md', shown)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        self.assertFalse(any(method in ('workspace.apply', 'workspace.transact') for method, _ in self.core.calls))

    def test_unknown_category_cannot_open_an_undeclared_view_and_gone_clears_details(self):
        self.feed(pane.snapshot({('startup', 'current'): FACTS}))
        self.core.calls.clear()
        with self.assertRaises(pane.VqroError):
            self.agents.startup({'resource': 'r2', 'category': '../outside'})
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        self.agents.startup({'resource': 'r2', 'category': 'skills'})
        self.agents.publish_gone('r2')
        shown = encoded(self.core.live['agents-startup-skills-r2'])
        self.assertIn('no longer current', shown)
        self.assertNotIn('/fixture/skills/review', shown)
        self.assertNotIn('r2', self.agents.open_startup)

    def test_open_table_tracks_startup_revisions_and_removal_without_resource_events(self):
        self.feed(pane.snapshot({('startup', 'current'): FACTS}))
        self.agents.startup({'resource': 'r2', 'category': 'skills'})
        self.feed(pane.line({'op': 'put', 'seq': 1, 'kind': 'startup', 'id': 'current', 'rev': 2,
                             'value': {'skills': [{'name': 'later', 'path': '/fixture/later'}]}}))
        shown = encoded(self.core.live['agents-startup-skills-r2'])
        self.assertIn('later', shown)
        self.assertNotIn('/fixture/skills/review', shown)
        self.feed(pane.line({'op': 'remove', 'seq': 2, 'kind': 'startup', 'id': 'current', 'rev': 3}))
        self.assertNotIn('later', encoded(self.core.live['agents-startup-skills-r2']))


if __name__ == '__main__':
    unittest.main()
