"""Worker-free oracle controls for the real collections changed-path proof."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

import e2e_collections_commands as native


class CollectionsNativeControls(unittest.TestCase):
    def proof(self):
        p = object.__new__(native.CollectionsProof)
        p.args, p.root, p.env, p.log = SimpleNamespace(vqro=Path('/private/vqro')), Path('/private/proof'), {}, []
        p.entry_id, p.stack_id = 'entry-real', 'stack-real'
        return p

    def test_script_uses_noninteractive_public_cli_and_refuses_popup_result(self):
        p = self.proof()
        result = SimpleNamespace(returncode=0, stdout=json.dumps({'stack_id': 'stack-real'}), stderr='')
        with mock.patch.object(native.subprocess, 'run', return_value=result) as run:
            self.assertEqual(p.script('collections.create', {'agents': ['r1']}), {'stack_id': 'stack-real'})
            args, kwargs = run.call_args
            self.assertEqual(args[0][1:4], ['run', '--json', 'collections.create'])
            self.assertEqual(kwargs['stdin'], native.subprocess.DEVNULL)
            self.assertTrue(kwargs['capture_output'])
            result.stdout = json.dumps({'client': {'popup': {'view': 'unexpected'}}})
            with self.assertRaises(AssertionError): p.script('collections.create', {})

    def test_cancel_closure_requires_root_row_and_no_stale_popup(self):
        title, label = 'Remove R131 live child from Review?', 'R131 live child'
        root = '│>▸ ● R131 live child · idle │'
        self.assertIsNotNone(native.cancelled_confirmation_target(root, label, title))
        for screen in ('', title, root+'\n'+title, root+'\n'+root,
                       root+'\n│ Keep programs running. This only │'):
            with self.subTest(screen=screen):
                self.assertIsNone(native.cancelled_confirmation_target(screen, label, title))

    def test_cancel_wait_observes_closure_without_reclicking(self):
        p = self.proof()
        p.confirmation_title = 'Remove R131 live child from Review?'
        p.screen = mock.Mock(side_effect=[p.confirmation_title+'\nR131 live child', '│ R131 live child │'])
        p.keys, p.click_label, p.frame = mock.Mock(), mock.Mock(), mock.Mock(return_value='│ R131 live child │')
        def wait(predicate, description, timeout):
            self.assertIsNone(predicate())
            self.assertIsNotNone(predicate())
        p.wait = wait
        p.wait_cancel_closed()
        p.keys.assert_not_called()
        p.click_label.assert_not_called()
        p.frame.assert_called_once_with('cancel-closed-child-restored', 'R131 live child')

    def test_stuck_popup_records_actual_timeout_and_does_not_reclick(self):
        p = self.proof()
        p.confirmation_title = 'Remove R131 live child from Review?'
        p.screen = lambda: p.confirmation_title+'\n│ R131 live child │'
        p.keys, p.click_label, p.ui = mock.Mock(), mock.Mock(), mock.Mock(return_value='actual ANSI frame')
        def timeout(predicate, description, timeout):
            self.assertIsNone(predicate())
            raise AssertionError('confirmation remained open')
        p.wait = timeout
        with mock.patch.object(Path, 'write_text') as write:
            with self.assertRaises(AssertionError): p.wait_cancel_closed()
            self.assertEqual(write.call_args_list[0].args, (p.screen(),))
            self.assertEqual(write.call_args_list[1].args, ('actual ANSI frame',))
        p.keys.assert_not_called()
        p.click_label.assert_not_called()
        self.assertEqual(p.log[-1]['cancel_close_timeout'], p.screen())

    def test_real_row_action_opens_exact_cancel_first_confirmation(self):
        p = self.proof()
        p.frame, p.keys, p.click_label = mock.Mock(), mock.Mock(), mock.Mock()
        p.screen = lambda: '│ R131 live child │'
        content = {'title': 'Remove R131 live child from Review?', 'items': [
            {'type': 'text', 'focusable': False, 'text': 'Keep programs running.'},
            {'text': 'Cancel', 'command': 'collections.remove', 'args': {'entry_id': p.entry_id, 'cancel': True}},
            {'text': 'Remove from collection', 'command': 'collections.remove',
             'args': {'entry_id': p.entry_id, 'stack_id': p.stack_id, 'confirm': True, 'bindings': {'agents-r1': 1}}}]}
        p.snapshot = lambda: {'live': {'declared-confirmation': content}}
        p.open_remove()
        self.assertTrue(p.keys.call_args.args[0].startswith('\x1b[<2;'))
        p.click_label.assert_called_once_with('Remove from collection…')
        self.assertEqual(p.log[-1]['actual_remove_confirmation'], content)
        content['items'][-1]['args']['stack_id'] = 'not-the-selected-stack'
        with self.assertRaises(AssertionError): p.open_remove()


if __name__ == '__main__':
    unittest.main()
