"""Hold native argv publication at the tabs naming seam; real extension over a fake public core."""
import copy
import unittest
from unittest import mock

import test_workspace_tabs as fixture


class TabTitlePublication(unittest.TestCase):
    def setUp(self):
        self.core = fixture.Core()
        self.tabs = fixture.load(self.core, 'tabs')
        self.held = {}
        original = self.core.call

        def call(method, args=None):
            result = original(method, args)
            if method == 'resource.spawn':
                rid = result['resource']['id']
                self.held[rid] = copy.deepcopy(self.core.resources[rid])
                self.core.resources[rid]['argv'] = None
                self.core.resources[rid]['name'] = None
                result['resource'] = copy.deepcopy(self.core.resources[rid])
            return result
        self.patch = mock.patch.object(self.core, 'call', side_effect=call)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def tab(self, index=0):
        return self.core.value('layout/main')['tabs'][index]

    def release(self, rid, argv=('/bin/sh',)):
        self.core.resources[rid] = dict(self.held[rid], argv=list(argv))
        self.tabs['tabs']['resource_state']('resource', {'id': rid})

    def test_requested_command_names_all_four_tabs_before_the_held_argv_update(self):
        for _ in range(4):
            self.core.handlers['tabs.open']({'argv': ['/bin/sh']})
        self.assertEqual([t['title'] for t in self.core.value('layout/main')['tabs']], ['sh'] * 4)
        self.assertTrue(all(r['argv'] is None for r in self.core.resources.values()),
                        'tab naming must not rewrite the backend observation')
        for rid in self.held:
            self.release(rid)
        self.assertEqual([t['title'] for t in self.core.value('layout/main')['tabs']], ['sh'] * 4)
        self.assertEqual(len(self.held), 4, 'no spawn replay')

    def test_requested_name_is_kept_before_backend_metadata_arrives(self):
        self.core.handlers['tabs.open']({'argv': ['/bin/sh'], 'name': 'my shell'})
        self.assertEqual(self.tab()['title'], 'my shell')

    def test_reported_command_takes_precedence_over_the_request_when_already_known(self):
        original = self.core.call

        def observed(method, args=None):
            result = original(method, args)
            if method == 'resource.spawn':
                result['resource']['argv'] = ['/bin/reported']
            return result

        with mock.patch.object(self.core, 'call', side_effect=observed):
            self.core.handlers['tabs.open']({'argv': ['/bin/requested']})
        self.assertEqual(self.tab()['title'], 'reported')

    def test_only_automatic_unknown_title_repairs_on_exact_later_argv_publication(self):
        self.core.handlers['tabs.open']({})
        rid = next(iter(self.held))
        self.assertEqual(self.tab()['title'], 'unknown command')
        self.tabs['tabs']['resource_state']('resource', {'id': rid})
        before = len(self.core.notes)
        self.core.resources[rid]['status'] = {'state': 'working'}
        self.tabs['tabs']['resource_state']('resource', {'id': rid})
        self.assertEqual(len(self.core.notes), before, 'progress alone must not scan/write layouts')
        self.release(rid)
        self.assertEqual(self.tab()['title'], 'sh')
        self.assertNotIn('tabs_auto_title', self.tab())

    def test_unknown_title_in_explicit_tab_placement_also_retains_automatic_provenance(self):
        self.core.handlers['tabs.open']({'argv': ['/bin/sh']})
        self.core.handlers['tabs.open']({'placement': {'where': 'tab', 'layout': 'main'}})
        rid = list(self.held)[1]
        self.assertEqual(self.tab(1)['title'], 'unknown command')
        self.assertEqual(self.tab(1)['tabs_auto_title'], rid)
        self.release(rid)
        self.assertEqual(self.tab(1)['title'], 'sh')
        self.assertNotIn('tabs_auto_title', self.tab(1))

    def test_other_resource_publication_and_view_rebinding_cannot_repair_the_placeholder(self):
        self.core.handlers['tabs.open']({})
        rid = next(iter(self.held))
        self.core.resources['other'] = {'id': 'other', 'kind': 'terminal', 'state': 'live', 'argv': ['/bin/other']}
        self.tabs['tabs']['resource_state']('resource', {'id': 'other'})
        self.assertEqual(self.tab()['title'], 'unknown command')
        self.core.apply([{'op': 'set', 'key': 'view/term-' + rid,
                          'value': {'kind': 'terminal', 'resource': 'other'}}], 'rebind fixture')
        self.release(rid)
        self.assertEqual(self.tab()['title'], 'unknown command')

    def test_argv_publication_before_layout_is_reconciled_by_the_layout_entries_event(self):
        original = self.core.apply
        released = []

        def apply(ops, note, **kwargs):
            if not released and any(op['key'] == 'layout/main' for op in ops):
                rid = next(iter(self.held))
                released.append(rid)
                self.release(rid)  # Native facts arrive before the new tab's layout publication.
            return original(ops, note, **kwargs)

        with mock.patch.object(self.core, 'apply', side_effect=apply):
            self.core.handlers['tabs.open']({})
        self.assertEqual(self.tab()['title'], 'unknown command')
        self.tabs['tabs']['resource_state']('entries', {'changes': [{'key': 'layout/main'}]})
        self.assertEqual(self.tab()['title'], 'sh')
        self.assertNotIn('tabs_auto_title', self.tab())

    def test_user_rename_to_unknown_command_is_never_repaired(self):
        self.core.handlers['tabs.open']({})
        rid = next(iter(self.held))
        self.core.handlers['tabs.rename']({'text': 'unknown command',
            'context': {'layout': 'main', 'tab_path': [], 'tab_index': 0}})
        self.release(rid)
        self.assertEqual(self.tab()['title'], 'unknown command')
        self.assertNotIn('tabs_auto_title', self.tab())

    def test_unmarked_legacy_title_is_not_assumed_to_be_automatic(self):
        self.core.handlers['tabs.open']({})
        rid = next(iter(self.held))
        root = copy.deepcopy(self.core.value('layout/main'))
        root['tabs'][0].pop('tabs_auto_title', None)
        self.core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'legacy title fixture')
        self.release(rid)
        self.assertEqual(self.tab()['title'], 'unknown command')


if __name__ == '__main__':
    unittest.main()
