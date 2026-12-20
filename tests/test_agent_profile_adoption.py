"""Legacy standalone view preferences become generic records once, not Stack defaults."""
import copy
from pathlib import Path
import sys
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import agents
from agent_fixture import FakeCore


class ProfileAdoption(unittest.TestCase):
    def test_one_undoable_adoption_preserves_fields_and_precedes_publication(self):
        core = FakeCore()
        old = {
            agents.VIEW_DEFAULTS: {'view': {'tools': 'show', 'thinking': 'show', 'history_label': 'hidden'}, 'future': 'keep'},
            agents.VIEW_PANE + 'r2': {'thinking': 'hide', 'future': {'keep': True}},
            agents.VIEW_PANE + 'r7': {'tools': 'summary', 'values': {'tools': 'show'}, 'future': 'keep'},
            agents.VIEW_PANE + 'future': {'thinking': 'show', 'values': None},
        }
        for key, value in old.items():
            core.entries[key] = {'version': 7, 'value': copy.deepcopy(value)}
        original = core.publish
        published = []

        def publish(view, content):
            published.append(view)
            self.assertEqual(core.value(agents.VIEW_PANE + 'r2')['values'],
                             {'tools': 'show', 'thinking': 'hide', 'history': 'hide'})
            original(view, content)

        core.publish = publish
        app = agents.Agents(core)
        self.assertTrue(published, 'the ordinary extension startup publishes its settings page')
        core.publish = original
        migrations = [ops for ops in core.transactions if any(op['key'] in old for op in ops)]
        self.assertEqual(len(migrations), 1)
        self.assertEqual({op['key'] for op in migrations[0]}, {agents.VIEW_DEFAULTS, agents.VIEW_PANE + 'r2'})
        for key in (agents.VIEW_DEFAULTS, agents.VIEW_PANE + 'r2'):
            adopted = core.value(key)
            self.assertEqual({field: value for field, value in adopted.items() if field != 'values'}, old[key])
        for key in (agents.VIEW_PANE + 'r7', agents.VIEW_PANE + 'future'):
            self.assertEqual(core.value(key), old[key], 'existing/future values records are not rewritten')
        count = len(core.transactions)
        app.migrate_view_profiles()
        self.assertEqual(len(core.transactions), count, 'idempotent, not a write on each redraw')
        self.assertEqual(app.presentation_of('r2')['defaults'], agents.VIEW_AXIS_DEFAULTS)
        self.assertEqual(app.presentation_of('r7')['defaults'], agents.VIEW_AXIS_DEFAULTS)
        self.assertEqual(app.presentation_of('r2')['settings'], agents.VIEW_PANE + 'r2')
        self.assertEqual(app.presentation_of('new')['settings'], agents.VIEW_DEFAULTS)
        self.assertEqual(app.view_of('new')['history_label'], 'hidden')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in core.calls))
        # Ordinary transaction Undo can restore both exact old records together.
        core.apply([{'op': 'set', 'key': key, 'value': old[key], 'expect': core.version(key)}
                    for key in (agents.VIEW_DEFAULTS, agents.VIEW_PANE + 'r2')], 'fixture undo')
        for key, value in old.items():
            self.assertEqual(core.value(key), value)
        app.event('entries', {'changes': [{'key': key, 'value': old[key], 'version': core.version(key)}
                                          for key in (agents.VIEW_DEFAULTS, agents.VIEW_PANE + 'r2')]})
        for key, value in old.items():
            self.assertEqual(core.value(key), value, 'Undo must stay exact after delivering the real callback')
        agents.Agents(core)
        for key, value in old.items():
            self.assertEqual(core.value(key), value, 'offered state survives extension restart outside Undo')

    def test_nonaxis_own_record_keeps_inherited_global_axes(self):
        core = FakeCore()
        core.entries[agents.VIEW_DEFAULTS] = {'version': 3, 'value': {'view': {
            'tools': 'show', 'thinking': 'show', 'history_label': 'hidden'}}}
        key = agents.VIEW_PANE + 'r2'
        old = {'system': 'hide', 'density': 'compact'}
        core.entries[key] = {'version': 3, 'value': copy.deepcopy(old)}
        app = agents.Agents(core)
        selected = core.value(app.presentation_of('r2')['settings'])
        self.assertEqual({**app.presentation_of('r2')['defaults'], **selected.get('values', {})},
                         {'tools': 'show', 'thinking': 'show', 'history': 'hide'})
        self.assertEqual(app.presentation_of('r2')['settings'], agents.VIEW_DEFAULTS)
        self.assertEqual(core.value(key), old, 'non-axis preferences are not copied or rewritten')
        core.apply([{'op': 'set', 'key': agents.VIEW_DEFAULTS, 'value': {'values': {
            'tools': 'summary', 'thinking': 'hide', 'history': 'show'}}, 'expect': core.version(agents.VIEW_DEFAULTS)}],
            'fixture defaults edit')
        selected = core.value(app.presentation_of('r2')['settings'])
        self.assertEqual(selected['values'], agents.VIEW_AXIS_DEFAULTS, 'no frozen copy masks later global defaults')

    def test_unknown_offered_claim_never_replays_workspace_adoption(self):
        from coordination_store import MemoryStore, StoreError
        core = FakeCore()
        key = agents.VIEW_DEFAULTS
        old = {'view': {'tools': 'show'}}
        core.entries[key] = {'version': 3, 'value': copy.deepcopy(old)}
        store = MemoryStore(domain='agents', byte_limit=512 * 1024)
        core.operational_stores['agents'] = store
        store.fault = 'after'
        with self.assertRaises(StoreError):
            agents.Agents(core)
        self.assertEqual(core.value(key), old)
        self.assertIn('view-profile-offered/' + key, store.snapshot())
        agents.Agents(core)
        self.assertEqual(core.value(key), old, 'a lost claim ACK must not replay adoption after restart')

    def test_128_records_use_bounded_claim_batches_and_one_workspace_transaction(self):
        core = FakeCore()
        for index in range(128):
            core.entries[agents.VIEW_PANE + 'r' + str(index)] = {'version': 1, 'value': {'thinking': 'hide', 'system': 'hide'}}
        agents.Agents(core)
        claims = [params for method, params in core.calls if method == 'operational.apply']
        self.assertEqual([len(params['ops']) for params in claims], [64, 64])
        migrations = [ops for ops in core.transactions if any(op['key'].startswith(agents.VIEW_PANE) for op in ops)]
        self.assertEqual(len(migrations), 1)
        self.assertEqual(len(migrations[0]), 128)
        self.assertTrue(all(core.value(op['key'])['system'] == 'hide' for op in migrations[0]))

    def test_make_defaults_updates_standalone_source_without_writing_explicit_stack_profile(self):
        import test_agent_pane as source
        fixture = source.AgentPane(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        app, core = fixture.agents, fixture.core
        core.entries['doc/collections/profiles/s'] = {'version': 3, 'value': {'values': {
            'tools': 'summary', 'thinking': 'hide', 'history': 'show'}}}
        core.entries['layout/test'] = {'version': 1, 'value': {'presentation': 'stack', 'id': 's', 'title': 'Stack',
            'profiles': {'agent-view': 'doc/collections/profiles/s'},
            'tabs': [{'id': 'child', 'title': 'Agent', 'node': {'view': 'agents-r7'}}]}}
        explicit = copy.deepcopy(core.entries['doc/collections/profiles/s'])
        for setting, value in (('tools', 'show'), ('thinking', 'show'), ('history_label', 'hidden')):
            app.set_view({'resource': 'r2', 'set': setting, 'value': value})
        app.set_view({'resource': 'r2', 'set': 'defaults'})
        self.assertIsNone(core.value(agents.VIEW_PANE + 'r7'))
        self.assertEqual(app.presentation_of('r7')['settings'], agents.VIEW_DEFAULTS)
        self.assertEqual(core.value(agents.VIEW_DEFAULTS)['values'], {'tools': 'show', 'thinking': 'show', 'history': 'hide'})
        self.assertEqual(app.view_of('r7')['tools'], 'show')
        self.assertEqual(app.view_of('r7')['thinking'], 'show')
        self.assertEqual(core.entries['doc/collections/profiles/s'], explicit)
        self.assertEqual(app.presentation_of('r7')['defaults'], agents.VIEW_AXIS_DEFAULTS,
                         'generic client selects the explicit Stack binding, not mutated declaration defaults')

    def test_current_controls_only_offer_declared_presentation_axes(self):
        core = FakeCore()
        app = agents.Agents(core)
        rows = app.view_rows('r2', app.view_of('r2'), {})
        for axis in ('tools', 'thinking'):
            row = next(row for row in rows if row.get('args', {}).get('set') == axis)
            self.assertEqual([option['value'] for option in row['options']], agents.VIEW_AXES[axis])

    def test_no_legacy_preferences_means_no_settings_transaction(self):
        core = FakeCore()
        app = agents.Agents(core)
        self.assertFalse(any(op['key'].startswith(agents.VIEW_PANE) or op['key'] == agents.VIEW_DEFAULTS
                             for ops in core.transactions for op in ops))
        before = copy.deepcopy(core.entries)
        app.presentation_of('new')
        self.assertEqual(core.entries, before, 'render-time selection never writes preferences')


if __name__ == '__main__':
    unittest.main()
