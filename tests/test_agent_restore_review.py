"""Independent relay145 review negatives; fake-only, no product/native calls.
Run with candidate (or base) checkout's tests directory on PYTHONPATH.
"""
import copy
import unittest
import test_agent_restore as fixture
from agent_restore import PREFIX
from vqro_ext import VqroError


class ReviewRegressions(unittest.TestCase):
    def setUp(self):
        self.case = fixture.Tests()
        self.case.setUp()
        self.ext = self.case.ext
        self.policy = self.case.policy

    def test_placed_partial_original_uses_compatible_canonical_launch_metadata(self):
        e = self.ext
        for prefix in ('view/', PREFIX):
            e.entries[prefix + 'agents-r20'] = copy.deepcopy(e.entries[prefix + 'agents-r2'])
        e.entries[PREFIX + 'agents-r20']['value'].update(adopted=True, configuration=None)
        e.entries[PREFIX + 'agents-r2']['value'].update(configuration='selected', testing_enabled=True)
        e.entries['layout/inactive'] = {'version': 1, 'value': {
            'tabs': [{'node': {'view': 'agents-r20'}}], 'active': 0}}
        fixture.ended_source(e)
        self.case.resumed = True
        self.case.done()
        self.policy.reconcile()
        self.assertEqual(len(self.case.launches), 1,
                         'compatible richer canonical metadata must not strand the placed adopted original')
        self.assertEqual(e.value('view/agents-r20')['resource'], 'r3')
        self.assertEqual(self.case.launches[0]['view'], 'agents-r20')
        self.assertEqual(self.case.launches[0]['record']['configuration'], 'selected')
        self.assertIs(self.case.launches[0]['record']['testing_enabled'], True)
        self.assertIsNone(self.case.attempts.get('agents-r2'), 'retained canonical source never claims a native attempt')

    def test_new_layout_placement_before_retirement_keeps_alias_restart_metadata(self):
        e = self.ext
        record = copy.deepcopy(e.value(PREFIX + 'agents-r2'))
        record['resource'] = 'r3'
        e.entries['view/agents-r3'] = {'version': 1, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': 'r3', 'agent_binding': True}}
        e.entries[PREFIX + 'agents-r3'] = {'version': 1, 'value': copy.deepcopy(record)}
        e.entries['layout/main'] = {'version': 1, 'value': {
            'tabs': [{'node': {'view': 'agents-r2'}}], 'active': 0}}
        original = e.apply
        fired = []
        def apply(ops, note, **kwargs):
            if note == 'agent-restore: retain canonical restart metadata' and not fired:
                self.assertFalse(any(op['op'] == 'delete' for op in ops))
                fired.append(True)
                original([{'op': 'set', 'key': 'layout/new', 'expect': 0,
                           'value': {'tabs': [{'node': {'view': 'agents-r3'}}], 'active': 0}}],
                         'human places canonical in new workspace')
            return original(ops, note, **kwargs)
        e.apply = apply
        self.policy.retain_canonical_records('agents-r2', record, 'r2')
        self.assertTrue(fired)
        self.assertIsNotNone(e.value(PREFIX + 'agents-r3'),
                             'do not retire the restart descriptor of a concurrently placed alias')
        self.assertTrue(all(e.value(PREFIX + 'agents-r3')[key] == value for key, value in record.items()))
        self.assertIn('agents-r3', str(e.value('layout/new')))

    def test_uncertain_retention_hint_does_not_undo_confirmed_native_handoff(self):
        e = self.ext
        fixture.ended_source(e)
        self.case.resumed = True
        invoke = e.invoke
        def selected(name, args):
            result = invoke(name, args)
            if name == 'pi.restore':
                record = copy.deepcopy(e.value(PREFIX + 'agents-r2'))
                record['resource'] = 'r3'
                e.entries[PREFIX + 'agents-r3'] = {'version': 1, 'value': record}
                e.entries['view/agents-r3'] = {'version': 1, 'value': {
                    'kind': 'panel', 'owner': 'agents', 'resource': 'r3', 'agent_binding': True}}
            return result
        e.invoke = selected
        original = e.apply
        fired = []
        def apply(ops, note, **kwargs):
            result = original(ops, note, **kwargs)
            if note == 'agent-restore: retain canonical restart metadata':
                fired.append(True)
                raise VqroError('hint acknowledgement lost', 'unknown')
            return result
        e.apply = apply
        self.case.done()
        self.policy.reconcile()
        self.assertTrue(fired)
        self.assertEqual(len(self.case.launches), 1)
        self.assertEqual(e.value('view/agents-r2')['resource'], 'r3')
        self.assertEqual(self.case.attempts.get('agents-r2')['state'], 'resumed')
        self.assertFalse(any(key.startswith('view/restored-') for key in e.entries))

    def test_partial_metadata_does_not_borrow_conflicting_positive_fields(self):
        for field, left, right in [('configuration', 'other', 'selected'),
                ('testing_enabled', False, True), ('principal', 'p1', 'p2'),
                ('provider', 'backend-a', 'backend-b'), ('cwd', '/one', '/two'),
                ('runtime', 'pi', 'codex')]:
            with self.subTest(field=field):
                self.setUp()
                original = copy.deepcopy(self.ext.value(PREFIX + 'agents-r2'))
                candidate = copy.deepcopy(original)
                original['configuration'] = None
                candidate['configuration'] = 'selected'
                original[field], candidate[field] = left, right
                self.ext.entries[PREFIX + 'agents-r2']['value'] = candidate
                self.assertEqual(self.policy.canonical_metadata('agents-r20', original, 'r2'), original)
                self.assertFalse(self.case.launches)

    def test_canonical_metadata_change_wins_before_partial_original_dispatch(self):
        e = self.ext
        for prefix in ('view/', PREFIX):
            e.entries[prefix + 'agents-r20'] = copy.deepcopy(e.entries[prefix + 'agents-r2'])
        e.entries[PREFIX + 'agents-r20']['value'].update(adopted=True, configuration=None)
        e.entries[PREFIX + 'agents-r2']['value'].update(configuration='selected', testing_enabled=True)
        e.entries['layout/inactive'] = {'version': 1, 'value': {
            'tabs': [{'node': {'view': 'agents-r20'}}], 'active': 0}}
        fixture.ended_source(e)
        self.case.resumed = True
        original = e.apply
        fired = []
        def apply(ops, note, **kwargs):
            if note == 'agent-restore: preserve compatible launcher metadata' and not fired:
                fired.append(True)
                value = dict(e.value(PREFIX + 'agents-r2'), configuration='changed')
                original([{'op': 'set', 'key': PREFIX + 'agents-r2', 'value': value,
                           'expect': e.version(PREFIX + 'agents-r2')}], 'human changes source metadata')
            return original(ops, note, **kwargs)
        e.apply = apply
        self.case.done()
        self.policy.reconcile()
        self.assertTrue(fired)
        self.assertFalse(self.case.launches)
        self.assertIsNone(e.value(PREFIX + 'agents-r20')['configuration'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
