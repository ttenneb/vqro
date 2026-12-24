"""In-memory guards for explicit migration/Undo/frame upgrade evidence; no processes or sockets."""
import copy
import unittest
from types import SimpleNamespace

import e2e_upgrade as upgrade

MARKER = 'doc/collections/default-collapsed-migration'
NOTE = 'collections: collapse children by default (undo restores)'


class CollectionUpgradeTests(unittest.TestCase):
    def migration_method(self):
        method = getattr(upgrade.Upgrade, 'collection_migration_undo', None)
        self.assertTrue(callable(method), 'upgrade must verify the recorded migration and actual Undo')
        return method

    def fixture(self):
        original = {'presentation':'stack','id':'helpers','title':'Helpers','future':{'keep':1},'tabs':[
            {'id':'a','title':'A','expanded':True,'size':{'cells':18},'min_rows':6,'node':{'view':'a'}},
            {'id':'b','title':'B','expanded':False,'size':{'cells':28},'node':{'view':'b'}}]}
        ordinary = {'tabs':[{'title':'ordinary','expanded':True,'node':{'view':'a'}}]}
        collapsed = copy.deepcopy(original); collapsed['tabs'][0]['expanded'] = False
        entries = {'layout/stack':{'version':10,'value':collapsed},
                   'layout/ordinary':{'version':3,'value':ordinary},
                   MARKER:{'version':4,'value':{'version':1}},
                   'doc/vqro/defaults':{'version':1,'value':{}},
                   'extension/icons':{'version':2,'value':{'enabled':False}},
                   'doc/settings/agents':{'version':3,'value':{}},
                   'doc/upgrade/saved-layouts':{'version':4,'value':{'stack':original,'ordinary':ordinary}}}
        history = {'txns':[{'id':7,'actor':'extension:collections','note':NOTE,'changes':[
            {'key':'layout/stack','before':{'value':original,'version':1},'after_version':10}]}]}
        calls, checks = [], []
        def call(method, params=None):
            calls.append((method, params))
            if method == 'workspace.history':
                return copy.deepcopy(history)
            self.assertEqual(method, 'workspace.revert')
            self.assertEqual(params, {'txn':7})
            entries['layout/stack'] = {'version':11,'value':copy.deepcopy(original)}
            return {'txn':8,'undoable':True,'changes':[{'key':'layout/stack'}]}
        fake = SimpleNamespace(layouts={'stack':original,'ordinary':ordinary},
            snapshot=lambda: {'entries':copy.deepcopy(entries)}, call=call,
            check=lambda name, condition, *detail: checks.append((name, bool(condition))),
            capture_public_history=lambda phase: None)
        return fake, entries, history, calls, checks

    def test_binding_dispatch_uses_the_recovery_prefix_before_the_function_key(self):
        method = getattr(upgrade.Upgrade, 'prefix_key', None)
        self.assertTrue(callable(method))
        calls = []
        fake = SimpleNamespace(tmux=lambda *args:calls.append(args), screen=lambda:'vqro (Ctrl-g)')
        method(fake, 'F7')
        self.assertEqual(calls, [('send-keys','-t','upgrade','C-g'), ('send-keys','-t','upgrade','F7')])

    def test_before_render_captures_both_shapes_and_restores_exact_fixture(self):
        method = getattr(upgrade.Upgrade, 'legacy_collection_renders', None)
        self.assertTrue(callable(method))
        spec = upgrade.FIXTURE['agent_beside_collection']
        original = upgrade.agent_beside_collection_layout(spec, [f'r{i}' for i in range(15)])
        calls = []
        fake = SimpleNamespace(layouts={spec['name']:original},
            apply=lambda ops: calls.append(copy.deepcopy(ops)),
            collection_before_frame=lambda label: calls.append(label),
            snapshot=lambda:{'entries':{'layout/'+spec['name']:{'value':calls[-1][0]['value']}}},
            check=lambda *args: None)
        method(fake)
        self.assertEqual([row for row in calls if isinstance(row,str)], ['collapsed','one-expanded'])
        writes = [row for row in calls if isinstance(row,list)]
        self.assertEqual(writes[-1][0]['value'], original)
        self.assertTrue(all(not row['expanded'] for row in writes[0][0]['value']['children'][1]['tabs']))
        self.assertEqual(sum(row['expanded'] for row in writes[1][0]['value']['children'][1]['tabs']), 1)

    def test_before_render_failure_still_restores_the_original_layout(self):
        method = getattr(upgrade.Upgrade, 'legacy_collection_renders', None)
        self.assertTrue(callable(method))
        spec = upgrade.FIXTURE['agent_beside_collection']
        original = upgrade.agent_beside_collection_layout(spec, [f'r{i}' for i in range(15)])
        writes = []
        def fail(label):
            raise RuntimeError('owned capture failed')
        fake = SimpleNamespace(layouts={spec['name']:original}, apply=lambda ops:writes.append(copy.deepcopy(ops)),
                               collection_before_frame=fail, check=lambda *args:None)
        with self.assertRaises(RuntimeError):
            method(fake)
        self.assertEqual(writes[-1][0]['value'], original)

    def test_legacy_upgrade_seed_has_expanded_children_and_exact_body_requests(self):
        spec = upgrade.FIXTURE['agent_beside_collection']
        self.assertEqual(spec.get('migration_expanded_children'), [1,3])
        root = upgrade.agent_beside_collection_layout(spec, [f'r{i}' for i in range(15)])
        rows = root['children'][1]['tabs']
        self.assertEqual([row['expanded'] for row in rows], [True,False,True,False,False])
        self.assertTrue(all(row['size'] == {'cells':14} and row['min_rows'] == 6 for row in rows))

    def test_normalization_changes_only_stack_expansion_and_never_input(self):
        normalize = getattr(upgrade, 'collapsed_stack_defaults', None)
        self.assertTrue(callable(normalize))
        fake, _, _, _, _ = self.fixture()
        original = copy.deepcopy(fake.layouts)
        result = {name:normalize(root) for name,root in original.items()}
        expected = copy.deepcopy(original)
        expected['stack']['tabs'][0]['expanded'] = False
        self.assertEqual(result, expected)
        self.assertEqual(fake.layouts, original)

    def test_recorded_migration_undo_restores_exact_tree_and_preserves_marker(self):
        method = self.migration_method()
        fake, entries, _, calls, checks = self.fixture()
        marker = copy.deepcopy(entries[MARKER])
        method(fake)
        self.assertEqual([params for name,params in calls if name == 'workspace.revert'], [{'txn':7}])
        self.assertEqual(entries['layout/stack']['value'], fake.layouts['stack'])
        self.assertEqual(entries[MARKER], marker)
        self.assertTrue(checks and all(condition for _,condition in checks), checks)

    def test_controlled_probe_history_is_outside_the_original_layout_undo_scope(self):
        fake, _, history, calls, checks = self.fixture()
        history['txns'].append({'id': 99, 'actor': 'extension:collections', 'note': NOTE,
                                'changes': [{'key': 'layout/upgrade-migration-restart', 'before': None,
                                             'after_version': 30}]})
        self.migration_method()(fake)
        self.assertEqual([params for name, params in calls if name == 'workspace.revert'], [{'txn': 7}])
        self.assertTrue(all(condition for _, condition in checks), checks)

    def test_unrelated_layout_corruption_is_not_normalized_away_or_reverted(self):
        method = self.migration_method()
        fake, entries, _, calls, checks = self.fixture()
        entries['layout/stack']['value']['future']['keep'] = 'corrupt'
        method(fake)
        self.assertFalse(any(name == 'workspace.revert' for name,_ in calls))
        self.assertTrue(any(not condition for _,condition in checks), checks)

    def test_wrong_author_or_extra_transaction_key_refuses_undo(self):
        method = self.migration_method()
        for change in ('author', 'extra-key'):
            fake, _, history, calls, checks = self.fixture()
            if change == 'author':
                history['txns'][0]['actor'] = 'client:untrusted-note-copy'
            else:
                history['txns'][0]['changes'].append({'key':'doc/settings/agents','before':None,'after_version':12})
            method(fake)
            self.assertFalse(any(name == 'workspace.revert' for name,_ in calls))
            self.assertTrue(any(not condition for _,condition in checks), checks)

    def test_marker_is_part_of_the_exact_second_restart_guard(self):
        fake, entries, _, _, _ = self.fixture()
        stable = upgrade.Upgrade.stable_entries(fake)
        self.assertIn(MARKER, stable)
        self.assertEqual(stable[MARKER], entries[MARKER])


if __name__ == '__main__':
    unittest.main()
