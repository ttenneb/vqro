"""Durable package origin, not caller shape, gates NEW claims; recovery stays intact."""
import copy
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from coordination_engine import Coordinator
from coordination_policy import PolicyError
from coordination_store import MemoryStore
from test_coordination_engine import OWNER, resource
from test_vqro_plugin import profile, catalogue, native_tuple
import vqro_plugin as plugin

WORKER = dict(principal='p:worker', actor='p:worker', author='client:test:2', kind='agent', agent='r1')
DECL = 'doc/agents/terminals/r1'
RESTORE = 'doc/agent-restore/views/term-r1'
REGISTRY = 'doc/settings/agent-integrations'


class PluginClaimGuard(unittest.TestCase):
    def setUp(self):
        self.make()

    def make(self, *, package=True, selection='installed', follow_current=False):
        self.n = 0
        self.config = {'doc/principals/owner': {'value': 'p:owner', 'version': 1},
                       'doc/agents/grants/worker': {'version': 1, 'value': {'who': 'p:worker', 'can': ['receive'], 'on': 'agent:r1', 'until_ms': None}}}
        self.resources = {'r1': resource()}
        self.resources['r1'].update(kind='terminal', state='live', principal='p:worker')
        pull = {'points': {p: {'precision': 'exact'} for p in ('turn', 'settle', 'idle')}, 'insert': 'user', 'evidence': 'entry'}
        self.resources['r1']['data']['agent']['pull'] = pull
        declaration = {'app': 'pi', 'pull': pull}
        restored = {'resource': 'r1', 'host': 'r1', 'runtime': 'tier1-pi'}
        if package:
            value = profile()
            parsed = plugin.parse_registry({'v': 2, 'profiles': [value]})['profiles']['p']
            binding = plugin.binding_for(parsed, selection)
            facts = native_tuple(); facts.pop('event'); facts['activation_source'] = selection
            declaration.update(plugin_contract=1, plugin_binding=binding, plugin_native_tuple=facts)
            restored.update(plugin_contract=1, plugin_binding=copy.deepcopy(binding))
            self.config[REGISTRY] = {'version': 1, 'value': {'v': 2, 'profiles': [value]}}
        self.config[DECL] = {'version': 1, 'value': declaration}
        self.config[RESTORE] = {'version': 1, 'value': restored}
        self.store = MemoryStore()
        self.engine = Coordinator(self.store, config=lambda: copy.deepcopy(self.config), resources=lambda: copy.deepcopy(self.resources),
                                  clock=lambda: 1000, core_epoch='core', owner_incarnation='guard-test')
        # Split authoritative state from deliberately retained SDK-like cached config.
        self.authoritative = copy.deepcopy(self.config)
        self.engine.plugin_cut = lambda: {'entries': copy.deepcopy(self.authoritative), 'resources': copy.deepcopy(self.resources)}
        self.engine.plugin_catalogue = catalogue
        self.engine.reconcile({'op': self.op(), 'agent': 'r1', 'consumer': 'c', 'records': []}, WORKER)
        self.engine.scope({'op': self.op(), 'action': 'resume', 'scope': 'workspace',
                           'expect': self.engine.scope_preview('workspace')['expect']}, OWNER)
        op = self.op()
        self.sent = self.engine.send({'op': op, 'submission': op, 'to': 'r1', 'mode': 'boundary',
                                     'follow_current_session': follow_current,
                                     'content': [{'type': 'text', 'text': 'private fixture'}]}, OWNER)

    def op(self):
        self.n += 1
        return self.engine.window()['epoch'] + ':' + str(self.n)

    def args(self, **extra):
        return dict(op=self.op(), agent='r1', consumer='c', at='turn', **extra)

    def assert_refused(self, **extra):
        with self.assertRaises(PolicyError): self.engine.take(self.args(**extra), WORKER)
        self.assertNotEqual(self.engine.get(self.sent['delivery'])['state'], 'claimed')

    def test_inbox_off_cannot_be_bypassed_by_any_caller_package_shape(self):
        for extra in ({}, {'plugin_context': None}, {'plugin_binding': {'kind': 'legacy'}}, {'selection': 'injected'}):
            with self.subTest(extra=extra):
                self.make()
                self.authoritative[REGISTRY]['value']['profiles'][0]['features']['inbox'] = False
                self.assert_refused(**extra)

    def test_disabled_or_revision_changed_registry_is_authoritative_not_cached(self):
        for field, changed in (('enabled', False), ('revision', 3)):
            with self.subTest(field=field):
                self.make()
                self.authoritative[REGISTRY]['value']['profiles'][0][field] = changed
                self.assert_refused()

    def test_injected_packaging_does_not_erase_durable_package_policy(self):
        self.make(selection='injected')
        self.authoritative[REGISTRY]['value']['profiles'][0]['features']['inbox'] = False
        self.assert_refused(selection='injected')

    def test_injected_positive_requires_its_own_exact_qualification(self):
        self.make(selection='injected')
        cat = catalogue()
        cat['runtimes']['pi']['features']['inbox']['qualification'][0]['activation_source'] = 'injected'
        self.engine.plugin_catalogue = lambda: cat
        self.assertEqual(len(self.engine.take(self.args(), WORKER)['records']), 1)

    def test_missing_or_conflicting_durable_context_never_defaults_legacy(self):
        for target in (DECL, RESTORE):
            with self.subTest(target=target):
                self.make()
                self.authoritative[target]['value'].pop('plugin_binding')
                self.assert_refused()
        self.make()
        self.authoritative[RESTORE]['value']['plugin_binding']['profile_revision'] = 3
        self.assert_refused()
        self.make(); self.authoritative.pop(DECL)
        self.assert_refused()

    def test_unavailable_cut_and_fresh_receive_revocation_refuse_new_claims(self):
        def unavailable(): raise TimeoutError('private unavailable fixture')
        self.engine.plugin_cut = unavailable
        self.assert_refused()
        self.make(); self.authoritative.pop('doc/agents/grants/worker')
        self.assert_refused()

    def test_package_positive_and_real_unbound_legacy_positive(self):
        self.assertEqual(len(self.engine.take(self.args(), WORKER)['records']), 1)
        self.make(package=False)
        self.assertEqual(len(self.engine.take(self.args(), WORKER)['records']), 1)

    def assert_no_content(self):
        try:
            result = self.engine.take(self.args(), WORKER)
        except PolicyError:
            return
        self.assertEqual(result['records'], [])
        self.assertNotEqual(self.engine.get(self.sent['delivery'])['state'], 'claimed')

    def test_fresh_unavailable_or_new_session_never_reuses_cached_facts(self):
        for changed in ('unavailable', 'session'):
            with self.subTest(changed=changed):
                self.make()
                fresh = copy.deepcopy(self.resources)
                if changed == 'unavailable': fresh['r1']['available'] = False
                else: fresh['r1']['data']['agent']['session'] = {'id': 'session-B'}
                self.engine.plugin_cut = lambda: {'entries': copy.deepcopy(self.authoritative), 'resources': copy.deepcopy(fresh)}
                self.assert_no_content()

    def test_two_individually_inadmissible_cuts_cannot_be_mixed_to_claim(self):
        def cut_then_notification():
            entries = copy.deepcopy(self.authoritative)
            fresh = copy.deepcopy(self.resources); fresh['r1']['available'] = False
            self.authoritative[REGISTRY]['value']['profiles'][0]['features']['inbox'] = False
            self.config[REGISTRY]['value']['profiles'][0]['features']['inbox'] = False
            self.resources['r1']['available'] = True
            return {'entries': entries, 'resources': fresh}
        self.engine.plugin_cut = cut_then_notification
        self.assert_no_content()

    def test_claim_attempt_uses_the_same_fresh_follow_current_session(self):
        self.make(follow_current=True)
        fresh = copy.deepcopy(self.resources); fresh['r1']['data']['agent']['session'] = {'id': 'session-B'}
        self.engine.plugin_cut = lambda: {'entries': copy.deepcopy(self.authoritative), 'resources': fresh}
        result = self.engine.take(self.args(), WORKER)
        self.assertEqual(len(result['records']), 1)
        self.assertEqual(self.engine.get(self.sent['delivery'])['attempt']['session'], 'session-B')

    def test_package_take_uses_the_real_service_catalogue_callback(self):
        import json
        import tempfile
        from unittest.mock import patch
        import coordination
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'agent-integrations-assets.json').write_text(json.dumps(catalogue()), encoding='utf-8')
            self.engine.plugin_catalogue = coordination.CoordinationService.plugin_catalogue
            with patch.object(coordination, '__file__', str(root / 'coordination.py')):
                result = self.engine.take(self.args(), WORKER)
            self.assertEqual(len(result['records']), 1)
            self.assertEqual(result['records'][0]['delivery'], self.sent['delivery'])

    def test_native_package_origin_vetoes_legacy_shaped_durable_records(self):
        self.make(package=False)
        value = profile(); value['features']['inbox'] = False
        parsed = plugin.parse_registry({'v': 2, 'profiles': [value]})['profiles']['p']
        self.resources['r1']['data']['agent'].update(plugin_contract=1, plugin_binding=plugin.binding_for(parsed, 'installed'))
        self.authoritative[REGISTRY] = {'version': 1, 'value': {'v': 2, 'profiles': [value]}}
        self.assert_no_content()

    def test_production_cut_refreshes_and_refuses_degraded_state(self):
        import threading
        from types import SimpleNamespace
        from coordination import CoordinationService
        from vqro_ext import VqroError
        service = CoordinationService.__new__(CoordinationService)
        service.ext = SimpleNamespace(entries={}, resources={}, cache_lock=threading.RLock(), degraded=None)
        def fresh():
            service.ext.entries = copy.deepcopy(self.authoritative)
            service.ext.resources = copy.deepcopy(self.resources)
        service.ext.fresh = fresh
        cut = service.plugin_cut()
        self.assertEqual(cut['entries'][DECL], self.authoritative[DECL])
        self.assertEqual(cut['resources']['r1']['principal'], 'p:worker')
        service.ext.degraded = 'known gap'
        with self.assertRaises(VqroError): service.plugin_cut()

    def test_already_admitted_operation_lookup_and_report_survive_withdrawal(self):
        args = self.args()
        first = self.engine.take(args, WORKER)
        self.authoritative[REGISTRY]['value']['profiles'][0]['features']['inbox'] = False
        def unavailable(): raise TimeoutError('no new claim cut should run')
        self.engine.plugin_cut = unavailable
        again = self.engine.take(args, WORKER)
        self.assertEqual(again['records'], [])
        self.assertEqual(again['claims'], first['claims'])
        row = first['records'][0]
        self.engine.report({'op': self.op(), 'delivery': row['delivery'], 'claim': row['claim'], 'consumer': 'c', 'stage': 'inserted'}, WORKER)
        self.assertEqual(self.engine.get(row['delivery'])['state'], 'inserted')


if __name__ == '__main__': unittest.main()
