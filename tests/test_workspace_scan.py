"""On-demand presentation scans; real private Git fixtures, no live core/runtime/model."""
import copy
import os
import unittest
from unittest import mock

import test_workspace_tree as tree


class WorkspaceScan(unittest.TestCase):
    setUp = tree.WorkspaceTree.setUp
    git = tree.WorkspaceTree.git
    scan = tree.WorkspaceTree.scan

    def seed(self):
        self.scan(self.repo, self.node, self.models)
        self.q = self.ws['requests']
        self.q.take()

    def calls_during(self, visible, **options):
        calls = []
        original = self.ws['git']
        def git(path, *args):
            calls.append((os.path.realpath(path), args))
            return original(path, *args)
        with mock.patch.dict(self.ws['scan'].__globals__, {'git': git}):
            self.ws['scan'](visible=visible, **options)
        return calls

    def test_start_publishes_topology_without_hidden_status_or_ahead(self):
        self.seed()
        self.ws['last_data'][0] = []
        self.core.live.pop('workspaces', None)  # true cold start, not a restart with a last-good projection
        calls = self.calls_during(set(), initial=True)
        self.assertTrue(any(args[:2] == ('worktree', 'list') for _, args in calls))
        self.assertFalse(any(args[0] in ('status', 'rev-list') for _, args in calls))
        group = self.core.live['workspaces']['data'][0]
        self.assertEqual(len(group['worktrees']), 2)
        self.assertTrue(all(row['checked'] is False for row in [group, *group['worktrees']]))

    def test_add_without_sidebar_first_publishes_checked_default_rows(self):
        self.seed()
        self.core.entries[self.ws['LIST']] = {'value': {'items': []}, 'version': 2}
        self.ws['scan'](visible=set())
        (self.node / 'dirty.txt').write_text('fixture change')
        self.git('-C', str(self.models), 'commit', '-q', '--allow-empty', '-m', 'ahead')
        self.core.entries[self.ws['LIST']] = {'value': {'items': [{'path': str(self.repo)}]}, 'version': 3}
        calls = self.calls_during(set(), live_visibility=True)
        group = self.core.live['workspaces']['data'][0]
        children = {row['path']: row for row in group['worktrees']}
        self.assertTrue(all(row['checked'] for row in [group, *group['worktrees']]))
        self.assertEqual(children[str(self.node)]['dirty'], 1)
        self.assertEqual(children[str(self.models)]['ahead'], 1)
        self.assertEqual(len([1 for _, args in calls if args[0] == 'status']), 3)
        self.assertFalse(self.q.visible, 'no published sidebar was needed for the change scan')

    def test_add_default_cut_keeps_unobserved_rows_explicitly_unchecked(self):
        self.seed()
        self.core.entries[self.ws['LIST']] = {'value': {'items': []}, 'version': 2}
        self.ws['scan'](visible=set())
        self.core.entries['doc/settings/sidebar'] = {'value': {'worktrees': {'limit': 1}}, 'version': 1}
        self.core.entries[self.ws['LIST']] = {'value': {'items': [{'path': str(self.repo)}]}, 'version': 3}
        calls = self.calls_during(set(), live_visibility=True)
        group = self.core.live['workspaces']['data'][0]
        self.assertEqual(len([1 for _, args in calls if args[0] == 'status']), 2)
        hidden = [row for row in group['worktrees'] if row['checked'] is False]
        self.assertEqual(len(hidden), 1)
        self.assertNotIn('dirty', hidden[0], 'unchecked is not a fabricated clean observation')
        self.assertNotIn('ahead', hidden[0])

    def test_open_without_sidebar_refreshes_entry_default_scope_once(self):
        self.seed()
        (self.node / 'dirty.txt').write_text('fixture change')
        self.ws['shown_in_window']({}, self.ws['layout_name'](str(self.repo)))
        self.assertEqual(self.q.take(), set())
        calls = self.calls_during(set(), live_visibility=True)
        group = self.core.live['workspaces']['data'][0]
        self.assertEqual(next(row for row in group['worktrees'] if row['path'] == str(self.node))['dirty'], 1)
        self.assertEqual(len([1 for _, args in calls if args[0] == 'status']), 3)
        self.assertFalse(self.q.changed_layouts)
        self.assertIsNone(self.q.take())

    def test_first_failed_status_does_not_claim_checked(self):
        self.seed()
        self.ws['last_data'][0] = []
        self.core.live.pop('workspaces', None)
        original = self.ws['git']
        def git(path, *args):
            return None if args[0] == 'status' else original(path, *args)
        with mock.patch.dict(self.ws['scan'].__globals__, {'git': git}):
            self.ws['scan']()
        group = self.core.live['workspaces']['data'][0]
        self.assertTrue(all(row['checked'] is False for row in [group, *group['worktrees']]))

    def test_visible_facts_deduplicate_saved_worktree_graphs_and_skip_hidden(self):
        self.seed()
        visible = {str(self.repo), str(self.node)}
        calls = self.calls_during(visible)
        self.assertEqual([path for path, args in calls if args[0] == 'status'], sorted(visible))
        ahead = [(path, args[-1]) for path, args in calls if args[0] == 'rev-list']
        self.assertEqual(ahead, [(str(self.node), 'main..HEAD')])
        self.assertEqual(sum(args[:2] == ('worktree', 'list') for _, args in calls), 1)
        self.assertNotIn(str(self.models), [path for path, args in calls if args[0] in ('status', 'rev-list')])

    def test_collapsing_during_scan_skips_the_now_hidden_checkout(self):
        self.seed()
        self.q.show({str(self.repo), str(self.node)})
        self.q.take()
        calls = []
        original = self.ws['git']
        def git(path, *args):
            calls.append((path, args))
            if args[0] == 'status':
                self.q.show({str(self.repo)})
            return original(path, *args)
        with mock.patch.dict(self.ws['scan'].__globals__, {'git': git}):
            self.ws['scan'](visible={str(self.repo), str(self.node)}, live_visibility=True)
        self.assertEqual([path for path, args in calls if args[0] == 'status'], [str(self.repo)])
        self.assertFalse(any(args[0] == 'rev-list' for _, args in calls))

    def test_visibility_is_published_rows_not_collapsed_or_more_placeholders(self):
        content = {'items': [
            {'command': 'workspaces.open', 'args': {'path': str(self.repo)}, 'children': [
                {'command': 'workspaces.open', 'args': {'path': str(self.node)}}]},
            {'expanded': False, 'children': [{'command': 'workspaces.open', 'args': {'path': str(self.models)}}]},
            {'command': 'sidebar.worktrees_more', 'args': {'path': str(self.models)}}]}
        self.assertEqual(self.ws['visible_paths'](content), {str(self.repo), str(self.node)})

    def test_visibility_additions_expand_and_repeated_badges_do_not_loop(self):
        self.seed()
        self.q.show({str(self.repo)})
        self.assertEqual(self.q.take(), {str(self.repo)})
        self.q.show({str(self.repo)})
        self.assertIsNone(self.q.take())
        self.q.show({str(self.repo), str(self.node)})
        self.assertEqual(self.q.take(), {str(self.node)})
        self.q.show({str(self.repo)})
        self.assertIsNone(self.q.take(), 'closing a row does not scan hidden children')

    def test_expansion_with_no_new_paths_still_refreshes_the_visible_repo(self):
        self.seed()
        path = str(self.repo)
        self.q.show({path}, expanded={path: False})
        self.q.take()
        self.q.show({path}, expanded={path: True})
        self.assertEqual(self.q.take(), {path}, 'changed_only can hide every child while the repo opens')
        self.q.show({path}, expanded={path: True})
        self.assertIsNone(self.q.take(), 'ordinary badge publications do not masquerade as expansion')

    def test_activation_events_coalesce_without_another_scan_thread(self):
        self.seed()
        self.q.show({str(self.repo)})
        self.q.take()
        with mock.patch('threading.Thread', side_effect=AssertionError('scan must use its worker')):
            for key in ('workspace/active', self.ws['LIST'], 'workspace/active'):
                self.ws['on_event']('entries', {'changes': [{'key': key}]})
        self.assertEqual(self.q.take(), {str(self.repo)})
        self.assertIsNone(self.q.take())
        self.ws['shown_in_window']({}, 'main')
        self.assertEqual(self.q.take(), {str(self.repo)}, 'reselection without a transaction still queues facts')

    def test_sidebar_reselection_signal_uses_existing_projection_without_rpc(self):
        self.seed()
        self.q.show({str(self.repo)})
        self.q.take()
        for index in range(2):
            self.sidebar['publish_snapshot']()
            self.ws['on_event']('view.content', {'view': 'sidebar'})
            self.q.take()
            before_calls = copy.deepcopy(self.core.calls)
            with mock.patch.dict(self.sidebar['switch'].__globals__, {'select_ops': lambda *_: []}):
                self.sidebar['switch']('same target', 'main')
            self.assertEqual(self.core.calls, before_calls, 'activation signal does not add a navigation RPC')
            self.sidebar['publish_snapshot']()
            self.ws['on_event']('view.content', {'view': 'sidebar'})
            self.assertIsNotNone(self.q.take())
            self.ws['on_event']('view.content', {'view': 'sidebar'})
            self.assertIsNone(self.q.take(), 'unchanged signal is not another activation')

    def test_worktree_dir_mtime_and_exact_five_minute_deadline(self):
        self.seed()
        self.q.show({str(self.repo)})
        self.q.take()
        self.q.tick(now=self.q.deadline - 1)
        self.assertIsNone(self.q.take())
        new = self.root / 'added'
        self.git('worktree', 'add', '-q', '-b', 'added', str(new))
        self.q.tick(now=self.q.deadline - .5)
        self.assertEqual(self.q.take(), {str(self.repo)})
        self.q.tick(now=self.q.deadline - .1)
        self.assertIsNone(self.q.take())
        due = self.q.deadline
        self.q.tick(now=due)
        self.assertEqual(self.q.take(), {str(self.repo)})
        self.q.tick(now=due + .001)
        self.assertIsNone(self.q.take())

    def test_absent_worktrees_directory_gets_a_watch_before_first_link(self):
        self.seed()
        repo = self.root / 'single'
        repo.mkdir()
        self.git('-C', str(repo), 'init', '-q', '-b', 'main')
        self.git('-C', str(repo), 'commit', '-q', '--allow-empty', '-m', 'single')
        self.scan(repo)
        self.q.show({str(repo)})
        self.q.take()
        self.q.tick(now=self.q.deadline - 1)
        self.assertIsNone(self.q.take())
        self.git('-C', str(repo), 'worktree', 'add', '-q', '-b', 'first', str(self.root / 'first'))
        self.q.tick(now=self.q.deadline - .5)
        self.assertEqual(self.q.take(), {str(repo)})

    def test_failed_git_retains_published_fields_and_explicit_refresh_includes_hidden(self):
        self.seed()
        before = copy.deepcopy(self.core.live['workspaces']['data'])
        with mock.patch.dict(self.ws['scan'].__globals__, {'git': lambda *_: None}):
            self.ws['scan'](visible={str(self.repo), str(self.node)})
        self.assertEqual(self.core.live['workspaces']['data'], before)
        calls = []
        original = self.ws['git']
        def git(path, *args):
            calls.append((path, args))
            return original(path, *args)
        with mock.patch.dict(self.ws['scan'].__globals__, {'git': git}):
            self.ws['refresh']({})
        self.assertIn(str(self.models), [path for path, args in calls if args[0] == 'status'])

    def test_restart_reuses_last_good_projection_without_unknown_flicker(self):
        self.seed()
        before = copy.deepcopy(self.core.live['workspaces']['data'])
        self.ws['last_data'][0] = []
        with mock.patch.dict(self.ws['scan'].__globals__, {'git': lambda *_: None}):
            self.ws['scan'](visible=set())
        self.assertEqual(self.core.live['workspaces']['data'], before)
        self.assertEqual(len(self.ws['last_data'][0]), 3, 'cache restoration does not replace saved membership')

    def test_unknown_visibility_fields_degrade_without_work(self):
        for content in (None, {}, {'items': None}, {'items': [None, {'args': None}, {'children': 'not rows'}]}):
            self.assertEqual(self.ws['visible_paths'](content), set())

    def test_membership_change_during_scan_discards_old_publication(self):
        self.seed()
        before = copy.deepcopy(self.core.live['workspaces']['data'])
        self.q.show({str(self.repo)})
        self.q.take()
        original = self.ws['git']
        changed = []
        def git(path, *args):
            if args[0] == 'status' and not changed:
                self.core.entries[self.ws['LIST']] = {'value': {'items': []}, 'version': 2}
                changed.append(True)
            return original(path, *args)
        with mock.patch.dict(self.ws['scan'].__globals__, {'git': git}):
            self.ws['scan'](visible={str(self.repo)})
        self.assertEqual(self.core.live['workspaces']['data'], before)
        self.assertEqual(self.q.take(), {str(self.repo)})
        self.ws['scan'](visible={str(self.repo)})
        self.assertEqual(self.core.live['workspaces']['data'], [])

    def test_stat_tick_does_not_enter_a_manual_scan_or_call_git(self):
        self.seed()
        guard = self.ws['lock']
        with guard, mock.patch('os.stat', side_effect=AssertionError('scan is busy')):
            self.q.tick(now=self.q.deadline)
        self.assertIsNone(self.q.take())

    def test_membership_ownership_stays_live_while_presentation_is_cached(self):
        self.seed()
        new = self.root / 'live-only'
        self.git('worktree', 'add', '-q', '-b', 'live-only', str(new))
        self.assertNotIn(str(new), {row['path'] for row in self.ws['last_data'][0][0]['worktrees']})
        self.assertIn(self.ws['layout_name'](str(new)), self.ws['owned_layouts'](str(self.repo)))
        self.assertNotIn(str(new), {row['path'] for row in self.ws['last_data'][0][0]['worktrees']}, 'authority must not quietly refresh UI caches')


if __name__ == '__main__':
    unittest.main()
