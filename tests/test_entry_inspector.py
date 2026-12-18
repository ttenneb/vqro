"""Read-only bounded history evidence; no processes, sockets or persistent writer metadata."""
import copy
import os
from pathlib import Path
import sys
import unittest

EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(EXT))
from entry_inspector import inspect_entry, panel
from vqro_ext import VqroError


class RPC:
    def __init__(self, entry=None, txns=()):
        self.entry, self.txns, self.calls = entry, list(txns), []
        self.history_error = None

    def call(self, method, params):
        self.calls.append((method, copy.deepcopy(params)))
        if method == 'workspace.history':
            if self.history_error:
                raise self.history_error
            return {'txns': copy.deepcopy(self.txns[:params['limit']])}
        if method == 'workspace.get':
            return copy.deepcopy(self.entry)
        raise AssertionError('Inspector attempted an effect: ' + method)


def txn(version=7, **fields):
    return {'id': 12, 'author': 'ext:workspaces', 'actor': 'extension:workspaces', 'principal': 'p:effective',
            'initiator': 'p:initiator', 'on_behalf_of': 'client:original', 'at_ms': 1234,
            'changes': [{'key': 'workspace/active', 'after_version': version}], **fields}


class EntryInspectorTests(unittest.TestCase):
    def test_current_writer_is_proved_by_the_exact_observed_entry_version(self):
        rpc = RPC({'version': 7, 'value': {'layout': 'main'}}, [txn(), txn(6, id=11, author='client:previous')])
        result = inspect_entry(rpc, 'workspace/active')
        self.assertEqual(result['version'], 7)
        self.assertEqual(result['current_writer'], result['writers'][0])
        writer = result['current_writer']
        self.assertEqual(writer['author'], 'ext:workspaces')
        self.assertEqual(writer['attribution'], {'actor': 'extension:workspaces', 'principal': 'p:effective',
                                                 'initiator': 'p:initiator', 'label': 'unknown'})
        self.assertEqual((writer['on_behalf_of'], writer['at_ms']), ('client:original', 1234))
        self.assertEqual([w['txn'] for w in result['writers']], [12, 11])
        self.assertNotIn('value', result)
        self.assertEqual([name for name, _ in rpc.calls], ['workspace.history', 'workspace.get'])
        self.assertEqual(result['history']['older_writers'], 'unknown')

    def test_optional_causal_attribution_is_retained_as_evidence(self):
        cause = {'kind': 'command', 'id': 'settings.prefix', 'provenance': 'observed'}
        result = inspect_entry(RPC({'version': 7, 'value': {}}, [txn(cause=cause, correlation='probe')]), 'workspace/active')
        self.assertEqual(result['current_writer']['attribution']['cause'], cause)
        self.assertEqual(result['current_writer']['attribution']['correlation'], 'probe')
        self.assertIn('probe', str(panel(result)))

    def test_evicted_or_outside_requested_history_is_explicitly_unknown(self):
        for txns in ([], [txn(6)], [txn(changes=[{'key': 'doc/other', 'after_version': 7}])]):
            result = inspect_entry(RPC({'version': 7, 'value': {}}, txns), 'workspace/active')
            self.assertEqual(result['current_writer'], 'unknown')
            self.assertIn('not in the retained/requested history', result['history']['reason'])

    def test_a_write_between_history_and_entry_read_is_not_misattributed(self):
        result = inspect_entry(RPC({'version': 8, 'value': {}}, [txn(7)]), 'workspace/active')
        self.assertEqual(result['current_writer'], 'unknown')
        self.assertEqual(result['writers'][0]['version'], 7)

    def test_deleted_or_never_existing_entries_have_no_current_writer_claim(self):
        for txns in ([], [txn(None)]):
            result = inspect_entry(RPC(None, txns), 'workspace/active')
            self.assertFalse(result['present'])
            self.assertEqual(result['current_writer'], 'unknown')
            if txns:
                self.assertEqual(result['writers'][0]['operation'], 'delete')

    def test_legacy_absent_attribution_remains_unknown_never_the_reader(self):
        old = {'id': 2, 'author': 'client:old', 'changes': [{'key': 'workspace/active', 'after_version': 7}]}
        writer = inspect_entry(RPC({'version': 7, 'value': {}}, [old]), 'workspace/active')['current_writer']
        self.assertEqual(writer['author'], 'client:old')
        self.assertTrue(all(value == 'unknown' for value in writer['attribution'].values()))
        self.assertEqual((writer['at_ms'], writer['on_behalf_of']), ('unknown', 'unknown'))

    def test_unavailable_or_oversized_history_is_unknown_without_effect_retry(self):
        for kind in ('too_large', 'unavailable'):
            rpc = RPC({'version': 7, 'value': {}})
            rpc.history_error = VqroError('history unavailable', kind)
            result = inspect_entry(rpc, 'workspace/active')
            self.assertEqual(result['current_writer'], 'unknown')
            self.assertIn(kind, result['history']['reason'])
            self.assertEqual(len(rpc.calls), 2)

    def test_limit_and_key_validation_precede_reads(self):
        for key, limit in (('', 10), (None, 10), ('workspace/active', True), ('workspace/active', 0), ('workspace/active', 101)):
            rpc = RPC()
            with self.assertRaises(VqroError) as error:
                inspect_entry(rpc, key, limit=limit)
            self.assertEqual(error.exception.kind, 'invalid')
            self.assertEqual(rpc.calls, [])

    def test_popup_shows_evidence_fields_and_unknowns_without_entry_values(self):
        result = inspect_entry(RPC({'version': 7, 'value': {'secret': 'not-for-popup'}}, [txn()]), 'workspace/active')
        content = panel(result)
        text = str(content)
        for field in ('ext:workspaces', 'extension:workspaces', 'p:effective', 'p:initiator', 'client:original', '1234', 'unknown'):
            self.assertIn(field, text)
        self.assertNotIn('not-for-popup', text)
        self.assertEqual(content['items'][-1]['command'], 'settings.inspect')
        self.assertEqual(content['items'][-1]['args']['key'], 'workspace/active')


if __name__ == '__main__':
    unittest.main()
