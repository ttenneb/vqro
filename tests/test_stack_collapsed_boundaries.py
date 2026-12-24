"""Reviewer boundary controls: public precondition cap and atomic private legacy reset."""
import ast
import copy
import inspect
import unittest

import e2e_upgrade as upgrade
from test_stack_collapsed_restart import DurableCore, MARKER, PLAN, child, collections, stack
from vqro_ext import VqroError


class PublicLimitCore(DurableCore):
    def apply(self, ops, note, **kwargs):
        # Exact public server.rs workspace.apply limit, not the unbounded ordinary fake.
        if len(kwargs.get('preconditions') or []) > 1024:
            raise VqroError('workspace.apply supports at most 1024 preconditions', 'invalid')
        return super().apply(ops, note, **kwargs)


class CollapsedBoundaries(unittest.TestCase):
    def test_1025_small_layouts_fit_without_exceeding_public_precondition_cap(self):
        core = PublicLimitCore()
        core.apply([{'op': 'set', 'key': 'view/a', 'value': {'kind': 'panel'}}], 'view')
        rows = [{'op': 'set', 'key': 'layout/' + str(i),
                 'value': stack('s', child('a')) if i == 0 else {'view': 'a'}} for i in range(1025)]
        for start in range(0, len(rows), 512):
            core.apply(rows[start:start + 512], 'bounded fixture seed')
        try:
            collections.migrate_collapsed_defaults(core)
        except VqroError as error:
            self.fail('1025 admitted layouts must migrate under the real public cap: ' + error.kind)
        self.assertIs(core.value('layout/0')['tabs'][0]['expanded'], False)
        self.assertEqual(len(core.value(PLAN)['layouts']), 1025)
        self.assertEqual(core.value(PLAN)['status'], 'done')
        self.assertEqual(core.value(MARKER), {'version': 1})

    def test_edit_between_snapshot_and_plan_claim_is_skipped_not_requalified(self):
        core = DurableCore()
        core.apply([{'op': 'set', 'key': 'view/a', 'value': {'kind': 'panel'}},
                    {'op': 'set', 'key': 'layout/a', 'value': stack('a', child('a'))}], 'seed')
        def edit(ops, note):
            if not any(op['key'] == MARKER for op in ops):
                return
            core.before_apply = None
            root = copy.deepcopy(core.value('layout/a'))
            root['explicit_new_choice'] = True
            core.apply([{'op': 'set', 'key': 'layout/a', 'value': root}], 'owner edits before claim')
        core.before_apply = edit
        collections.migrate_collapsed_defaults(core)
        self.assertIs(core.value('layout/a')['tabs'][0]['expanded'], True)
        self.assertTrue(core.value('layout/a')['explicit_new_choice'])
        self.assertEqual(core.value(PLAN)['status'], 'done')
        self.assertTrue(core.diagnostics)
        self.assertFalse(core.notices)

    def test_private_legacy_reset_clears_completed_plan_and_marker_atomically(self):
        core = DurableCore()
        original = stack('a', child('a'))
        core.apply([{'op': 'set', 'key': 'view/a', 'value': {'kind': 'panel'}},
                    {'op': 'set', 'key': 'layout/a', 'value': original}], 'seed')
        collections.migrate_collapsed_defaults(core)
        self.assertEqual(core.value(PLAN)['status'], 'done')
        reset = getattr(upgrade, 'collections_migration_reset_ops', None)
        self.assertTrue(callable(reset), 'private legacy fixture must reset BOTH migration documents')
        ops = reset(core.entries)
        self.assertEqual({op['key'] for op in ops}, {MARKER, PLAN})
        self.assertTrue(all(op['expect'] == core.version(op['key']) for op in ops))
        core.apply([*ops, {'op': 'set', 'key': 'layout/a', 'value': original}], 'atomic private legacy seed')
        self.assertIsNone(core.value(MARKER))
        self.assertIsNone(core.value(PLAN))
        collections.migrate_collapsed_defaults(core)
        self.assertIs(core.value('layout/a')['tabs'][0]['expanded'], False)
        self.assertEqual(core.value(PLAN)['status'], 'done')

    def test_actual_legacy_seed_calls_the_two_document_reset_helper(self):
        tree = ast.parse(inspect.getsource(upgrade.Upgrade.seed).strip())
        self.assertTrue(any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                            and node.func.id == 'collections_migration_reset_ops' for node in ast.walk(tree)),
                        'testing a helper alone must not leave real Upgrade.seed on marker-only reset')


if __name__ == '__main__':
    unittest.main()
