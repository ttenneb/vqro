"""Default migration and owner-only launch provisioning; public RPC fixtures only."""
import copy
import os
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))))
from vqro_ext import VqroError
from agent_notices_setup import migrate_default, MIGRATION, recorded_parent


class Ext:
    def __init__(self):
        self.entries = {'extension/agent-notices': {'version': 1, 'value': {'argv': ['custom'], 'enabled': False}},
                        'doc/principals/owner': {'version': 1, 'value': 'p:owner'}}
        self.info = {'safe_mode': False}
        self.context = dict.fromkeys(('principal', 'actor', 'initiator'), 'p:owner')
        self.resources = {'r1': {'id': 'r1', 'kind': 'agent', 'principal': 'p:parent', 'available': True},
                          'r2': {'id': 'r2', 'kind': 'agent', 'principal': 'p:child', 'available': True}}
        self.calls, self.logs, self.notices = [], [], []
        self.vqro = self
        self.fail_apply = None
        self.fail_grant = None
    def caller(self): return self.context
    def value(self, key): return copy.deepcopy(self.entries.get(key, {}).get('value'))
    def version(self, key): return self.entries.get(key, {}).get('version', 0)
    def fresh(self): pass
    def log(self, *args): self.logs.append(args)
    def notify(self, *args): self.notices.append(args)
    def call(self, method, args):
        self.calls.append((method, copy.deepcopy(args)))
        if method == 'workspace.get': return copy.deepcopy(self.entries.get(args['key']))
        if method == 'resource.list': return {'resources': [copy.deepcopy(r) for r in self.resources.values()
                                                             if not args.get('id') or r['id'] == args['id']]}
        if method == 'workspace.snapshot': return {'safe_mode': self.info['safe_mode'], 'entries': copy.deepcopy(self.entries),
                                                   'resources': copy.deepcopy(list(self.resources.values()))}
        raise AssertionError(method)
    def apply(self, ops, note):
        self.calls.append(('apply', copy.deepcopy(ops)))
        if self.fail_apply == len([c for c in self.calls if c[0] == 'apply']):
            raise VqroError('CAS conflict', 'conflict')
        for op in ops:
            assert op['expect'] == self.version(op['key'])
            self.entries[op['key']] = {'version': op['expect'] + 1, 'value': copy.deepcopy(op['value'])}
        return {'changes': []}
    def invoke(self, name, args):
        self.calls.append((name, copy.deepcopy(args)))
        if name.endswith('window'): return {'epoch': 'window'}
        if self.fail_grant: raise VqroError('refused', self.fail_grant)
        return {'state': 'accepted'}


class MigrationTests(unittest.TestCase):
    def test_marker_commits_first_and_custom_argv_survives(self):
        ext = Ext(); migrate_default(ext)
        writes = [ops for method, ops in ext.calls if method == 'apply']
        self.assertEqual(len(writes), 2)
        self.assertEqual(writes[0][0]['key'], MIGRATION)
        self.assertEqual(writes[1][0]['key'], 'extension/agent-notices')
        self.assertEqual(ext.value('extension/agent-notices'), {'argv': ['custom'], 'enabled': True})
        self.assertTrue(ext.notices); self.assertTrue(ext.logs)
    def test_user_off_or_undo_of_enable_never_reenabled(self):
        ext = Ext(); migrate_default(ext)
        ext.entries['extension/agent-notices']['value']['enabled'] = False
        before = len(ext.calls); migrate_default(ext)
        self.assertFalse(ext.value('extension/agent-notices')['enabled'])
        self.assertFalse(any(method == 'apply' for method, _ in ext.calls[before:]))
    def test_enable_conflict_keeps_marker_and_does_not_retry(self):
        ext = Ext(); ext.fail_apply = 2; migrate_default(ext)
        self.assertIsNotNone(ext.value(MIGRATION)); self.assertFalse(ext.value('extension/agent-notices')['enabled'])
        before = len(ext.calls); migrate_default(ext)
        self.assertFalse(any(method == 'apply' for method, _ in ext.calls[before:]))
        self.assertTrue(ext.notices)
    def test_safe_mode_and_removed_extension_are_not_reenabled(self):
        ext = Ext(); ext.info['safe_mode'] = True; migrate_default(ext)
        self.assertFalse(any(method == 'apply' for method, _ in ext.calls))
        ext.info['safe_mode'] = False; del ext.entries['extension/agent-notices']; migrate_default(ext)
        self.assertNotIn('extension/agent-notices', ext.entries)


class PresentationHintTests(unittest.TestCase):
    # These hints deliberately confer no authority; the public coordination tests
    # prove that mutable restore hints never substitute for a protected receipt.
    def test_unique_launcher_is_recorded_not_guessed_for_owner_or_shared_identity(self):
        ext = Ext(); self.assertIsNone(recorded_parent(ext, ext.resources['r2']))
        ext.context = dict.fromkeys(('principal', 'actor', 'initiator'), 'p:parent')
        self.assertEqual(recorded_parent(ext, ext.resources['r2'])['agent'], 'r1')
        ext.resources['r3'] = dict(ext.resources['r1'], id='r3')
        self.assertIsNone(recorded_parent(ext, ext.resources['r2']))
    def test_recorded_membership_parent_precedes_launcher_without_mutating_membership(self):
        ext = Ext()
        ext.entries['doc/agents/members/r2'] = {'version': 1, 'value': {'project': None, 'reports_to': 'r1'}}
        self.assertEqual(recorded_parent(ext, ext.resources['r2'])['agent'], 'r1')
        self.assertFalse(any(name == 'apply' for name, _ in ext.calls))


if __name__ == '__main__': unittest.main()
