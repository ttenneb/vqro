"""Missing-folder cleanup is a reversible layout edit, never terminal/agent lifecycle authority."""
import copy
import shutil
import unittest
from unittest import mock

from test_workspace_remove import WorkspaceRemove, VqroError
from test_sidebar_tree import find


class WorkspaceMissing(unittest.TestCase):
    setUp = WorkspaceRemove.setUp
    git = WorkspaceRemove.git
    scan = WorkspaceRemove.scan
    layouts = WorkspaceRemove.layouts

    def prepare(self):
        path = self.root / 'vanished folder'
        self.scan(path)
        self.layouts(path)
        self.core.resources['r0'] = {'id': 'r0', 'kind': 'terminal', 'state': 'live',
                                     'argv': ['sh'], 'cwd': str(path)}
        return path

    def cleanup(self, path, **args):
        return self.core.popup_result(self.core.handlers['workspaces.remove']({
            'path': str(path), 'missing_only': True, **args}))

    def confirmation(self, path):
        result = self.cleanup(path)
        self.assertEqual(result['client']['popup']['view'], self.ws['MISSING_CONFIRM'])
        popup = self.core.live[self.ws['MISSING_CONFIRM']]
        return popup, popup['items'][-1]['args']

    def test_confirmation_view_is_declared_before_live_publication(self):
        view = self.ws['MISSING_CONFIRM']
        self.assertEqual(self.core.value('view/' + view)['kind'], 'panel')
        self.assertNotIn(view, self.core.live)

    def test_mock_refuses_published_popup_without_a_declaration(self):
        path = self.prepare()
        view = self.ws['MISSING_CONFIRM']
        self.core.entries.pop('view/' + view)
        with self.assertRaisesRegex(VqroError, 'undeclared popup view'):
            self.cleanup(path)
        self.assertIn(view, self.core.live, 'publication alone is insufficient')

    def test_positive_missing_only_and_unknown_errors(self):
        missing = self.ws['missing_folder']
        self.assertIs(missing(self.repo), False)
        self.assertIs(missing(self.root / 'absent'), True)
        for error in (PermissionError(), NotADirectoryError(), OSError('read failed')):
            with self.subTest(error=error), mock.patch('os.stat', side_effect=error):
                self.assertIsNone(missing(self.repo))

    def test_missing_worktree_children_offer_cleanup_in_sidebar_and_switcher(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        shutil.rmtree(self.node)
        data = self.scan(self.repo)
        child = next(row for row in data[0]['worktrees'] if row['path'] == str(self.node))
        self.assertTrue(child['missing'])
        row = find(self.sidebar['build'](), 'wt:' + str(self.node))
        self.assertEqual(row['command'], 'workspaces.remove')
        self.assertTrue(row['args']['missing_only'])
        self.assertNotIn('workspaces.shell', [item['command'] for item in row['menu']])
        switch = next(item for item in self.ws['switcher']()['items'] if item.get('args', {}).get('path') == str(self.node))
        self.assertTrue(switch['args']['missing_only'])
        self.assertIn({'text': 'missing', 'style': 'error'}, switch['badges'])

    def test_unknown_scan_clears_missing_not_reinferred_from_git_failure(self):
        path = self.prepare()
        globals_ = self.ws['scan'].__globals__
        with mock.patch.dict(globals_, {'missing_folder': lambda _: None, 'git': lambda *_: None}):
            self.ws['scan']()
        self.assertNotIn('missing', self.core.live['workspaces']['data'][0])

    def test_cancel_first_collapsed_exact_scope_and_no_mutation(self):
        path = self.prepare()
        before = copy.deepcopy(self.core.entries)
        popup, args = self.confirmation(path)
        self.assertEqual(popup['items'][0]['text'], 'Clean up its layout? Programs stay running.')
        actions = [row for row in popup['items'] if row.get('command')]
        self.assertEqual(actions[0]['text'], 'Cancel')
        details = next(row for row in popup['items'] if row['text'] == 'Details')
        self.assertIs(details['expanded'], False)
        self.assertIn('Remove layout and its settings: ' + self.ws['layout_name'](str(path)),
                      [row['text'] for row in details['children']])
        self.assertEqual(self.core.entries, before)
        self.core.handlers['workspaces.remove'](actions[0]['args'])
        self.assertEqual(self.core.entries, before)
        self.assertEqual(self.core.calls, [])
        self.assertNotIn('idle', str(popup).lower())

    def test_required_scope_undo_and_program_observations_request_wrapping(self):
        path = self.prepare()
        self.core.resources['r0']['data'] = {'foreground': {'name': 'sleep'}}
        popup, _ = self.confirmation(path)
        self.assertEqual(set(popup['requires']), {'tree', 'wrap'})
        details = next(row for row in popup['items'] if row['text'] == 'Details')
        text_rows = [row for row in popup['items'] + details['children'] if row.get('type') == 'text']
        self.assertTrue(text_rows)
        self.assertTrue(all(row.get('wrap') is True for row in text_rows))
        self.assertTrue(any('foreground observed: sleep' in row['text'] for row in text_rows))
        self.assertTrue(any('Undo restores layouts' in row['text'] for row in text_rows))

    def test_native_foreground_display_only_agents_and_unknown_are_retained(self):
        path = self.prepare()
        self.core.resources['r0']['data'] = {'foreground': {'name': 'sleep', 'argv': ['sleep', '99']}}
        self.core.resources['host'] = {'id': 'host', 'kind': 'terminal', 'state': 'live', 'argv': ['sh']}
        self.core.resources['agent'] = {'id': 'agent', 'kind': 'agent', 'state': 'live', 'host': 'host'}
        self.core.apply([
            {'op': 'set', 'key': 'view/bridge', 'value': {'kind': 'terminal', 'resource': 'host'}},
            {'op': 'set', 'key': 'layout/' + self.ws['layout_name'](str(path)), 'value': {'tabs': [
                {'node': {'view': 'v0'}}, {'node': {'view': 'bridge'}}], 'active': 0}}], 'fixture')
        rows = self.ws['kept_program_rows']({'v0', 'bridge'})
        self.assertIn('foreground observed: sleep', rows[-1]['text'])
        self.assertTrue(any(row.get('command') == 'tabs.show' and row['args']['resource'] == 'r0' for row in rows))
        bridge = next(row for row in rows if 'agent/bridge host:' in row['text'])
        self.assertNotIn('command', bridge)
        self.assertIn('current program unknown', bridge['text'])
        resources = copy.deepcopy(self.core.resources)
        _, args = self.confirmation(path)
        views = {k: copy.deepcopy(v) for k, v in self.core.entries.items() if k.startswith('view/')}
        result = self.core.handlers['workspaces.remove'](args)
        self.assertEqual(result['programs'], 'unchanged')
        self.assertEqual(self.core.resources, resources)
        self.assertEqual({k: v for k, v in self.core.entries.items() if k.startswith('view/')}, views)
        self.assertEqual(self.core.calls, [])

    def test_kept_unplaced_terminal_remains_reachable_in_existing_sidebar(self):
        path = self.prepare()
        _, args = self.confirmation(path)
        self.core.handlers['workspaces.remove'](args)
        self.ws['scan']()
        row = find(self.sidebar['build'](), 'term:r0')
        self.assertIsNotNone(row)
        self.assertEqual(row['command'], 'sidebar.show')
        self.assertEqual(row['args'], {'resource': 'r0'})
        self.assertEqual(self.core.calls, [])

    def test_scripts_always_refuse_even_with_confirm_guard_or_ui_context(self):
        path = self.prepare()
        _, args = self.confirmation(path)
        self.core.live.pop(self.ws['MISSING_CONFIRM'])
        self.core._command_context.interaction = 'script'
        before = copy.deepcopy(self.core.entries)
        for supplied in ({}, {'confirm': True}, {'cancel': True}, dict(args, context={'layout': 'main'})):
            with self.subTest(args=supplied), self.assertRaises(VqroError) as caught:
                self.cleanup(path, **{k: v for k, v in supplied.items() if k not in ('path', 'missing_only')})
            self.assertIsNone(caught.exception.data['confirm_args'])
            self.assertEqual(caught.exception.data['next']['argv'], ['vqro', 'tui'])
            self.assertNotIn(self.ws['MISSING_CONFIRM'], self.core.live)
            self.assertEqual(self.core.entries, before)
            self.assertEqual(self.core.calls, [])

    def test_bare_confirm_cannot_bypass_observed_scope(self):
        path = self.prepare()
        before = copy.deepcopy(self.core.entries)
        self.assertIn('popup', self.cleanup(path, confirm=True)['client'])
        self.assertEqual(self.core.entries, before)

    def test_changed_membership_layout_settings_view_or_active_scope_refuses(self):
        path = self.prepare()
        name = self.ws['layout_name'](str(path))
        base = copy.deepcopy(self.core.entries)
        changes = [
            ('layout/' + name, self.core.value('layout/' + name)),
            ('doc/layout/' + name, {'cwd': str(path), 'title': 'changed'}),
            ('view/v0', {'kind': 'terminal', 'resource': 'different'}),
            (self.ws['LIST'], {'items': [{'path': str(path)}, {'path': str(self.repo)}]}),
            ('workspace/active', {'layout': name}),
        ]
        for key, value in changes:
            with self.subTest(key=key):
                self.core.entries = copy.deepcopy(base)
                _, args = self.confirmation(path)
                self.core.apply([{'op': 'set', 'key': key, 'value': value}], 'concurrent edit')
                before = copy.deepcopy(self.core.entries)
                with self.assertRaises(VqroError):
                    self.core.handlers['workspaces.remove'](args)
                self.assertEqual(self.core.entries, before)

    def test_reappearance_and_unknown_absence_refuse(self):
        path = self.prepare()
        _, args = self.confirmation(path)
        path.mkdir()
        before = copy.deepcopy(self.core.entries)
        with self.assertRaises(VqroError):
            self.core.handlers['workspaces.remove'](args)
        self.assertEqual(self.core.entries, before)
        path.rmdir()
        with mock.patch.dict(self.ws['remove_missing'].__globals__, {'missing_folder': lambda _: None}):
            with self.assertRaises(VqroError):
                self.core.handlers['workspaces.remove'](args)
        self.assertEqual(self.core.entries, before)

    def test_recheck_absence_immediately_before_transaction(self):
        path = self.prepare()
        _, args = self.confirmation(path)
        before = copy.deepcopy(self.core.entries)
        with mock.patch.dict(self.ws['remove_missing'].__globals__, {'missing_folder': mock.Mock(side_effect=[True, False])}):
            with self.assertRaises(VqroError):
                self.core.handlers['workspaces.remove'](args)
        self.assertEqual(self.core.entries, before)

    def test_registered_child_layout_shared_with_parent_is_retained(self):
        self.scan(self.repo, self.node)
        self.layouts(self.repo, self.node, self.models)
        shutil.rmtree(self.node)
        self.scan(self.repo, self.node)
        _, args = self.confirmation(self.node)
        before = copy.deepcopy(self.core.entries)
        result = self.core.handlers['workspaces.remove'](args)
        self.assertEqual(result['removed_layouts'], [])
        self.assertIn(self.ws['layout_name'](str(self.node)), result['retained_layouts'])
        self.assertEqual(self.core.value(self.ws['LIST'])['items'], [{'path': str(self.repo), 'name': 'Saved ' + self.repo.name}])
        for key, entry in before.items():
            if key.startswith(('layout/', 'doc/layout/', 'view/')):
                self.assertEqual(self.core.entries[key], entry)

    def test_unsaved_child_only_removes_its_layout_keeps_parent_and_siblings(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        shutil.rmtree(self.node)
        self.scan(self.repo)
        _, args = self.confirmation(self.node)
        self.core.handlers['workspaces.remove'](args)
        self.assertIsNone(self.core.value('layout/' + self.ws['layout_name'](str(self.node))))
        for path in (self.repo, self.models):
            self.assertIsNotNone(self.core.value('layout/' + self.ws['layout_name'](str(path))))
        self.assertEqual(len(self.core.value(self.ws['LIST'])['items']), 1)
        self.assertEqual(self.core.calls, [])

    def test_uncertain_git_ownership_retains_layout(self):
        path = self.prepare()
        self.scan(path, self.repo)
        with mock.patch.dict(self.ws['remove_missing'].__globals__, {'git': lambda *_: None}):
            _, args = self.confirmation(path)
            result = self.core.handlers['workspaces.remove'](args)
        self.assertEqual(result['removed_layouts'], [])
        self.assertIsNotNone(self.core.value('layout/' + self.ws['layout_name'](str(path))))

    def test_active_without_main_is_kept_and_with_main_uses_one_transaction(self):
        path = self.prepare()
        name = self.ws['layout_name'](str(path))
        self.core.apply([{'op': 'set', 'key': 'workspace/active', 'value': {'layout': name}}], 'fixture')
        _, args = self.confirmation(path)
        self.assertEqual(args['_remove_guard']['retain'], [name])
        self.core.apply([{'op': 'set', 'key': 'layout/main', 'value': {'tabs': [], 'active': 0}}], 'fixture')
        _, args = self.confirmation(path)
        before = copy.deepcopy(self.core.entries)
        notes = len(self.core.notes)
        self.core.handlers['workspaces.remove'](args)
        self.assertEqual(len(self.core.notes), notes + 1)
        self.assertEqual(self.core.value('workspace/active'), {'layout': 'main'})
        self.assertIsNone(self.core.value('layout/' + name))
        # The transaction consists only of restorable store edits. Actual public Undo is covered by the native harness.
        touched = [self.ws['LIST'], 'workspace/active', 'layout/' + name, 'doc/layout/' + name]
        self.core.apply([dict(op='set', key=key, value=before[key]['value']) for key in touched], 'restore fixture values')
        for key in touched:
            self.assertEqual(self.core.value(key), before[key]['value'])
        self.assertEqual(self.core.calls, [])

    def test_unknown_unlisted_path_and_invalid_intent_refuse(self):
        with self.assertRaises(VqroError):
            self.cleanup(self.root / 'unknown')
        for args in ({'missing_only': 'yes'}, {'missing_only': True, 'only_this': True}):
            with self.subTest(args=args), self.assertRaises(VqroError):
                self.core.handlers['workspaces.remove']({'path': str(self.node), **args})


if __name__ == '__main__':
    unittest.main()
