"""Deterministic metadata ordering/bounds, NOT native/Core/runtime qualification."""
import copy
import json
from pathlib import Path
import unittest

from coordination_store import encoded
from coordination_engine import CoordinationError, digest
import test_coordination_recipe_history as recipe_fixture
import test_coordination_engine as fixture


class ReceiptCompaction(unittest.TestCase):
    def actual(self):
        # Captured synthetic/private-run outcome; no native body/credentials.
        path = Path(__file__).parent / 'fixtures/coordination/receipt-compaction-1084.json'
        return json.loads(path.read_text())

    def maintain(self, value):
        f = fixture.EngineTests(); f.setUp()
        key = 'message/' + value['delivery']
        f.store.apply([{'op': 'set', 'key': key, 'expect': 0, 'value': value}], control=True)
        limit = f.store.byte_limit
        f.engine._safe_maintain()
        self.assertEqual(f.store.byte_limit, limit)
        self.assertEqual(f.ledger, [])
        return f, key, f.store.get(key)['value']

    def test_actual_1084_to_1002_shape_keeps_receipt_before_first_compaction(self):
        value = self.actual()
        self.assertEqual(encoded(value), 1084)
        no_hash = copy.deepcopy(value); no_hash.pop('content_hash')
        self.assertEqual(encoded(no_hash), 1002)
        value.pop('incomplete')
        f, key, result = self.maintain(value)
        self.assertLessEqual(encoded(result), 1024)
        self.assertEqual(result['result']['receipt'], value['result']['receipt'])
        self.assertEqual(result['attempt']['steps'], value['attempt']['steps'])
        self.assertEqual(result['from'], value['from'])
        self.assertIsNone(f.engine.maintenance_error)

    def test_actual_receipt_added_to_already_incomplete_row_is_normalized(self):
        value = self.actual()
        f, key, result = self.maintain(value)
        self.assertEqual(encoded(result), 1002)
        self.assertEqual(result['result']['receipt'], value['result']['receipt'])
        self.assertIsNone(f.engine.maintenance_error)
        before = copy.deepcopy(f.store.get(key))
        f.engine._safe_maintain()
        self.assertEqual(f.store.get(key), before, 'bounded normalization is idempotent')
        f.engine.fence(); f.engine = f.make_engine()
        self.assertEqual(f.engine.get(value['delivery'])['result']['receipt'], value['result']['receipt'])
        self.assertEqual(f.ledger, [])

    def test_maximum_legal_recipe_late_receipt_is_bounded_before_persistence(self):
        for run in ('r' * 128, '"' * 128, '\\' * 128, '🦄' * 32):
            with self.subTest(run_encoding=repr(run[:1])):
                f, delivery, _, args, caller = recipe_fixture.RecipeHistoryTests().recipe(
                    large_metadata=True, final_outcome='accepted')
                key = 'message/' + delivery
                before = copy.deepcopy(f.store.get(key)['value'])
                self.assertEqual(encoded(before), 945)
                self.assertEqual(len(run.encode()), 128)
                apply = f.store.apply
                writes = []
                def save(changes, **kwargs):
                    for change in changes:
                        if change['key'] == key and change.get('value', {}).get('incomplete'):
                            writes.append(encoded(change['value']))
                            self.assertLessEqual(encoded(change['value']), 1024, 'legal recipe ACK write')
                    return apply(changes, **kwargs)
                f.store.apply = save
                self.assertTrue(f.engine.observe_receipts('r1', 'i1', [{'epoch': 'e1', 'seq': 1,
                    'receipt': {'delivery': delivery, 'stage': 'queued', 'run': run}}]))
                after = f.store.get(key)['value']
                self.assertTrue(writes)
                self.assertLessEqual(encoded(after), 1024)
                receipt = after['result']['receipt']
                self.assertEqual((receipt['delivery'], receipt['stage']), (delivery, 'queued'))
                self.assertNotIn('run', receipt)
                self.assertEqual(receipt['run_hash'], digest(run))
                self.assertTrue(receipt['incomplete'])
                self.assertEqual(after['attempt'], before['attempt'])
                self.assertEqual(after['submission_hash'], before['submission_hash'])
                self.assertEqual(after['from'], {'principal_hash': digest(caller['principal'])})
                self.assertEqual(f.engine.send(dict(args, op=f.op()), caller)['delivery'], delivery)
                self.assertEqual(len(f.ledger), 3, 'bounded history is not replay permission')
                self.assertIsNone(f.engine.maintenance_error)

    def test_unrepresentable_late_receipt_refuses_atomically_instead_of_writing_oversize(self):
        f, delivery, _, _, _ = recipe_fixture.RecipeHistoryTests().recipe(
            large_metadata=True, final_outcome='accepted')
        snapshot = copy.deepcopy(f.store.snapshot())
        with self.assertRaises(CoordinationError) as caught:
            f.engine.observe_receipts('r1', 'i1', [{'epoch': 'e' * 256, 'seq': 1,
                'receipt': {'delivery': delivery, 'stage': 'queued', 'run': 'r' * 128}}])
        self.assertEqual(caught.exception.kind, 'too_large')
        self.assertEqual(f.store.snapshot(), snapshot)
        self.assertLessEqual(encoded(f.store.get('message/' + delivery)['value']), 1024)
        self.assertEqual(len(f.ledger), 3)

    def test_optional_run_hash_never_replaces_native_request_or_receipt_identity(self):
        value = self.actual()
        value['result']['receipt']['run'] = 'r' * 128
        value['from']['principal'] = 'p:' + 'x' * 254
        receipt = copy.deepcopy(value['result']['receipt'])
        # Force the shared late-update path, not a synthetic native ACK.
        f = fixture.EngineTests(); f.setUp()
        f.engine._normalize_retained_receipt(value)
        self.assertLessEqual(encoded(value), 1024)
        after = value['result']['receipt']
        for field in ('delivery', 'stage', 'native_request', 'source', 'sha256'):
            self.assertEqual(after[field], receipt[field])
        self.assertEqual(after['run_hash'], digest('r' * 128))
        self.assertEqual(f.ledger, [])

    def test_unrepresentable_native_request_identity_is_refused_not_hashed(self):
        value = self.actual()
        value['result']['receipt'].update(run='r' * 128, native_request='n:' + 'q' * 126)
        before = copy.deepcopy(value)
        f = fixture.EngineTests(); f.setUp()
        with self.assertRaises(CoordinationError) as caught:
            f.engine._normalize_retained_receipt(value)
        self.assertEqual(caught.exception.kind, 'too_large')
        self.assertEqual(value, before, 'even a long native request is never replaced by a hash')
        self.assertEqual(f.ledger, [])

    def test_generic_typed_receipt_also_bounds_the_already_compacted_write(self):
        value = self.actual()
        value['result'].pop('receipt')
        value['result']['native']['stage'] = 'admitted'  # generic admitted → queued lifecycle
        f, key, _ = self.maintain(value)
        f.resources['r4'] = fixture.resource('r4')
        apply = f.store.apply
        writes = []
        def save(changes, **kwargs):
            for change in changes:
                if change['key'] == key and change.get('value', {}).get('incomplete'):
                    self.assertLessEqual(encoded(change['value']), 1024)
                    writes.append(copy.deepcopy(change['value']))
            return apply(changes, **kwargs)
        f.store.apply = save
        self.assertTrue(f.engine.observe_receipts('r4', 'i1', [{'epoch': 'e1', 'seq': 1,
            'receipt': {'delivery': value['delivery'], 'stage': 'queued', 'run': 'r' * 128}}]))
        self.assertTrue(writes)
        receipt = f.store.get(key)['value']['result']['receipt']
        self.assertEqual((receipt['delivery'], receipt['stage'], receipt['run']),
                         (value['delivery'], 'queued', 'r' * 128))
        self.assertEqual(f.ledger, [])
        self.assertIsNone(f.engine.maintenance_error)

    def test_unrepresentable_legacy_receipt_is_not_silently_replaced_by_hash(self):
        value = self.actual()
        value['result']['receipt']['future_metadata'] = 'legacy' * 1000
        f, key, result = self.maintain(value)
        self.assertEqual(result, value)
        self.assertEqual(f.engine.maintenance_error['kind'], 'compaction_incomplete')
        self.assertIn(key, f.engine.maintenance_error['records'])

    def test_late_receipt_does_not_rehash_an_existing_opaque_principal_marker(self):
        value = self.actual()
        value['from'] = {'principal_hash': 'a' * 64}
        f, key, result = self.maintain(value)
        self.assertLessEqual(encoded(result), 1024)
        self.assertEqual(result['from'], value['from'])
        self.assertEqual(result['result']['receipt'], value['result']['receipt'])
        self.assertIsNone(f.engine.maintenance_error)

    def test_both_sides_of_1024_boundary_preserve_receipt_without_quota_change(self):
        for total in (1023, 1024, 1025):
            with self.subTest(encoded_bytes=total):
                value = self.actual()
                value.pop('content_hash')
                value['reason'] = ''
                value['reason'] = 'x' * (total - encoded(value))
                self.assertEqual(encoded(value), total)
                f, key, result = self.maintain(value)
                self.assertLessEqual(encoded(result), 1024)
                self.assertEqual(result['result']['receipt'], value['result']['receipt'])
                self.assertEqual(result['reason'], value['reason'])
                self.assertIsNone(f.engine.maintenance_error)


if __name__ == '__main__':
    unittest.main()
