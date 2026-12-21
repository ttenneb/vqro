"""Relay-107: ordinary panes retain their pre-collections view modes on upgrade.

Real Agents startup/adoption and published panel, in-memory backend only. Unlike
legacy transcript tests these assertions inspect panel(), the actual UI source.
"""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import agents
from agent_fixture import FakeCore
import test_agent_pane as source

# Native supervised-extension wire shape: transport author is not provenance.
NATIVE_ADOPTION = {'author': 'client:fixture:2', 'actor': 'extension:agents', 'principal': 'extension:agents'}


class LiveAdoptionChain(unittest.TestCase):
    def start(self, proof=True):
        fixture = json.loads((Path(__file__).parent / 'fixtures/agent_view_live_chain.json').read_text())
        core = FakeCore()
        core.entries.update(copy.deepcopy(fixture['current']['entries']))
        core.history = list(reversed(fixture['history']['txns'])) if proof else []
        return core, agents.Agents(core), fixture['current']['entries']

    def test_live_chain_restores_own_choices_and_current_inheritance_not_old_defaults(self):
        core, app, original = self.start()
        direct = {'r134', 'r165', 'r172', 'r249', 'r252', 'r260'}
        inherited = {'r160', 'r169', 'r205', 'r210', 'r212', 'r267'}
        for rid in direct | inherited:
            with self.subTest(rid=rid):
                key = agents.VIEW_PANE + rid
                self.assertEqual(app.view_of(rid)['thinking'], 'summary')
                self.assertEqual(app.view_of(rid)['tools'], 'summary')
                if rid in direct:
                    self.assertEqual(core.value(key)['values']['thinking'], 'summary')
                else:
                    self.assertNotIn('thinking', core.value(key)['values'])
                self.assertEqual({k: v for k, v in core.value(key).items() if k != 'values'},
                                 {k: v for k, v in original[key]['value'].items() if k != 'values'})
        for key in (agents.VIEW_DEFAULTS, agents.VIEW_PANE + 'r276', agents.VIEW_PANE + 'r80'):
            self.assertEqual(core.entries[key], original[key], 'later human choices and unshadowed panes stay exact')
        self.assertEqual(app.view_of('r276')['thinking'], 'show')
        self.assertEqual(app.view_of('r80')['thinking'], 'show')
        self.assertEqual(app.unrepaired_view_modes, 0)
        # Inheritance remains live after another legitimate global change.
        core.entries[agents.VIEW_DEFAULTS]['value']['view']['thinking'] = 'hide'
        for rid in inherited:
            self.assertEqual(app.view_of(rid)['thinking'], 'hide')
        for rid in direct:
            self.assertEqual(app.view_of(rid)['thinking'], 'summary')

    def test_evicted_live_chain_preserves_hide_and_counts_only_unproven_shadows(self):
        core, app, original = self.start(proof=False)
        for key, entry in original.items():
            self.assertEqual(core.entries[key], entry)
        self.assertEqual(app.unrepaired_view_modes, 12)
        self.assertEqual(app.view_of('r276')['thinking'], 'show')


class UpgradedOrdinaryPane(unittest.TestCase):
    def start(self, adopted=False, many_tools=False, proof=True):
        core = FakeCore()
        saved = {'tools': 'summary', 'thinking': 'summary', 'system': 'summary'}
        if adopted:
            # The collections-era adoption preserved the legacy field, but its
            # narrower axes inserted hide into values, shadowing that field.
            saved['values'] = {'tools': 'summary', 'thinking': 'hide'}
        key = agents.VIEW_PANE + 'r2'
        core.entries[key] = {'version': 7, 'value': copy.deepcopy(saved)}
        if adopted and proof:
            core.history = [{'id': 4, **NATIVE_ADOPTION, 'note': 'agents: adopt standalone presentation profile values',
                             'changes': [{'key': key, 'after_version': 7, 'before': {'version': 6,
                                          'value': {k: v for k, v in saved.items() if k != 'values'}}}]}]
        core.entries['layout/upgrade-main'] = {'version': 4, 'value': {
            'split': 'h', 'children': [{'view': 'upgrade-sidebar'}, {'tabs': [
                {'title': 'Shell', 'node': {'view': 'upgrade-shell'}},
                {'title': 'Agents', 'node': {'split': 'h', 'children': [
                    {'view': 'agents-r2'}, {'tabs': [{'title': 'Other', 'node': {'view': 'agents-r7'}}], 'active': 0}]}}
            ], 'active': 1}]}}
        fixture = source.AgentPane()
        with patch.object(source, 'FakeCore', return_value=core):
            fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.make_v0()
        if many_tools:
            core.providers['items']['capabilities']['items.stream'].update(entities=128, entity_bytes=512 * 1024)
            fixture.agents.conversations['r2'].view = agents.AgentItemView(max_entities=128, max_entity_bytes=512 * 1024)
        values = {
            ('message', 'question'): {'position': 1, 'role': 'user', 'content': source.text('Inspect'), 'final': True},
            ('message', 'thought'): {'position': 2, 'role': 'thought', 'content': source.text('Retained thinking'), 'final': True},
        }
        count = 24 if many_tools else 2
        for index in range(count):
            values['tool', str(index)] = {'position': index + 3, 'title': 'read', 'status': 'completed',
                                         'input': {'path': 'file-' + str(index)},
                                         'content': source.text('output ' + ('x' * 4000 if many_tools else str(index)))}
        values['message', 'reply'] = {'position': count + 3, 'role': 'assistant', 'content': source.text('Final reply'), 'final': True}
        fixture.feed(source.snapshot(values, coverage='tail'))
        return core, fixture.agents, fixture.agents.panel(core.resources['r2'])

    @staticmethod
    def modes(core, placement, **settings):
        values = {'tools': 'summary', 'thinking': 'summary', **settings}
        core.entries[agents.VIEW_PANE + 'r2'] = {'version': 20, 'value': {**values, 'values': values}}
        if placement != 'ordinary':
            core.entries['doc/custom-stack-profile'] = {'version': 3, 'value': {'values': values}}
            stack = {'presentation': 'stack', 'id': 's', 'title': 'Helpers',
                     'profiles': {'agent-view': 'doc/custom-stack-profile'},
                     'tabs': [{'id': 'a', 'title': 'Agent', 'node': {'view': 'agents-r2'}}]}
            if placement == 'stack':
                core.entries['layout/upgrade-main']['value'] = stack
            else:
                core.entries['layout/stack-copy'] = {'version': 1, 'value': stack}

    def test_shared_client_fixtures_are_actual_python_publications(self):
        import json
        from agent_view_fixture import cases
        expected = json.loads((Path(__file__).parent / 'fixtures/client/agent-view-modes.json').read_text())
        self.assertEqual({'cases': cases()}, expected)

    def test_axis_matrix_uses_the_actual_publication_for_ordinary_and_stack(self):
        import itertools
        for placement in ('ordinary', 'stack'):
            tools = ('show', 'summary', 'hide') if placement == 'ordinary' else ('summary', 'show')
            for tool_mode, thought_mode in itertools.product(tools, ('show', 'summary', 'hide')):
                with self.subTest(placement=placement, tools=tool_mode, thinking=thought_mode):
                    core, app, _ = self.start()
                    self.modes(core, placement, tools=tool_mode, thinking=thought_mode)
                    panel = app.panel(core.resources['r2'])
                    ids = [row.get('id') for row in panel['items']]
                    self.assertEqual(ids.count('thinking:thought'), int(thought_mode == 'summary'))
                    self.assertEqual(ids.count('th:thought'), int(thought_mode == 'show'))
                    self.assertEqual(ids.count('g:0'), int(tool_mode == 'summary'))
                    self.assertEqual(ids.count('t:0'), int(tool_mode == 'show'))
                    self.assertIn('m:reply', ids)
                    self.assertFalse(any(row.get('presentation') for row in source.all_rows(panel['items'])))
                    if tool_mode == thought_mode == 'show':
                        self.assertLess(ids.index('th:thought'), ids.index('t:0'))
                        self.assertLess(ids.index('t:1'), ids.index('m:reply'))
                    for row in panel['items']:
                        if row.get('id') in ('thinking:thought', 'g:0'):
                            self.assertFalse(row['expanded'])

    def test_system_axis_matrix_remains_independent_in_both_placements(self):
        for placement in ('ordinary', 'stack'):
            for mode in ('show', 'summary', 'hide'):
                with self.subTest(placement=placement, system=mode):
                    core, app, _ = self.start()
                    self.modes(core, placement, system=mode)
                    c = app.conversations['r2']
                    with c.lock:
                        c.view.entities['message', 'system'] = (1, {'position': 1, 'role': 'system',
                                                                  'content': source.text('Native notice'), 'final': True})
                    panel = app.panel(core.resources['r2'])
                    ids = [row.get('id') for row in panel['items']]
                    self.assertEqual(ids.count('s:system'), int(mode == 'summary'))
                    if mode == 'hide':
                        self.assertNotIn('Native notice', str(panel['items']))
                    else:
                        self.assertIn('Native notice', str(panel['items']))

    def test_disagreeing_occurrences_choose_most_complete_and_explain_it(self):
        core, app, _ = self.start()
        self.modes(core, 'both', thinking='hide', tools='summary')
        core.entries[agents.VIEW_PANE + 'r2']['value'].update(thinking='summary', tools='show',
                                                                          values={'thinking': 'summary', 'tools': 'show'})
        panel = app.panel(core.resources['r2'])
        self.assertEqual(panel['view_modes'], {'values': {'tools': 'show', 'thinking': 'summary', 'system': 'show'},
                                             'conflicts': ['tools', 'thinking'], 'occurrences': 2})
        self.assertIn('One publication uses Show > Summary > Hide', str(app.gear_panel(core.resources['r2'])))
        self.assertTrue(any(row.get('id') == 'thinking:thought' for row in panel['items']))
        self.assertTrue(any(row.get('id') == 't:0' for row in panel['items']))

    def test_alias_placement_does_not_reset_the_ordinary_views_table_cursor(self):
        core, app, _ = self.start(many_tools=True)
        core.entries['view/alias'] = {'version': 1, 'value': {'kind': 'panel', 'owner': 'agents',
                                                           'agent_binding': True, 'resource': 'r2'}}
        core.entries['doc/alias-profile'] = {'version': 1, 'value': {'values': {'tools': 'show', 'thinking': 'show'}}}
        core.entries['layout/alias'] = {'version': 1, 'value': {'presentation': 'stack', 'id': 'alias-stack',
            'title': 'Alias', 'profiles': {'agent-view': 'doc/alias-profile'},
            'tabs': [{'id': 'a', 'title': 'Alias', 'node': {'view': 'alias'}}]}}
        app.publish_panel(core.resources['r2'])
        ordinary = core.live['agents-r2']
        self.assertEqual(core.live['alias']['view_modes']['values']['tools'], 'show')
        footer = next(row for row in source.all_rows(ordinary['items']) if row.get('id') == 'pager:g:0')
        before = [row['id'] for row in source.all_rows(ordinary['items']) if row.get('id', '').startswith('t:')]
        core.handlers['agents.table_page'](footer['chips'][0]['args'])
        after = [row['id'] for row in source.all_rows(core.live['agents-r2']['items']) if row.get('id', '').startswith('t:')]
        self.assertNotEqual(before, after)
        self.assertIn('g:0', app.table_pages['r2'][1].state)

    def test_layout_move_and_arbitrary_profile_key_change_republish(self):
        core, app, _ = self.start()
        self.modes(core, 'stack', tools='show', thinking='show')
        app.event('entries', {'changes': [{'key': 'layout/upgrade-main'}]})
        self.assertEqual(core.live['agents-r2']['view_modes']['values']['thinking'], 'show')
        core.entries['doc/custom-stack-profile']['value']['values']['thinking'] = 'summary'
        app.event('entries', {'changes': [{'key': 'doc/custom-stack-profile'}]})
        self.assertEqual(core.live['agents-r2']['view_modes']['values']['thinking'], 'summary')
        core.entries['layout/upgrade-main']['value'] = {'view': 'agents-r2'}
        core.entries[agents.VIEW_PANE + 'r2']['value']['values']['thinking'] = 'hide'
        app.event('entries', {'changes': [{'key': 'layout/upgrade-main'}]})
        self.assertEqual(core.live['agents-r2']['view_modes']['values']['thinking'], 'hide')

    def test_ordinary_options_keep_all_three_modes_on_every_axis(self):
        core, app, _ = self.start()
        options = app.view_rows('r2', app.view_of('r2'), {})
        for axis in ('thinking', 'tools', 'system'):
            with self.subTest(axis=axis):
                row = next(row for row in options if row.get('args', {}).get('set') == axis)
                self.assertEqual({option['value'] for option in row['options']}, {'show', 'summary', 'hide'})

    def test_precollections_saved_thinking_summary_is_not_shadowed_by_adoption(self):
        core, app, panel = self.start()
        self.assertEqual(core.value(agents.VIEW_PANE + 'r2')['thinking'], 'summary')
        self.assertEqual(app.view_of('r2')['thinking'], 'summary')
        self.assertEqual(panel['view_modes']['values']['thinking'], 'summary')

    def test_collections_adopted_saved_thinking_summary_is_recovered(self):
        _, app, panel = self.start(adopted=True)
        self.assertEqual(app.view_of('r2')['thinking'], 'summary')
        self.assertEqual(panel['view_modes']['values']['thinking'], 'summary')

    def test_native_attribution_not_transport_author_proves_adoption(self):
        from agent_view_settings import proven_shadow
        key = agents.VIEW_DEFAULTS
        entry = {'version': 38, 'value': {'view': {'thinking': 'summary', 'tools': 'summary'},
                                         'values': {'thinking': 'hide', 'tools': 'summary'}}}
        txn = {'id': 6, 'at_ms': 1797843439270, **NATIVE_ADOPTION,
               'note': 'agents: adopt standalone presentation profile values',
               'changes': [{'key': key, 'after_version': 38, 'before': {'version': 37,
                            'value': {'view': {'thinking': 'summary', 'tools': 'summary'}}}}]}
        self.assertEqual(proven_shadow(key, entry, [txn]), {'thinking': 'summary'})
        for actor, principal in ((None, None), ('owner', 'owner'),
                                 ('extension:agents', 'owner'), ('owner', 'extension:agents')):
            with self.subTest(actor=actor, principal=principal):
                unproven = dict(txn, actor=actor, principal=principal, author='ext:agents')
                self.assertEqual(proven_shadow(key, entry, [unproven]), {},
                                 'even a matching author cannot replace both core-derived identities')

    def test_repair_reads_adoption_beyond_latest_100_retained_transactions(self):
        core = FakeCore()
        key = agents.VIEW_DEFAULTS
        core.entries[key] = {'version': 7, 'value': {'view': {'thinking': 'summary'},
                                                   'values': {'thinking': 'hide', 'tools': 'summary'}}}
        adoption = {'id': 4, **NATIVE_ADOPTION, 'note': 'agents: adopt standalone presentation profile values',
                    'changes': [{'key': key, 'after_version': 7, 'before': {'version': 6,
                                 'value': {'view': {'thinking': 'summary'}}}}]}
        core.history = [{'id': index, 'changes': []} for index in range(502, 4, -1)] + [adoption]
        agents.Agents(core)
        self.assertEqual(core.value(key)['values']['thinking'], 'summary')
        self.assertIn(('workspace.history', {'limit': 500}), core.calls)

    def test_proven_inherited_summary_is_restored_in_the_pane_not_only_globally(self):
        core = FakeCore()
        global_key, pane_key = agents.VIEW_DEFAULTS, agents.VIEW_PANE + 'r2'
        before = {global_key: {'view': {'thinking': 'summary', 'tools': 'summary'}}, pane_key: {'tools': 'summary'}}
        values = {'thinking': 'hide', 'tools': 'summary'}
        for key, legacy in before.items():
            core.entries[key] = {'version': 7, 'value': {**legacy, 'values': dict(values)}}
        core.history = [{'id': 4, **NATIVE_ADOPTION, 'note': 'agents: adopt standalone presentation profile values',
                         'changes': [{'key': key, 'after_version': 7, 'before': {'version': 6, 'value': legacy}}
                                     for key, legacy in before.items()]}]
        app = agents.Agents(core)
        self.assertEqual(core.value(global_key)['values']['thinking'], 'summary')
        self.assertEqual(app.view_of('r2')['thinking'], 'summary')
        self.assertEqual(app.unrepaired_view_modes, 0)

    def test_inherited_removal_uses_later_global_choice_not_adoption_era_default(self):
        core = FakeCore()
        global_key, pane_key = agents.VIEW_DEFAULTS, agents.VIEW_PANE + 'r2'
        before = {global_key: {'view': {'thinking': 'summary', 'tools': 'summary'}}, pane_key: {'tools': 'summary'}}
        current_global = {'view': {'thinking': 'show', 'tools': 'summary'},
                          'values': {'thinking': 'show', 'tools': 'summary'}}
        core.entries[global_key] = {'version': 50, 'value': copy.deepcopy(current_global)}
        core.entries[pane_key] = {'version': 7, 'value': {'tools': 'summary',
                                                       'values': {'thinking': 'hide', 'tools': 'summary'}}}
        core.history = [{'actor': 'extension:agents', 'principal': 'owner',
                         'note': 'agents: default view for agent panes', 'changes': [
                             {'key': global_key, 'after_version': 50, 'before': {'version': 7, 'value': {
                                 **before[global_key], 'values': {'thinking': 'hide', 'tools': 'summary'}}}}]},
                        {'id': 4, **NATIVE_ADOPTION, 'note': 'agents: adopt standalone presentation profile values',
                         'changes': [{'key': key, 'after_version': 7, 'before': {'version': 6, 'value': value}}
                                     for key, value in before.items()]}]
        app = agents.Agents(core)
        self.assertEqual(core.value(global_key), current_global, 'later human choice is untouched')
        self.assertEqual(core.version(global_key), 50)
        self.assertNotIn('thinking', core.value(pane_key)['values'])
        self.assertEqual(app.view_of('r2')['thinking'], 'show')
        self.assertEqual(app.unrepaired_view_modes, 0)

    def test_proven_inherited_tools_hide_is_restored_not_frozen_as_summary(self):
        core = FakeCore()
        global_key, pane_key = agents.VIEW_DEFAULTS, agents.VIEW_PANE + 'r2'
        before = {global_key: {'view': {'thinking': 'show', 'tools': 'hide'}}, pane_key: {'thinking': 'show'}}
        for key, legacy in before.items():
            core.entries[key] = {'version': 7, 'value': {**legacy, 'values': {'thinking': 'show', 'tools': 'summary'}}}
        core.history = [{'id': 4, **NATIVE_ADOPTION, 'note': 'agents: adopt standalone presentation profile values',
                         'changes': [{'key': key, 'after_version': 7, 'before': {'version': 6, 'value': legacy}}
                                     for key, legacy in before.items()]}]
        app = agents.Agents(core)
        self.assertEqual(core.value(global_key)['values']['tools'], 'hide')
        self.assertEqual(app.view_of('r2')['tools'], 'hide')
        self.assertEqual(app.view_of('r2')['thinking'], 'show')
        self.assertEqual(app.unrepaired_view_modes, 0)

    def test_inherited_axis_removal_follows_a_concurrent_global_choice(self):
        import contextlib
        import io
        core = FakeCore()
        global_key, pane_key = agents.VIEW_DEFAULTS, agents.VIEW_PANE + 'r2'
        before = {global_key: {'view': {'thinking': 'summary', 'tools': 'summary'}}, pane_key: {'tools': 'summary'}}
        for key, legacy in before.items():
            core.entries[key] = {'version': 7, 'value': {**legacy, 'values': {'thinking': 'hide', 'tools': 'summary'}}}
        core.history = [{'id': 4, **NATIVE_ADOPTION, 'note': 'agents: adopt standalone presentation profile values',
                         'changes': [{'key': key, 'after_version': 7, 'before': {'version': 6, 'value': legacy}}
                                     for key, legacy in before.items()]}]
        original = core.apply
        fences = []

        def concurrent(ops, note, **kwargs):
            if note == 'agents: restore transaction-proven legacy view modes' and ops[0]['key'] == pane_key:
                fences.extend(kwargs.get('preconditions') or [])
                core.entries[global_key]['version'] += 1
                core.entries[global_key]['value']['view']['thinking'] = 'hide'
            return original(ops, note, **kwargs)

        core.apply = concurrent
        with contextlib.redirect_stderr(io.StringIO()):
            app = agents.Agents(core)
        self.assertEqual(fences, [], 'removing an inherited axis must not fence a legitimate global edit')
        self.assertEqual(app.view_of('r2')['thinking'], 'hide')
        self.assertNotIn('thinking', core.value(pane_key)['values'])
        self.assertGreater(core.version(pane_key), 7)
        core.apply = original
        with contextlib.redirect_stderr(io.StringIO()):
            agents.Agents(core)
        self.assertNotIn('thinking', core.value(pane_key)['values'], 'removed inherited axis is not reinserted')

    def test_unproven_inherited_summary_shadow_is_counted_without_overriding_hide(self):
        core = FakeCore()
        core.entries[agents.VIEW_DEFAULTS] = {'version': 7, 'value': {'view': {'thinking': 'summary'},
                                                                  'values': {'thinking': 'summary', 'tools': 'summary'}}}
        core.entries[agents.VIEW_PANE + 'r2'] = {'version': 7, 'value': {'tools': 'summary',
                                               'values': {'thinking': 'hide', 'tools': 'summary'}}}
        app = agents.Agents(core)
        self.assertEqual(app.view_of('r2')['thinking'], 'hide')
        self.assertEqual(app.unrepaired_view_modes, 1)

    def test_unproven_adoption_shape_keeps_the_visible_choice_and_reports_it(self):
        core, app, panel = self.start(adopted=True, proof=False)
        self.assertEqual(app.view_of('r2')['thinking'], 'hide')
        self.assertEqual(panel['view_modes']['values']['thinking'], 'hide')
        self.assertEqual(core.value(agents.VIEW_PANE + 'r2')['thinking'], 'summary', 'legacy field is not destroyed')
        self.assertIn('lack retained adoption proof', str(app.gear_panel(core.resources['r2'])))

    def test_proven_repair_is_undoable_and_never_replayed_on_restart(self):
        core, app, _ = self.start(adopted=True)
        key = agents.VIEW_PANE + 'r2'
        self.assertEqual(app.view_of('r2')['thinking'], 'summary')
        self.assertTrue(any(op.get('key') == key for ops in core.transactions for op in ops))
        value = core.value(key)
        value['values']['thinking'] = 'hide'
        core.apply([{'op': 'set', 'key': key, 'value': value}], 'fixture undo repair')
        count = len(core.transactions)
        app.migrate_view_profiles()
        self.assertEqual(len(core.transactions), count)
        agents.Agents(core)
        self.assertEqual(core.value(key)['values']['thinking'], 'hide')

    def test_later_user_axis_write_is_not_repaired_even_with_adoption_in_history(self):
        core, app, _ = self.start(adopted=True, proof=False)
        key = agents.VIEW_PANE + 'r2'
        core.history = [{'author': 'client:owner', 'note': 'choose Hide', 'changes': [
            {'key': key, 'after_version': core.version(key), 'before': {'version': 6, 'value': core.value(key)}}]}]
        app.migrate_view_profiles()
        self.assertEqual(app.view_of('r2')['thinking'], 'hide')

    def test_published_summary_has_one_activity_not_every_inline_step(self):
        for adopted in (False, True):
            with self.subTest(adopted=adopted):
                _, app, panel = self.start(adopted=adopted)
                self.assertEqual(app.view_of('r2')['tools'], 'summary')
                groups = [row for row in panel['items'] if row.get('id', '').startswith('g:')]
                self.assertEqual(len(groups), 1, 'Summary must declare the collapsed Activity, not one inline row per tool')
                self.assertFalse(groups[0]['expanded'])

    def test_tools_pager_belongs_to_its_table_not_after_final_reply(self):
        _, _, panel = self.start(many_tools=True)
        paths = []

        def walk(items, parents=()):
            for row in items:
                if row.get('id', '').startswith('pager:g:'):
                    paths.append(parents)
                walk(row.get('children', []), parents + (row.get('id'),))

        walk(panel['items'])
        self.assertEqual(len(paths), 1, 'fixture must exercise a real multi-page tools window')
        self.assertTrue(any(str(parent).startswith('g:') for parent in paths[0]),
                        'tools pager must be nested inside the Activity table, not a detached conversation row')


if __name__ == '__main__':
    unittest.main()
