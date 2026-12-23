"""Generic script control wraps the existing owned-layout plan; no second removal planner."""
import copy
import json
import unittest
from unittest.mock import patch

import test_workspace_remove as fixture
from vqro_ext import VqroError


class WorkspaceScript(unittest.TestCase):
    setUp = fixture.WorkspaceRemove.setUp
    git = fixture.WorkspaceRemove.git
    scan = fixture.WorkspaceRemove.scan
    layouts = fixture.WorkspaceRemove.layouts
    remove = fixture.WorkspaceRemove.remove

    def test_script_refuses_with_safe_listing_only_alternative_even_for_renderer_context(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        self.core._command_context.interaction = 'script'
        before = copy.deepcopy(self.core.entries)
        with self.assertRaises(VqroError) as caught:
            self.remove(self.repo, context={'layout':'main'})
        data = caught.exception.data
        self.assertEqual(data['outcome'], 'rejected')
        self.assertIn('programs keep running', data['impact'])
        self.assertEqual(data['next']['argv'][:3], ['vqro','run','workspaces.remove'])
        args = json.loads(data['next']['argv'][-1])
        self.assertTrue(args['only_this'])
        self.assertEqual(self.core.entries, before)
        self.assertNotIn(self.ws['REMOVE_CONFIRM'], self.core.live)
        self.assertFalse(any(call.args[0] == 'client.list' for call in self.core.call.call_args_list))
        self.core.handlers['workspaces.remove'](args)
        self.assertEqual(self.core.value(self.ws['LIST']), {'items':[]})
        for key, entry in before.items():
            if key.startswith(('layout/','doc/layout/','view/')):
                self.assertEqual(self.core.entries[key], entry)

    def test_script_confirm_true_cannot_bypass_observed_scope_fence(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        self.core._command_context.interaction = 'script'
        with self.assertRaises(VqroError) as caught:
            self.remove(self.repo, confirm=True)
        args = caught.exception.data['confirm_args']
        self.assertIn('_remove_guard', args)
        self.core.handlers['workspaces.remove'](args)
        self.assertEqual(self.core.value(self.ws['LIST']), {'items':[]})

    def test_safe_alternative_refuses_if_the_original_scope_changed(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        self.core._command_context.interaction = 'script'
        with self.assertRaises(VqroError) as caught:
            self.remove(self.repo)
        args = json.loads(caught.exception.data['next']['argv'][-1])
        key = 'layout/' + self.ws['layout_name'](str(self.node))
        self.core.apply([{'op':'set','key':key,'value':self.core.value(key)}], 'competing write')
        before = copy.deepcopy(self.core.entries)
        with self.assertRaises(VqroError):
            self.core.handlers['workspaces.remove'](args)
        self.assertEqual(self.core.entries, before)

    def test_post_mkdir_list_failure_does_not_claim_pre_effect_rejection(self):
        self.core._command_context.interaction = 'script'
        path = self.root / 'created-before-list-failure'
        with patch.object(self.core, 'apply', side_effect=VqroError('list write refused', 'conflict')):
            with self.assertRaises(VqroError) as caught:
                self.core.handlers['workspaces.add']({'path':str(path)})
        self.assertTrue(path.is_dir())
        self.assertEqual(caught.exception.data['outcome'], 'indeterminate')
        self.assertEqual(caught.exception.data['created_directory'], str(path))
        self.assertEqual(caught.exception.data['next']['text'], 'inspect the original delivery; do not resend.')
        self.assertIn('list write refused', str(caught.exception))

    def test_post_mkdir_error_data_object_absent_and_opaque_are_preserved(self):
        self.core._command_context.interaction = 'script'
        cases = (None, {'detail':'backend refusal'}, ['opaque'], [['key','value']],
                 'opaque', '', False, True, 0, 7, [])
        for index, original in enumerate(cases):
            with self.subTest(data=original):
                path = self.root / f'created-before-error-{index}'
                wire = {'code':-32000,'message':'list write refused','data':original}
                error = VqroError('list write refused', 'invalid', data=original, wire_error=wire)
                before = copy.deepcopy(original)
                with patch.object(self.core, 'apply', side_effect=error):
                    with self.assertRaises(VqroError) as caught:
                        self.core.handlers['workspaces.add']({'path':str(path)})
                result = caught.exception
                self.assertTrue(path.is_dir())
                self.assertEqual(result.kind, error.kind)
                self.assertEqual(result.data['outcome'], 'indeterminate')
                self.assertEqual(result.data['created_directory'], str(path))
                self.assertEqual(result.data['next']['text'], 'inspect the original delivery; do not resend.')
                if isinstance(original, dict):
                    for key, value in original.items():
                        self.assertEqual(result.data[key], value)
                else:
                    self.assertEqual(result.data['original_error_data'], original)
                    self.assertIs(type(result.data['original_error_data']), type(original))
                self.assertIs(result.wire_error, wire)
                self.assertEqual(original, before)
                json.dumps(result.data, allow_nan=False)

    def test_interactive_choice_does_not_require_client_profile_inference(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        self.core.caller.return_value = None
        reply = self.remove(self.repo)
        self.assertIn('popup', reply['client'])
        self.assertFalse(any(call.args[0] == 'client.list' for call in self.core.call.call_args_list))

    def test_duplicate_add_is_structured_before_mkdir_and_open_alternative_is_declared(self):
        self.scan(self.repo)
        self.core._command_context.interaction = 'script'
        before = copy.deepcopy(self.core.entries)
        with patch('os.mkdir') as mkdir, self.assertRaises(VqroError) as caught:
            self.core.handlers['workspaces.add']({'path':str(self.node)})
        data = caught.exception.data
        self.assertEqual(data['outcome'], 'rejected')
        self.assertEqual(data['next']['argv'][:3], ['vqro','run','workspaces.open'])
        self.assertIn('focus', data['next']['text'])
        self.assertEqual(self.core.command_metadata['workspaces.open']['execution'], {'script':True})
        self.assertEqual(self.core.entries, before)
        mkdir.assert_not_called()


if __name__ == '__main__':
    unittest.main()
