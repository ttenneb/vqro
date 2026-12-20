"""Retention policy using only a fake public extension surface; no threads or sockets."""
from pathlib import Path
import os
import runpy
import sys
import threading
import types
import unittest
from unittest import mock

EXT = Path(os.environ.get("VQRO_TEST_EXTENSIONS_DIR", Path(__file__).resolve().parents[1] / "extensions"))
sys.path.insert(0, str(EXT))
import vqro_ext
from agent_fixture import FakeCore


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.core = FakeCore("retention")
        self.core.cache_lock = threading.RLock()
        self.core.run = lambda: None
        replacement = types.SimpleNamespace(Extension=lambda *a, **k: self.core,
                                           VqroError=vqro_ext.VqroError, views_in=vqro_ext.views_in)
        with mock.patch.dict(sys.modules, {"vqro_ext": replacement}), mock.patch("threading.Thread"):
            self.module = runpy.run_path(str(EXT / "retention.py"))

    def plan(self, now, **kwargs):
        with mock.patch.object(self.module["time"], "monotonic", return_value=now):
            return self.module["plan"](**kwargs)

    def test_unavailable_agents_and_terminals_are_never_forgotten_by_time(self):
        # Host live (bridge may reconnect), host never reported in this run (inventory not synced after a
        # restart), no host at all, shown or not: an unexplained disconnect stays visible as unknown.
        self.core.resources["r1"] = {"id": "r1", "kind": "terminal", "state": "live", "available": False}
        self.core.resources["r2"] = {"id": "r2", "kind": "agent", "state": "live", "available": False, "host": "r1"}
        self.core.resources["r4"] = {"id": "r4", "kind": "agent", "state": "live", "available": False, "host": "r3"}
        self.core.resources["r5"] = {"id": "r5", "kind": "agent", "state": "live", "available": False}
        self.core.entries["layout/main"] = {"version": 1, "value": {"tabs": [{"node": {"view": "agents-r5"}}]}}
        for now in (0, 60, 3600, 10**6):
            self.assertEqual(self.plan(now), ([], None))

    def test_collapsed_archived_stack_children_remain_retention_roots(self):
        self.core.entries['view/agent-r17'] = {'version': 1, 'value': {
            'kind': 'panel', 'resource': 'r17', 'bridge': {'instance': 'i', 'ref': 'agent'}}}
        self.core.entries['layout/main'] = {'version': 1, 'value': {
            'presentation': 'stack', 'id': 'archive', 'title': 'Archived', 'tabs': [
                {'id': 'old', 'title': 'Old', 'expanded': False, 'node': {'view': 'agent-r17'}}]}}
        self.module['prune_bridge_views']()
        self.assertIn('view/agent-r17', self.core.entries)
        del self.core.entries['layout/main']
        self.module['prune_bridge_views']()
        self.assertNotIn('view/agent-r17', self.core.entries)

    def test_collapsed_stack_finished_terminal_resource_is_not_forgettable_until_unshown(self):
        self.core.providers['p'] = {'capabilities': {'resource.forget': {}}}
        self.core.resources['r17'] = {'id': 'r17', 'kind': 'terminal', 'state': 'finished', 'available': True, 'provider': 'p'}
        self.core.entries['view/term-r17'] = {'version': 1, 'value': {'kind': 'terminal', 'resource': 'r17'}}
        self.core.entries['layout/main'] = {'version': 1, 'value': {'presentation': 'stack', 'id': 'archive', 'title': 'Archived',
            'tabs': [{'id': 'old', 'title': 'Old', 'expanded': False, 'node': {'view': 'term-r17'}}]}}
        self.assertEqual(self.plan(0, keep=0, grace=0)[0], [])
        del self.core.entries['layout/main']
        self.assertEqual(self.plan(1, keep=0, grace=0)[0], ['r17'])

    def test_explicit_finished_only_command_never_forgets_agents(self):
        self.core.resources["r1"] = {"id": "r1", "kind": "agent", "state": "live", "available": False}
        self.assertEqual(self.module["forget_ended"]({}), {"forgotten": 0})
        self.assertEqual(self.core.calls, [])

    def test_reconnect_race_never_promotes_cached_candidate_into_native_forget(self):
        self.core.resources["r9"] = {"id": "r9", "kind": "terminal", "state": "finished", "available": True}
        self.core.resources["r1"] = {"id": "r1", "kind": "agent", "state": "live", "available": False, "host": "r9"}
        cached = set()
        self.assertEqual(self.plan(0, cached_due=cached)[0], ["r1"])
        self.core.resources["r1"].update(available=True, state="finished")
        call = mock.Mock(return_value={"outcome": "observed"})
        self.core.vqro = types.SimpleNamespace(call=call)
        self.module["forget"]("r1", cached="r1" in cached)
        call.assert_called_once_with("resource.forget_cached", {"resource": "r1"})

    def test_agent_with_finished_or_removed_host_is_forgotten_at_once(self):
        self.core.resources["r1"] = {"id": "r1", "kind": "terminal", "state": "live", "available": True}
        self.core.resources["r2"] = {"id": "r2", "kind": "agent", "state": "live", "available": True, "host": "r1"}
        self.core.resources["r3"] = {"id": "r3", "kind": "terminal", "state": "live", "available": True}
        self.core.resources["r4"] = {"id": "r4", "kind": "agent", "state": "live", "available": True, "host": "r3"}
        self.plan(0)
        self.core.resources["r2"]["available"] = self.core.resources["r4"]["available"] = False
        self.core.resources["r1"]["state"] = "finished"  # Stop agent: the bridge terminal ended
        del self.core.resources["r3"]                     # seen earlier, now removed (e.g. tmux pane gone)
        cached = set()
        ids, _ = self.plan(1, cached_due=cached)
        self.assertEqual(sorted(ids), ["r2", "r4"])
        self.assertEqual(cached, {"r2", "r4"}, "retired as cached facts, never a native forget")

    def test_archived_collapsed_and_restore_paused_layout_references_are_roots(self):
        self.core.resources['host'] = {'id':'host','kind':'terminal','provider':'other','state':'finished','available':True}
        self.core.resources['worker'] = {'id':'worker','kind':'agent','host':'host','state':'live','available':False}
        self.core.providers['other']['capabilities']['resource.forget'] = {}
        self.core.entries['view/worker'] = {'version':1,'value':{'kind':'panel','owner':'agents',
            'resource':'worker','publication_paused':True}}
        self.core.entries['layout/main'] = {'version':1,'value':{
            'presentation':'stack','id':'helpers','title':'Helpers','tabs':[
                {'id':'archived','title':'Archived','expanded':False,'node':{
                    'presentation':'stack','id':'archive','title':'Archived','tabs':[
                        {'id':'worker','title':'Worker','expanded':False,'node':{'view':'worker'}}]}}]}}
        self.assertEqual(self.plan(100, keep=0, grace=0), ([], None))
        # The document annotation is NOT a second retention graph. Removing the
        # layout reference deliberately returns the old resource to normal policy.
        del self.core.entries['layout/main']
        self.assertEqual(set(self.plan(101, keep=0, grace=0)[0]), {'host','worker'})

    def test_requested_host_kill_retires_cached_agent_despite_paused_archive_reference(self):
        self.core.resources['host'] = {'id': 'host', 'kind': 'terminal', 'state': 'finished',
                                       'available': True, 'exit': {'reason': 'killed'}}
        self.core.resources['worker'] = {'id': 'worker', 'kind': 'agent', 'host': 'host',
                                         'state': 'live', 'available': False}
        self.core.entries.update({
            'view/worker': {'version': 1, 'value': {'kind': 'panel', 'owner': 'agents',
                                                  'resource': 'worker', 'publication_paused': True}},
            'layout/main': {'version': 1, 'value': {'presentation': 'stack', 'id': 'archive',
                'title': 'Archived', 'tabs': [{'id': 'worker', 'title': 'Worker', 'expanded': False,
                                              'node': {'view': 'worker'}}]}},
            'doc/agent-restore/views/worker': {'version': 1, 'value': {'resource': 'worker', 'host': 'host'}},
            'doc/collections/annotations/worker': {'version': 1, 'value': {'entry': 'worker',
                'identity': {'resource': 'worker'}, 'receipt': {'view': 'worker'}}},
        })
        cached = set()
        self.assertEqual(self.plan(0, cached_due=cached), (['worker'], None))
        self.assertEqual(cached, {'worker'}, 'retire cached facts, never native forget or another stop')
        self.assertIn('doc/collections/annotations/worker', self.core.entries)
        self.assertIn('view/worker', self.core.entries, 'normal gone-pane handling owns presentation')
        self.assertEqual(self.core.calls, [])

    def test_non_requested_or_unconfirmed_host_end_keeps_referenced_agent(self):
        self.core.resources['host'] = {'id': 'host', 'kind': 'terminal', 'state': 'finished', 'available': True}
        self.core.resources['worker'] = {'id': 'worker', 'kind': 'agent', 'host': 'host',
                                         'state': 'live', 'available': False}
        self.core.entries['view/worker'] = {'version': 1, 'value': {'kind': 'panel', 'resource': 'worker'}}
        self.core.entries['layout/main'] = {'version': 1, 'value': {'view': 'worker'}}
        for reason in (None, 'exited', 'server_stop', 'holder_lost', 'stopped_by_restart', 'host_shutdown', 'unknown'):
            with self.subTest(reason=reason):
                self.core.resources['host']['exit'] = {'reason': reason, 'signal': 9}
                self.assertEqual(self.plan(0), ([], None))
        self.core.resources['host'].update(state='live', exit={'reason': 'killed'})
        self.assertEqual(self.plan(1), ([], None), 'a reason without observed host end is insufficient')
        self.core.resources['host'].update(state='finished')
        self.core.resources['worker']['available'] = True
        self.assertEqual(self.plan(2), ([], None), 'a connected agent must not be retired')
        self.core.resources['worker']['available'] = False
        self.assertEqual(self.plan(3, include_unavailable=False), ([], None), 'finished-only Forget excludes agents')

    def test_collection_annotations_expire_after_last_layout_reference_and_undo_grace(self):
        original_call = self.core.call
        def call(method, params=None):
            if method == 'workspace.apply':
                for guard in params.get('preconditions', []):
                    if self.core.version(guard['key']) != guard['expect']:
                        raise vqro_ext.VqroError('layout changed', 'conflict')
                return self.core.apply(params['ops'], params['note'])
            return original_call(method, params)
        self.core.call = call
        self.core.entries.update({
            'view/worker':{'version':1,'value':{'kind':'terminal','resource':'worker'}},
            'layout/main':{'version':1,'value':{'presentation':'stack','id':'s','title':'Helpers',
                'profiles':{'agent-view':'doc/collections/profiles/s'},'tabs':[
                    {'id':'e','title':'Worker','expanded':False,'node':{'view':'worker'}}]}},
            'doc/collections/annotations/e':{'version':1,'value':{'entry':'e','stack':'s',
                'identity':{'resource':'worker'},'receipt':{'view':'worker'}}},
            'doc/collections/stacks/s':{'version':1,'value':{'stack':'s','purpose':'helpers'}},
            'doc/collections/profiles/s':{'version':1,'value':{'values':{'tools':'show'}}},
        })
        self.plan(0)
        with mock.patch.object(self.module['time'], 'monotonic', return_value=1000):
            self.module['prune_collection_annotations']()
        self.assertIn('doc/collections/annotations/e', self.core.entries)
        old_layout = self.core.entries.pop('layout/main')
        self.assertEqual(self.plan(1000)[1], self.module['GRACE'])
        # Undo during the same resource-retention grace preserves annotation state.
        self.core.entries['layout/main'] = old_layout
        self.plan(1010)
        with mock.patch.object(self.module['time'], 'monotonic', return_value=1100):
            self.module['prune_collection_annotations']()
        self.assertIn('doc/collections/annotations/e', self.core.entries)
        self.core.entries.pop('layout/main')
        self.plan(1200)
        with mock.patch.object(self.module['time'], 'monotonic', return_value=1200 + self.module['GRACE']):
            self.module['prune_collection_annotations']()
        self.assertFalse(any(key.startswith('doc/collections/') for key in self.core.entries))
        self.assertIn('view/worker', self.core.entries)
        self.assertFalse(any(method.startswith('resource.') for method, _ in self.core.calls))

    def test_collection_cleanup_is_bounded_and_layout_cas_protects_concurrent_undo(self):
        self.core.entries['view/other'] = {'version':1,'value':{'kind':'panel'}}
        self.core.entries['layout/main'] = {'version':1,'value':{'view':'other'}}
        for index in range(70):
            self.core.entries['doc/collections/annotations/e' + str(index)] = {'version':1,'value':{
                'entry':'e' + str(index),'identity':{'resource':'old'},'receipt':{'view':'old'}}}
        self.plan(0)
        from collections_state import annotation_cleanup
        ops, _ = annotation_cleanup(self.core.entries, self.module['GRACE'],
                                    self.module['annotation_unreferenced_at'], self.module['GRACE'])
        self.assertEqual(len(ops), 64)
        def call(method, params=None):
            self.assertEqual(method, 'workspace.apply')
            # Event barrier: Undo/layout restoration wins immediately before
            # the GC's serialized CAS, rather than relying on a timer/sleep.
            self.core.entries['layout/main']['version'] += 1
            for guard in params['preconditions']:
                if self.core.version(guard['key']) != guard['expect']:
                    raise vqro_ext.VqroError('Undo won', 'conflict')
            self.fail('cleanup must fence the observed layout version')
        with mock.patch.object(self.core, 'call', side_effect=call), \
             mock.patch.object(self.module['time'], 'monotonic', return_value=self.module['GRACE']):
            self.module['prune_collection_annotations']()
        self.assertEqual(sum(key.startswith('doc/collections/annotations/') for key in self.core.entries), 70)

    def test_collection_cleanup_guards_view_documents_and_known_absent_targets(self):
        for target in ('view/ref', 'view/worker', 'doc/settings/shared-profile'):
            with self.subTest(target=target):
                self.setUp()
                self.core.entries.update({
                    'view/ref':{'version':1,'value':{'kind':'panel','presentation':{'settings':'doc/settings/shared-profile'}}},
                    'layout/main':{'version':1,'value':{'view':'ref'}},
                    'doc/collections/annotations/e':{'version':1,'value':{'entry':'e',
                        'identity':{'resource':'worker'},'receipt':{'view':'worker'}}},
                })
                self.plan(0)
                def call(method, params=None):
                    self.assertEqual(method, 'workspace.apply')
                    self.core.apply([{'op':'set','key':target,'value':{'kind':'panel','resource':'worker'}}], 'reference event barrier')
                    for guard in params['preconditions']:
                        if self.core.version(guard['key']) != guard['expect']:
                            raise vqro_ext.VqroError('reference changed', 'conflict')
                    self.fail('the observed or known-absent reference key must be fenced')
                with mock.patch.object(self.core, 'call', side_effect=call), \
                     mock.patch.object(self.module['time'], 'monotonic', return_value=self.module['GRACE']):
                    self.module['prune_collection_annotations']()
                self.assertIn('doc/collections/annotations/e', self.core.entries)

    def test_new_unknown_reference_key_is_the_documented_post_grace_metadata_window(self):
        self.core.entries.update({
            'view/other':{'version':1,'value':{'kind':'panel'}},
            'view/worker':{'version':1,'value':{'kind':'terminal','resource':'worker'}},
            'layout/main':{'version':1,'value':{'view':'other'}},
            'doc/collections/annotations/e':{'version':1,'value':{'entry':'e',
                'identity':{'resource':'worker'},'receipt':{'view':'worker'}}},
        })
        self.plan(0)
        def call(method, params=None):
            self.assertEqual(method, 'workspace.apply')
            self.core.apply([{'op':'set','key':'layout/new-key','value':{'view':'worker'}}], 'new layout at commit gap')
            for guard in params['preconditions']:
                if self.core.version(guard['key']) != guard['expect']:
                    raise vqro_ext.VqroError('changed', 'conflict')
            return self.core.apply(params['ops'], params['note'])
        with mock.patch.object(self.core, 'call', side_effect=call), \
             mock.patch.object(self.module['time'], 'monotonic', return_value=self.module['GRACE']):
            self.module['prune_collection_annotations']()
        self.assertNotIn('doc/collections/annotations/e', self.core.entries)
        self.assertEqual(self.core.value('layout/new-key'), {'view':'worker'})
        self.assertEqual(self.core.value('view/worker')['resource'], 'worker')
        self.assertFalse(any(method.startswith('resource.') for method, _ in self.core.calls))

    def test_bridge_cleanup_preserves_live_referenced_and_user_views(self):
        for i in range(1, 5):
            self.core.entries[f"view/agent-r{i}"] = {"version": 1, "value": {"kind": "panel", "bridge": {"instance": "i", "ref": "agent"}}}
        self.core.entries["view/agent-status-r1"] = {"version": 1, "value": {"kind": "panel", "bridge": {"instance": "i", "ref": "agent"}}}
        self.core.entries["view/agent-status-r2"] = {"version": 1, "value": {"kind": "panel", "bridge": {"instance": "i", "ref": "agent"}}}
        self.core.resources["r2"] = {"id": "r2", "kind": "agent"}
        self.core.entries["layout/main"] = {"version": 1, "value": {"tabs": [{"node": {"view": "agent-r3"}}]}}
        del self.core.entries["view/agent-r4"]["value"]["bridge"]
        self.module["prune_bridge_views"]()
        self.assertNotIn("view/agent-r1", self.core.entries)
        self.assertNotIn("view/agent-status-r1", self.core.entries)
        self.assertIn("view/agent-status-r2", self.core.entries)
        for i in (2, 3, 4):
            self.assertIn(f"view/agent-r{i}", self.core.entries)


if __name__ == "__main__":
    unittest.main()
