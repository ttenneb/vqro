"""Persistence-cut properties; metadata models only, never native qualification."""
import ast
import copy
from pathlib import Path
from contextlib import contextmanager
import itertools
import random
import unittest
from unittest.mock import patch

import coordination_engine as engine
from coordination_store import MemoryStore, StoreError, encoded
import test_coordination_engine as fixtures
import test_coordination_recipe_history as recipes
import test_coordination_receipt_ordering as orders


class ReceiptPersistence(unittest.TestCase):
    def test_coordinator_has_one_store_apply_cut_and_it_is_working_commit(self):
        tree = ast.parse(Path(engine.__file__).read_text())
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and node.func.attr == 'apply'
                 and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == 'store']
        self.assertEqual(len(calls), 1, 'new persistence paths must not bypass the shared bound')
        working = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Working')
        commit = next(node for node in working.body if isinstance(node, ast.FunctionDef) and node.name == 'commit')
        self.assertIn(calls[0], list(ast.walk(commit)))

    @contextmanager
    def retained_write_guard(self):
        owners, committing, writes, live = {}, {}, [], []
        commit, apply = engine.Working.commit, MemoryStore.apply
        def register(work, **kwargs):
            key = id(work.engine.store)
            owners[key] = work.engine
            committing[key] = committing.get(key, 0) + 1
            try:
                return commit(work, **kwargs)
            finally:
                committing[key] -= 1
        def save(store, changes, **kwargs):
            if not committing.get(id(store)):
                return apply(store, changes, **kwargs)  # explicitly marked raw snapshot restoration in fixture setup
            coordinator = owners.get(id(store))
            for change in changes:
                value = change.get('value') or {}
                if not change['key'].startswith('message/') or not (value.get('result') or {}).get('receipt'):
                    continue
                target = (value.get('to') or {}).get('agent')
                attempt = (value.get('attempt') or {}).get('id')
                active = coordinator and attempt and coordinator.native_inflight.get(target) == attempt
                if active and 'content' in value and not value.get('incomplete'):
                    live.append(encoded(value))  # real worker still owns its full claim
                    continue
                self.assertLessEqual(encoded(value), 1024, 'ANY retained receipt write, regardless of flags/caller')
                writes.append(copy.deepcopy(value))
            return apply(store, changes, **kwargs)
        with patch.object(engine.Working, 'commit', register), patch.object(MemoryStore, 'apply', save):
            yield writes, live

    def deferred(self):
        apply = MemoryStore.apply
        failed = []
        def fail_gc(store, changes, **kwargs):
            if not failed and any(c['key'].startswith('message/') and (c.get('value') or {}).get('incomplete') for c in changes):
                failed.append(True)
                raise StoreError('io', 'one transient first-GC failure')
            return apply(store, changes, **kwargs)
        with patch.object(MemoryStore, 'apply', fail_gc):
            f, delivery, _, _, _ = recipes.RecipeHistoryTests().recipe(
                large_metadata=True, final_outcome='accepted')
        self.assertTrue(failed)
        self.assertFalse(f.engine.native_inflight)
        before = f.store.get('message/' + delivery)['value']
        self.assertFalse(before.get('incomplete'))
        self.assertGreater(encoded(before), 1024)
        self.assertEqual(f.engine.maintenance_error['kind'], 'io')
        receipt = {'delivery': delivery, 'stage': 'queued', 'run': 'r' * 128}
        self.assertTrue(f.engine.observe_receipts('r1', 'i1', [{'epoch': 'e1', 'seq': 1, 'receipt': receipt}]))
        after = f.store.get('message/' + delivery)['value']
        self.assertLessEqual(encoded(after), 1024)
        self.assertIsNone(f.engine.maintenance_error)
        self.assertEqual(len(f.ledger), 3)
        return f, delivery

    def test_generic_late_receipt_after_transient_gc_failure_is_bounded_at_write(self):
        with self.retained_write_guard() as (writes, _):
            self.deferred()
        self.assertTrue(writes)

    def test_property_every_retained_receipt_write_across_ordering_lifecycle_matrix(self):
        with self.retained_write_guard() as (writes, live):
            case = orders.ReceiptWritePaths()
            for before, run in itertools.product((False, True), ('r' * 128, '"' * 128, '\\' * 128, '🦄' * 32)):
                f, delivery, _, _, _, _, _ = case.recipe(before, run=run)
                f.engine.fence(); f.engine = f.make_engine()
                f.engine._safe_maintain()
            f, delivery = self.deferred()
            f.engine.fence(); f.engine = f.make_engine()
            case.test_restart_first_gc_of_valid_preprojection_snapshot()
            case.test_restart_then_late_typed_receipt_is_bounded_before_write()
        self.assertTrue(writes)
        self.assertTrue(live, 'the property distinguishes genuine in-flight full claims')

    def test_property_direct_persistence_cannot_bypass_bound_with_missing_or_false_flags(self):
        case = orders.ReceiptWritePaths()
        _, _, _, _, _, _, snapshots = case.recipe(True)
        full = snapshots[0]
        combinations = list(itertools.product(('missing', False, None, True), (False, True), ('r' * 128, '"' * 128)))
        random.Random(134).shuffle(combinations)
        accepted, refused = 0, 0
        with self.retained_write_guard():
            for flag, sequence, run in combinations:
                with self.subTest(incomplete=flag, final_seq=sequence, run=run[:1]):
                    f = fixtures.EngineTests(); f.setUp()
                    value = copy.deepcopy(full)
                    value.pop('incomplete', None)
                    if flag != 'missing':
                        value['incomplete'] = flag
                    if sequence:
                        value['final_seq'] = 37
                    value['result']['receipt']['run'] = run
                    work = engine.Working(f.engine)
                    work.put('message/' + value['delivery'], value)  # no caller-side normalization
                    before = copy.deepcopy(f.store.snapshot())
                    try:
                        work.commit(control=True)
                    except engine.CoordinationError as error:
                        self.assertEqual(error.kind, 'too_large')
                        self.assertEqual(f.store.snapshot(), before)
                        refused += 1
                    else:
                        self.assertLessEqual(encoded(f.store.get('message/' + value['delivery'])['value']), 1024)
                        accepted += 1
                    self.assertEqual(f.ledger, [])
        self.assertGreater(accepted, 0)
        self.assertGreater(refused, 0, 'false compact flag on a full snapshot cannot make oversize acceptable')

    def test_unrepresentable_batch_refuses_before_any_persistence(self):
        case = orders.ReceiptWritePaths()
        _, _, _, _, _, _, snapshots = case.recipe(True)
        f = fixtures.EngineTests(); f.setUp()
        good = copy.deepcopy(snapshots[0]); bad = copy.deepcopy(good)
        bad['delivery'] += ':bad'
        bad['result']['receipt']['source']['epoch'] = 'e' * 4096
        work = engine.Working(f.engine)
        work.put('message/' + good['delivery'], good)
        work.put('message/' + bad['delivery'], bad)
        before = copy.deepcopy(f.store.snapshot())
        with self.assertRaises(engine.CoordinationError) as caught:
            work.commit(control=True)
        self.assertEqual(caught.exception.kind, 'too_large')
        self.assertEqual(f.store.snapshot(), before)
        self.assertEqual(f.ledger, [])
