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


class RefusalConnector(unittest.TestCase):
    def test_missing_named_pi_plugin_is_proven_pre_spawn_and_gets_owned_shell(self):
        fixture = policy_fixture.TerminalRestore()
        fixture.setUp()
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
        self.assertEqual(fixture.shells, [{'provider': 'fake', 'cwd': '/work'}])
        self.assertEqual(ext.value('view/pane')['resource'], 'shell-1')
        self.assertIsNone(ext.value(PREFIX + 'pane'))
        self.assertTrue(any('account extension unavailable' in text for text, _ in ext.notices))


if __name__ == '__main__':
    unittest.main()
