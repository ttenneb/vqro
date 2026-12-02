"""Actual launcher refusal -> actual restore policy connector, no runtime/backend/model."""
import copy
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import test_tier1_restore as policy_fixture
import tier1
from agent_restore import PREFIX
from vqro_ext import VqroError


class RefusalConnector(unittest.TestCase):
    def qualify_fixture(self, fixture):
        root = tempfile.TemporaryDirectory(prefix='tier1-proof-')
        self.addCleanup(root.cleanup)
        ext = fixture.ext
        ext.info = {'state_dir': root.name}
        ext.files_shared_posix = lambda resource: 'yes'  # explicit synthetic D23 proof for this connector
        fixture.inventory_providers['fake']['generation'] = 1
        ext.resources['old'].update(provider_generation=1, machine={'os_family': 'posix'},
            files_shared={'state': 'yes', 'root': root.name, 'epoch': ext.epoch, 'connection': 'probe'})

    def test_missing_named_pi_plugin_is_proven_pre_spawn_and_gets_owned_shell(self):
        fixture = policy_fixture.TerminalRestore()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.qualify_fixture(fixture)
        ext = fixture.ext
        ext.value = lambda key, default=None: copy.deepcopy(ext.entries.get(key, {}).get('value', default))
        account = {'id': 'b', 'label': 'B', 'runtime': 'pi', 'kind': 'subscription',
                   'provider': 'fake-base', 'native_provider': 'vqro_b'}
        ext.entries['doc/settings/accounts'] = {'version': 1, 'value': {'accounts': [account]}}
        descriptor = tier1.account_descriptor(ext, account)
        record = ext.entries[PREFIX + 'pane']['value']
        native = {'id': 'native', 'cwd': '/work', 'file': '/native/session.jsonl'}
        record.update(runtime='tier1-pi', argv=['pi'], account=descriptor, session=native)
        ext.entries['doc/agents/terminals/old']['value']['session'] = native
        launcher = tier1.Tier1.__new__(tier1.Tier1)
        launcher.ext = ext
        launcher.restore_lock = threading.Lock()
        launcher.restore_attempted = set()
        original = ext.invoke
        native_commands = []

        def invoke(name, args):
            if name == 'tier1.restore':
                native_commands.append(copy.deepcopy(args))
                return launcher.restore(args)
            return original(name, args)

        ext.invoke = invoke
        fixture.stopped()
        with tempfile.TemporaryDirectory(prefix='missing-t1-account-') as directory, patch.object(tier1, 'HERE', Path(directory)):
            fixture.policy.reconcile()
        self.assertEqual(len(native_commands), 1)
        self.assertEqual(fixture.shells, [{'provider': 'fake', 'cwd': '/work', 'observation': True}])
        self.assertEqual(ext.value('view/pane')['resource'], 'shell-1')
        self.assertIsNone(ext.value(PREFIX + 'pane'))
        self.assertTrue(any('account extension unavailable' in text for text, _ in ext.notices))

    def test_reserved_refusal_kind_from_native_dispatch_cannot_authorize_second_spawn(self):
        for marker in ('restore_pre_spawn_refused', 'restore_provider_not_ready'):
            with self.subTest(marker=marker):
                self.dispatch_marker_cannot_authorize_second_spawn(marker)

    def dispatch_marker_cannot_authorize_second_spawn(self, marker):
        fixture = policy_fixture.TerminalRestore()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.qualify_fixture(fixture)
        ext = fixture.ext
        ext.value = lambda key, default=None: copy.deepcopy(ext.entries.get(key, {}).get('value', default))
        native = {'id': 'native', 'cwd': '/work', 'file': '/native/session.jsonl'}
        ext.entries[PREFIX + 'pane']['value'].update(runtime='tier1-pi', argv=['pi'], session=native)
        ext.entries['doc/agents/terminals/old']['value']['session'] = native
        launcher = tier1.Tier1.__new__(tier1.Tier1)
        launcher.ext = ext
        launcher.restore_lock = threading.Lock()
        launcher.restore_attempted = set()
        original_invoke, original_call = ext.invoke, ext.call

        def invoke(name, args):
            return launcher.restore(args) if name == 'tier1.restore' else original_invoke(name, args)

        def dispatched(method, args):
            result = original_call(method, args)
            if method == 'resource.spawn':
                raise VqroError('adapter returned a colliding error kind after dispatch', marker)
            return result

        ext.invoke, ext.call = invoke, dispatched
        fixture.stopped()
        fixture.policy.reconcile()
        fixture.policy.reconcile('provider', {'name': 'fake'})
        self.assertEqual(len(fixture.shells), 1, 'one native dispatch, never a plain-shell second spawn')
        self.assertIn('argv', fixture.shells[0])
        self.assertEqual(ext.value('view/pane')['resource'], 'old')
        self.assertEqual(fixture.attempts.get('pane')['state'], 'claimed')


if __name__ == '__main__':
    unittest.main()
