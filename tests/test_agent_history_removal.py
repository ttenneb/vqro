"""relay-104: restored conversation is ordinary conversation; old preference is retired once."""
import copy
import pathlib
import sys
import unittest
from unittest import mock

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / 'extensions')]
import agents
import agent_transcript as transcript
import collections_state
import tab_stacks
from agent_fixture import FakeCore
import test_agent_pane as source


class HistoryRemoval(unittest.TestCase):
    def test_live_and_restored_rows_keep_the_same_quiet_unattributed_caption(self):
        names = transcript.Names({'r2': {'name': 'Pi'}}, 'r2')
        value = {'role': 'user', 'position': 1, 'content': source.text('Hello'), 'at_ms': 1234567890000}
        restored = dict(value, historical=True, history_label='restored history')
        self.assertEqual(transcript.message_rows('one', value, names, {}),
                         transcript.message_rows('one', restored, names, {}))
        self.assertEqual(transcript.message_rows('one', restored, names, {})[0]['text'], 'unknown sender? · ' + transcript.when(value['at_ms']))
        self.assertNotIn('history_label', transcript.DEFAULT_VIEW)

    def test_profile_contract_has_only_tools_and_thinking(self):
        self.assertEqual(set(agents.VIEW_AXES), {'tools', 'thinking'})
        self.assertEqual(set(collections_state.PROFILE_AXES), {'tools', 'thinking'})
        self.assertEqual(set(tab_stacks.AGENT_PROFILE_DEFAULTS), {'tools', 'thinking'})

    def test_unknown_tail_does_not_claim_messages_are_actually_missing(self):
        names = transcript.Names({'r2': {'name': 'Pi'}}, 'r2')
        self.assertEqual(transcript.rows({}, names, 'tail', presentation=True), [])
        self.assertEqual(transcript.rows({}, names, 'all_retained', presentation=True), [])

    def test_one_short_gap_only_after_known_pane_loss(self):
        names = transcript.Names({'r2': {'name': 'Pi'}}, 'r2')
        values = {('message', str(i)): (1, {'role': 'assistant', 'position': i,
                  'content': source.text(str(i) * 2000), 'final': True}) for i in range(20)}
        with mock.patch.object(transcript, 'BUDGET', 5000):
            rows = transcript.rows(values, names, 'tail', presentation=True)
        notices = [row for row in rows if row.get('group') == transcript.COVERAGE_GROUP]
        self.assertEqual([row['text'] for row in notices], ['Earlier messages not shown'])
        self.assertFalse(notices[0].get('essential'))

    def test_window_pane_and_publication_loss_share_one_notice(self):
        import agent_display
        fixture = source.AgentPane(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        fixture.make_v0()
        values = {('message', str(i)): {'role': 'assistant', 'position': i,
                  'content': source.text(str(i) * 2000), 'final': True} for i in range(100)}
        fixture.feed(source.snapshot(values))
        self.assertGreater(fixture.agents.conversations['r2'].view.dropped, 0)
        with mock.patch.object(transcript, 'BUDGET', 5000):
            panel = fixture.agents.panel(fixture.core.resources['r2'])
        self.assertEqual(sum(row.get('id') == transcript.HISTORY_GAP['id'] for row in panel['items']), 1)
        budget = agent_display.charge('fixture', agent_display.skeleton(panel))
        fitted = agent_display.fit('fixture', panel, budget)
        self.assertEqual(sum(row.get('id') == transcript.HISTORY_GAP['id'] for row in fitted['items']), 1)
        self.assertEqual(fitted['items'][0]['text'], 'Earlier messages not shown')
        self.assertFalse(fitted['items'][0].get('essential'))

    def test_generic_upstream_gap_marker_deduplicates_with_local_loss(self):
        fixture = source.AgentPane(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        fixture.make_v0()
        values = dict(source.CONVERSATION)
        values['notice', 'upstream'] = {'text': 'Earlier messages not shown', 'display_hint': 'conversation_gap'}
        fixture.feed(source.snapshot(values))
        fixture.agents.conversations['r2'].view.window['dropped'] = 1
        panel = fixture.agents.panel(fixture.core.resources['r2'])
        gaps = [row for row in panel['items'] if row.get('id') == transcript.HISTORY_GAP['id']]
        self.assertEqual(len(gaps), 1)
        self.assertFalse(any('Pi notice: Earlier messages' in row.get('text', '') for row in panel['items']))
        self.assertFalse(gaps[0].get('essential'))

    def test_live_gap_hints_are_generic_and_unknown_values_are_ignored(self):
        known = {'text': 'Earlier messages not shown', 'display_hint': 'conversation_gap'}
        self.assertEqual(transcript.notice_rows([(None, known)], 'Any runtime'), [transcript.HISTORY_GAP])
        for hint in ('future-hint', None, False, 7, {}, []):
            unknown = {'text': 'ordinary notice', 'display_hint': hint}
            rows = transcript.entity_rows('notice', 'future', unknown, 'Any runtime')
            self.assertIn('ordinary notice', rows[0]['text'])
            self.assertNotEqual(rows[0].get('id'), transcript.HISTORY_GAP['id'])
            self.assertIn('ordinary notice', transcript.notice_rows([(None, unknown)])[0]['text'])
        empty = {'text': '', 'display_hint': 'conversation_gap'}
        self.assertEqual(transcript.entity_rows('notice', 'empty', empty), [])
        self.assertEqual(transcript.notice_rows([(None, empty)]), [])

    def test_migration_drops_only_retired_values_in_all_three_namespaces(self):
        core = FakeCore()
        keys = [agents.VIEW_PANE + 'r2', agents.VIEW_DEFAULTS, 'doc/collections/profiles/s']
        old = {'history_label': 'hidden', 'values': {'history': 'hide', 'tools': 'show', 'future': 7},
               'view': {'history_label': 'shown', 'thinking': 'hide'}, 'future': {'keep': True}}
        for key in keys:
            core.entries[key] = {'version': 3, 'value': copy.deepcopy(old)}
        untouched = 'doc/unrelated'
        core.entries[untouched] = {'version': 3, 'value': copy.deepcopy(old)}
        app = agents.Agents(core)
        wanted = {'values': {'tools': 'show', 'future': 7}, 'view': {'thinking': 'hide'}, 'future': {'keep': True}}
        for key in keys:
            self.assertEqual(core.value(key), wanted)
        self.assertEqual(core.value(untouched), old)
        count = len(core.transactions)
        app.migrate_view_profiles()
        self.assertEqual(len(core.transactions), count)
        # Undo is ordinary workspace state. Operational offer must not reapply it.
        core.apply([{'op': 'set', 'key': key, 'value': old, 'expect': core.version(key)} for key in keys], 'fixture undo')
        app.migrate_view_profiles()
        agents.Agents(core)
        for key in keys:
            self.assertEqual(core.value(key), old)

    def test_uncertain_claim_and_workspace_effects_never_replay(self):
        import contextlib
        import io
        from coordination_store import MemoryStore
        from vqro_ext import VqroError
        for failure in ('claim_after', 'workspace_before', 'workspace_after'):
            with self.subTest(failure=failure):
                core = FakeCore()
                key = 'doc/collections/profiles/s'
                old = {'values': {'history': 'show', 'tools': 'summary'}}
                core.entries[key] = {'version': 1, 'value': copy.deepcopy(old)}
                store = MemoryStore(domain='agents', byte_limit=512 * 1024)
                core.operational_stores['agents'] = store
                original = core.apply
                if failure == 'claim_after':
                    store.fault = 'after'
                else:
                    def uncertain(ops, note=''):
                        if not any(op['key'] == key for op in ops):
                            return original(ops, note)
                        if failure == 'workspace_after':
                            original(ops, note)
                        raise VqroError('unconfirmed fixture effect', 'indeterminate')
                    core.apply = uncertain
                with contextlib.redirect_stderr(io.StringIO()):
                    agents.Agents(core)
                self.assertIn('agents.restart_all', core.handlers)
                core.apply = original
                count = len(core.transactions)
                agents.Agents(core)
                self.assertEqual(len(core.transactions), count, 'an offered range must not be replayed')
                core.apply([{'op': 'set', 'key': key, 'value': old, 'expect': core.version(key)}], 'fixture undo')
                count = len(core.transactions)
                agents.Agents(core)
                self.assertEqual(core.value(key), old)
                self.assertEqual(len(core.transactions), count)

    def test_large_record_is_cleaned_alone_not_silently_skipped(self):
        core = FakeCore()
        key = 'doc/collections/profiles/large'
        future = 'x' * (agents.PROFILE_ADOPTION_BYTES + 100)
        core.entries[key] = {'version': 1, 'value': {'values': {'history': 'show', 'future': future}}}
        agents.Agents(core)
        self.assertEqual(core.value(key), {'values': {'future': future}})

    def test_cleanup_is_not_limited_to_four_adoption_passes(self):
        core = FakeCore()
        for index in range(600):
            core.entries['doc/collections/profiles/' + str(index).zfill(4)] = {
                'version': 1, 'value': {'values': {'history': 'show', 'tools': 'summary'}}}
        agents.Agents(core)
        self.assertTrue(all('history' not in entry['value']['values'] for key, entry in core.entries.items()
                            if key.startswith('doc/collections/profiles/')))
        self.assertLessEqual(len(core.operational_stores['agents'].snapshot()), 1,
                             'one bounded cursor, not per-document claims')


if __name__ == '__main__':
    unittest.main()
