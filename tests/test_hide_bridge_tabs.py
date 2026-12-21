"""The operator helper discovers coordinates read-only and sends only guarded keep closes."""
import copy
from pathlib import Path
import runpy
import unittest

helper = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/hide-agent-bridge-tabs.py'))


def fixture():
    view = lambda resource: {'value': {'kind': 'terminal', 'resource': resource}, 'version': 1}
    tab = lambda view: {'title': view, 'node': {'view': view}}
    return {'resources': [{'id': 'r2', 'kind': 'agent', 'host': 'r1'}, {'id': 'r1', 'kind': 'terminal'}],
            'entries': {'view/a': view('r1'), 'view/b': view('r1'), 'view/other': view('r9'),
                'layout/main': {'version': 7, 'value': {'tabs': [tab('a'), tab('other'), tab('b')], 'active': 0}},
                'layout/other': {'version': 4, 'value': {'tabs': [tab('a'), tab('other')], 'active': 0}}}}


class HideBridgeTabs(unittest.TestCase):
    def test_lookup_uses_host_binding_not_agent_or_view_names(self):
        host, targets, mixed = helper['plan'](fixture(), 'r2')
        self.assertEqual(host, 'r1')
        self.assertEqual(len(targets), 3)
        self.assertEqual(mixed, [])
        self.assertEqual({row['context']['layout'] for row in targets}, {'main', 'other'})
        self.assertTrue(all(row['bindings'] == {v: 'r1' for v in row['bindings']} for row in targets))

    def test_mixed_tabs_and_stack_children_are_not_removed(self):
        snapshot = fixture()
        snapshot['entries']['layout/main']['value'] = {'tabs': [{'node': {
            'split': 'h', 'children': [{'view': 'a'}, {'view': 'other'}]}}], 'active': 0}
        snapshot['entries']['layout/other']['value']['presentation'] = 'stack'
        _, targets, mixed = helper['plan'](snapshot, 'r2')
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0]['command'], 'panes.close')
        self.assertEqual(targets[0]['context'], {'layout': 'main', 'path': [0, 0], 'view': 'a'})
        self.assertTrue(mixed)

    def test_every_close_is_keep_only_fresh_versioned_and_pinned_in_descending_order(self):
        snapshot = fixture()
        calls = []
        def call(method, args=None):
            if method == 'workspace.snapshot':
                return copy.deepcopy(snapshot)
            self.assertEqual(method, 'tabs.close')
            self.assertIs(args['keep'], True)
            self.assertNotIn('stop', args)
            ctx = args['context']
            row = snapshot['entries']['layout/' + ctx['layout']]
            self.assertEqual(ctx['layout_version'], row['version'])
            self.assertEqual(args['_close_targets']['resources'], ['r1'])
            row['value']['tabs'].pop(ctx['tab_index'])
            row['version'] += 1
            calls.append(args)
        helper['hide']('r2', call, lambda *_: None)
        self.assertEqual(len(calls), 3)
        self.assertEqual([t['node']['view'] for t in snapshot['entries']['layout/main']['value']['tabs']], ['other'])
        self.assertEqual([t['node']['view'] for t in snapshot['entries']['layout/other']['value']['tabs']], ['other'])

    def test_changed_host_or_unknown_close_stops_without_replay(self):
        for changed in (True, False):
            snapshot, calls, reads = fixture(), [], []
            def call(method, args=None):
                if method == 'workspace.snapshot':
                    reads.append(method)
                    if changed and len(reads) > 1:
                        snapshot['resources'][0]['host'] = 'replacement'
                    return copy.deepcopy(snapshot)
                calls.append((method, args))
                raise RuntimeError('unknown close outcome')
            with self.assertRaises(RuntimeError):
                helper['hide']('r2', call, lambda *_: None)
            self.assertEqual(len(calls), 0 if changed else 1)


if __name__ == '__main__':
    unittest.main()
