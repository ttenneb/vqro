"""Codex extension policy doubles; actual bridge/backend evidence is a separate suite."""
import copy
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

EXT = Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(EXT))
from codex import Codex, DEFAULTS, SETTINGS, runtimes
from vqro_ext import VqroError
from agent_fixture import FakeCore


class Core(FakeCore):
    def __init__(self): super().__init__('codex');self.native_ref={'sessionId':'saved-a','accountId':'workspace-a'}
    def add_agent(self):
        super().add_agent()
        self.resources['r2']['data']['agent'] = {'v': 0, 'epoch': 'fixture-e1', 'session': None,
            'caps': {'rev': 1, 'agent.session': {'actions': ['new']}}}
    def call(self, method, args):
        if method=='resource.invoke' and args.get('op')=='agent.command':
            self.calls.append((method,copy.deepcopy(args)))
            command=args['args']
            if command['name']=='_account.list':return {'outcome':'observed','data':{'logins':[dict(self.native_ref,active=True)]}}
            if command['name']=='_account.bind':
                if command['args']['login_ref']!=self.native_ref:return {'outcome':'rejected','error':{'message':'Codex agents share one login; switch the group instead'}}
                account=dict(command['args']['account'],rev=1,native={'login_ref':self.native_ref})
                self.resources[args['resource']]['data']['agent']['account']=account
                return {'outcome':'observed','data':{'account_confirmed':True,'account':account}}
        if method == 'resource.invoke' and args.get('op') == 'agent.session':
            self.calls.append((method, copy.deepcopy(args)))
            self.resources[args['resource']]['data']['agent']['session'] = {'id': 'fixture-session'}
            return {'outcome': 'observed'}
        return super().call(method, args)
    def invoke(self, name, args=None):
        if name == 'coord.request_route':
            self.calls.append((name, copy.deepcopy(args)))
            key = 'doc/agents/request-routes/' + args['agent']
            if args.get('action') == 'initialize':
                caller = self.caller_record.get('principal')
                matched = [row for row in self.resources.values() if row.get('kind') == 'agent'
                           and (row.get('data') or {}).get('agent', {}).get('principal') == caller]
                route = 'coordinator' if len(matched) == 1 else 'human'
                self.apply([{'op': 'set', 'key': key, 'expect': args['expect'], 'value': {'route': route}}], 'route mock')
                return {'state': 'accepted'}
            return {'configured': self.value(key, {}).get('route'), 'route': self.value(key, {}).get('route')}
        return super().invoke(name, args)


class CodexLauncherTests(unittest.TestCase):
    def setUp(self): self.core = Core(); self.launcher = Codex(self.core)
    def new(self, **args): return self.core.handlers['codex.new'](args)
    def spawns(self): return [args for method, args in self.core.calls if method == 'resource.spawn']
    def configure(self, row): self.core.apply([{'op': 'set', 'key': SETTINGS, 'value': {'runtimes': [row]}}], 'settings mock')

    def test_default_native_owns_auth_and_no_prompt_is_sent(self):
        self.assertEqual(self.core.value(SETTINGS), DEFAULTS)
        self.assertEqual(self.spawns(), [])
        with patch('pathlib.Path.open', side_effect=AssertionError('no native profile IO')):
            result = self.new(cwd='/project')
        spawn, = self.spawns()
        self.assertEqual(spawn['argv'], ['vqro-bridge-codex', '--slots', '1', '--endpoint-principal', result['principal'],
                                         '--', 'codex', 'app-server', '--stdio'])
        self.assertEqual(set(spawn['env']), {'VQRO_PRINCIPAL', 'VQRO_CODEX_SETUP'})
        self.assertEqual(spawn['env']['VQRO_CODEX_SETUP'], 'shared')
        self.assertRegex(result['principal'], r'^p:[0-9a-f]{32}$')
        self.assertEqual(spawn['env']['VQRO_PRINCIPAL'], result['principal'])
        self.assertTrue(spawn['bridge']); self.assertEqual(spawn['cwd'], '/project')
        self.assertEqual(result['request_route'], {'configured': 'human', 'route': 'human', 'confirmed': True})
        effects = [args for method, args in self.core.calls if method == 'resource.invoke']
        self.assertEqual(len(effects), 1)
        self.assertEqual((effects[0]['op'], effects[0]['args']['action']), ('agent.session', 'new'))
        self.assertEqual(result['session'], {'confirmed': True, 'created': True})
        self.assertIn(('agents.show', {'resource': 'r2'}), self.core.calls)
        # Notice finalization may perform read-only policy discovery after the
        # observed session refresh; it must not change native effect ordering.
        self.assertIn(('resource.list', {'id': 'r2'}), self.core.calls)
        self.assertEqual(effects[-1]['op'], 'agent.session')
        self.assertEqual(self.core.value('doc/agent-restore/views/agents-r2')['session']['id'], 'fixture-session')

    def registered(self):
        self.core.apply([{'op':'set','key':'doc/settings/accounts','value':{'accounts':[
            {'id':ident,'label':ident.upper(),'runtime':'codex','kind':'subscription','login_ref':{'sessionId':'saved-'+ident,'accountId':'workspace-'+ident}} for ident in ('a','b')]}}],'registry fixture')
    def test_shared_login_maps_active_a_without_selecting_inactive_b(self):
        self.registered();result=self.new(account='normal')
        account=self.core.resources['r2']['data']['agent']['account']
        self.assertEqual(account['id'],'a')
        self.assertNotIn('VQRO_CODEX_LOGIN_REF',self.spawns()[0]['env'])
        methods=[a['args'].get('name') for m,a in self.core.calls if m=='resource.invoke' and a['op']=='agent.command']
        self.assertEqual(methods,['_account.list','_account.bind'])
    def test_inactive_launch_selection_is_refused_before_empty_thread_or_prompt(self):
        self.registered()
        with self.assertRaisesRegex(VqroError,'Codex agents share one login; switch the group instead'):self.new(account='b')
        self.assertEqual(__import__('json').loads(self.spawns()[0]['env']['VQRO_CODEX_LOGIN_REF']),{'sessionId':'saved-b','accountId':'workspace-b'})
        self.assertFalse(any(m=='resource.invoke' and a['op']=='agent.session' for m,a in self.core.calls))
        self.assertFalse(any((r.get('data') or {}).get('agent',{}).get('account',{}).get('id')=='b' for r in self.core.resources.values()))
    def test_fresh_principal_cannot_be_overridden_by_configured_owner(self):
        self.configure({'name': 'configured', 'argv': ['/literal codex', 'a;$(no-shell)'],
                        'bridge_env': {'VQRO_PRINCIPAL': 'owner'}})
        first = self.new(); second = self.new()
        self.assertNotEqual(first['principal'], second['principal'])
        self.assertTrue(all(spawn['env']['VQRO_PRINCIPAL'].startswith('p:') for spawn in self.spawns()))
        self.assertNotEqual(self.spawns()[0]['name'], self.spawns()[1]['name'])
        self.assertEqual(self.spawns()[0]['argv'][-2:], ['/literal codex', 'a;$(no-shell)'])

    def test_explicit_dedicated_profile_is_only_literal_environment_not_file_io(self):
        self.configure({'name': 'dedicated', 'argv': ['codex', 'app-server'], 'home': '/test/profile/home',
                        'codex_home': '/test/profile/config', 'bridge_argv': ['/host/bridge']})
        with patch('pathlib.Path.open', side_effect=AssertionError('no credential/config IO')):
            self.new()
        spawn, = self.spawns()
        self.assertEqual(spawn['env']['HOME'], '/test/profile/home')
        self.assertEqual(spawn['env']['CODEX_HOME'], '/test/profile/config')
        self.assertEqual(spawn['argv'][0], '/host/bridge')
        self.assertEqual(self.core.value(SETTINGS)['runtimes'][0]['codex_home'], '/test/profile/config')

    def test_route_initialize_uses_sdk_caller_not_a_claimed_role(self):
        self.core.caller_record = {'principal': 'coordinator:one', 'actor': 'coordinator:one'}
        self.core.resources['r77'] = {'id': 'r77', 'kind': 'agent', 'host': 'other',
            'data': {'agent': {'principal': 'coordinator:one'}}}
        result = self.new(role='human', placement={'where':'popup'})
        writes = [args for name, args in self.core.calls if name == 'coord.request_route' and args.get('action') == 'initialize']
        self.assertEqual(len(writes), 1); self.assertNotIn('route', writes[0])
        self.assertEqual(writes[0]['expect'], 0)
        self.assertEqual(result['request_route']['configured'], 'coordinator')
        self.assertFalse(any(name == 'coord.request_route' and args.get('action') == 'set' for name, args in self.core.calls))

    def test_profile_and_runtime_validation_precedes_launch(self):
        for row in ({'name': 'x', 'argv': []}, {'name': 'x', 'argv': ['codex'], 'home': ''},
                    {'name': 'x', 'argv': ['codex'], 'codex_home': None},
                    {'name': 'x', 'argv': ['codex'], 'bridge_env': {'HOME': None}}):
            with self.subTest(row=row), self.assertRaises(VqroError): runtimes({'runtimes': [row]})
        self.assertEqual(self.spawns(), [])

    def test_picker_waits_for_selection_without_any_native_effect(self):
        self.core.apply([{'op': 'set', 'key': SETTINGS, 'value': {'runtimes': [
            {'name': 'one', 'argv': ['one']}, {'name': 'two', 'argv': ['two']}]}}], 'settings')
        self.assertEqual(self.new()['client']['popup']['view'], 'codex-runtimes')
        self.assertEqual(self.spawns(), [])
        self.new(runtime='two'); self.assertEqual(self.spawns()[0]['argv'][-1], 'two')

    def test_scoped_source_cwd_lookup(self):
        self.core.resources['r88'] = {'id': 'r88', 'cwd': '/source'}
        with patch.object(self.core, 'fresh', side_effect=AssertionError('no global launch refresh')):
            self.new(context={'resource': 'r88'})
        self.assertEqual(self.spawns()[0]['cwd'], '/source')
        self.assertIn(('resource.list', {'id': 'r88'}), self.core.calls)

    def test_observed_not_ready_does_not_repeat_spawn(self):
        self.core.make_agent = False
        self.core.command_deadline = lambda **_: time.monotonic() + 5  # less than the setup reserve; no real-time wait
        result = self.new()
        self.assertEqual((result['outcome'], result['host'], result['ready']), ('observed', 'r1', False))
        self.assertEqual(len(self.spawns()), 1)
        with self.core.notice_changed:
            self.assertTrue(self.core.notice_changed.wait_for(
                lambda: any('NOT set up yet' in text for text, _ in self.core.notices), 5))

    def test_unrelated_or_ambiguous_agent_is_not_chosen(self):
        self.core.make_agent = False
        self.core.resources['r9'] = {'id': 'r9', 'kind': 'agent', 'available': True, 'host': 'unrelated'}
        self.core.command_deadline = lambda **_: time.monotonic() + 5
        self.assertFalse(self.new()['ready'])
        del self.core.command_deadline
        self.core.make_agent = True; self.core.resources['r9']['host'] = 'r3'
        self.assertFalse(self.new()['ready']); self.assertEqual(len(self.spawns()), 2)

    def test_wait_uses_resource_events_not_repeated_status_reads(self):
        original = self.core.call; count = []
        def call(method, args):
            if method == 'resource.list' and 'host' in args:
                count.append(1)
                if len(count) == 1: raise VqroError('busy', 'overloaded')
            return original(method, args)
        with patch.object(self.core, 'call', side_effect=call): self.new()
        self.assertEqual(len(count), 0); self.assertEqual(len(self.spawns()), 1)

    def test_failed_record_write_is_retried_without_respawn(self):
        from agent_restore import record_launch
        calls = []
        def fail_once(*args, **kwargs):
            calls.append(copy.deepcopy(args[1]))
            if len(calls) == 1:
                raise VqroError('write refused', 'io')
            return record_launch(*args, **kwargs)
        with patch('agent_restore.record_launch', side_effect=fail_once):
            self.new()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(len(self.spawns()), 1)
        self.assertIsNotNone(self.core.value('doc/agent-restore/views/agents-r2'))
        self.assertFalse(any('restart record unconfirmed' in text for text, _ in self.core.notices))

    def test_unconfirmed_durability_is_not_upgraded_by_readback(self):
        from agent_restore import record_launch
        def adopted_then_lost(*args, **kwargs):
            record_launch(*args, **kwargs)
            raise VqroError('reply lost after adoption', 'durability_unconfirmed')
        with patch('agent_restore.record_launch', side_effect=adopted_then_lost) as save:
            self.new()
        self.assertEqual(save.call_count, 1)
        self.assertEqual(len(self.spawns()), 1)
        self.assertIsNotNone(self.core.value('doc/agent-restore/views/agents-r2'))
        self.assertTrue(any('restart record unconfirmed' in text for text, _ in self.core.notices))

    def test_retry_cannot_overwrite_winner_inserted_after_absent_readback(self):
        from agent_restore import record_launch, launch_record
        attempts = []
        winner = {}
        key = 'doc/agent-restore/views/agents-r2'
        def concurrent_writer(ext, observed, view, brand, metadata, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise VqroError('write refused', 'io')
            record = launch_record(ext, observed, brand, metadata)
            record.update(adopted=True, session={'id': 'newer-native-session'})
            ext.apply([{'op': 'set', 'key': key, 'value': record, 'expect': 0}], 'concurrent adoption')
            winner.update(copy.deepcopy(ext.entries[key]))
            return record_launch(ext, observed, view, brand, metadata, **kwargs)
        with patch('agent_restore.record_launch', side_effect=concurrent_writer):
            self.new()
        self.assertEqual(self.core.entries[key], winner)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(len(self.spawns()), 1)
        self.assertTrue(any('restart record unconfirmed' in text for text, _ in self.core.notices))

    def test_create_retry_repairs_absent_store_despite_equal_stale_cache(self):
        key = 'doc/agent-restore/views/agents-r2'
        store, writes = {}, []
        original_apply, original_call = self.core.apply, self.core.call
        def apply(ops, note):
            if len(ops) != 1 or ops[0]['key'] != key:
                return original_apply(ops, note)
            op = copy.deepcopy(ops[0])
            self.assertEqual(op['expect'], store.get(key, {}).get('version', 0))
            writes.append(op)
            row = {'version': len(writes), 'value': op['value']}
            store[key] = copy.deepcopy(row)
            if len(writes) == 1:
                # Adopted entry event reaches the cache, but its write reply fails.
                self.core.entries[key] = copy.deepcopy(row)
                raise VqroError('adopted but durability unconfirmed', 'durability_unconfirmed')
            return {'changes': [{'key': key, 'version': row['version']}]}
        def call(method, args):
            if method == 'workspace.get' and args.get('key') == key:
                # A public delete is authoritative before readback; its event
                # has not yet removed the equal bytes from the launch cache.
                store.pop(key, None)
                self.assertIsNotNone(self.core.value(key))
                return None
            return original_call(method, args)
        with patch.object(self.core, 'apply', side_effect=apply), patch.object(self.core, 'call', side_effect=call):
            self.new()
        self.assertIn(key, store)
        self.assertEqual(len(writes), 2)
        self.assertEqual(writes[1]['expect'], 0)
        self.assertEqual(len(self.spawns()), 1)

    def test_persistent_record_failure_keeps_warning_without_respawn(self):
        with patch('agent_restore.record_launch', side_effect=VqroError('refused', 'io')) as save:
            self.new()
        self.assertEqual(save.call_count, 2)
        self.assertEqual(len(self.spawns()), 1)
        self.assertTrue(any('restart record unconfirmed' in text for text, _ in self.core.notices))

    def test_unknown_spawn_is_attempted_only_once(self):
        original = self.core.call
        def call(method, args):
            if method == 'resource.spawn':
                self.core.calls.append((method, copy.deepcopy(args)))
                raise VqroError('native outcome unknown', 'indeterminate')
            return original(method, args)
        with patch.object(self.core, 'call', side_effect=call), self.assertRaises(VqroError): self.new()
        self.assertEqual(len(self.spawns()), 1)
        self.assertTrue(any('no automatic retry' in text for text, _ in self.core.notices))

    def test_optional_ui_failures_preserve_observed_host_and_agent(self):
        self.core.fail_agents = self.core.fail_tabs = True
        result = self.new()
        self.assertEqual((result['host'], result['agent']), ('r1', 'r2'))
        self.assertEqual(len(self.spawns()), 1)
        self.assertTrue(any('resource picker' in text for text, _ in self.core.notices))

    def test_route_failure_never_replays_or_claims_confirmation(self):
        original = self.core.invoke
        def invoke(name, args=None):
            if name == 'coord.request_route': raise VqroError('denied', 'forbidden')
            return original(name, args)
        with patch.object(self.core, 'invoke', side_effect=invoke): result = self.new()
        self.assertEqual(result['request_route'], {'confirmed': False})
        self.assertEqual((result['outcome'], result['agent']), ('observed', 'r2'))
        self.assertEqual(len(self.spawns()), 1)

    def test_malformed_route_readback_is_not_confirmed(self):
        original = self.core.invoke
        def invoke(name, args=None):
            if name == 'coord.request_route' and args.get('action') == 'inspect':
                return {'route': 'not-a-route', 'configured': None}
            return original(name, args)
        with patch.object(self.core, 'invoke', side_effect=invoke): self.assertFalse(self.new()['request_route']['confirmed'])

    def test_unknown_session_outcome_is_never_replayed(self):
        original = self.core.call
        def call(method, args):
            if method == 'resource.invoke':
                self.core.calls.append((method, copy.deepcopy(args)))
                raise VqroError('native session outcome unknown', 'indeterminate')
            return original(method, args)
        with patch.object(self.core, 'call', side_effect=call): result = self.new()
        self.assertEqual(result['session'], {'confirmed': False})
        self.assertEqual(len(self.spawns()), 1)
        self.assertEqual(len([args for method, args in self.core.calls if method == 'resource.invoke']), 1)
        self.assertEqual(result['agent'], 'r2')

    def test_configuration_updates_only_own_settings(self):
        self.core.apply([{'op': 'set', 'key': 'doc/settings/pi', 'value': {'preserve': True}}], 'other')
        before = self.core.value(SETTINGS)
        with self.assertRaises(VqroError): self.core.handlers['codex.configure']({'text': 'not JSON'})
        self.assertEqual(self.core.value(SETTINGS), before)
        self.core.handlers['codex.configure']({'text': '[{"name":"dedicated","argv":["codex"],"codex_home":"/profile"}]'})
        self.assertEqual(self.core.value('doc/settings/pi'), {'preserve': True})
        self.assertEqual(self.spawns(), [])


if __name__ == '__main__': unittest.main()
