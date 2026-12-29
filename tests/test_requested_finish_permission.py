"""A2: requested typed-finish authority never opens the parent's general gate."""
import copy
import unittest
from test_coordination_engine import open_gates
from unittest import mock
import test_coordination_launch_notices as fixture


class RequestedFinishPermission(unittest.TestCase):
    def setUp(self):
        self.base = fixture.LaunchNoticeTests()
        self.base.setUp()
        self.engine = self.base.service.engine
        self.wakes = []
        self.engine.wake = lambda agent,count:self.wakes.append((agent,count))

    def requested(self, witness=None):
        witness = witness or self.base.command('notice.parent',{})
        return self.base.launch(requested_finish={key:copy.deepcopy(witness[key]) for key in ('parent','pin')})

    def notice(self, registered):
        receipt = registered['receipt']
        arm = self.base.arm(receipt)['arm']
        self.base.native(1)
        return self.base.settled(receipt,arm,1)

    def pause(self):
        preview = self.engine.scope_preview('agent:r1')
        return self.base.command('scope',self.base.fresh(action='pause',scope='agent:r1',expect=preview['expect'],
            reason='default_closed'),'p:owner')  # free text cannot impersonate default policy

    def effects(self):
        return [args for method,args in self.base.ext.vqro.calls if method=='resource.invoke']

    def test_requested_canonical_rpc_delivers_without_opening_general_gate(self):
        registered = self.requested()
        self.assertEqual(registered['notice_permission']['state'],'eligible')
        sent = self.notice(registered)
        record = self.engine.get(sent['delivery'])
        self.assertIsNone(self.engine._eligibility(record,self.engine.policy()))
        self.assertTrue(self.wakes)
        self.engine.dispatch_one('r1')
        self.assertEqual(len(self.effects()),1)
        self.assertEqual(self.effects()[0]['resource'],'r1')
        self.assertFalse(open_gates(self.engine))
        self.assertFalse(self.engine.scope_preview('agent:r1')['gates']['r1']['open'])
        self.assertFalse(any(key.startswith('doc/agents/grants/') for key in self.base.ext.entries))

    def test_omitted_request_keeps_phase_a_notice_held(self):
        self.notice(self.base.launch())
        self.engine.dispatch_one('r1')
        self.assertFalse(self.effects())
        self.assertFalse(self.wakes)

    def test_explicit_pause_before_creation_wins_even_with_default_reason_text(self):
        self.pause()
        registered = self.requested()
        self.assertEqual(registered['notice_permission']['state'],'blocked')
        self.notice(registered)
        self.engine.dispatch_one('r1')
        self.assertFalse(self.effects())

    def test_explicit_pause_after_creation_prevents_native_submission(self):
        self.notice(self.requested())
        self.pause()
        self.engine.dispatch_one('r1')
        self.assertFalse(self.effects())

    def test_missing_permit_is_not_proof_of_default_pause(self):
        self.engine._close_admission(['r1'])
        registered = self.requested()
        self.assertEqual(registered['notice_permission']['state'],'blocked')
        self.notice(registered)
        self.engine.dispatch_one('r1')
        self.assertFalse(self.effects())

    def test_unknown_control_is_not_treated_as_default_closed(self):
        get = self.engine.store.get
        with mock.patch.object(self.engine.store,'get',side_effect=lambda key:None if key=='control' else get(key)):
            registered = self.requested()
        self.assertEqual(registered['notice_permission']['state'],'blocked')
        self.notice(registered)
        self.engine.dispatch_one('r1')
        self.assertFalse(self.effects())

    def test_prepared_parent_pin_cannot_be_substituted(self):
        witness = self.base.command('notice.parent',{})
        witness['pin']['session'] = 'replacement'
        with self.assertRaises(fixture.fixture.PolicyError): self.requested(witness)

    def test_initial_dependency_publication_and_normal_settlement_do_not_revoke(self):
        sent = self.notice(self.requested())
        self.base.service.on_event('view.content',{'view':'agents.restart.admission',
            'content':{'instance':'first-known','revision':0}})
        self.base.service.on_event('extension',{'name':'agents','state':{'status':'running'}})
        record = self.engine.get(sent['delivery'])
        self.assertIsNone(self.engine._eligibility(record,self.engine.policy()))
        self.base.ext.resources['r2']['data']['agent']['state'] = 'unknown'  # metadata, NOT endpoint departure
        self.engine.launch_notices.sweep()
        self.assertIsNone(self.engine._eligibility(record,self.engine.policy()))

    def test_second_live_parent_is_not_the_original_initiator_parent(self):
        from coordination_launch_notices import binding, pin
        resources = self.base.ext.resources
        resources['r3'] = fixture.endpoint('r3','p:third','r13')
        resources['r13'] = dict(resources['r11'],id='r13',principal='p:third',incarnation='host-r13')
        other = binding(resources,'r3')
        with self.assertRaises(fixture.fixture.PolicyError):
            self.requested({'parent':other,'pin':pin(resources,other,self.engine.core_epoch)})
        sent = self.notice(self.requested())
        changed = self.engine.get(sent['delivery'])
        changed['to'].update(agent='r3',incarnation='i-r3',session='session-r3')
        self.assertFalse(self.engine._rpc_admitted(changed))
        self.assertFalse(self.effects())

    def test_raw_foreign_and_malformed_requests_cannot_create_permission(self):
        witness = self.base.command('notice.parent',{})
        request = {key:witness[key] for key in ('parent','pin')}
        for principal,author in (('p:child','client:boot:child'),('p:other','client:boot:other'),('p:owner','client:owner')):
            with self.subTest(principal=principal), self.assertRaises(fixture.fixture.PolicyError):
                self.base.command('notice.launch',self.base.fresh(child='r2',spawn='r10',effect='e:spawn',requested_finish=request),principal,author)
        for value in (True,None,{'parent':witness['parent']},dict(request,untrusted=True)):
            with self.subTest(value=value), self.assertRaises(fixture.fixture.PolicyError):
                self.base.launch(requested_finish=value)
        self.assertFalse(self.engine.launch_notices.requested_pairs)

    def test_other_verified_launcher_is_not_pi_new_consent(self):
        self.base.clients.append({'actual_author':'client:codex','actor':'extension:codex','author':'ext:codex'})
        witness = self.base.command('notice.parent',{})
        args = self.base.fresh(child='r2',spawn='r10',effect='e:spawn',requested_finish={key:witness[key] for key in ('parent','pin')})
        with self.assertRaises(fixture.fixture.PolicyError):
            self.base.service.handle('command.invoke',{'name':'coordination.notice.launch','args':args,
                'principal':'p:lead','actor':'extension:codex','initiator':'p:lead','author':'client:codex','caller':'client:codex'})
        self.assertFalse(self.engine.launch_notices.requested_pairs)

    def test_forged_content_cannot_use_the_pair_gate(self):
        sent = self.notice(self.requested())
        record = self.engine.get(sent['delivery'])
        record['content'] = [{'type':'text','text':'unrelated task'}]
        self.assertIsNotNone(self.engine._eligibility(record,self.engine.policy()))
        self.assertFalse(self.effects())


if __name__=='__main__': unittest.main()
