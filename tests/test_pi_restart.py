"""Exact-session restart against fake core/runtime facts only; never a live process."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from agent_fixture import FakeCore
from vqro_ext import VqroError
from pi_restart import PiRestarts
import test_coordination_service as coordination_fixture

SESSION = '01234567-89ab-4cde-8fab-0123456789ab'


class Restart(unittest.TestCase):
    def setUp(self):
        self.ext = FakeCore('pi')
        self.ext.entries['extension/test-unit'] = {'version': 1, 'value': {'enabled': True}}
        self.ext.epoch = 'fixture-core'
        self.native = {'v': 0, 'lifecycle': 'live', 'state': 'idle', 'epoch': 'old-epoch', 'queue': [], 'requests': [],
                       'tool_principal': 'p:original', 'caps': {'rev': 1, 'agent': {'tool_principal': 'env'}, 'agent.command': {}},
                       'commands': [{'name': 'vqro-restart-quiesce'}],
                       'session': {'id': SESSION, 'native': {'file': '/fake/history.jsonl'}, 'cwd': '/fake/work',
                                   'model': {'id': 'custom', 'effort': 'high', 'native': {'provider': 'fake-provider', 'api': 'fake-api'}}}}
        self.source = {'id': 'old', 'kind': 'agent', 'state': 'live', 'available': True, 'host': 'host',
                       'incarnation': '', 'provider': 'pi-native', 'instance': 'old-instance', 'principal': 'p:original', 'provider_generation': 1,
                       'data': {'agent': self.native}}
        self.ext.resources = {'old': self.source, 'host': {'id': 'host', 'kind': 'terminal', 'state': 'live',
                                                        'available': True, 'provider': 'fake-backend', 'instance': 'backend-boot',
                                                        'incarnation': '', 'bridge': True, 'principal': 'p:original'}}
        self.ext.providers = {'pi-native': {'role': 'runtime', 'host': 'host', 'connected': True, 'capabilities': {'agent.command': {}}},
                              'fake-backend': {'connected': True, 'capabilities': {'terminal.spawn': {'env': True}}}}
        self.record = {'runtime': 'pi', 'resource': 'old', 'host': 'host', 'provider': 'fake-backend', 'configuration': 'pi',
                       'session': copy.deepcopy(self.native['session']), 'model': copy.deepcopy(self.native['session']['model']),
                       'cwd': '/fake/work', 'principal': 'p:original', 'account': None, 'account_unknown': False}
        self.ext.entries.update({'doc/agent-restore/views/pane': {'version': 4, 'value': self.record},
                                 'view/pane': {'version': 5, 'value': {'kind': 'panel', 'owner': 'agents', 'resource': 'old'}},
                                 'layout/main': {'version':1,'value':{'tabs':[{'node':{'view':'pane'}}]}},
                                 'doc/settings/pi': {'version': 2, 'value': {'runtimes': [{'name': 'pi', 'argv': ['pi', '--mode', 'rpc']}]}}})
        self.stop_exit = True
        self.spawn_error = None
        self.wrong_readback = False
        self.rebind = False
        self.fresh_idle = True
        self.operational = {}
        original = self.ext.call
        def call(method, args):
            if method == 'operational.register': return {}
            if method == 'operational.get': return {'epoch': self.ext.epoch, 'entry': copy.deepcopy(self.operational.get(args['key']))}
            if method == 'operational.apply':
                changes = []
                for op in args['ops']:
                    version = self.operational.get(op['key'], {}).get('version', 0)
                    if op.get('expect') != version: raise VqroError('exists', 'conflict')
                    self.operational[op['key']] = {'version': version + 1, 'value': copy.deepcopy(op['value'])}
                    changes.append({'key': op['key'], 'version': version + 1})
                return {'changes': changes}
            if method == 'resource.invoke':
                self.ext.calls.append((method, copy.deepcopy(args)))
                if args.get('op') == 'agent.command' and args.get('args', {}).get('name') == 'get_state':
                    model = self.native['session']['model']
                    return {'outcome':'observed', 'data':{'source':'native.get_state', 'epoch':self.native['epoch'],
                        'session':self.native['session']['id'], 'idle':self.fresh_idle, 'queue_empty':True,
                        'model':{'id':model['id'],'provider':model['native']['provider'],'api':model['native']['api'],'thinking':model['effort']}}}
                if self.stop_exit:
                    self.native.update(lifecycle='ended', state='unknown')
                    self.source['exit'] = {'success': True, 'code': 0}
                    self.ext.resources['host'].update(state='finished', exit={'success': True, 'code': 0})
                return {'outcome': 'accepted'}
            return original(method, args)
        self.ext.call = call
        invoke = self.ext.invoke
        def admission(name, args):
            if name == 'agents.restart.admission':
                return {'resource': args['resource'], 'reservation': args['reservation'],
                        **({'released': True} if args.get('action') == 'release' else {'closed': True})}
            return invoke(name, args)
        self.ext.invoke = admission
        self.pi = type('Pi', (), {'ext': self.ext, 'initialize_request_route': lambda _self, _rid: {}})()
        self.flow = PiRestarts(self.pi)
        self.ext.providers['pi-native'].update(software={'name':'vqro-bridge-pi'}, synced=True)
        # Native unit cases retain their intentionally non-core old/new ids.
        # test_pi_restart_continuity connects the real coordinator with rN ids.
        self.continuity_records = {}
        saved_invoke = self.ext.invoke
        def invoke(name, args):
            if name == 'coordination.inbox.window': return {'epoch':'fixture-window'}
            if name.startswith('coordination.notice.restart.'):
                action = name.rsplit('.',1)[1]
                records = self.continuity_records
                if action == 'check':
                    raise VqroError('No protected launch receipt in this owner-only fixture.', 'forbidden')
                if action == 'prepare':
                    intent = 'intent:' + args['attempt']
                    records[intent] = {'state':'prepared','intent':intent,'attempt':args['attempt'],
                        'source':{'id':args['source']},'pin':{'epoch':args['guard']['epoch'],'session':args['guard']['session']}}
                    return {'state':'prepared','intent':intent,'source':args['source'],'attempt':args['attempt'],'guard':args['guard']}
                if action == 'get': return copy.deepcopy(records[args.get('reservation') or args.get('intent')])
                if action == 'reserve':
                    reservation = 'res:' + args['intent']
                    records[reservation] = dict(copy.deepcopy(records[args['intent']]),state='reserved',reservation=reservation)
                    records[args['intent']].update(state='consumed',reservation=reservation)
                    return {'state':'reserved','reservation':reservation,'relations':0}
                key = args.get('reservation') or args.get('intent')
                state = {'stop_admitted':'stopping','spawn_observed':'witnessed','attest':'active','cancel':'cancelled'}[action]
                records[key]['state'] = state
                if action == 'attest': records[key].update(successor={'id':args['child']},lineage='lineage:fixture')
                return {'state':state,'reservation':key}
            return saved_invoke(name,args)
        self.ext.invoke = invoke
        testing = patch('pi_testing.rpc_testing_launch', side_effect=lambda _ext, _root, _launcher, _default, env: ([], env))
        testing.start()
        self.addCleanup(testing.stop)

    def prepare(self):
        return self.flow.prepare({'resource': 'old', 'view': 'pane'})

    def launch(self, ext, params, **kwargs):
        self.ext.calls.append(('fake.launch', copy.deepcopy(params)))
        if self.spawn_error: raise self.spawn_error
        host = dict(copy.deepcopy(self.ext.resources['host']), id='new-host', state='live', available=True)
        self.ext.resources['new-host'] = host
        if kwargs.get('restart_witness'):
            kwargs['restart_witness']({'outcome':'observed','effect':'effect:actual-fake-launch','resource':host})
        native = copy.deepcopy(self.native)
        native.update(lifecycle='live', state='idle', epoch='new-epoch')
        if self.wrong_readback: native['session']['model']['effort'] = 'low'
        self.ext.resources['new'] = dict(copy.deepcopy(self.source), id='new', host='new-host', instance='new-instance',
                                         provider='new-provider', data={'agent': native})
        self.ext.providers['new-provider'] = {'role': 'runtime', 'host': 'new-host', 'software': {'name':'vqro-bridge-pi'},
                                                'connected':True,'synced':True}
        if self.rebind: self.ext.entries['view/pane']['version'] += 1
        kwargs['show_agent']('new')  # must not open a new tab
        return {'outcome': 'observed', 'agent': 'new', 'host': 'new-host', 'ready': True}

    def execute(self, ticket):
        with patch('pi_restart.launch', side_effect=self.launch):
            return self.flow.restart({'ticket': ticket})

    def test_unplaced_saved_agent_offers_successor_without_automatic_placement(self):
        self.ext.entries['layout/main']['value']={'tabs':[]}
        invoke=self.ext.invoke
        def show(name,args):
            if name=='tabs.show_unplaced':
                self.assertEqual(self.ext.value('view/pane')['resource'],'new')
                self.ext.calls.append((name,copy.deepcopy(args)))
                return {'view':'pane','placement':'opened','client':{'layout':'main'}}
            return invoke(name,args)
        self.ext.invoke=show
        plan=self.prepare()
        self.assertTrue(plan['open_pane'])
        self.assertFalse(any(method=='tabs.show_unplaced' for method,_ in self.ext.calls))
        result=self.execute(plan['ticket'])
        self.assertEqual(result['pane_placement'],'offered')
        self.assertEqual(result['running_agent'],'new')
        self.assertEqual(self.ext.value('view/pane')['resource'],'old')
        self.assertEqual(sum(method=='tabs.show_unplaced' for method,_ in self.ext.calls),0)

    def test_unplaced_offer_never_dispatches_placement_even_without_tabs(self):
        for reply in ('missing',{}):
            with self.subTest(reply=reply):
                self.setUp(); self.ext.entries['layout/main']['value']={'tabs':[]}
                invoke=self.ext.invoke
                def show(name,args):
                    if name=='tabs.show_unplaced':
                        self.ext.calls.append((name,copy.deepcopy(args)))
                        if reply=='missing':raise VqroError('Command absent','not_found')
                        return reply
                    return invoke(name,args)
                self.ext.invoke=show
                plan=self.prepare(); result=self.execute(plan['ticket'])
                self.assertTrue(result['resumed']); self.assertTrue(result['bound'])
                self.assertEqual(result['pane_placement'],'offered')
                self.assertEqual(result['running_agent'],'new')
                self.assertFalse(any(method in ('tabs.show','tabs.show_unplaced') for method,_ in self.ext.calls))

    def test_unplaced_failed_readback_never_opens_a_pane(self):
        self.ext.entries['layout/main']['value']={'tabs':[]}
        self.wrong_readback=True
        plan=self.prepare(); result=self.execute(plan['ticket'])
        self.assertFalse(result['resumed'])
        self.assertFalse(any(method=='tabs.show_unplaced' for method,_ in self.ext.calls))

    def test_new_human_placement_after_cut_refuses_binding_without_overwriting_it(self):
        self.ext.entries['layout/main']['value']={'tabs':[]}
        plan=self.prepare()
        def launch(ext,params,**kwargs):
            answer=self.launch(ext,params,**kwargs)
            self.ext.entries['layout/main']['value']={'tabs':[{'node':{'view':'pane'}}]}
            return answer
        with patch('pi_restart.launch',side_effect=launch):
            result=self.flow.restart({'ticket':plan['ticket']})
        self.assertTrue(result['resumed']);self.assertFalse(result['bound'])
        self.assertEqual(self.ext.value('view/pane')['resource'],'old')
        self.assertEqual(result['running_agent'],'new')
        self.assertFalse(any(method=='tabs.show_unplaced' for method,_ in self.ext.calls))
    def test_waiting_worker_needs_live_owner_authorization_before_any_native_stop(self):
        ticket = self.prepare()['ticket']
        self.ext.caller_record = {'actor':'extension:agents','principal':'extension:agents','initiator':'extension:agents'}
        with self.assertRaises(VqroError):
            self.execute(ticket)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.calls))
        self.ext.caller_record = {'actor':'owner','principal':'owner','initiator':'owner'}
        self.ext.handlers['pi.restart.authorize']({'ticket':ticket})
        self.ext.caller_record = {'actor':'extension:agents','principal':'extension:agents','initiator':'extension:agents'}
        result = self.execute(ticket)
        self.assertEqual(result['state'], 'restarted')
        self.assertEqual(result['notices']['state'], 'active')

    def paused_restore(self):
        self.record.update(pause_reason='restart', testing_enabled=False)
        self.ext.entries['view/pane']['value'].update(publication_paused=True, agent_binding=True)
        self.ext.providers['fake-backend']['synced'] = True
        # FakeCore.apply is deliberately receipt-free for older unit cases.
        # This new handoff case models a definite workspace ACK explicitly.
        apply = self.ext.apply
        def acknowledged(ops, note='', **kwargs):
            apply(ops, note, **kwargs)
            return {'changes': [{'key': op['key'], 'version': self.ext.version(op['key'])}
                                for op in ops if op['op'] != 'delete']}
        self.ext.apply = acknowledged
        key = 'operational/agent-restore/pane'
        self.operational[key] = {'version': 9, 'value': {'epoch': 'previous-core', 'state': 'resumed',
                                                      'source': 'original', 'resource': 'old'}}
        return key

    def test_owner_paused_restore_recovery_uses_existing_physical_restart_without_resetting_old_claim(self):
        key = self.paused_restore()
        previous = copy.deepcopy(self.operational[key])
        plan = self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        self.assertTrue(plan['paused_restore_recovery'])
        self.assertFalse(any(method in ('resource.invoke', 'resource.spawn') for method, _ in self.ext.calls))
        result = self.execute(plan['ticket'])
        self.assertTrue(result['paused_restore_recovery'])
        self.assertEqual(result['state'], 'restarted')
        self.assertTrue(result['bound'])
        self.assertEqual(self.ext.value('view/pane')['resource'], 'new')
        self.assertFalse(self.ext.value('view/pane')['publication_paused'])
        self.assertEqual(self.operational[key], previous)
        self.assertEqual(len([1 for method, _ in self.ext.calls if method == 'fake.launch']), 1)
        journals = [row['value'] for row in self.operational.values() if row['value'].get('state') == 'attempted']
        self.assertTrue(any(row.get('paused_restore_recovery') for row in journals))

    def test_paused_recovery_never_attests_old_typed_notice_routing(self):
        self.paused_restore()
        plan = self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        with patch.object(self.flow.continuity, 'attest', wraps=self.flow.continuity.attest) as attest:
            result = self.execute(plan['ticket'])
        attest.assert_not_called()
        self.assertTrue(result['bound'])
        self.assertEqual(result['notices']['state'], 'held')
        self.assertEqual(result['notices']['transferred'], 0)

    def test_paused_recovery_owner_purpose_is_pinned_in_existing_physical_journal(self):
        self.paused_restore()
        plan = self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        result = self.execute(plan['ticket'])
        self.assertTrue(result['resumed'])
        journals = [row['value'] for row in self.operational.values() if row['value'].get('ticket') == plan['ticket']]
        self.assertEqual(len(journals), 1)
        self.assertEqual(journals[0]['purpose'], 'paused_restore_recovery')

    def test_paused_recovery_refuses_unheld_other_session_id_aliased_to_same_native_file(self):
        self.paused_restore()
        self.ext.entries['view/pane']['value']['publication_paused'] = False
        other = copy.deepcopy(self.source)
        other.update(id='other', host='other-host', available=False)
        other['data']['agent']['session']['id'] = 'different-native-id'
        self.ext.resources['other'] = other
        with self.assertRaises(VqroError):
            self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        self.assertFalse(any(method in ('resource.invoke', 'fake.launch') for method, _ in self.ext.calls))

    def test_paused_recovery_refuses_unavailable_declared_terminal_file_alias(self):
        self.paused_restore()
        self.ext.resources['external'] = {'id': 'external', 'kind': 'terminal', 'state': 'unknown', 'available': False}
        self.ext.entries['doc/agents/terminals/external'] = {'version': 1, 'value': {
            'runtime': 'pi', 'session': {'id': 'other-id', 'native': {'file': '/fake/history.jsonl'}}}}
        with self.assertRaises(VqroError):
            self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        self.assertFalse(any(method in ('resource.invoke', 'fake.launch') for method, _ in self.ext.calls))

    def test_paused_recovery_unknown_endpoint_cannot_lose_its_saved_session_identity(self):
        self.paused_restore()
        self.ext.resources['external'] = {'id': 'external', 'kind': 'agent', 'state': 'unknown', 'available': False}
        self.ext.entries['doc/agent-restore/views/external'] = {'version': 1, 'value': {
            'runtime': 'pi', 'resource': 'external', 'session': copy.deepcopy(self.record['session'])}}
        with self.assertRaises(VqroError):
            self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        self.assertFalse(any(method in ('resource.invoke', 'fake.launch') for method, _ in self.ext.calls))

    def test_paused_recovery_stays_human_owner_only_even_for_a_launching_principal(self):
        self.paused_restore()
        self.ext.caller_record = {'principal': 'launcher', 'actor': 'launcher', 'initiator': 'launcher'}
        owner = copy.deepcopy(self.ext.entries['doc/principals/owner'])
        with patch.object(self.flow, 'requester', return_value=(owner, 'launcher')):
            with self.assertRaises(VqroError):
                self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        self.assertFalse(any(method in ('resource.invoke', 'fake.launch') for method, _ in self.ext.calls))

    def test_paused_recovery_revalidates_token_and_collection_before_any_stop(self):
        for field in ('restore_token', 'collections_binding'):
            with self.subTest(field=field):
                self.setUp()
                self.paused_restore()
                plan = self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
                self.ext.entries['view/pane']['value'][field] = 'retargeted'
                self.ext.entries['view/pane']['version'] += 1
                with self.assertRaises(VqroError):
                    self.execute(plan['ticket'])
                self.assertFalse(any(method in ('resource.invoke', 'fake.launch') for method, _ in self.ext.calls))

    def test_paused_recovery_releases_only_selected_primary_and_keeps_other_alias_hold(self):
        self.paused_restore()
        self.ext.entries['view/alias'] = {'version': 6, 'value': copy.deepcopy(self.ext.value('view/pane'))}
        self.ext.entries['doc/agent-restore/views/alias'] = {'version': 7, 'value': copy.deepcopy(self.record)}
        self.ext.entries['layout/main']['value']['tabs'].append({'node': {'view': 'alias'}})
        plan = self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        result = self.execute(plan['ticket'])
        self.assertTrue(result['bound'])
        self.assertFalse(self.ext.value('view/pane')['publication_paused'])
        self.assertTrue(self.ext.value('view/alias')['publication_paused'])
        self.assertEqual(self.ext.value('view/alias')['resource'], 'new')
        self.assertEqual(self.ext.value('doc/agent-restore/views/alias')['resource'], 'new')

    def test_paused_recovery_requires_known_original_testing_intent_before_stop(self):
        self.paused_restore()
        self.record.pop('testing_enabled')
        with self.assertRaises(VqroError):
            self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        self.assertFalse(any(method in ('resource.invoke', 'fake.launch') for method, _ in self.ext.calls))

    def test_paused_recovery_never_replaces_a_contradictory_unobserved_native_exit(self):
        self.paused_restore()
        call = self.ext.call
        def unknown_native_exit(method, args):
            answer = call(method, args)
            if method == 'resource.invoke':
                return {'outcome': 'observed', 'data': {'exit': {'observed': False, 'code': 0, 'signal': False}}}
            return answer
        self.ext.call = unknown_native_exit
        plan = self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        result = self.execute(plan['ticket'])
        self.assertTrue(result['stop_requested'])
        self.assertFalse(result['resumed'])
        self.assertFalse(any(method == 'fake.launch' for method, _ in self.ext.calls))

    def test_paused_recovery_owner_change_at_binding_cut_refuses_all_view_writes(self):
        self.paused_restore()
        plan = self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        apply = self.ext.apply
        def owner_changed(ops, note='', **kwargs):
            if note == 'pi: exact-session restart in all agent panes':
                self.ext.entries['doc/principals/owner']['version'] += 1
                self.ext.entries['doc/principals/owner']['value'] = 'new-owner'
            return apply(ops, note, **kwargs)
        self.ext.apply = owner_changed
        result = self.execute(plan['ticket'])
        self.assertTrue(result['resumed'])
        self.assertFalse(result['bound'])
        self.assertEqual(self.ext.value('view/pane')['resource'], 'old')
        self.assertTrue(self.ext.value('view/pane')['publication_paused'])
        self.assertEqual(len([1 for method, _ in self.ext.calls if method == 'fake.launch']), 1)

    def test_paused_recovery_requires_existing_view_placement_before_native_admission(self):
        self.paused_restore()
        self.ext.entries['layout/main']['value'] = {'tabs': []}
        with self.assertRaises(VqroError):
            self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        self.assertFalse(any(method in ('resource.invoke', 'fake.launch') for method, _ in self.ext.calls))

    def test_ordinary_restart_still_refuses_publication_held_source(self):
        self.paused_restore()
        with self.assertRaises(VqroError):
            self.prepare()
        self.assertFalse(any(method in ('resource.invoke', 'resource.spawn', 'fake.launch') for method, _ in self.ext.calls))

    def test_paused_restore_recovery_rejects_other_or_unknown_matching_native_writer_before_stop(self):
        for available in (True, False):
            with self.subTest(available=available):
                self.paused_restore()
                other = copy.deepcopy(self.source)
                other.update(id='other', host='other-host', available=available)
                self.ext.resources['other'] = other
                with self.assertRaises(VqroError):
                    self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
                self.assertFalse(any(method in ('resource.invoke', 'resource.spawn', 'fake.launch') for method, _ in self.ext.calls))

    def test_paused_recovery_does_not_call_lost_binding_reply_an_acknowledged_handoff(self):
        self.paused_restore()
        plan = self.flow.prepare({'resource': 'old', 'view': 'pane', 'recover_paused': True})
        apply = self.ext.apply
        def lost_reply(ops, note='', **kwargs):
            answer = apply(ops, note, **kwargs)
            if note == 'pi: exact-session restart in all agent panes':
                raise VqroError('lost presentation ACK', 'unknown')
            return answer
        self.ext.apply = lost_reply
        result = self.execute(plan['ticket'])
        self.assertTrue(result['resumed'])
        self.assertFalse(result['bound'])
        self.assertTrue(result['reconnection_unconfirmed'])
        self.assertEqual(len([1 for method, _ in self.ext.calls if method == 'fake.launch']), 1)
        with self.assertRaises(VqroError):
            self.execute(plan['ticket'])

    def test_prepare_has_no_native_effects_and_preserves_exact_configuration(self):
        plan = self.prepare()
        self.assertEqual(plan['state'], 'ready')
        self.assertFalse(any(method in ('resource.invoke', 'resource.spawn') for method, _ in self.ext.calls))
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'restarted')
        params = next(args for method, args in self.ext.calls if method == 'fake.launch')
        self.assertEqual(params['env']['VQRO_PRINCIPAL'], 'p:original')
        self.assertIn('--session', params['argv'])
        self.assertEqual(params['argv'][-6:], ['--session', '/fake/history.jsonl', '--model', 'fake-provider/custom', '--thinking', 'high'])
        self.assertEqual(self.ext.value('view/pane')['resource'], 'new')
        self.assertEqual(self.ext.value('doc/agent-restore/views/pane')['resource'], 'new')
        self.assertFalse(any(method == 'tabs.show_unplaced' for method, _ in self.ext.calls))
        stop = next(args for method, args in self.ext.calls if method == 'resource.invoke')
        self.assertEqual(stop['args']['name'], 'vqro-restart-quiesce')
        self.assertNotIn('error_timestamp', json.loads(stop['args']['args']))

    def test_legacy_restart_reports_unknown_original_testing_selection_in_result_and_pane(self):
        self.assertNotIn('testing_enabled', self.record)
        plan = self.prepare()
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'restarted')
        params = next(args for method, args in self.ext.calls if method == 'fake.launch')
        self.assertNotIn('--testing-plugin', params['argv'])
        self.assertIn('testing hooks not restored: original setting unknown', result['notice'])
        self.assertIn('testing hooks not restored: original setting unknown', str(self.ext.value('view/pane')['agent_notice']))

    def test_testing_toggle_after_preview_refuses_before_stop_until_reconfirmed(self):
        for before, after in ((True, False), (False, True)):
            with self.subTest(before=before, after=after):
                case = Restart()
                case.setUp()
                try:
                    case.record['testing_enabled'] = True
                    case.ext.entries['extension/test-unit']['value']['enabled'] = before
                    with patch('pi_testing.rpc_testing_launch', side_effect=lambda _ext, _root, _launcher, _default, env:
                               (['--testing-plugin', '/fake/testing.ts'], dict(env, VQRO_TESTING_SOCKET='private'))):
                        prepared = case.prepare()
                        case.ext.entries['extension/test-unit']['value']['enabled'] = after
                        with self.assertRaisesRegex(VqroError, 'Settings changed; confirm the restart again'):
                            case.execute(prepared['ticket'])
                    self.assertFalse(any(name == 'fake.launch' for name, _ in case.ext.calls))
                    self.assertEqual(case.native['lifecycle'], 'live')
                finally:
                    case.doCleanups()

    def test_testing_toggle_at_final_spawn_cut_never_launches_forbidden_hooks(self):
        self.record['testing_enabled'] = True
        with patch('pi_testing.rpc_testing_launch', side_effect=lambda _ext, _root, _launcher, _default, env:
                   (['--testing-plugin', '/fake/testing.ts'], dict(env, VQRO_TESTING_SOCKET='private'))):
            prepared = self.prepare()
            def final_cut(ext, params, **kwargs):
                self.ext.entries['extension/test-unit']['value']['enabled'] = False
                kwargs['before_spawn']()
                return self.launch(ext, params, **kwargs)
            with patch('pi_restart.launch', side_effect=final_cut):
                result = self.flow.restart({'ticket': prepared['ticket']})
        self.assertEqual(result['state'], 'failed')
        self.assertIn('Settings changed; confirm the restart again', str(result))
        self.assertFalse(any(name == 'fake.launch' for name, _ in self.ext.calls))

    def test_global_off_wins_restart_without_rewriting_saved_testing_intent(self):
        for on, saved in ((on, saved) for on in (True, False) for saved in (True, False, None)):
            with self.subTest(global_on=on, saved=saved):
                case = Restart()
                case.setUp()
                try:
                    case.ext.entries['extension/test-unit']['value']['enabled'] = on
                    if saved is not None:
                        case.record['testing_enabled'] = saved
                    before = copy.deepcopy(case.record)
                    with patch('pi_testing.rpc_testing_launch', side_effect=lambda _ext, _root, _launcher, _default, env:
                               (['--testing-plugin', '/fake/testing.ts'], dict(env, VQRO_TESTING_SOCKET='private'))):
                        prepared = case.prepare()
                        result = case.execute(prepared['ticket'])
                    params = next(params for name, params in case.ext.calls if name == 'fake.launch')
                    self.assertEqual('--testing-plugin' in params['argv'], on and saved is True)
                    self.assertEqual('VQRO_TESTING_SOCKET' in params['env'], on and saved is True)
                    self.assertEqual(case.record, before)
                    self.assertEqual(case.ext.value('doc/agent-restore/views/pane').get('testing_enabled'), saved)
                    if not on:
                        self.assertIn('Testing is off; hooks not restored', result['notice'])
                    elif saved is None:
                        self.assertIn('testing hooks not restored: original setting unknown', result['notice'])
                finally:
                    case.doCleanups()

    def test_observed_model_thinking_replace_configured_flags_and_load_current_testing_assets(self):
        self.record['testing_enabled'] = True
        self.ext.entries['doc/settings/pi']['value']['runtimes'][0]['argv'] += ['--model', 'old/default', '--thinking', 'low']
        with patch('pi_testing.rpc_testing_launch', side_effect=lambda _ext, _root, _launcher, _default, env:
                   (['--testing-plugin', '/fake/new-plugin.ts'], dict(env, VQRO_TESTING_SOCKET='private-endpoint', VQRO_TESTING_STATE_DIR='/fake/state'))):
            plan = self.prepare()
            self.assertEqual(self.execute(plan['ticket'])['state'], 'restarted')
        params = next(args for method, args in self.ext.calls if method == 'fake.launch')
        self.assertEqual(params['argv'].count('--model'), 1)
        self.assertEqual(params['argv'].count('--thinking'), 1)
        self.assertEqual(params['argv'][params['argv'].index('--model') + 1], 'fake-provider/custom')
        self.assertIn('/fake/new-plugin.ts', params['argv'])
        self.assertEqual(params['env']['VQRO_TESTING_SOCKET'], 'private-endpoint')

    def test_named_account_keeps_the_same_opaque_alias_reference(self):
        account = {'id':'b','label':'B','runtime':'pi','kind':'subscription','provider':'fake-provider','native_provider':'alias-b'}
        self.ext.entries['doc/settings/accounts'] = {'version':7,'value':{'accounts':[account]}}
        self.native['session']['model']['native']['provider'] = 'alias-b'
        self.native['account'] = {'id':'b','provider':'fake-provider','native_provider':'alias-b'}
        self.record.update(account={'account':'b','ref':{'native_provider':'alias-b'},'revision':7},
                           session=copy.deepcopy(self.native['session']), model=copy.deepcopy(self.native['session']['model']))
        plan = self.prepare()
        self.assertEqual(self.execute(plan['ticket'])['state'], 'restarted')
        params = next(args for method, args in self.ext.calls if method == 'fake.launch')
        self.assertEqual(json.loads(params['env']['VQRO_PI_ACCOUNT'])['native_provider'], 'alias-b')
        self.assertEqual(params['argv'][params['argv'].index('--model') + 1], 'custom')

    def test_busy_queue_and_unknown_never_stop(self):
        for changes in ({'state': 'running'}, {'queue': [{}]}, {'queue': None}, {'requests': [{}]}, {'state': 'unknown'}):
            with self.subTest(changes=changes):
                self.native.update(state='idle', queue=[], requests=[])
                self.native.update(changes)
                plan = self.prepare()
                self.assertEqual(plan['state'], 'waiting')
                with self.assertRaises(VqroError): self.execute(plan['ticket'])
                self.flow.cancel({'ticket': plan['ticket']})
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.calls))

    def test_settle_then_one_attempt_and_no_replay(self):
        self.native['state'] = 'running'
        plan = self.prepare()
        self.native['state'] = 'idle'
        self.assertEqual(self.execute(plan['ticket'])['state'], 'restarted')
        with self.assertRaises(VqroError): self.execute(plan['ticket'])
        self.assertEqual(sum(method == 'resource.invoke' for method, _ in self.ext.calls), 1)

    def test_unknown_spawn_not_replayed_even_after_extension_restart(self):
        plan = self.prepare()
        self.spawn_error = VqroError('spawn unknown', 'indeterminate')
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'failed')
        self.assertTrue(result['stopped'])
        self.assertFalse(result['resumed'])
        with self.assertRaises(VqroError): self.execute(plan['ticket'])
        self.assertEqual(sum(method == 'fake.launch' for method, _ in self.ext.calls), 1)

    def test_positive_native_exit_survives_immediate_retention_removal(self):
        original = self.ext.call
        def retained(method, args):
            result = original(method, args)
            if method == 'resource.invoke':
                self.flow.event('resource', copy.deepcopy(self.source))
                self.ext.resources.pop('old')
            return result
        self.ext.call = retained
        plan = self.prepare()
        self.assertEqual(self.execute(plan['ticket'])['state'], 'restarted')

    def test_direct_owner_external_no_effect_releases_real_agents_admission_but_unknown_stop_does_not(self):
        from agent_restart import AgentRestarts
        for mode in ('busy read', 'typed stop rejection', 'missing status', 'stale read', 'changed after drain', 'uncertain stop'):
            with self.subTest(mode=mode):
                self.setUp()
                self.native['commands'] = [{'name':'get_state'}]
                self.native['caps']['agent.stop'] = {}
                agents_ext = FakeCore('agents')
                agents_ext.entries, agents_ext.resources = self.ext.entries, self.ext.resources
                agents_ext.caller_record = {'actor':'extension:pi','principal':'owner','initiator':'owner'}
                agents = AgentRestarts(agents_ext, asynchronous=False)
                invoke = self.ext.invoke
                def route(name, args):
                    if name == 'agents.restart.admission':
                        reply = agents_ext.handlers[name](args)
                        if args.get('action', 'close') == 'close':
                            self.assertIn('old', agents.blocked)
                            other = agents_ext.handlers[name]({'action':'release','resource':'old','reservation':'not-this-attempt'})
                            self.assertFalse(other['released'])
                            self.assertIn('old', agents.blocked)
                            if mode == 'changed after drain': self.native['epoch'] = 'changed'
                        return reply
                    return invoke(name, args)
                self.ext.invoke = route
                original = self.ext.call
                def call(method, args):
                    if method == 'resource.invoke':
                        if args['op'] == 'agent.stop' and mode == 'typed stop rejection':
                            raise VqroError('native busy', 'busy', data={'outcome':'rejected','sent':False})
                        if args.get('args', {}).get('name') == 'get_state' and mode == 'missing status':
                            raise VqroError('get_state unsupported', 'unsupported', data={'outcome':'rejected','sent':False})
                    result = original(method, args)
                    if method == 'resource.invoke' and args.get('args', {}).get('name') == 'get_state' and mode == 'stale read':
                        result['data']['model']['thinking'] = 'low'
                    return result
                self.ext.call = call
                self.fresh_idle = mode != 'busy read'
                self.stop_exit = mode != 'uncertain stop'
                plan = self.flow.prepare({'resource':'old','view':'pane','allow_older':True})
                with patch('pi_restart.EXIT_WAIT', 0), patch('pi_restart.launch', side_effect=self.launch):
                    result = self.flow.restart({'ticket':plan['ticket'],'older_confirmed':True})
                self.assertEqual(agents.jobs, {}, 'this is the direct public Pi entry, not a UI job')
                if mode == 'uncertain stop':
                    self.assertTrue(result['stop_requested'])
                    self.assertIn('old', agents.blocked)
                    self.assertIn('old', agents.reservations)
                else:
                    self.assertFalse(result['stop_requested'])
                    self.assertNotIn('old', agents.blocked)
                    self.assertNotIn('old', agents.reservations)
                    self.assertNotIn('old', agents.block_owners)
                    self.assertEqual(self.native['lifecycle'], 'live')
                    self.assertEqual(result['admission_release'], 'released')

    def test_real_typed_rejected_envelope_reports_no_stop_and_allows_only_a_new_confirmation(self):
        original = self.ext.call
        reject = True
        def envelope(method, args):
            if method == 'resource.invoke' and reject:
                self.ext.calls.append((method, copy.deepcopy(args)))
                raise VqroError('native start preflight won the gate', 'busy',
                                data={'kind':'busy', 'outcome':'rejected', 'sent':False})
            return original(method, args)
        self.ext.call = envelope
        plan = self.prepare()
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'skipped')
        self.assertIn('Not restarted: native start preflight', result['reason'])
        self.assertFalse(result['stop_requested'])
        self.assertFalse(result['stopped'])
        self.assertFalse(result['resumed'])
        self.assertEqual(self.native['lifecycle'], 'live')
        self.assertFalse(any(method == 'fake.launch' for method, _ in self.ext.calls))
        self.assertEqual(sum(method == 'resource.invoke' for method, _ in self.ext.calls), 1)
        reject = False
        fresh = self.prepare()  # explicitly new owner confirmation, not an automatic retry
        self.assertEqual(self.execute(fresh['ticket'])['state'], 'restarted')

    def test_lost_shutdown_ack_requires_separate_positive_exit_not_stop_replay(self):
        original = self.ext.call
        def lost(method, args):
            result = original(method, args)
            if method == 'resource.invoke': raise VqroError('native RPC ended before ACK', 'indeterminate')
            return result
        self.ext.call = lost
        plan = self.prepare()
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'restarted')
        self.assertEqual(result['stop_reply'], 'unconfirmed')
        self.assertEqual(sum(method == 'resource.invoke' for method, _ in self.ext.calls), 1)

    def test_removal_without_native_exit_witness_never_spawns(self):
        original = self.ext.call
        def removed(method, args):
            result = original(method, args)
            if method == 'resource.invoke': self.ext.resources.pop('old')
            return result
        self.ext.call = removed
        plan = self.prepare()
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'failed')
        self.assertFalse(any(method == 'fake.launch' for method, _ in self.ext.calls))

    def test_another_observed_native_writer_blocks_replacement_after_stop(self):
        plan = self.prepare()
        self.ext.resources['other'] = dict(copy.deepcopy(self.source), id='other', host='other-host')
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'failed')
        self.assertTrue(result['stopped'])
        self.assertFalse(any(method == 'fake.launch' for method, _ in self.ext.calls))

    def test_unconfirmed_stop_is_fenced_after_launcher_restart(self):
        self.stop_exit = False
        plan = self.prepare()
        with patch('pi_restart.time.monotonic', side_effect=[0, 9]):
            result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'failed')
        self.assertFalse(result['stopped'])
        self.flow = PiRestarts(self.pi)
        retry = self.prepare()
        # The shared source claim now refuses BEFORE notice authorization.
        with self.assertRaises(VqroError) as caught:
            self.execute(retry['ticket'])
        self.assertEqual(caught.exception.kind, 'conflict')
        self.assertEqual(sum(method == 'resource.invoke' for method, _ in self.ext.calls), 1)

    def test_readback_mismatch_never_claims_restart(self):
        plan = self.prepare()
        self.wrong_readback = True
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(self.ext.value('view/pane')['resource'], 'old')
        self.assertEqual(result['agent'], 'new')

    def test_human_rebind_wins_over_completed_native_resume(self):
        plan = self.prepare()
        self.rebind = True
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'restarted')
        self.assertTrue(result['reconnection_unconfirmed'])
        self.assertTrue(result['resumed'])
        self.assertFalse(result['bound'])
        self.assertEqual(self.ext.value('view/pane')['resource'], 'old')

    def test_configuration_model_session_and_owner_drift_refuse_before_stop(self):
        for key in ('session', 'model', 'owner', 'view', 'settings'):
            with self.subTest(key=key):
                self.setUp()
                plan = self.prepare()
                if key == 'session': self.native['session']['id'] = 'different'
                if key == 'model': self.native['session']['model']['effort'] = 'low'
                if key == 'owner': self.ext.entries['doc/principals/owner']['version'] += 1
                if key == 'view': self.ext.entries['view/pane']['version'] += 1
                if key == 'settings': self.ext.entries['doc/settings/pi']['version'] += 1
                with self.assertRaises(VqroError): self.execute(plan['ticket'])
                self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.calls))

    def test_delayed_publication_of_an_admitted_local_send_cannot_authorize_external_stop(self):
        self.native['commands'] = [{'name':'get_state'}]
        self.native['caps']['agent.stop'] = {}
        plan = self.flow.prepare({'resource':'old','view':'pane','allow_older':True})
        events = []
        original_call, original_invoke = self.ext.call, self.ext.invoke
        def call(method, args):
            if method == 'resource.invoke' and args['op'] == 'agent.send':
                events.append('local send acknowledged; native turn running')
                self.fresh_idle = False  # keep core resource publication at its previous idle cut
                return {'outcome':'accepted'}
            if method == 'resource.invoke' and args.get('args', {}).get('name') == 'get_state': events.append('native status read')
            return original_call(method, args)
        def invoke(name, args):
            if name == 'agents.restart.admission':
                events.append('own admission released' if args.get('action') == 'release' else 'local admission drained')
            return original_invoke(name, args)
        self.ext.call, self.ext.invoke = call, invoke
        self.ext.call('resource.invoke', {'resource':'old','op':'agent.send','args':{}})
        with patch('pi_restart.launch', side_effect=self.launch):
            result = self.flow.restart({'ticket':plan['ticket'],'older_confirmed':True})
        self.assertEqual(events, ['local send acknowledged; native turn running','local admission drained','native status read','own admission released'])
        self.assertIn('cannot prove it is idle right now', result['reason'])
        self.assertFalse(result['stop_requested'])
        self.assertEqual(self.native['lifecycle'], 'live')
        self.assertFalse(any(method == 'resource.invoke' and args['op'] == 'agent.stop' for method, args in self.ext.calls))
        self.assertFalse(any(method == 'fake.launch' for method, _ in self.ext.calls))

    def test_custom_launcher_is_qualified_by_capability_and_discloses_missing_guard(self):
        self.ext.entries['doc/settings/pi']['value']['runtimes'][0]['bridge_argv'] = ['fixture-custom-bridge']
        self.native['commands'] = [{'name':'get_state'}]
        self.native['caps']['agent.stop'] = {}
        plan = self.flow.prepare({'resource':'old','view':'pane','allow_older':True})
        self.assertEqual(plan['path'], 'external idle check')
        self.assertIn('custom bridge_argv must load the restart guard itself', plan['launcher_notice'])
        self.assertNotIn('predates', plan['risk'])
        self.flow.cancel({'ticket':plan['ticket']})
        self.native['commands'] = []
        with self.assertRaises(VqroError) as error:
            self.flow.prepare({'resource':'old','view':'pane','allow_older':True})
        self.assertIn('custom bridge_argv must load the restart guard itself', str(error.exception))
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.calls))

    def test_missing_causal_status_capability_refuses_even_with_external_confirmation(self):
        self.native['commands'] = []
        self.native['caps']['agent.stop'] = {}
        with self.assertRaises(VqroError) as error:
            self.flow.prepare({'resource':'old','view':'pane','allow_older':True})
        text = str(error.exception)
        self.assertIn('older or custom bridge', text)
        self.assertIn('missing', text)
        self.assertIn('Waiting until idle will not', text)
        self.assertNotIn('after it finishes', text)
        self.assertNotIn('cannot prove it is idle right now', text)
        self.assertEqual(error.exception.kind, 'unsupported')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.calls))

    def test_missing_guard_with_causal_status_requires_explicit_path_and_still_refuses_busy(self):
        self.native['commands'] = [{'name':'get_state'}]
        self.native['caps']['agent.stop'] = {}
        with self.assertRaises(VqroError): self.prepare()
        plan = self.flow.prepare({'resource': 'old', 'view': 'pane', 'allow_older': True})
        self.assertEqual(plan['path'], 'external idle check')
        with self.assertRaises(VqroError): self.execute(plan['ticket'])
        self.native['state'] = 'running'
        with self.assertRaises(VqroError): self.flow.restart({'ticket': plan['ticket'], 'older_confirmed': True})
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.calls))
        self.native['state'] = 'idle'
        with patch('pi_restart.launch', side_effect=self.launch):
            result = self.flow.restart({'ticket': plan['ticket'], 'older_confirmed': True})
        self.assertEqual(result['state'], 'restarted')
        self.assertEqual(result['path'], 'external idle check')
        stop = next(args for method, args in self.ext.calls if method == 'resource.invoke' and args['op'] == 'agent.stop')
        self.assertEqual(stop['op'], 'agent.stop')

    def test_only_one_active_native_ticket_can_reserve_a_source(self):
        first = self.prepare()
        with self.assertRaises(VqroError) as error: self.prepare()
        self.assertIn('already restarting', str(error.exception))
        self.flow.cancel({'ticket': first['ticket']})
        second = self.prepare()
        self.assertNotEqual(first['ticket'], second['ticket'])

    def test_nonowner_without_protected_launch_receipt_cannot_prepare(self):
        self.ext.caller_record = {'principal': 'some-agent', 'actor': 'some-agent', 'initiator': 'some-agent'}
        with self.assertRaises(VqroError): self.prepare()

    def test_delayed_registration_finishes_original_pane_without_another_spawn(self):
        plan = self.prepare()
        with patch('pi_restart.launch', return_value={'outcome': 'observed', 'host': 'new-host', 'ready': False}) as spawn:
            first = self.flow.restart({'ticket': plan['ticket']})
            self.assertEqual(first['finish_host'], 'new-host')
            self.assertEqual(self.ext.value('view/pane')['resource'], 'old')
            self.launch(self.ext, {}, show_agent=lambda _: {})
            from types import SimpleNamespace
            self.ext._agent_launches = SimpleNamespace(finish=lambda _args: {'outcome': 'observed', 'agent': 'new', 'host': 'new-host', 'ready': True})
            finished = self.flow.finish({'host': 'new-host'})
            self.assertEqual(finished['state'], 'restarted')
            self.assertEqual(self.ext.value('view/pane')['resource'], 'new')
            self.assertEqual(spawn.call_count, 1)
        with self.assertRaises(VqroError): self.flow.finish({'host': 'new-host'})

    def test_successor_without_new_epoch_refuses(self):
        plan = self.prepare()
        original = self.launch
        def same(*args, **kwargs):
            result = original(*args, **kwargs)
            self.ext.resources['new']['data']['agent']['epoch'] = 'old-epoch'
            return result
        with patch('pi_restart.launch', side_effect=same): result = self.flow.restart({'ticket': plan['ticket']})
        self.assertEqual(result['state'], 'failed')


if __name__ == '__main__':
    unittest.main()
