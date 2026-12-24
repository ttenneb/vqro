"""Restart/Undo fences for the saved-default migration over existing public fixtures."""
import copy
import unittest

from test_stack_collapsed_defaults import child, collections, groups, stack, NOTE
from vqro_ext import VqroError

MARKER = 'doc/collections/default-collapsed-migration'
PLAN = 'doc/collections/default-collapsed-plan'


class GenerationStopped(BaseException):
    pass


class DurableCore(groups.MoveCore):
    """Existing fixture, with store.rs's global monotonic versions across deletion/restart."""
    def __init__(self):
        super().__init__()
        self.rev = 0
        self.after_commit = self.before_apply = None
        self.diagnostics, self.notices = [], []

    def apply(self, ops, note, **kwargs):
        if self.before_apply:
            self.before_apply(ops, note)
        result = super().apply(ops, note, **kwargs)
        for op in ops:
            self.rev += 1
            if op['op'] not in ('delete', 'del'):
                self.entries[op['key']]['version'] = self.rev
        if self.after_commit:
            self.after_commit(ops, note)
        return result

    def restart(self):
        other = DurableCore()
        other.entries = copy.deepcopy(self.entries)
        other.transactions = copy.deepcopy(self.transactions)
        other.rev = self.rev
        return other

    def log(self, message):
        self.diagnostics.append(message)

    def notify(self, *args):
        self.notices.append(args)

    def undo(self, transaction):
        before, ops, _ = transaction
        inverse = [{'op': 'set', 'key': op['key'], 'value': before[op['key']]['value'],
                    'expect': self.version(op['key'])} if op['key'] in before else
                   {'op': 'delete', 'key': op['key'], 'expect': self.version(op['key'])}
                   for op in ops]
        self.apply(inverse, 'explicit whole-transaction Undo')


class CollapsedRestart(unittest.TestCase):
    def seeded(self):
        core = DurableCore()
        core.apply([{'op': 'set', 'key': 'view/a', 'value': {'kind': 'panel'}},
                    {'op': 'set', 'key': 'view/b', 'value': {'kind': 'panel'}},
                    {'op': 'set', 'key': 'layout/a', 'value': stack('a', child('a'))},
                    {'op': 'set', 'key': 'layout/b', 'value': stack('b', child('b'))}], 'seed')
        core.transactions.clear()
        return core

    def stop_after(self, core, predicate, error=GenerationStopped):
        def stop(ops, note):
            if predicate(ops, note):
                core.after_commit = None
                raise error()
        core.after_commit = stop
        with self.assertRaises(error):
            collections.migrate_collapsed_defaults(core)

    def marker_stop(self, core):
        self.stop_after(core, lambda ops, note: any(op['key'] == MARKER for op in ops))

    def first_layout_stop(self, core):
        self.stop_after(core, lambda ops, note: note == NOTE and ops[0]['key'] == 'layout/a')

    def expanded(self, core, key):
        return core.value('layout/' + key)['tabs'][0]['expanded']

    def check_done(self, core):
        self.assertEqual(core.value(MARKER), {'version': 1})
        self.assertIsInstance(core.value(PLAN), dict, 'durable original-version plan must survive')
        self.assertEqual(core.value(PLAN)['status'], 'done')
        before = copy.deepcopy(core.entries)
        count = len(core.transactions)
        collections.migrate_collapsed_defaults(core)
        self.assertEqual(core.entries, before)
        self.assertEqual(len(core.transactions), count)
        self.assertFalse(core.notices, 'conservative changed-layout skips are diagnostic, not notices')
        self.assertFalse(any(method.startswith('resource.') for method, _ in core.calls))

    def test_marker_and_eligible_version_plan_commit_together(self):
        core = self.seeded()
        versions = {key: core.version(key) for key in ('layout/a', 'layout/b')}
        self.marker_stop(core)
        _, ops, _ = core.transactions[0]
        self.assertEqual({op['key'] for op in ops}, {MARKER, PLAN})
        self.assertEqual(core.value(PLAN)['layouts'], versions)
        self.assertEqual(core.value(PLAN)['status'], 'pending')

    def test_restart_after_marker_finishes_both_untouched_layouts(self):
        core = self.seeded()
        self.marker_stop(core)
        restarted = core.restart()
        collections.migrate_collapsed_defaults(restarted)
        self.assertIs(self.expanded(restarted, 'a'), False)
        self.assertIs(self.expanded(restarted, 'b'), False)
        self.check_done(restarted)

    def test_restart_after_first_conversion_finishes_second_without_rewriting_first(self):
        core = self.seeded()
        self.first_layout_stop(core)
        first = copy.deepcopy(core.entries['layout/a'])
        restarted = core.restart()
        collections.migrate_collapsed_defaults(restarted)
        self.assertEqual(restarted.entries['layout/a'], first)
        self.assertIs(self.expanded(restarted, 'b'), False)
        self.check_done(restarted)

    def test_whole_transaction_undo_while_plan_pending_never_recollapses(self):
        core = self.seeded()
        self.first_layout_stop(core)
        transaction = next(row for row in core.transactions if row[2] == NOTE)
        self.assertEqual([op['key'] for op in transaction[1]], ['layout/a'])
        core.undo(transaction)
        undone = copy.deepcopy(core.entries['layout/a'])
        restarted = core.restart()
        collections.migrate_collapsed_defaults(restarted)
        self.assertEqual(restarted.entries['layout/a'], undone)
        self.assertIs(self.expanded(restarted, 'a'), True)
        self.assertIs(self.expanded(restarted, 'b'), False)
        self.check_done(restarted)

    def test_reexpand_while_plan_pending_then_restart_preserves_explicit_choice(self):
        core = self.seeded()
        self.first_layout_stop(core)
        root = copy.deepcopy(core.value('layout/a'))
        root['tabs'][0]['expanded'] = True
        core.apply([{'op': 'set', 'key': 'layout/a', 'value': root}], 'user re-expands')
        chosen = copy.deepcopy(core.entries['layout/a'])
        restarted = core.restart()
        collections.migrate_collapsed_defaults(restarted)
        self.assertEqual(restarted.entries['layout/a'], chosen)
        self.assertIs(self.expanded(restarted, 'b'), False)
        self.check_done(restarted)

    def test_late_layout_is_outside_original_plan(self):
        core = self.seeded()
        self.marker_stop(core)
        core.apply([{'op': 'set', 'key': 'layout/late', 'value': stack('late', child('a'))}], 'new layout')
        late = copy.deepcopy(core.entries['layout/late'])
        restarted = core.restart()
        collections.migrate_collapsed_defaults(restarted)
        self.assertEqual(restarted.entries['layout/late'], late)
        self.assertIs(self.expanded(restarted, 'a'), False)
        self.assertIs(self.expanded(restarted, 'b'), False)
        self.check_done(restarted)

    def test_changed_and_deleted_recreated_layouts_are_not_requalified(self):
        for recreate in (False, True):
            with self.subTest(recreate=recreate):
                core = self.seeded()
                original_version = core.version('layout/a')
                self.marker_stop(core)
                root = copy.deepcopy(core.value('layout/a'))
                if recreate:
                    core.apply([{'op': 'delete', 'key': 'layout/a'}], 'delete layout')
                root['future_owner_choice'] = True
                core.apply([{'op': 'set', 'key': 'layout/a', 'value': root}], 'explicit layout edit')
                self.assertGreater(core.version('layout/a'), original_version)
                chosen = copy.deepcopy(core.entries['layout/a'])
                restarted = core.restart()
                collections.migrate_collapsed_defaults(restarted)
                self.assertEqual(restarted.entries['layout/a'], chosen)
                self.assertIs(self.expanded(restarted, 'b'), False)
                self.assertTrue(restarted.diagnostics)
                self.check_done(restarted)

    def test_conversion_cas_conflict_does_not_override_a_new_choice(self):
        core = self.seeded()
        def edit(ops, note):
            if note != NOTE:
                return
            core.before_apply = None
            root = copy.deepcopy(core.value('layout/a'))
            root['future_owner_choice'] = True
            core.apply([{'op': 'set', 'key': 'layout/a', 'value': root}], 'concurrent owner choice')
        core.before_apply = edit
        collections.migrate_collapsed_defaults(core)
        self.assertIs(self.expanded(core, 'a'), True)
        self.assertTrue(core.value('layout/a')['future_owner_choice'])
        self.assertIs(self.expanded(core, 'b'), False)
        self.check_done(core)

    def test_legacy_marker_without_plan_is_not_backfilled_or_repaired(self):
        core = self.seeded()
        core.apply([{'op': 'set', 'key': MARKER, 'value': {'version': 1}}], 'legacy marker')
        before = copy.deepcopy(core.entries)
        collections.migrate_collapsed_defaults(core)
        self.assertEqual(core.entries, before)
        self.assertIsNone(core.value(PLAN))

    def test_deleted_planned_layout_is_not_resurrected(self):
        core = self.seeded()
        self.marker_stop(core)
        core.apply([{'op': 'delete', 'key': 'layout/a'}], 'delete planned layout')
        restarted = core.restart()
        collections.migrate_collapsed_defaults(restarted)
        self.assertIsNone(restarted.value('layout/a'))
        self.assertIs(self.expanded(restarted, 'b'), False)
        self.check_done(restarted)

    def test_unknown_or_malformed_plan_never_reconstructs_eligibility(self):
        for plan in ({'version': 2, 'status': 'pending', 'layouts': {}},
                     {'version': True, 'status': 'pending', 'layouts': {}},
                     {'version': 1, 'status': 'unknown', 'layouts': {}},
                     {'version': 1, 'status': 'pending', 'layouts': {'view/a': 1}},
                     {'version': 1, 'status': 'pending', 'layouts': {'layout/a': True}}):
            with self.subTest(plan=plan):
                core = self.seeded()
                core.apply([{'op': 'set', 'key': MARKER, 'value': {'version': 1}},
                            {'op': 'set', 'key': PLAN, 'value': plan}], 'unknown journal')
                before = copy.deepcopy(core.entries)
                collections.migrate_collapsed_defaults(core)
                self.assertEqual(core.entries, before)
                self.assertTrue(core.diagnostics)
                self.assertFalse(core.notices)

    def test_completed_plan_stays_closed_after_undo_and_restart(self):
        core = self.seeded()
        collections.migrate_collapsed_defaults(core)
        self.check_done(core)
        transaction = next(row for row in core.transactions if row[2] == NOTE)
        core.undo(transaction)
        chosen = copy.deepcopy(core.entries['layout/a'])
        restarted = core.restart()
        collections.migrate_collapsed_defaults(restarted)
        self.assertEqual(restarted.entries['layout/a'], chosen)
        self.check_done(restarted)

    def test_unknown_conversion_reply_is_not_replayed_after_restart(self):
        core = self.seeded()
        def uncertain(ops, note):
            if note == NOTE:
                core.after_commit = None
                raise VqroError('conversion receipt unavailable', 'unavailable')
        core.after_commit = uncertain
        with self.assertRaises(VqroError):
            collections.migrate_collapsed_defaults(core)
        first = copy.deepcopy(core.entries['layout/a'])
        restarted = core.restart()
        collections.migrate_collapsed_defaults(restarted)
        self.assertEqual(restarted.entries['layout/a'], first)
        self.assertIs(self.expanded(restarted, 'b'), False)
        self.assertEqual(sum(note == NOTE and ops[0]['key'] == 'layout/a'
                             for _, ops, note in restarted.transactions), 1)
        self.check_done(restarted)

    def test_unknown_marker_reply_is_not_retried_but_next_generation_uses_saved_plan(self):
        core = self.seeded()
        def uncertain(ops, note):
            if any(op['key'] == MARKER for op in ops):
                core.after_commit = None
                raise VqroError('marker receipt unavailable', 'unavailable')
        core.after_commit = uncertain
        with self.assertRaises(VqroError):
            collections.migrate_collapsed_defaults(core)
        self.assertEqual(sum(any(op['key'] == MARKER for op in ops) for _, ops, _ in core.transactions), 1)
        restarted = core.restart()
        collections.migrate_collapsed_defaults(restarted)
        self.assertIs(self.expanded(restarted, 'a'), False)
        self.assertIs(self.expanded(restarted, 'b'), False)
        self.check_done(restarted)


if __name__ == '__main__':
    unittest.main()
