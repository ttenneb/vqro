"""Publish the actual adaptive agents panel through the real core contract.

The fake item-stream fixture supplies producer input only; admission is checked
by vqro serve --fake in Sandbox, not by a Python mirror of panel_contract.rs.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', ROOT / 'extensions'))
sys.path.insert(0, str(EXT))
from vqro_testing import Sandbox
import test_agent_pane as source
from test_thinking_chunks import entities


@unittest.skipIf(sys.platform == 'win32', 'the existing private Integration sandbox is Unix-only')
class AgentsPanelRealContract(unittest.TestCase):
    def test_native_adoption_attribution_survives_restart_and_repairs_inheritance(self):
        binary = Path(os.environ.get('CARGO_TARGET_DIR', ROOT / 'target')) / 'debug' / 'vqro'
        if not binary.is_file():
            self.skipTest('build vqro before checking native adoption history')
        with tempfile.TemporaryDirectory(prefix='vph-') as directory:
            sandbox = Sandbox(EXT, {'entries': {}}, binary=binary, root=Path(directory) / 's')
            try:
                sandbox.prepare().start()
                sandbox.client.apply([{'op': 'set', 'key': 'extension/agents', 'value': {
                    'argv': [sys.executable, str(ROOT / 'tests/fixtures/profile_adoption_probe.py'),
                             str(sandbox.ext), str(sandbox.root / 'phase'),
                             str(ROOT / 'tests/fixtures/agent_view_live_chain.json')], 'enabled': True}}])

                def observe():
                    return sandbox.client.call('workspace.snapshot').get('live', {}).get(
                        'profile-proof', {}).get('probe', {})

                seeded = sandbox.client.wait(observe, lambda value: value.get('phase') == 'seed', 30)
                adoption = seeded['adoption']
                self.assertTrue(adoption['author'].startswith('client:'), adoption)
                self.assertEqual(adoption['actor'], 'extension:agents')
                self.assertEqual(adoption['principal'], 'extension:agents')
                self.assertEqual(seeded['global']['values']['thinking'], 'hide')
                self.assertEqual(len(adoption['changes']), 3)
                self.assertTrue(all(change['before']['version'] < change['after_version']
                                    for change in adoption['changes']))
                # Replay the actual final human preferences, not the adoption-era
                # global default. Owner writes must survive the automatic repair.
                fixture = json.loads((ROOT / 'tests/fixtures/agent_view_live_chain.json').read_text())
                keys = ('doc/settings/agents', 'doc/agents/view/r276')
                sandbox.client.apply([{'op': 'set', 'key': key,
                                       'value': fixture['current']['entries'][key]['value']} for key in keys],
                                     'fixture: later human view choices')
                chosen = {key: sandbox.client.call('workspace.snapshot')['entries'][key] for key in keys}
                sandbox.stop()
                sandbox.start(seed=False)
                repaired = sandbox.client.wait(observe, lambda value: value.get('phase') == 'repair', 30)
                self.assertEqual(repaired['adoption'], adoption, 'public history survives the real core restart')
                self.assertEqual(repaired['global'], chosen[keys[0]]['value'])
                self.assertEqual(repaired['user'], chosen[keys[1]]['value'])
                self.assertEqual(repaired['direct']['values']['thinking'], 'summary')
                self.assertNotIn('thinking', repaired['pane']['values'])
                self.assertEqual(repaired['effective']['thinking'], 'summary')
                snapshot = sandbox.client.call('workspace.snapshot')
                for key in keys:
                    self.assertEqual(snapshot['entries'][key], chosen[key], 'no human preference rewrite')
            finally:
                sandbox.cleanup()
            self.assertEqual(sandbox.leftovers, [], 'private core must leave no processes behind')

    def test_native_activity_states_pass_real_publication_contract(self):
        binary = Path(os.environ.get('CARGO_TARGET_DIR', ROOT / 'target')) / 'debug' / 'vqro'
        if not binary.is_file():
            self.skipTest('build vqro before checking the real panel publication contract')
        fixture = source.AgentPane()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.make_v0()
        resource = fixture.core.resources['r2']
        with tempfile.TemporaryDirectory(prefix='vpa-') as directory:
            sandbox = Sandbox(EXT, {'entries': {}}, binary=binary, root=Path(directory) / 's')
            try:
                sandbox.prepare().start()
                for placement in ('ordinary', 'stack'):
                    for mode in ('summary', 'show'):
                        node = {'view': 'agents-r2'}
                        fixture.core.entries['doc/agents/view/r2'] = {'version': 1, 'value': {
                            'values': {'thinking': mode, 'tools': mode}}}
                        if placement == 'stack':
                            fixture.core.entries['doc/profile/activity'] = {'version': 1, 'value': {
                                'values': {'thinking': mode, 'tools': mode}}}
                            node = {'presentation': 'stack', 'id': 's', 'title': 'Activity contract',
                                    'profiles': {'agent-view': 'doc/profile/activity'},
                                    'tabs': [{'id': 'a', 'title': 'Agent', 'node': node}]}
                        fixture.core.entries['layout/activity'] = {'version': 1, 'value': node}
                        for phase in ('idle', 'thinking', 'tools', 'writing', 'waiting', 'finished'):
                            with self.subTest(placement=placement, mode=mode, phase=phase):
                                values = {('message', 'u'): {'position': 0, 'role': 'user', 'final': True,
                                                             'content': source.text('Inspect')}}
                                if phase != 'idle':
                                    values['message', 'thought'] = {'position': 1, 'role': 'thought',
                                        'final': phase != 'thinking', 'content': source.text('Native reasoning')}
                                if phase in ('tools', 'writing', 'waiting', 'finished'):
                                    values['tool', 'tool'] = {'position': 2, 'title': 'read',
                                        'status': 'running' if phase == 'tools' else 'completed'}
                                if phase in ('writing', 'waiting', 'finished'):
                                    values['message', 'reply'] = {'position': 3, 'role': 'assistant',
                                        'final': phase != 'writing', 'content': source.text('Native reply')}
                                resource['data']['agent'].update(state=('requires_action' if phase == 'waiting'
                                    else 'idle' if phase in ('idle', 'finished') else 'running'))
                                fixture.feed(source.snapshot(values))
                                panel = fixture.agents.panel(resource)
                                spinning = [row for row in panel['items'] if row.get('spinner')]
                                expected = {'thinking': 'thinking:thought' if mode == 'summary' else 'th:thought',
                                            'tools': 'g:tool' if mode == 'summary' else 't:tool', 'writing': 'turn:u'}
                                self.assertEqual([row['id'] for row in spinning], [expected[phase]] if phase in expected else [])
                                for row in spinning:
                                    self.assertEqual(row['style'], 'plain')
                                    self.assertFalse(row.get('essential'))
                                    self.assertNotEqual(row.get('compact'), 'omit')
                                self.assertNotIn('working:', json.dumps(panel))
                                sandbox.client.call('view.publish', {'view': 'native-activity', 'content': panel})
            finally:
                sandbox.cleanup()
            self.assertEqual(sandbox.leftovers, [], 'private core must leave no processes behind')

    def test_chunked_thought_panel_passes_real_publication_contract(self):
        binary = Path(os.environ.get('CARGO_TARGET_DIR', ROOT / 'target')) / 'debug' / 'vqro'
        if not binary.is_file():
            self.skipTest('build vqro before checking the real panel publication contract')
        fixture = source.AgentPane()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.make_v0()
        fixture.core.entries['doc/agents/view/r2'] = {'version': 1, 'value': {
            'thinking': 'show', 'values': {'thinking': 'show', 'tools': 'summary'}}}
        # No extension/provider declarations: only a private fake core performs
        # admission. Sandbox strips inherited endpoints and disables providers.
        with tempfile.TemporaryDirectory(prefix='vpc-') as directory:
            sandbox = Sandbox(EXT, {'entries': {}}, binary=binary, root=Path(directory) / 's')
            try:
                sandbox.prepare().start()
                self.assertEqual(sandbox.info['canary']['status'], 'pass')
                # Prove this binary enforces the actual omit-on-interactive rule,
                # rather than accepting everything or failing on view ownership.
                with self.assertRaisesRegex(RuntimeError, 'malformed optional panel adaptive/presentation declaration'):
                    sandbox.client.call('view.publish', {'view': 'omit-control', 'content': {
                        'items': [{'text': 'Cannot omit an action', 'command': 'unused', 'compact': 'omit'}]}})
                for placement, chunked in ((p, c) for p in ('ordinary', 'stack') for c in (False, True)):
                    with self.subTest(placement=placement, chunked=chunked):
                        node = {'view': 'agents-r2'}
                        if placement == 'stack':
                            fixture.core.entries['doc/profile/contract'] = {'version': 1, 'value': {
                                'values': {'thinking': 'show', 'tools': 'summary'}}}
                            node = {'presentation': 'stack', 'id': 's', 'title': 'Contract',
                                    'profiles': {'agent-view': 'doc/profile/contract'},
                                    'tabs': [{'id': 'a', 'title': 'Agent', 'node': node}]}
                        fixture.core.entries['layout/contract'] = {'version': 1, 'value': node}
                        text = 'Upgrade retained reasoning'
                        values = ({key: record[1] for key, record in entities(text).items()} if chunked else {
                            ('message', 'm'): {'position': 1, 'role': 'assistant', 'final': True,
                                              'content': [{'type': 'thought', 'text': text}]}})
                        fixture.feed(source.snapshot(values))
                        panel = fixture.agents.panel(fixture.core.resources['r2'])
                        self.assertIn('adaptive', panel)
                        thought = next(row for row in source.all_rows(panel['items']) if row.get('id') == 'th:m')
                        self.assertNotIn('presentation', thought)
                        if chunked:
                            self.assertEqual(thought['on_toggle']['command'], 'agents.thinking_detail')
                            self.assertTrue(thought['menu'])
                        result = sandbox.client.call('view.publish', {'view': 'agents-contract', 'content': panel})
                        self.assertEqual(result['outcome'], 'accepted')
                        snapshot = sandbox.client.call('workspace.snapshot')
                        self.assertEqual(snapshot['live']['agents-contract'], panel)
                # A multiline warn/error notice: its blank line is a safety row, never omittable.
                for severity in ('warn', 'error'):
                    with self.subTest(notice=severity):
                        fixture.feed(source.snapshot({('notice', 'n'): {
                            'position': 1, 'text': 'first\n\nlast', 'severity': severity}}))
                        panel = fixture.agents.panel(fixture.core.resources['r2'])
                        result = sandbox.client.call('view.publish', {'view': 'agents-contract', 'content': panel})
                        self.assertEqual(result['outcome'], 'accepted')
            finally:
                sandbox.cleanup()
            self.assertEqual(sandbox.leftovers, [], 'private core must leave no processes behind')


if __name__ == '__main__':
    unittest.main()
