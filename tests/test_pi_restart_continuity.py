"""Pi + actual protected coordination handlers; all facts/processes are fake."""
import copy
import unittest
from unittest.mock import patch
import test_pi_restart as native_fixture
from test_coordination_launch_notices import endpoint
import test_coordination_service as coord_fixture
from pi_restart import PiRestarts
from vqro_ext import VqroError


class PiContinuityPipelineTests(unittest.TestCase):
    def setUp(self):
        native_fixture.Restart.setUp(self)
        self.ext.resources['r1'] = self.ext.resources.pop('old')
        self.source['id'] = 'r1'
        self.record['resource'] = 'r1'
        self.ext.entries['view/pane']['value']['resource'] = 'r1'
        self.coord_ext = coord_fixture.FakeExtension()
        self.coord_ext.epoch = self.ext.epoch
        self.coord_ext.snapshot_header['epoch'] = self.ext.epoch
        self.coord_ext.entries, self.coord_ext.resources, self.coord_ext.providers = self.ext.entries, self.ext.resources, self.ext.providers
        original_call = self.coord_ext.vqro.call
        self.coord_ext.vqro.call = lambda method, args=None: {'clients': [
            {'actual_author':'client:fixture-pi','actor':'extension:pi','author':'ext:pi'}]} if method == 'client.list' else original_call(method,args)
        self.coordination = coord_fixture.CoordinationService(self.coord_ext)
        original = self.ext.invoke
        def invoke(name, args):
            if name.startswith('coordination.'):
                caller = self.ext.caller()
                return self.command(name.removeprefix('coordination.'), args, caller['principal'], caller['initiator'])
            return original(name,args)
        self.ext.invoke = invoke
        self.skip_witness, self.delayed = False, False
        self.ext.resources['parent-host'] = dict(self.ext.resources['host'],id='parent-host',principal='p:lead')
        self.ext.resources['r3'] = endpoint('r3','p:lead','parent-host')
        self.ext.providers['pi-r3'] = {'role':'runtime','software':{'name':'vqro-bridge-pi'},'connected':True,'synced':True}
        window = self.command('inbox.window', {})['epoch']
        self.receipt = self.command('notice.launch', {'op':window+':original','child':'r1','spawn':'host','effect':'effect:original'},
                                    'p:lead','p:lead')['receipt']
        self.original_receipt = copy.deepcopy(self.coordination.engine.launch_notices.get(self.receipt))
        # The mocked native launch still has the shared driver's read-only
        # observed-host API. Relay103 consults it even after partial setup;
        # this fixture must not require a synthetic production shortcut.
        from types import SimpleNamespace
        def observed_finish(args):
            agents = [r for r in self.ext.resources.values() if r.get('kind') == 'agent'
                      and r.get('host') == args['host'] and r.get('available')]
            if len(agents) != 1:
                return {'outcome': 'observed', 'host': args['host'], 'ready': False, 'state': 'starting'}
            return {'outcome': 'observed', 'host': args['host'], 'agent': agents[0]['id'], 'ready': True}
        self.ext._agent_launches = SimpleNamespace(finish=observed_finish)

    def command(self, name, args, principal='owner', initiator='owner'):
        return self.coordination.handle('command.invoke', {'name':'coordination.'+name,'args':args,
            'author':'client:fixture-pi','caller':'client:fixture-pi','actor':'extension:pi',
            'principal':principal,'initiator':initiator})

    def prepare(self):
        return self.flow.prepare({'resource':'r1','view':'pane'})

    def launch(self, ext, params, **kwargs):
        if self.skip_witness: kwargs.pop('restart_witness',None)
        answer = native_fixture.Restart.launch(self, ext, params, **kwargs)
        self.ext.resources['r2'] = self.ext.resources.pop('new')
        self.ext.resources['r2']['id'] = 'r2'
        answer['agent'] = 'r2'
        if self.delayed: answer.pop('agent'); answer['ready'] = False
        return answer

    execute = native_fixture.Restart.execute

    def paused_recovery(self):
        key = native_fixture.Restart.paused_restore(self)
        self.operational[key]['value']['resource'] = 'r1'
        return self.flow.prepare({'resource': 'r1', 'view': 'pane', 'recover_paused': True})

    def test_paused_recovery_delayed_host_finish_keeps_owner_purpose_and_skips_typed_migration(self):
        plan = self.paused_recovery()
        self.delayed = True
        result = self.execute(plan['ticket'])
        self.assertEqual(result['state'], 'pending')
        with patch.object(self.coordination.engine.launch_notices, 'migrate_pending',
                          wraps=self.coordination.engine.launch_notices.migrate_pending) as migrate:
            finished = self.flow.finish({'host': result['finish_host']})
        migrate.assert_not_called()
        self.assertTrue(finished['paused_restore_recovery'])
        self.assertTrue(finished['binding_acknowledged'])
        self.assertTrue(finished['bound'])
        self.assertEqual(finished['notices']['state'], 'held')
        self.assertEqual(len([1 for name, _ in self.ext.calls if name == 'fake.launch']), 1)

    def test_paused_recovery_host_finish_cannot_lose_owner_purpose_before_typed_attestation(self):
        plan = self.paused_recovery()
        self.delayed = True
        result = self.execute(plan['ticket'])
        pending_plan = self.flow.pending[result['finish_host']][0]
        pending_plan.pop('paused_restore_recovery')  # simulate a host-recovery reconstruction omitting the new field
        with patch.object(self.coordination.engine.launch_notices, 'migrate_pending',
                          wraps=self.coordination.engine.launch_notices.migrate_pending) as migrate:
            finished = self.flow.finish({'host': result['finish_host']})
        migrate.assert_not_called()
        self.assertFalse(finished['bound'])
        self.assertEqual(len([1 for name, _ in self.ext.calls if name == 'fake.launch']), 1)

    def test_paused_recovery_reservation_finish_requires_protected_owner_purpose_and_actual_ack(self):
        plan = self.paused_recovery()
        result = self.execute(plan['ticket'])
        self.assertTrue(result['bound'])
        reservation = result['notices']['reservation']
        key = self.flow.attempt_key(self.flow.tickets[plan['ticket']]['source']) if plan['ticket'] in self.flow.tickets else next(
            key for key, row in self.operational.items() if row['value'].get('ticket') == plan['ticket'])
        journal = copy.deepcopy(self.operational[key])
        for mutation in ('missing_proof', 'wrong_purpose', 'missing_ack'):
            with self.subTest(mutation=mutation):
                self.operational[key] = copy.deepcopy(journal)
                value = self.operational[key]['value']
                if mutation == 'missing_proof': value.pop('paused_restore_recovery')
                if mutation == 'wrong_purpose': value['purpose'] = 'ordinary'
                if mutation == 'missing_ack':
                    value.pop('binding_acknowledged')
                    value.pop('binding_ack_versions')
                self.flow = PiRestarts(self.pi)  # no launcher RAM; only protected witness/proof remains
                if mutation != 'missing_ack':
                    with self.assertRaises(VqroError):
                        self.flow.finish({'reservation': reservation})
                else:
                    finished = self.flow.finish({'reservation': reservation})
                    self.assertTrue(finished['resumed'])
                    self.assertFalse(finished['bound'])
                    self.assertTrue(finished['reconnection_unconfirmed'])
        self.operational[key] = journal
        self.flow = PiRestarts(self.pi)
        finished = self.flow.finish({'reservation': reservation})
        self.assertTrue(finished['paused_restore_recovery'])
        self.assertTrue(finished['binding_acknowledged'])
        self.assertTrue(finished['bound'])
        self.assertEqual(finished['notices']['state'], 'held')
        self.assertEqual(len([1 for name, _ in self.ext.calls if name == 'fake.launch']), 1)

    def test_cancel_during_owner_authorization_compacts_the_late_positive_intent(self):
        invoke = self.ext.invoke
        owner_callback = copy.deepcopy(self.ext.caller())
        ticket = None
        def cancel_at_reply(name, args):
            answer = invoke(name, args)
            if name == 'coordination.notice.restart.prepare':
                self.assertEqual(self.flow.cancel({'ticket': ticket})['state'], 'cancelled')
                # The late cleanup has only its own verified launcher identity,
                # not the original owner's callback authority.
                self.ext.caller_record = {'actor': 'extension:pi', 'principal': 'extension:pi',
                                          'initiator': 'extension:pi'}
            return answer
        self.ext.invoke = cancel_at_reply
        for _ in range(70):
            self.ext.caller_record = copy.deepcopy(owner_callback)
            ticket = self.prepare()['ticket']
            with self.assertRaises(VqroError):
                self.flow.continuity.authorize({'ticket': ticket})
        self.assertFalse(self.flow.tickets)
        self.assertFalse(self.flow.sources)
        self.assertFalse(any(name in ('resource.invoke', 'fake.launch') for name, _ in self.ext.calls))
        self.source['state'], self.native['lifecycle'] = 'finished', 'ended'
        self.coordination = coord_fixture.CoordinationService(self.coord_ext)
        for _ in range(8):
            self.coordination.engine.lifecycle_sweep()
        intents = [row['value'] for key, row in self.coordination.engine.store.view().items()
                   if key.startswith('restart-intents/')]
        self.assertLessEqual(len(intents), 64)
        self.assertFalse(any(row['state'] == 'prepared' for row in intents))
        self.assertTrue(all('pin' not in row and 'owner_revision' not in row for row in intents))

    def test_parallel_authorization_creates_one_intent_and_cancel_reclaims_it(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        entered, release = threading.Event(), threading.Event()
        invoke = self.ext.invoke
        prepares = []
        def overlap(name, args):
            answer = invoke(name, args)
            if name == 'coordination.notice.restart.prepare':
                prepares.append(answer['intent'])
                if not entered.is_set():
                    entered.set()
                    self.assertTrue(release.wait(timeout=5))
            return answer
        self.ext.invoke = overlap
        with ThreadPoolExecutor(max_workers=1) as pool:
            for iteration in range(70):
                entered.clear()
                release.clear()
                ticket = self.prepare()['ticket']
                first = pool.submit(self.flow.continuity.authorize, {'ticket': ticket})
                try:
                    self.assertTrue(entered.wait(timeout=5))
                    with self.assertRaises(VqroError):
                        self.flow.continuity.authorize({'ticket': ticket})
                finally:
                    release.set()
                self.assertEqual(first.result(timeout=5)['state'], 'authorized')
                intent = self.flow.tickets[ticket]['continuity_intent']
                # A known completed authorization is idempotent, without a new intent.
                self.assertEqual(self.flow.continuity.authorize({'ticket': ticket})['state'], 'authorized')
                self.assertEqual(self.flow.tickets[ticket]['continuity_intent'], intent)
                self.assertEqual(len(prepares), iteration + 1)
                self.assertEqual(self.flow.cancel({'ticket': ticket})['state'], 'cancelled')
        self.assertFalse(self.flow.tickets)
        self.assertFalse(self.flow.sources)
        self.coordination = coord_fixture.CoordinationService(self.coord_ext)
        for _ in range(8):
            self.coordination.engine.lifecycle_sweep()
        intents = [row['value'] for key, row in self.coordination.engine.store.view().items()
                   if key.startswith('restart-intents/')]
        self.assertFalse(any(row['state'] == 'prepared' for row in intents))
        self.assertLessEqual(len(intents), 64)
        self.assertEqual(self.native['lifecycle'], 'live')
        self.assertFalse(any(name in ('resource.invoke', 'fake.launch') for name, _ in self.ext.calls))

    def test_acknowledged_intent_alias_loss_reuses_or_cancels_the_same_receipt(self):
        for restore_alias in (False, True):
            with self.subTest(restore_alias=restore_alias):
                self.setUp()
                ticket = self.prepare()['ticket']
                self.flow.continuity.authorize({'ticket': ticket})
                intent = self.flow.tickets[ticket].pop('continuity_intent')
                if restore_alias:
                    self.assertEqual(self.flow.continuity.authorize({'ticket': ticket})['state'], 'authorized')
                    self.assertEqual(self.flow.tickets[ticket]['continuity_intent'], intent)
                self.assertEqual(self.flow.cancel({'ticket': ticket})['state'], 'cancelled')
                rows = [row['value'] for key, row in self.coordination.engine.store.view().items()
                        if key.startswith('restart-intents/')]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['intent'], intent)
                self.assertEqual(rows[0]['state'], 'cancelled')
                self.assertFalse(any(name in ('resource.invoke', 'fake.launch') for name, _ in self.ext.calls))

    def test_uncertain_authorization_reply_cannot_create_a_second_intent(self):
        ticket = self.prepare()['ticket']
        invoke = self.ext.invoke
        intents = []
        def lose_reply(name, args):
            answer = invoke(name, args)
            if name == 'coordination.notice.restart.prepare':
                intents.append(answer['intent'])
                raise VqroError('Fixture lost prepare reply after its write.', 'indeterminate')
            return answer
        self.ext.invoke = lose_reply
        with self.assertRaises(VqroError):
            self.flow.continuity.authorize({'ticket': ticket})
        with self.assertRaises(VqroError):
            self.flow.continuity.authorize({'ticket': ticket})
        self.assertEqual(len(intents), 1)
        self.assertEqual(self.flow.cancel({'ticket': ticket})['state'], 'cancelled')
        # Unknown replies retain evidence until existing positive retirement,
        # not cancellation's absence of an acknowledged intent or a retry.
        self.assertEqual(self.coordination.engine.restart_continuity.get(intents[0], 'restart-intents/')['state'], 'prepared')
        self.source['state'], self.native['lifecycle'] = 'finished', 'ended'
        self.coordination.engine.lifecycle_sweep()
        self.assertEqual(self.coordination.engine.restart_continuity.get(intents[0], 'restart-intents/')['state'], 'cancelled')
        self.assertFalse(any(name in ('resource.invoke', 'fake.launch') for name, _ in self.ext.calls))

    def test_unreserved_intent_after_launcher_lifetime_loss_reclaims_only_on_positive_invalidation(self):
        ticket = self.prepare()['ticket']
        self.flow.continuity.authorize({'ticket': ticket})
        intent = self.flow.tickets[ticket]['continuity_intent']
        self.flow.tickets.clear()  # simulate losing the launcher's private lifetime
        self.flow.sources.clear()
        self.coordination = coord_fixture.CoordinationService(self.coord_ext)
        self.coordination.engine.lifecycle_sweep()
        self.assertEqual(self.coordination.engine.restart_continuity.get(intent, 'restart-intents/')['state'], 'prepared')
        self.ext.resources.pop('r1')
        self.ext.providers[self.source['provider']].update(connected=False, synced=False)
        self.coordination.engine.lifecycle_sweep()
        self.assertEqual(self.coordination.engine.restart_continuity.get(intent, 'restart-intents/')['state'], 'prepared')
        self.ext.resources['r1'] = self.source
        self.source['state'], self.native['lifecycle'] = 'finished', 'ended'
        self.coordination.engine.lifecycle_sweep()
        row = self.coordination.engine.store.view()['restart-intents/' + intent]['value']
        self.assertEqual(row['state'], 'cancelled')
        self.assertNotIn('pin', row)
        self.assertFalse(any(name in ('resource.invoke', 'fake.launch') for name, _ in self.ext.calls))

    def test_prior_core_unreserved_intent_compacts_without_ending_the_live_source(self):
        ticket = self.prepare()['ticket']
        self.flow.continuity.authorize({'ticket': ticket})
        intent = self.flow.tickets[ticket]['continuity_intent']
        self.coord_ext.epoch = 'later-core'
        self.coordination = coord_fixture.CoordinationService(self.coord_ext)
        self.coordination.engine.lifecycle_sweep()
        row = self.coordination.engine.store.view()['restart-intents/' + intent]['value']
        self.assertEqual(row['state'], 'cancelled')
        self.assertNotIn('pin', row)
        self.assertEqual(self.native['lifecycle'], 'live')
        self.assertFalse(any(name in ('resource.invoke', 'fake.launch') for name, _ in self.ext.calls))

    def test_normal_restart_activates_original_incoming_relation_without_new_receipt(self):
        result = self.execute(self.prepare()['ticket'])
        self.assertEqual(result['state'],'restarted')
        self.assertEqual(result['notices']['state'],'active')
        self.assertEqual(self.coordination.engine.launch_notices.get(self.receipt),self.original_receipt)
        current = self.coordination.engine.launch_notices.effective(self.receipt)
        self.assertEqual(current['child']['id'],'r2')
        self.assertEqual(current['launcher']['agent']['id'],'r3')
        self.assertEqual(sum(k.startswith('launch-receipts/') for k in self.coordination.engine.store.view()),1)

    def test_missing_immediate_witness_reports_partial_native_success_and_never_recreates_it(self):
        self.skip_witness = True
        result = self.execute(self.prepare()['ticket'])
        self.assertEqual(result['state'],'failed')
        self.assertTrue(result['resumed'])
        self.assertTrue(result['bound'])
        self.assertEqual(result['notices']['state'],'unconfirmed')
        self.assertEqual(self.coordination.engine.launch_notices.get(self.receipt),self.original_receipt)
        finished = self.flow.finish({'host':'new-host'})
        self.assertEqual(finished['state'],'failed')
        self.assertEqual(sum(name == 'fake.launch' for name,_ in self.ext.calls),1)
        self.assertFalse(any(k.startswith('launch-lineage/') for k in self.coordination.engine.store.view()))

    def test_uncertain_binding_is_not_dispatched_again_by_either_finish_or_fresh_launcher(self):
        for route in ('host', 'reservation', 'fresh-reservation'):
            with self.subTest(route=route):
                self.setUp()
                apply, invoke = self.ext.apply, self.ext.invoke
                attempts = []
                def lost_attest(name, args):
                    answer = invoke(name, args)
                    if name == 'coordination.notice.restart.attest':
                        raise VqroError('active lineage reply lost', 'indeterminate')
                    return answer
                def lost_binding(ops, note, **kwargs):
                    if note == 'pi: exact-session restart in all agent panes':
                        attempts.append(copy.deepcopy(ops))
                        if len(attempts) == 1:
                            raise VqroError('binding outcome unknown', 'timeout')
                    return apply(ops, note, **kwargs)
                self.ext.invoke, self.ext.apply = lost_attest, lost_binding
                first = self.execute(self.prepare()['ticket'])
                self.assertTrue(first['binding_attempted'])
                self.assertFalse(first['bound'])
                if route == 'fresh-reservation':
                    self.flow = PiRestarts(self.pi)
                # Final cards no longer offer Finish after an uncertain write;
                # explicit observation uses the known host/reservation metadata.
                selected = ({'host':first['host']} if route == 'host'
                            else {'reservation':first['notices']['reservation']})
                self.flow.finish(selected)
                self.assertEqual(len(attempts), 1)
                self.assertEqual(self.ext.value('view/pane')['resource'], 'r1')
                self.assertEqual(sum(name == 'fake.launch' for name, _ in self.ext.calls), 1)

    def test_lost_presentation_claim_reply_never_dispatches_the_binding(self):
        call, apply = self.ext.call, self.ext.apply
        attempts = []
        def lose_claim(method, args):
            answer = call(method, args)
            if method == 'operational.apply' and args.get('note') == 'pi: claim exact restart presentation dispatch':
                raise VqroError('presentation claim reply lost', 'timeout')
            return answer
        def binding(ops, note, **kwargs):
            if note == 'pi: exact-session restart in all agent panes':
                attempts.append(copy.deepcopy(ops))
            return apply(ops, note, **kwargs)
        self.ext.call, self.ext.apply = lose_claim, binding
        first = self.execute(self.prepare()['ticket'])
        self.assertEqual(len(attempts), 0)
        self.flow = PiRestarts(self.pi)
        self.flow.finish({'reservation':first['notices']['reservation']})
        self.assertEqual(len(attempts), 0)
        self.assertEqual(self.ext.value('view/pane')['resource'], 'r1')
        self.assertEqual(sum(name == 'fake.launch' for name, _ in self.ext.calls), 1)

    def test_lost_claim_final_card_opens_running_agent_without_dispatch_on_both_finish_routes(self):
        from agent_restart import AgentRestarts
        for route in ('host', 'fresh-reservation'):
            with self.subTest(route=route):
                self.setUp()
                call, apply = self.ext.call, self.ext.apply
                bindings = []
                lost = False
                def lose_claim(method, args):
                    nonlocal lost
                    answer = call(method, args)
                    if method == 'operational.apply' and args.get('note') == 'pi: claim exact restart presentation dispatch' and not lost:
                        lost = True
                        raise VqroError('claim committed; reply lost', 'timeout')
                    return answer
                def bind(ops, note, **kwargs):
                    if note == 'pi: exact-session restart in all agent panes':
                        bindings.append(copy.deepcopy(ops))
                    return apply(ops, note, **kwargs)
                self.ext.call, self.ext.apply = lose_claim, bind
                first = self.execute(self.prepare()['ticket'])
                self.assertEqual(first['state'], 'restarted')
                self.assertTrue(first['reconnection_unconfirmed'])
                self.assertFalse(first['bound'])
                if route == 'fresh-reservation':
                    self.flow = PiRestarts(self.pi)
                result = self.flow.finish({'host':first['host']} if route == 'host'
                    else {'reservation':first['notices']['reservation']})
                self.assertEqual(result['state'], 'restarted')
                self.assertTrue(result['reconnection_unconfirmed'])
                self.assertEqual(result['running_agent'], 'r2')
                self.assertFalse(result['bound'])
                self.assertEqual(bindings, [])
                self.assertEqual(sum(name == 'fake.launch' for name, _ in self.ext.calls), 1)
                agents = AgentRestarts(self.ext, asynchronous=False)
                row = dict(result, label='r1', inbox={})
                agents.jobs['claim-job'] = {'job':'claim-job','state':'confirmed',
                    'owner':copy.deepcopy(self.ext.entries['doc/principals/owner']),'agents':[row]}
                card = agents.pending_panel('r1')
                visible = ' '.join(item.get('text', '') for item in card['items'])
                self.assertIn('running', visible)
                self.assertIn('unconfirmed', visible)
                self.assertNotIn('failed', visible)
                self.assertNotIn('claim', visible)  # internal job ids may occur in collapsed control args
                self.assertFalse(next(item for item in card['items'] if item.get('text') == 'Details')['expanded'])
                actions = [item for item in card['items'] if item.get('command')]
                self.assertEqual(actions, [{'text':'Open running agent','command':'agents.show','args':{'resource':'r2'}}])
                agents.publish('claim-job')
                self.assertNotIn('failed', str(self.ext.live['agents-restart-report']))
                agents.publish_details('claim-job')
                self.assertIn('claim', str(self.ext.live['agents-restart-details']))

    def test_committed_binding_host_finish_reads_back_without_another_write(self):
        apply = self.ext.apply
        bindings = []
        def lose_binding(ops, note, **kwargs):
            answer = apply(ops, note, **kwargs)
            if note == 'pi: exact-session restart in all agent panes':
                bindings.append(copy.deepcopy(ops))
                raise VqroError('binding committed; reply lost', 'timeout')
            return answer
        self.ext.apply = lose_binding
        first = self.execute(self.prepare()['ticket'])
        self.assertTrue(first['bound'])
        self.assertEqual(first['state'], 'restarted')
        self.assertFalse(first.get('reconnection_unconfirmed'))
        with self.assertRaises(VqroError):
            self.flow.finish({'host':first['host']})
        self.flow = PiRestarts(self.pi)
        finished = self.flow.finish({'reservation':first['notices']['reservation']})
        self.assertTrue(finished['bound'])
        self.assertEqual(len(bindings), 1)
        self.assertEqual(sum(name == 'fake.launch' for name, _ in self.ext.calls), 1)

    def test_busy_reservation_finish_keeps_ui_recovery_until_idle(self):
        from agent_restart import AgentRestarts
        self.delayed = True
        first = self.execute(self.prepare()['ticket'])
        agents = AgentRestarts(self.ext, asynchronous=False)
        row = dict(first, view='pane', label='r1', inbox={'source':'r1'})
        agents.jobs['busy-job'] = {'job':'busy-job','state':'confirmed',
            'owner':copy.deepcopy(self.ext.entries['doc/principals/owner']),'agents':[row]}
        call = self.ext.call
        def finish(method, args):
            if method == 'command.invoke' and args['name'] == 'pi.restart.finish':
                return self.flow.finish(args['args'])
            return call(method, args)
        self.ext.call = finish
        self.ext.resources['r2']['data']['agent']['state'] = 'running'
        agents.finish({'job':'busy-job','resource':'r1'})
        self.assertEqual(row['state'], 'pending')
        self.assertTrue(row.get('finish_host') or row.get('finish_reservation'))
        self.ext.resources['r2']['data']['agent']['state'] = 'idle'
        agents.finish({'job':'busy-job','resource':'r1'})
        self.assertTrue(row['bound'])
        self.assertEqual(sum(name == 'fake.launch' for name, _ in self.ext.calls), 1)

    def test_rejected_stop_cancels_exact_hold_without_changing_original_relation(self):
        original = self.ext.call
        def refused(method,args):
            if method == 'resource.invoke': raise VqroError('native busy','busy',data={'outcome':'rejected'})
            return original(method,args)
        self.ext.call = refused
        result = self.execute(self.prepare()['ticket'])
        self.assertFalse(result['stop_requested'])
        self.assertEqual(result['notices']['state'],'cancelled')
        self.assertEqual(self.coordination.engine.launch_notices.get(self.receipt),self.original_receipt)
        self.assertEqual(self.native['lifecycle'],'live')

    def test_fresh_owner_can_finish_known_no_effect_cleanup_after_callback_loss(self):
        invoke, call = self.ext.invoke, self.ext.call
        lost = True
        def unavailable(name,args):
            if lost and name == 'coordination.notice.restart.cancel':
                raise VqroError('cleanup callback expired','timeout')
            return invoke(name,args)
        def refused(method,args):
            if method == 'resource.invoke': raise VqroError('native busy','busy',data={'outcome':'rejected'})
            return call(method,args)
        self.ext.invoke, self.ext.call = unavailable, refused
        result = self.execute(self.prepare()['ticket'])
        self.assertFalse(result['stop_requested'])
        self.assertEqual(result['notices']['state'],'unconfirmed')
        lost = False
        self.flow = PiRestarts(self.pi)
        finished = self.flow.finish({'reservation':result['notices']['reservation']})
        self.assertEqual(finished['notices']['state'],'cancelled')
        self.assertFalse(finished['stop_requested'])
        self.assertEqual(self.native['lifecycle'],'live')
        self.assertEqual(self.coordination.engine.launch_notices.get(self.receipt),self.original_receipt)
        self.assertFalse(any(name == 'fake.launch' for name,_ in self.ext.calls))

    def test_recovery_rechecks_protected_model_and_does_not_attest_a_mismatched_runtime(self):
        self.delayed, self.wrong_readback = True, True
        result = self.execute(self.prepare()['ticket'])
        self.flow = PiRestarts(self.pi)
        finished = self.flow.finish({'reservation':result['notices']['reservation']})
        self.assertEqual(finished['state'],'failed')
        self.assertFalse(finished['resumed'])
        self.assertFalse(any(k.startswith('launch-lineage/') for k in self.coordination.engine.store.view()))
        self.assertEqual(sum(name == 'fake.launch' for name,_ in self.ext.calls),1)

    def test_recovery_does_not_clobber_a_newer_human_pane_binding(self):
        self.delayed = True
        result = self.execute(self.prepare()['ticket'])
        self.ext.entries['view/pane'] = {'version':6,'value':{'kind':'panel','owner':'agents','resource':'r3'}}
        self.flow = PiRestarts(self.pi)
        finished = self.flow.finish({'reservation':result['notices']['reservation']})
        self.assertEqual(finished['state'],'restarted')
        self.assertTrue(finished['reconnection_unconfirmed'])
        self.assertFalse(finished['bound'])
        self.assertEqual(finished['notices']['state'],'active')
        self.assertEqual(self.ext.entries['view/pane']['value']['resource'],'r3')
        self.assertEqual(sum(name == 'fake.launch' for name,_ in self.ext.calls),1)

    def test_post_witness_launcher_restart_finishes_readback_and_lineage_without_spawn_replay(self):
        self.delayed = True
        result = self.execute(self.prepare()['ticket'])
        reservation = result['notices']['reservation']
        self.flow = PiRestarts(self.pi)  # launcher RAM and pending callback are gone
        finished = self.flow.finish({'reservation':reservation})
        self.assertEqual(finished['state'],'restarted')
        self.assertTrue(finished['bound'])
        self.assertEqual(finished['notices']['state'],'active')
        self.assertEqual(self.coordination.engine.launch_notices.get(self.receipt),self.original_receipt)
        self.assertEqual(sum(name == 'fake.launch' for name,_ in self.ext.calls),1)


if __name__ == '__main__': unittest.main()
