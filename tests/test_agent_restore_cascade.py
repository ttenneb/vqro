"""Restore policy against the actual coordination engine, with synthetic endpoints only."""
import copy
import unittest
from test_coordination_engine import open_gates
import test_coordination_engine as fixtures
from test_coordination_policy import entry, grant
from test_agent_restore import Fake, MemoryAttempts
from agent_restore import Restore, PREFIX, MEMBERS, RESTORE_PRINCIPAL
from coordination_policy import GRANTS, PolicyError
from vqro_ext import VqroError


class Cascade(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.EngineTests(); self.f.setUp()
        self.ext = Fake(); self.ext.entries = self.f.config; self.ext.resources = self.f.resources
        self.attempts = MemoryAttempts(); self.restore = Restore(self.ext, self.attempts, asynchronous=False)
        self.calls = []
        self.f.engine.config_apply = lambda ops, ctx: self.ext.apply(ops, 'coord: configuration')
        self.ext.invoke = self.invoke
        for n, parent in ((1,None),(2,'r1'),(3,'r2'),(4,'r1')):
            self.ext.entries[MEMBERS + 'r'+str(n)] = entry({'project':'p', 'reports_to':parent})
            self.ext.entries[GRANTS + 'rekey'+str(n)] = entry(grant(RESTORE_PRINCIPAL, ['membership.rekey'], 'agent:r'+str(n)))
            self.ext.entries[GRANTS + 'pause'+str(n)] = entry(grant(RESTORE_PRINCIPAL, ['pause'], 'agent:r1'+str(n)))
        self.attempts.put('pass', {'epoch':self.ext.epoch, 'views':['v'+str(n) for n in range(1,5)],
                                 'sources':{'v'+str(n):'r'+str(n) for n in range(1,5)}})
        self.ext.actor = RESTORE_PRINCIPAL

    def invoke(self, name, args):
        self.calls.append((name, copy.deepcopy(args)))
        ctx = {'principal':self.ext.actor, 'actor':self.ext.actor, 'author':'test', 'kind':'extension'}
        try:
            if name == 'coord.inbox.window': return self.f.engine.window()
            if name == 'coord.status': return {'state':'ready', 'configuration':self.f.engine.configuration_status()}
            if name == 'coord.membership.set': return self.f.engine.config_action('membership', args, ctx)
            if name == 'coord.grants': return self.f.engine.config_action('grants', args, ctx)
            if name == 'coord.scope':
                if args['action'] == 'inspect': return self.f.engine.scope_preview(args['scope'])
                if args['action'] == 'result': return self.f.engine.scope_result(args['receipt'], args.get('page'))
                return self.f.engine.scope(args, ctx)
            if name == 'agents.bind':
                key = 'view/' + args['view']; value = copy.deepcopy(self.ext.value(key))
                value.update(resource=args['resource'], publication_paused=False, agent_notice=args['notice_items'])
                return self.ext.apply([{'op':'set', 'key':key, 'value':value, 'expect':args['expect']}], 'bind')
        except PolicyError as error:
            raise VqroError(str(error), error.kind) from error
        raise AssertionError(name)

    def restored(self, n, terminal=False):
        source, target, view = 'r'+str(n), 'r1'+str(n), 'v'+str(n)
        resource = dict(fixtures.resource(target), state='live')
        resource['data']['agent']['session'] = {'id':'session-'+str(n)}
        self.ext.resources[target] = resource
        record = {'resource':target, 'session':{'id':'session-'+str(n)}, 'account_unknown':False}
        if terminal:
            resource.update(kind='terminal', principal='p:terminal-' + str(n))
            record.update(runtime='tier1-pi', principal=resource['principal'])
            self.ext.entries['doc/agents/terminals/' + target] = entry({'session': record['session'],
                'pull': {'points': {'idle': {'precision': 'exact'}}, 'insert': 'context', 'evidence': 'none'}})
        self.ext.entries[PREFIX + view] = entry(record)
        self.ext.entries['view/' + view] = entry({'kind':'terminal', 'resource':target} if terminal else
                                                {'kind':'panel', 'owner':'agents', 'resource':target})
        pause = self.restore.pause_resource(target)
        self.attempts.put(view, {'epoch':self.ext.epoch, 'resource':target, 'source':source,
                                 'pause_receipt':pause.get('receipt'), 'state':'resumed', 'reason':'restart'})
        self.restore.remember_restore(view, {'resource':source}, record, pause)

    def unpause(self, n):
        self.ext.actor = 'p:owner'
        return self.restore.unpause({'view':'v'+str(n)})

    def test_each_selected_terminal_gets_receive_under_owner_proof_before_cascade_opens(self):
        for terminal_root in (False, True):
            for order in ((1, 2), (2, 1)):
                with self.subTest(terminal_root=terminal_root, order=order):
                    self.setUp()
                    for n in order:
                        self.restored(n, terminal=n == 2 or terminal_root)
                    self.assertEqual(self.ext.value(MEMBERS + 'r12')['reports_to'], 'r11')
                    result = self.unpause(1)
                    self.assertEqual(set(result['targets']), {'r11', 'r12'})
                    expected = (1, 2) if terminal_root else (2,)
                    for n in expected:
                        self.assertEqual(self.ext.value(GRANTS + 'tier1-r1' + str(n)), {
                            'who': 'p:terminal-' + str(n), 'on': 'agent:r1' + str(n), 'can': ['receive']})
                        self.assertEqual(self.attempts.get('v' + str(n))['state'], 'unpaused')
                    self.assertEqual(open_gates(self.f.engine), {'r11', 'r12'})
                    self.assertFalse(self.f.ledger)

    def test_terminal_receive_refusal_skips_child_without_opening_its_gate(self):
        self.restored(1); self.restored(2, terminal=True)
        original = self.ext.invoke

        def refused(name, args):
            if name == 'coord.grants':
                raise VqroError('receive grant refused', 'no_grant')
            return original(name, args)

        self.ext.invoke = refused
        result = self.unpause(1)
        self.assertEqual(open_gates(self.f.engine), {'r11'})
        self.assertEqual(self.attempts.get('v2')['state'], 'resumed')
        self.assertIn('receive grant unconfirmed', next(row['reason'] for row in result['members'] if row['agent'] == 'r12'))

    def test_newer_terminal_child_pause_gets_neither_receive_nor_resume(self):
        self.restored(1); self.restored(2, terminal=True)
        self.ext.actor = 'p:owner'
        self.invoke('coord.scope', {'op': self.f.op(), 'scope': 'agent:r12', 'action': 'pause', 'reason': 'review',
                    'expect': self.f.engine.scope_preview('agent:r12')['expect']})
        self.unpause(1)
        self.assertIsNone(self.ext.value(GRANTS + 'tier1-r12'))
        self.assertEqual(open_gates(self.f.engine), {'r11'})

    def test_parent_first_and_child_first_produce_same_subtree(self):
        for order in ((1,2,3,4),(3,4,2,1)):
            with self.subTest(order=order):
                self.setUp()
                for n in order: self.restored(n)
                self.ext.resources['r14']['data']['agent']['launched_by'] = 'r12'
                self.assertFalse(open_gates(self.f.engine))
                result = self.unpause(2)
                self.assertEqual(result['targets'], ['r12','r13'])
                self.assertEqual(open_gates(self.f.engine), {'r12','r13'})
                self.assertFalse(self.f.ledger)

    def test_finished_available_prior_root_cannot_poison_an_independent_rekey(self):
        self.ext.entries[MEMBERS+'r2']['value']['reports_to'] = None
        self.restored(1)
        prior_row = copy.deepcopy(self.ext.entries[MEMBERS+'r11'])
        prior_custody = copy.deepcopy(self.ext.entries[MEMBERS+'r1'])
        self.ext.resources['r11'].update(state='finished', available=True)
        self.restored(2)
        self.assertTrue(self.restore.restored_claims()['r12']['linked'])
        self.assertIsNone(self.ext.value(MEMBERS+'r12')['reports_to'])
        self.assertEqual(self.ext.entries[MEMBERS+'r11'], prior_row)
        self.assertEqual(self.ext.entries[MEMBERS+'r1'], prior_custody)
        requests = [args for name,args in self.calls if name=='coord.membership.set'
                    and any(move['from']=='r2' for move in args['moves'])]
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]['references'], [])
        del self.ext.resources['r11']
        self.restore.rekey_memberships()
        requests_after = [args for name,args in self.calls if name=='coord.membership.set'
                          and any(move['from']=='r2' for move in args['moves'])]
        self.assertEqual(requests_after, requests)
        self.assertTrue(self.restore.restored_claims()['r12']['linked'])
        self.assertFalse(open_gates(self.f.engine))
        self.assertFalse(self.f.ledger)

    def test_newer_human_child_pause_is_not_overridden(self):
        for n in (1,2,3,4): self.restored(n)
        self.ext.actor = 'p:owner'
        self.invoke('coord.scope', {'op':self.f.op(), 'scope':'agent:r12', 'action':'pause', 'reason':'human review',
            'expect':self.f.engine.scope_preview('agent:r12')['expect']})
        result = self.unpause(1)
        self.assertEqual(open_gates(self.f.engine), {'r11','r13','r14'})
        self.assertIn('human review', next(row['reason'] for row in result['members'] if row['agent']=='r12'))

    def test_same_core_coordinator_restart_preserves_later_closed_pause_provenance(self):
        for principal, reason in (('p:owner','human review'), (RESTORE_PRINCIPAL,'restart')):
            with self.subTest(principal=principal, reason=reason):
                self.setUp()
                for n in (1,2,4): self.restored(n)
                self.ext.actor = 'p:owner'
                self.invoke('coord.scope', {'op':self.f.op(), 'scope':'agent:r14', 'action':'resume',
                    'expect':self.f.engine.scope_preview('agent:r14')['expect']})
                self.ext.actor = principal
                paused = self.invoke('coord.scope', {'op':self.f.op(), 'scope':'agent:r12', 'action':'pause', 'reason':reason,
                    'expect':self.f.engine.scope_preview('agent:r12')['expect']})
                self.assertEqual(open_gates(self.f.engine), {'r14'})
                previous_epoch = self.f.engine.control_epoch
                observed = []
                for _ in range(2):
                    self.f.engine = self.f.make_engine()
                    self.assertNotEqual(self.f.engine.control_epoch, previous_epoch)
                    previous_epoch = self.f.engine.control_epoch
                    self.assertFalse(open_gates(self.f.engine))
                    gate = self.f.engine.scope_preview('agent:r12')['gates']['r12']
                    observed.append(gate)
                result = self.unpause(1)
                self.assertEqual(open_gates(self.f.engine), {'r11','r14'})
                for gate in observed:
                    self.assertFalse(gate['open'])
                    self.assertEqual((gate['reason'],gate['receipt']), (reason,paused['receipt']))
                self.assertIn('later pause: '+reason, next(row['reason'] for row in result['members'] if row['agent']=='r12'))
                self.assertFalse(self.f.ledger)

    def test_same_reason_but_new_pause_receipt_is_preserved(self):
        self.restored(1); self.restored(2)
        self.invoke('coord.scope', {'op':self.f.op(), 'scope':'agent:r12', 'action':'pause', 'reason':'restart',
            'expect':self.f.engine.scope_preview('agent:r12')['expect']})
        result = self.unpause(1)
        self.assertEqual(open_gates(self.f.engine), {'r11'})
        self.assertIn('later pause', next(row['reason'] for row in result['members'] if row['agent']=='r12'))

    def test_public_record_cannot_reauthorize_a_switched_native_session(self):
        self.restored(1)
        self.ext.resources['r11']['data']['agent']['session'] = {'id':'other-session'}
        self.ext.entries[PREFIX+'v1']['value']['session'] = {'id':'other-session'}
        result = self.unpause(1)
        self.assertFalse(open_gates(self.f.engine))
        self.assertEqual(result['selected'], 0)
        self.assertIn('session changed', result['members'][0]['reason'])

    def test_child_publication_suspension_is_not_overridden(self):
        self.restored(1); self.restored(2)
        self.ext.entries['view/v2']['version'] += 1
        self.ext.entries['view/v2']['value'].update(publication_paused=True)
        result = self.unpause(1)
        self.assertEqual(open_gates(self.f.engine), {'r11'})
        self.assertEqual(self.ext.value('view/v2')['resource'], 'r12')
        self.assertTrue(self.ext.value('view/v2')['publication_paused'])
        self.assertIn('publication suspended', next(row['reason'] for row in result['members'] if row['agent']=='r12'))

    def test_initial_pause_preserves_an_existing_human_pause(self):
        self.restored(1)
        self.ext.actor = 'p:owner'
        human = self.invoke('coord.scope', {'op':self.f.op(), 'scope':'agent:r11', 'action':'pause', 'reason':'review',
            'expect':self.f.engine.scope_preview('agent:r11')['expect']})
        self.ext.actor = RESTORE_PRINCIPAL
        result = self.restore.pause_resource('r11')
        self.assertEqual(result['state'], 'preserved')
        self.assertEqual(self.f.engine.scope_preview('agent:r11')['gates']['r11']['receipt'], human['receipt'])

    def test_missing_rekey_grant_keeps_individual_unpause(self):
        self.ext.entries.pop(GRANTS + 'rekey1')
        self.restored(1); self.restored(2)
        result = self.unpause(1)
        self.assertEqual(result['targets'], ['r11'])
        self.assertEqual(open_gates(self.f.engine), {'r11'})
        self.assertIn(MEMBERS + 'r1', self.ext.entries)
        self.assertNotIn(MEMBERS + 'r11', self.ext.entries)

    def test_failed_report_stays_old_and_is_reported(self):
        self.restored(1); self.restored(2)
        self.attempts.put('v3', {'epoch':self.ext.epoch, 'source':'r3', 'reason':'native resume unavailable'})
        result = self.unpause(1)
        self.assertEqual(open_gates(self.f.engine), {'r11','r12'})
        self.assertEqual(self.ext.value(MEMBERS+'r3')['reports_to'], 'r2')
        self.assertIn('native resume unavailable', next(row['reason'] for row in result['members'] if row['agent']=='r3'))

    def test_unknown_pair_is_not_resent_in_a_growing_batch(self):
        original = self.ext.invoke
        requests = []
        def uncertain(name, args):
            if name == 'coord.membership.set':
                requests.append(copy.deepcopy(args['moves']))
                if len(requests) == 1:
                    raise VqroError('uncertain membership reply', 'timeout')
            return original(name, args)
        self.ext.invoke = uncertain
        self.restored(1); self.restored(2)
        self.assertEqual(requests, [[{'from':'r1','to':'r11'}], [{'from':'r2','to':'r12'}]])
        self.assertNotIn(MEMBERS+'r11', self.ext.entries)
        self.assertFalse(open_gates(self.f.engine))

    def test_publicly_removed_mapping_is_not_recreated_by_a_later_restore(self):
        self.restored(1)
        self.ext.entries.pop(MEMBERS+'r11')
        self.restored(2)
        self.assertNotIn(MEMBERS+'r11', self.ext.entries)
        self.assertFalse(self.restore.restored_claims()['r11']['linked'])
        moves = [move for name,args in self.calls if name=='coord.membership.set' for move in args['moves']]
        self.assertEqual(sum(move['from']=='r1' for move in moves), 1)

    def test_accepted_parent_scope_preserves_later_child_publication_suspension(self):
        self.restored(1); self.restored(2)
        original = self.ext.invoke
        def suspend(name, args):
            result = original(name, args)
            if name == 'coord.scope' and args.get('action') == 'resume':
                self.ext.entries['view/v2']['version'] += 1
                self.ext.entries['view/v2']['value']['publication_paused'] = True
            return result
        self.ext.invoke = suspend
        self.unpause(1)
        self.assertEqual(open_gates(self.f.engine), {'r11','r12'})
        self.assertEqual(self.ext.value('view/v2')['resource'], 'r12')
        self.assertTrue(self.ext.value('view/v2')['publication_paused'])

    def test_extension_restart_inspects_committed_rekey_without_repeat(self):
        self.restored(2)
        state = self.attempts.get('membership'); state['entries']['r12']['linked'] = False
        state['last']['state'] = 'unknown'; self.attempts.put('membership', state)
        before = sum(name=='coord.membership.set' for name,args in self.calls)
        restarted = Restore(self.ext, self.attempts, asynchronous=False)
        restarted.rekey_memberships()
        self.assertEqual(sum(name=='coord.membership.set' for name,args in self.calls), before)
        self.assertTrue(restarted.restored_claims()['r12']['linked'])
        self.assertFalse(open_gates(self.f.engine))
