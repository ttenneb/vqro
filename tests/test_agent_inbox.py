"""Read-only recipient inbox through the registered public command; fixture I/O only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from agent_fixture import FakeCore
from agents import Agents
from vqro_ext import VqroError


class AgentInbox(unittest.TestCase):
    def setUp(self):
        self.core = FakeCore()
        self.core.add_agent()
        self.core.resources['r1'] = {'id': 'r1', 'kind': 'terminal', 'state': 'live',
                                     'principal': 'agent:self'}
        resource = self.core.resources['r2']
        resource.update(incarnation='inc1', principal='not-self', status={'state': 'working', 'app': 'pi'})
        resource['data']['agent'] = {'epoch': 'epoch1', 'principal': 'also-not-self',
                                     'session': {'id': 'session1'}, 'queue': [
                                         {'id': None, 'mode': 'boundary', 'preview': 'one'},
                                         {'id': None, 'mode': 'settle', 'preview': 'two'}]}
        self.core.caller_record.update(principal='agent:self', actor='agent:self', initiator='agent:self')
        self.agents = Agents(self.core)
        self.core.calls.clear()

    def inbox(self, args=None):
        handler = self.core.handlers.get('agents.inbox')
        self.assertIsNotNone(handler, 'agents.inbox must be a registered read-only command')
        return handler(args or {})

    def assert_no_native_effect(self):
        self.assertFalse(any(name in ('resource.invoke', 'resource.kill', 'resource.spawn')
                             for name, _ in self.core.calls))

    def test_registered_self_list_uses_host_principal_and_structured_text(self):
        result = self.inbox()
        self.assertEqual(result['version'], 1)
        self.assertEqual(result['agent'], 'r2')
        self.assertEqual(result['counts']['pi'], 2)
        self.assertEqual(len(result['rows']), 2)
        self.assertTrue(all(row['source'] == 'pi' for row in result['rows']))
        self.assertIsInstance(result['text'], str)
        self.assert_no_native_effect()

    def test_unknown_host_binding_never_uses_agent_or_args_principal(self):
        self.core.resources['r1'].pop('principal')
        self.core.resources['r2']['principal'] = 'agent:self'
        self.core.resources['r2']['data']['agent']['principal'] = 'agent:self'
        with self.assertRaises(VqroError):
            self.inbox({'principal': 'owner', 'context': {'principal': 'owner', 'resource': 'r2'}})
        self.assert_no_native_effect()

    def test_shared_host_binding_is_not_guessed(self):
        self.core.resources['r3'] = dict(self.core.resources['r2'], id='r3')
        with self.assertRaises(VqroError):
            self.inbox()
        self.assert_no_native_effect()

    def test_only_explicit_owner_can_override_agent(self):
        with self.assertRaises(VqroError):
            self.inbox({'agent': 'r2'})
        self.core.caller_record.update(principal='owner', actor='owner', initiator='owner')
        self.assertEqual(self.inbox({'agent': 'r2'})['agent'], 'r2')
        with self.assertRaises(VqroError):
            self.inbox()  # owner is not an implicit first-agent selection
        self.assert_no_native_effect()

    def test_read_returns_one_complete_body_without_clearing(self):
        result = self.inbox({'action': 'read', 'n': 1})
        self.assertEqual(len(result['rows']), 1)
        self.assertEqual(result['rows'][0]['body'], 'one')
        self.assertTrue(result['rows'][0]['body_complete'])
        self.assertEqual(len(self.core.resources['r2']['data']['agent']['queue']), 2)
        self.assert_no_native_effect()

    def test_reserved_and_unknown_callback_identities_deny_before_any_projection_read(self):
        for principal in (None, '', 'undeclared', 'UNDECLARED', 'owner-unset', 'system', 'Extension:x',
                          'HOST:x', 'system:x', 'a b', 'a\u200b', '界' * 86, ['owner']):
            with self.subTest(principal=principal):
                self.core.caller_record['principal'] = principal
                self.core.calls.clear()
                with self.assertRaises(VqroError):
                    self.inbox({'principal': 'owner'})
                self.assertFalse(self.core.calls)

    def test_forwarded_callback_keeps_effective_recipient_not_extension_actor(self):
        self.core.caller_record.update(actor='extension:agents', initiator='agent:self')
        self.assertEqual(self.inbox()['agent'], 'r2')

    def test_mutating_or_unknown_actions_never_invoke_native(self):
        for action in ('take_all', 'take', 'drop', 'later', 'surprise'):
            with self.subTest(action=action):
                with self.assertRaises(VqroError) as caught:
                    self.inbox({'action': action, 'source': 'pi'})
                self.assertEqual(caught.exception.data['outcome'], 'rejected')
                self.assertIn('deliver', caught.exception.data['next']['text'])
        self.assert_no_native_effect()

    def test_ambiguous_utf8_boundary_never_guesses_full_text(self):
        facts = self.core.resources['r2']['data']['agent']
        for preview in ('x' * 253, 'x' * 254, 'x' * 255, 'x' * 256, '界' * 85):
            with self.subTest(length=len(preview.encode())):
                facts['queue'] = [{'id': None, 'mode': 'settle', 'preview': preview}]
                row = self.inbox({'action': 'read', 'n': 1})['rows'][0]
                self.assertFalse(row['body_complete'])
                self.assertFalse(row['body_available'])
                self.assertNotIn('body', row)
        self.assert_no_native_effect()

    def test_incomplete_or_malformed_native_queue_is_unknown_not_empty(self):
        facts = self.core.resources['r2']['data']['agent']
        for queue, incomplete in ((None, []), ([], ['queue']), ([], True), ([None], []),
                                  ([{'preview': 'x' * 257}], []), ([{}] * 33, [])):
            with self.subTest(queue=queue, incomplete=incomplete):
                facts.update(queue=queue, incomplete=incomplete)
                result = self.inbox()
                self.assertIsNone(result['counts']['pi'])
                self.assertIn('pi', result['incomplete'])
                self.assertEqual(result['rows'], [])
        self.assert_no_native_effect()

    def test_pending_send_can_be_read_but_is_not_a_native_queue_fact(self):
        resource = self.core.resources['r2']
        text = 'long incoming text ' * 100
        record = self.agents.send_queue.admit(resource, text, 'auto', principal='owner')
        result = self.inbox()
        self.assertEqual(result['counts'], {'pi': 2, 'send': 1, 'coord': None})
        row = next(row for row in result['rows'] if row['source'] == 'send')
        self.assertEqual(row['sender']['label'], 'You')
        self.assertNotIn('body', row)
        read = self.inbox({'action': 'read', 'locator': row['locator']})
        self.assertEqual(read['rows'][0]['body'], text)
        self.assertEqual(self.agents.send_queue.records[record['delivery']]['stage'], 'recorded')
        self.assert_no_native_effect()

    def test_native_match_is_display_only_and_not_double_counted(self):
        resource = self.core.resources['r2']
        record = self.agents.send_queue.admit(resource, 'one', 'boundary', principal='owner')
        record.update(stage='dispatched', dispatched_ms=0, native_outcome='accepted')
        resource['data']['agent']['queue'][0]['observed_at_ms'] = 100
        result = self.inbox()
        self.assertEqual(result['counts']['send'], 0)
        self.assertEqual(result['rows'][0]['sender']['label'], 'You')
        self.assertEqual(record['stage'], 'dispatched')
        self.assert_no_native_effect()

    def test_duplicate_native_text_never_supplies_sender_or_delivery_identity(self):
        resource = self.core.resources['r2']
        record = self.agents.send_queue.admit(resource, 'one', 'boundary', principal='owner')
        record.update(stage='dispatched', dispatched_ms=0, native_outcome='accepted')
        resource['data']['agent']['queue'] = [
            {'mode': 'boundary', 'preview': 'one', 'observed_at_ms': 100},
            {'mode': 'boundary', 'preview': 'one', 'observed_at_ms': 100}]
        result = self.inbox()
        self.assertEqual(result['counts']['send'], 1)
        self.assertTrue(all(row['sender_evidence'] == 'unknown' for row in result['rows'] if row['source'] == 'pi'))
        self.assert_no_native_effect()

    def test_public_project_uses_same_normalized_rows_without_private_bodies(self):
        result = self.agents.inbox.project('r2')
        self.assertIsInstance(result['text'], str)
        self.assertTrue(all('body_complete' in row and '_body' not in row for row in result['rows']))
        locator = result['rows'][0]['locator']
        self.core.resources['r2']['data']['agent']['queue'].reverse()
        with self.assertRaises(VqroError):
            self.inbox({'action': 'read', 'locator': locator})
        self.assert_no_native_effect()

    def test_coord_count_is_recipient_filtered_complete_and_current(self):
        invoke = self.core.invoke
        def read(name, args=None):
            if name == 'coord.inbox.window':
                return {'epoch': 'current'}
            if name == 'coord.inbox.list':
                self.assertEqual(args, {'target': 'r2'})
                return {'revision': 'cut', 'next': None, 'items': [
                    {'delivery': 'c1', 'to': {'agent': 'r2'}, 'state': 'held'},
                    {'delivery': 'c2', 'to': {'agent': 'r2'}, 'state': 'completed'}]}
            return invoke(name, args)
        self.core.invoke = read
        self.assertEqual(self.inbox()['counts']['coord'], 1)
        self.assert_no_native_effect()

    def test_late_host_rebinding_during_count_cannot_return_old_bodies(self):
        def read(name, args=None):
            self.core.resources['r1']['principal'] = 'someone-else'
            return {'epoch': 'current'} if name == 'coord.inbox.window' else {'revision': 'cut', 'next': None, 'items': []}
        self.core.invoke = read
        with self.assertRaises(VqroError):
            self.inbox({'action': 'read', 'n': 1})
        self.assert_no_native_effect()

    def test_registered_command_is_declared_in_extension_capabilities(self):
        repo = Path(__file__).resolve().parents[1]
        manifest = json.loads((repo / 'extensions/manifests/agents.json').read_text())
        self.assertIn('command/agents.inbox', manifest['provides'])

    def test_installed_selection_contains_inbox_without_a_new_payload_path(self):
        from extension_layout import install_extensions
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='inbox-installed-') as directory:
            destination = Path(directory) / 'ext'
            install_extensions(repo / 'extensions', destination, defaults=False,
                               include=('*.py', 'manifests/*.json'))
            self.assertEqual((destination / 'agent_context.py').read_bytes(),
                             (repo / 'extensions/agent_context.py').read_bytes())
            self.assertFalse((destination / 'agent_inbox.py').exists())
            manifest = json.loads((destination / 'manifests/agents.json').read_text())
            self.assertIn('command/agents.inbox', manifest['provides'])
            check = ('import inspect,sys;sys.path.insert(0,sys.argv[1]);'
                     'from agent_context import Inbox,recipient;'
                     'assert callable(Inbox.run) and callable(Inbox.project);'
                     'assert list(inspect.signature(recipient).parameters)==["ext","args"]')
            result = subprocess.run([sys.executable, '-I', '-c', check, str(destination)],
                                    env={'HOME': directory, 'PATH': os.environ['PATH'], 'PYTHONDONTWRITEBYTECODE': '1'},
                                    cwd=directory, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_no_native_effect()

    def test_read_only_does_not_clear_when_take_is_unqualified(self):
        with self.assertRaises(VqroError):
            self.inbox({'action': 'take_all', 'source': 'pi'})
        self.assertEqual(len(self.core.resources['r2']['data']['agent']['queue']), 2)
        self.assert_no_native_effect()
