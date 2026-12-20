"""Actual agents admission and durable coordination; fake RPC/native only."""
import copy
import unittest
from agent_fixture import FakeCore
from agent_restart import AgentRestarts
from coordination import CoordinationService
from test_coordination_engine import OWNER
from test_coordination_service import FakeExtension


class AdmissionRecovery(unittest.TestCase):
    def setUp(self):
        self.ext = FakeExtension()
        self.service = CoordinationService(self.ext)
        self.engine = self.service.engine
        self.gate = FakeCore('agents')
        self.gate.epoch = self.ext.epoch
        self.gate.resources = {}
        self.flow = AgentRestarts(self.gate, asynchronous=False)
        self.native, self.signals = [], []
        publish = self.gate.publish
        def signal(view, content):
            self.assertFalse(self.flow.lock._is_owned(), 'publication must not hold the admission lock')
            publish(view, content)
            if view == 'agents.restart.admission':
                self.signals.append(copy.deepcopy(content))
                self.service.on_event('view.content', {'view': view, 'content': content})
        self.gate.publish = signal
        call = self.ext.vqro.call
        def route(method, params=None):
            if method == 'command.invoke' and params['name'] == 'agents.restart.admission':
                args = params['args']
                self.gate.caller_record = {'author': 'client:fixture-coord'}
                return self.flow.admission(args)
            if method == 'resource.invoke':
                self.native.append(copy.deepcopy(params))
            return call(method, params)
        self.ext.vqro.call = route
        self.n = 0
        self.engine.scope({'op': self.op(), 'action': 'resume', 'scope': 'workspace',
                           'expect': self.engine.scope_preview('workspace')['expect']}, OWNER)

    def op(self):
        self.n += 1
        return self.engine.window()['epoch'] + ':availability-' + str(self.n)

    def send(self, **extra):
        operation = self.op()
        return self.engine.send({'op': operation, 'submission': operation, 'to': 'r1', 'mode': 'start',
                                 'send_new': True, 'content': [{'type': 'text', 'text': operation}], **extra}, OWNER)

    def flush(self):
        # This is the existing worker's publication boundary, outside policy locks.
        flush = getattr(self.flow, 'publish_admission', None)
        if flush:
            flush()

    def pending_lane(self):
        original = self.send()
        self.engine.dispatch_one()
        self.assertEqual(self.engine.get(original['delivery'])['state'], 'held')
        newer = self.send()
        self.assertIsNone(self.engine.dispatch_one(), 'newer mail must not overtake a held lane head')
        waiting = self.engine.get(newer['delivery'])
        self.assertEqual(waiting['reason'], 'waiting_for_agents_extension')
        self.assertEqual(waiting['status'], 'waiting for the agents extension')
        self.assertEqual(self.native, [])
        return original, newer

    def delivered_in_order_once(self, original, newer):
        self.assertTrue(self.signals, 'recovery must publish one generic availability revision')
        self.assertEqual(self.engine.dispatch_one()['state'], 'accepted')
        self.assertEqual(self.engine.dispatch_one()['state'], 'accepted')
        self.assertEqual([row['args']['delivery'] for row in self.native],
                         [original['delivery'], newer['delivery']])
        self.assertIsNone(self.engine.dispatch_one())

    def test_real_gate_target_cache_update_reoffers_original_before_newer_mail(self):
        original, newer = self.pending_lane()
        self.gate.resources = copy.deepcopy(self.ext.resources)
        self.flow.event('resource', self.gate.resources['r1'])
        self.flush()
        self.delivered_in_order_once(original, newer)

    def test_real_gate_capacity_release_reoffers_original_before_newer_mail(self):
        self.gate.resources = copy.deepcopy(self.ext.resources)
        leases = []
        for holder in range(8):
            for _ in range(32):
                author = 'client:other-' + str(holder)
                lease = self.flow.leases.enter('r1', author)
                leases.append((lease['lease'], author))
        original, newer = self.pending_lane()
        for lease, author in leases:
            self.flow.leases.leave(lease, author)
        self.flush()
        self.delivered_in_order_once(original, newer)

    def test_real_release_and_proven_cancel_without_native_change_publish_recovery(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                self.setUp()
                self.gate.resources = copy.deepcopy(self.ext.resources)
                self.flow.block('r1', 'reservation')
                original, newer = self.pending_lane()
                if cancel:
                    self.gate.invoke = lambda *_: {'state': 'cancelled'}
                    self.flow.cancel_unstarted({'resource': 'r1', 'reservation': 'reservation', 'ticket': 'ticket'})
                else:
                    self.assertTrue(self.flow.release('r1', 'reservation'))
                self.flush()
                self.delivered_in_order_once(original, newer)

    def test_expired_deferred_head_reoffers_successor_in_the_same_release_pass(self):
        now = [1000]
        self.engine.clock = lambda: now[0]
        self.gate.resources = copy.deepcopy(self.ext.resources)
        self.flow.block('r1', 'reservation')
        original = self.send(expires_at_ms=1100)
        self.engine.dispatch_one()
        newer = self.send(priority='high')
        self.assertIsNone(self.engine.dispatch_one())
        now[0] = 1200
        self.assertTrue(self.flow.release('r1', 'reservation'))
        self.flush()
        # Consume the one availability event just as work() does before schedule.
        self.service.dispatch_dirty = False
        self.service.event.clear()
        self.service.schedule()
        for job in tuple(self.service.jobs):
            job.result(timeout=2)
        self.assertEqual(self.engine.get(original['delivery'])['state'], 'expired')
        self.assertEqual([row['args']['delivery'] for row in self.native], [newer['delivery']],
                         'no extra timer/event/manual dispatch may be needed after the head expires')
        self.assertEqual(self.engine.get(newer['delivery'])['state'], 'accepted')
        self.assertIsNone(self.engine.dispatch_one())

    def test_lease_expiry_publishes_a_hint_without_forgiving_unreported_uncertainty(self):
        self.gate.resources = copy.deepcopy(self.ext.resources)
        lease = self.flow.leases.enter('r1', 'client:sender')
        self.flow.leases.reap(now=float('inf'))
        self.flush()
        self.assertTrue(self.signals)
        self.assertIn(lease['lease'], self.flow.leases.unknown)
        self.assertFalse(self.native)


if __name__ == '__main__':
    unittest.main()
