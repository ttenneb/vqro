"""Every retained receipt write boundary; deterministic metadata, NOT native proof."""
import copy
import unittest
from test_coordination_engine import open_gates
from unittest.mock import patch

import coordination_engine as engine
from coordination_store import MemoryStore, encoded
import test_coordination_recipe_history as recipes


class ReceiptWritePaths(unittest.TestCase):
    def recipe(self, before, *, run='r' * 128, epoch='e1'):
        finish = engine.Coordinator._finish_attempt
        normalize = engine.Coordinator._normalize_retained_receipt
        apply = MemoryStore.apply
        writes, full = [], []
        def save(store, changes, **kwargs):
            for change in changes:
                value = change.get('value') or {}
                if (change['key'].startswith('message/') and value.get('incomplete')
                        and (value.get('result') or {}).get('receipt')):
                    self.assertLessEqual(encoded(value), 1024, 'retained receipt write, not eventual GC')
                    writes.append(copy.deepcopy(value))
            return apply(store, changes, **kwargs)
        def capture(coordinator, record, **kwargs):
            active = coordinator.native_inflight.get(record['to']['agent']) == (record.get('attempt') or {}).get('id')
            if active and not record.get('incomplete') and (record.get('result') or {}).get('receipt'):
                full.append(copy.deepcopy(record))
            return normalize(coordinator, record, **kwargs)
        def observe(coordinator, original, *args, **kwargs):
            self.last_engine, self.last_delivery = coordinator, original['delivery']
            if before:
                self.assertTrue(coordinator.observe_receipts('r1', 'i1', [{'epoch': epoch, 'seq': 1,
                    'receipt': {'delivery': original['delivery'], 'stage': 'queued', 'run': run}}]))
            return finish(coordinator, original, *args, **kwargs)
        with patch.object(MemoryStore, 'apply', save), \
             patch.object(engine.Coordinator, '_finish_attempt', observe), \
             patch.object(engine.Coordinator, '_normalize_retained_receipt', capture):
            f, delivery, live, args, caller = recipes.RecipeHistoryTests().recipe(
                large_metadata=True, final_outcome='accepted')
            if not before:
                self.assertTrue(f.engine.observe_receipts('r1', 'i1', [{'epoch': epoch, 'seq': 1,
                    'receipt': {'delivery': delivery, 'stage': 'queued', 'run': run}}]))
        return f, delivery, live, args, caller, writes, full

    def check(self, f, delivery):
        value = f.store.get('message/' + delivery)['value']
        self.assertTrue(value.get('incomplete'))
        self.assertLessEqual(encoded(value), 1024)
        self.assertIsNone(f.engine.maintenance_error)
        self.assertEqual(len(value['attempt']['steps']), 3)
        self.assertEqual(len(f.ledger), 3)
        return value

    def test_maximum_legal_metadata_all_run_encodings_in_both_callback_orders(self):
        for before in (False, True):
            for run in ('r' * 128, '"' * 128, '\\' * 128, '🦄' * 32):
                with self.subTest(before_finalization=before, run=repr(run[:1])):
                    f, delivery, live, args, caller, writes, full = self.recipe(before, run=run)
                    value = self.check(f, delivery)
                    receipt = value['result']['receipt']
                    self.assertEqual((receipt['delivery'], receipt['stage'], receipt['source']),
                        (delivery, 'queued', {'epoch': 'e1', 'seq': 1}))
                    self.assertEqual(receipt['run_hash'], engine.digest(run))
                    self.assertTrue(writes)
                    self.assertEqual(bool(full), before)
                    self.assertEqual(len(live['native']['data']['opaque']), 20000, 'live native result stays full')
                    if before:
                        self.assertEqual(live['receipt']['run'], run, 'live caller receipt stays unchanged')
                    self.assertEqual(f.engine.send(dict(args, op=f.op()), caller)['delivery'], delivery)
                    self.assertEqual(len(f.ledger), 3, 'no retained projection may replay native steps')

    def test_first_gc_projection_keeps_final_sequence_and_receipt_from_valid_full_snapshot(self):
        f, delivery, _, _, _, _, full = self.recipe(True)
        self.assertTrue(full)
        projected = f.engine._compact_message(full[0], 37)
        self.assertIsNotNone(projected)
        self.assertLessEqual(encoded(projected), 1024)
        self.assertEqual(projected['final_seq'], 37, 'retention ordering is not optional identity pruning')
        self.assertNotIn('reason', projected, 'null reason is optional; real failure reasons stay')
        self.assertEqual(projected['result']['receipt']['delivery'], delivery)
        self.assertEqual(projected['result']['receipt']['run_hash'], engine.digest('r' * 128))

    def test_maintenance_first_gc_of_captured_preprojection_record(self):
        f, delivery, _, _, _, _, full = self.recipe(True)
        key = 'message/' + delivery
        # Restore a VALID snapshot captured immediately before final projection,
        # as an older writer/crash can leave; never synthesize a native receipt.
        row = f.store.get(key)
        f.store.apply([{'op': 'set', 'key': key, 'expect': row['version'], 'value': full[0]}], control=True)
        f.engine._safe_maintain()
        value = self.check(f, delivery)
        self.assertIn('final_seq', value)

    def test_restart_first_gc_of_valid_preprojection_snapshot(self):
        f, delivery, _, _, _, _, full = self.recipe(True)
        key = 'message/' + delivery
        row = f.store.get(key)
        f.store.apply([{'op': 'set', 'key': key, 'expect': row['version'], 'value': full[0]}], control=True)
        f.engine.fence(); f.engine = f.make_engine()
        self.check(f, delivery)
        self.assertEqual(open_gates(f.engine), set())

    def test_restart_bounded_receipts_in_both_orders_is_idempotent(self):
        for before in (False, True):
            with self.subTest(before_finalization=before):
                f, delivery, _, _, _, _, _ = self.recipe(before)
                value = copy.deepcopy(self.check(f, delivery))
                f.engine.fence(); f.engine = f.make_engine()
                self.assertEqual(self.check(f, delivery), value)
                self.assertEqual(open_gates(f.engine), set())

    def test_restart_then_late_typed_receipt_is_bounded_before_write(self):
        f, delivery, _, _, _ = recipes.RecipeHistoryTests().recipe(
            large_metadata=True, final_outcome='accepted')
        f.engine.fence(); f.engine = f.make_engine()
        apply = f.store.apply
        writes = []
        def save(changes, **kwargs):
            for change in changes:
                if change['key'] == 'message/' + delivery:
                    self.assertLessEqual(encoded(change['value']), 1024)
                    writes.append(copy.deepcopy(change['value']))
            return apply(changes, **kwargs)
        f.store.apply = save
        self.assertTrue(f.engine.observe_receipts('r1', 'i1', [{'epoch': 'e1', 'seq': 1,
            'receipt': {'delivery': delivery, 'stage': 'queued', 'run': 'r' * 128}}]))
        self.assertTrue(writes)
        self.check(f, delivery)
        self.assertEqual(open_gates(f.engine), set())

    def test_unrepresentable_before_finalization_refuses_and_fences_existing_attempt(self):
        with self.assertRaises(engine.CoordinationError) as caught:
            self.recipe(True, epoch='e' * 256)
        self.assertEqual(caught.exception.kind, 'too_large')
        coordinator = self.last_engine
        self.assertEqual(coordinator.attention.get(self.last_delivery), 'outcome_persistence_failed')
        self.assertNotIn('r1', open_gates(coordinator))
