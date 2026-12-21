"""One physical-source fence across native restart producers; no live effects."""
import copy
import unittest
from unittest.mock import patch
import test_pi_restart as ordinary
import test_pi_resume_consumption as error_resume
from agent_restart_watch import identity
from pi_restart import PiRestarts
from accounts_pi import PiCutover
from vqro_ext import VqroError


class PhysicalFence(unittest.TestCase):
    def ordinary(self):
        case = ordinary.Restart()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_source_claim_is_acknowledged_before_notice_authorization(self):
        case = self.ordinary()
        ticket = case.prepare()['ticket']
        invoke = case.ext.invoke
        def checked(name, args):
            if name == 'coordination.notice.restart.prepare':
                entry = case.operational.get(case.flow.attempt_key(identity(case.source)))
                self.assertIsNotNone(entry, 'physical source must already be fenced')
                self.assertEqual(entry['value']['state'], 'claimed')
                self.assertEqual(entry['value']['ticket'], ticket)
            return invoke(name, args)
        case.ext.invoke = checked
        case.flow.continuity.authorize({'ticket': ticket})

    def test_lost_source_claim_ack_never_authorizes_notices_or_dispatches(self):
        case = self.ordinary()
        ticket = case.prepare()['ticket']
        call = case.ext.call
        def lost(method, args):
            answer = call(method, args)
            if method == 'operational.apply':
                raise VqroError('source claim reply lost', 'indeterminate')
            return answer
        case.ext.call = lost
        with self.assertRaises(VqroError):
            case.flow.continuity.authorize({'ticket': ticket})
        self.assertEqual(case.continuity_records, {})
        self.assertFalse(any(name in ('resource.invoke', 'fake.launch') for name, _ in case.ext.calls))
        case.ext.call = call
        with self.assertRaises(VqroError):
            case.flow.continuity.authorize({'ticket': ticket})

    def test_acknowledged_cancel_releases_only_the_undispatched_claim(self):
        case = self.ordinary()
        ticket = case.prepare()['ticket']
        case.flow.continuity.authorize({'ticket': ticket})
        self.assertEqual(case.flow.cancel({'ticket': ticket})['state'], 'cancelled')
        another = case.prepare()['ticket']
        case.flow.continuity.authorize({'ticket': another})
        self.assertFalse(any(name == 'resource.invoke' for name, _ in case.ext.calls))

    def test_error_claim_blocks_ordinary_notice_authorization(self):
        case = self.ordinary()
        case.flow.physical.claim({'source':identity(case.source), 'ticket':'account:protected',
                                  'purpose':'error_account', 'account_claim':'protected'})
        ticket = case.prepare()['ticket']
        with self.assertRaises(VqroError):case.flow.continuity.authorize({'ticket': ticket})
        self.assertEqual(case.continuity_records, {})

    def test_lost_dispatch_cas_ack_sends_nothing_and_fences_a_fresh_launcher(self):
        case = self.ordinary()
        ticket = case.prepare()['ticket']
        case.flow.continuity.authorize({'ticket': ticket})
        call = case.ext.call
        def lost(method, args):
            answer = call(method, args)
            if method == 'operational.apply' and args['ops'][0]['value'].get('state') == 'attempted':
                raise VqroError('dispatch receipt lost', 'indeterminate')
            return answer
        case.ext.call = lost
        result = case.execute(ticket)
        self.assertFalse(result.get('stop_requested'))
        self.assertFalse(any(name in ('resource.invoke', 'fake.launch') for name, _ in case.ext.calls))
        case.ext.call = call
        case.flow = PiRestarts(case.pi)
        with self.assertRaises(VqroError):case.flow.continuity.authorize({'ticket':case.prepare()['ticket']})

    def test_legacy_error_recovery_lost_physical_claim_ack_never_launches(self):
        core, journal, frontend, token = error_resume.ResumeConsumption().fixture(automatic=False)
        call = core.call
        def lost(method, args=None):
            answer = call(method, args)
            if method == 'operational.apply' and args.get('domain') == 'pi-restart':
                raise VqroError('physical claim receipt lost', 'indeterminate')
            return answer
        core.call = lost
        with patch('pi.launch') as launch, self.assertRaises(VqroError):frontend.resume({'_claim':token})
        launch.assert_not_called()
        self.assertIsNone(journal.lookup(token)['resume_launch'])
        core.call = call
        with patch('pi.launch') as launch, self.assertRaises(VqroError):frontend.resume({'_claim':token})
        launch.assert_not_called()

    def test_competing_producers_have_one_atomic_physical_source_winner(self):
        import threading
        case=self.ordinary();barrier=threading.Barrier(3);call=case.ext.call
        won=[];lost=[]
        def raced(method,args):
            if method=='operational.apply' and args['ops'][0]['value'].get('state')=='claimed':
                barrier.wait(timeout=3)
            with case.ext.cache_lock:return call(method,args)
        case.ext.call=raced
        def claim(purpose):
            try:won.append(case.flow.physical.claim({'source':identity(case.source),'ticket':purpose,'purpose':purpose}))
            except VqroError as error:lost.append(error.kind)
        threads=[threading.Thread(target=claim,args=(kind,)) for kind in ('ordinary','manual_account','error_account')]
        for thread in threads:thread.start()
        for thread in threads:thread.join(timeout=4)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(len(won),1);self.assertEqual(lost,['conflict','conflict'])
        self.assertFalse(any(name=='resource.invoke' for name,_ in case.ext.calls))

    def test_core_epoch_change_refuses_a_previously_authorized_ticket(self):
        case=self.ordinary();ticket=case.prepare()['ticket']
        case.flow.continuity.authorize({'ticket':ticket})
        case.ext.epoch='another-core'
        with self.assertRaises(VqroError):case.execute(ticket)
        self.assertFalse(any(name in ('resource.invoke','fake.launch') for name,_ in case.ext.calls))

    def test_positive_legacy_recovery_can_claim_a_rejected_no_effect_source(self):
        core,journal,frontend,token=error_resume.ResumeConsumption().fixture(automatic=False)
        source=identity(core.resources['r1']);key=PiRestarts.attempt_key(source)
        core.physical_entries[key]={'version':1,'value':{'state':'rejected','source':source}}
        with patch('pi.launch',return_value={'outcome':'observed','agent':'new','host':'new-host'}) as launch:
            frontend.resume({'_claim':token})
        self.assertEqual(launch.call_count,1)
        self.assertTrue(core.physical_entries[key]['value']['launch_claimed'])
        self.assertEqual(journal.lookup(token)['resume_launch']['state'],'observed')

    def error_case(self):
        core, journal, frontend, token = error_resume.ResumeConsumption().fixture(automatic=False)
        core.epoch = 'physical-core'
        source = core.resources['r1']
        key = PiRestarts.attempt_key(identity(source))
        stored = {key: {'version': 1, 'value': {'state': 'claimed', 'ticket': 'ordinary-owner-ticket',
                    'source': identity(source), 'purpose': 'ordinary'}}}
        call = core.call
        def multiplex(method, args=None):
            if (args or {}).get('domain') == 'pi-restart':
                if method == 'operational.get':
                    return {'epoch': core.epoch, 'entry': copy.deepcopy(stored.get(args['key']))}
                if method == 'operational.register': return {}
                if method == 'operational.apply':
                    raise AssertionError('occupied physical source must not be overwritten')
            return call(method, args)
        core.call = multiplex
        return core, journal, frontend, token, source

    def test_error_account_cutover_cannot_stop_an_ordinary_claimed_source(self):
        core, journal, frontend, token, source = self.error_case()
        source['available'] = True
        source.pop('exit')
        source['data']['agent']['lifecycle'] = 'live'
        call, invoke, stops = core.call, core.invoke, []
        def native(method, args=None):
            if method == 'resource.invoke':
                stops.append(args)
                source.update(available=False, exit={'success': True, 'code': 0})
                source['data']['agent']['lifecycle'] = 'ended'
                return {'outcome': 'accepted'}
            return call(method, args)
        def public(name, args=None):
            if name == 'pi.resume': return frontend.resume(args)
            return invoke(name, args)
        core.call, core.invoke = native, public
        setup = error_resume.PiPrepare()
        setup.setUp()
        with patch('pi.launch') as launch:
            try: PiCutover(core).restart(dict(setup.args(False), _claim=token))
            except VqroError: pass
            self.assertEqual(stops, [], 'error guard must not race an occupied physical source')
            launch.assert_not_called()

    def test_error_resume_cannot_launch_under_another_physical_claim(self):
        core, journal, frontend, token, source = self.error_case()
        with patch('pi.launch') as launch:
            try: frontend.resume({'_claim': token})
            except VqroError: pass
            launch.assert_not_called()
        self.assertIsNone(journal.lookup(token)['resume_launch'])
