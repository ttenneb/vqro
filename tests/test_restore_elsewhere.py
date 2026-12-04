"""Running-elsewhere presentation evidence is typed, bounded and pre-dispatch only."""
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
import agent_restore
from pi_restore import restore as pi_restore
from test_pi_restore import Restore as PiFixture
from test_codex_restore import RestoreTests as CodexFixture
from test_claude_restore import RestoreTests as ClaudeFixture
from vqro_ext import VqroError


def live(rid='other', sid='native', kind='agent'):
    return {'id': rid, 'kind': kind, 'state': 'live', 'available': True,
            'data': {'agent': {'lifecycle': 'live', 'session': {'id': sid}}}}


class RefusalMetadata(unittest.TestCase):
    def setUp(self):
        self.record = {'resource': 'old', 'runtime': 'pi', 'session': {'id': 'native'}}

    def envelope(self, rows, entries=None):
        return agent_restore.elsewhere_refusal(self.record, rows, entries)

    def test_exact_positive_other_resource_is_bounded_typed_no_effect_evidence(self):
        self.assertEqual(self.envelope([live()]), {'v': 1, 'kind': 'running_elsewhere',
            'phase': 'pre_dispatch', 'source': 'old', 'runtime': 'pi', 'session': 'native', 'resources': ['other']})

    def test_original_resource_even_different_host_is_not_elsewhere(self):
        self.assertIsNone(self.envelope([dict(live('old'), host='different-host')]))

    def test_unknown_unavailable_ended_or_different_session_never_gets_actions(self):
        for row in (dict(live(), available=False), dict(live(), state='unknown'),
                    dict(live(), state='finished'), live(sid='different'),
                    dict(live(), data={'agent': {'lifecycle': 'unknown', 'session': {'id': 'native'}}})):
            with self.subTest(row=row): self.assertIsNone(self.envelope([row]))

    def test_terminal_uses_explicit_declaration_not_title_or_argv(self):
        terminal = dict(live(kind='terminal'), data={}, name='native', argv=['native'])
        self.assertIsNone(self.envelope([terminal]))
        self.assertEqual(self.envelope([terminal], {'doc/agents/terminals/other': {
            'value': {'session': {'id': 'native'}}}})['resources'], ['other'])

    def test_overflow_invalid_ids_and_malformed_native_values_fail_closed(self):
        for rows in ([live(str(i)) for i in range(33)], [live(rid='x' * 129)],
                     [dict(live(), data={'agent': {'session': []}})]):
            with self.subTest(rows=rows): self.assertIsNone(self.envelope(rows))

    def test_pi_refusal_is_typed_without_launch(self):
        f = PiFixture(); f.setUp(); f.record['resource'] = 'old'
        f.rows = [live(sid=f.record['session']['id'])]
        with patch('pi_restore.launch') as launch:
            result = pi_restore(f.pi, {'view': 'pane', 'record': f.record})
        launch.assert_not_called()
        self.assertEqual(result['refusal']['phase'], 'pre_dispatch')
        self.assertEqual(result['refusal']['resources'], ['other'])

    def test_codex_refusal_is_typed_without_launch(self):
        f = CodexFixture(); f.setUp()
        f.core.resources['other'] = live(sid=f.record['session']['id'])
        with patch('codex_restore.launch') as launch: result = f.restore()
        launch.assert_not_called()
        self.assertEqual(result['refusal']['resources'], ['other'])

    def test_claude_refusal_is_typed_without_spawn(self):
        f = ClaudeFixture(); f.setUp(); f.record['resource'] = 'old'; f.durable = copy.deepcopy(f.record)
        f.existing = [live(sid=f.record['session']['id'])]
        result = f.restore()
        self.assertEqual(result['refusal']['resources'], ['other'])
        self.assertFalse(any(name == 'resource.spawn' for name, _ in f.calls))

    def test_tier1_refusal_is_typed_before_dispatch_fence(self):
        from tier1 import Tier1
        obj = object.__new__(Tier1)
        obj.require_restore_files = lambda record: Path('.')
        obj.require_restore_provider = lambda provider: {'resources': [live(kind='terminal')],
            'entries': {'doc/agents/terminals/other': {'value': {'session': {'id': 'native'}}}}}
        record = dict(self.record, runtime='tier1-pi', provider='backend')
        with self.assertRaises(VqroError) as raised: obj.restore_context(record, record['session'])
        self.assertEqual(raised.exception.kind, 'restore_running_elsewhere')
        self.assertEqual(raised.exception.data['refusal']['resources'], ['other'])

    def test_backend_wire_error_kind_cannot_forge_inprocess_pre_dispatch_evidence(self):
        from tier1 import Tier1
        from agent_restore import ElsewherePreDispatch
        obj = object.__new__(Tier1)
        obj.require_restore_files = lambda record: Path('.')
        def backend(provider):
            raise VqroError('untrusted backend kind', 'restore_running_elsewhere',
                            data={'refusal': self.envelope([live()])})
        obj.require_restore_provider = backend
        with self.assertRaises(VqroError) as raised:
            obj.restore_context(dict(self.record, provider='backend'), self.record['session'])
        self.assertNotIsInstance(raised.exception, ElsewherePreDispatch)

    def test_previous_uncertain_attempt_is_never_relabelled_by_later_live_conflict(self):
        from pi_restore import _attempted
        pi = PiFixture(); pi.setUp(); pi.record['resource'] = 'old'
        pi.rows = [live(sid=pi.record['session']['id'])]
        _attempted.add(pi.record['session']['id'])
        self.assertNotIn('refusal', pi_restore(pi.pi, {'view': 'pane', 'record': pi.record}))
        codex = CodexFixture(); codex.setUp()
        codex.core.resources['other'] = live(sid=codex.record['session']['id'])
        codex.launcher.restorer.attempted.add(codex.record['session']['id'])
        self.assertNotIn('refusal', codex.restore())
        claude = ClaudeFixture(); claude.setUp(); claude.record['resource'] = 'old'
        claude.durable = copy.deepcopy(claude.record)
        claude.existing = [live(sid=claude.record['session']['id'])]
        claude.obj._restore_attempts = {claude.record['session']['id']}
        self.assertNotIn('refusal', claude.restore())

    def test_unknown_native_dispatch_error_is_not_promoted_to_pre_dispatch(self):
        f = PiFixture(); f.setUp()
        with patch('pi_restore.launch', side_effect=VqroError('unknown native effect', 'indeterminate')):
            result = pi_restore(f.pi, {'view': 'pane', 'record': f.record})
        self.assertNotIn('refusal', result)


def load_tests(loader, tests, pattern):
    return loader.loadTestsFromTestCase(RefusalMetadata)


if __name__ == '__main__': unittest.main()
