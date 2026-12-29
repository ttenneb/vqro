"""Protected preview/lineage controls through existing mocked coordination handlers."""
import copy
import unittest
from unittest import mock

import test_coordination_restart_continuity as fixture
import test_coordination_service as service_fixture
import test_agent_context as context_fixture


class PreviewAndLineageTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.RestartContinuityTests()
        self.base.setUp()
        self.base.clients.append(dict(actual_author='client:boot:agents', actor='extension:agents', author='ext:agents'))

    def agents(self, name, args, principal='p:lead', author='client:boot:agents'):
        return self.base.service.handle('command.invoke', {'name': 'coordination.notice.restart.' + name,
            'args': args, 'principal': principal, 'actor': 'extension:agents', 'initiator': principal,
            'author': author, 'caller': author})

    def test_verified_agents_forwarding_is_read_only_preview_not_stop_admission(self):
        self.base.launch()
        before = copy.deepcopy(self.base.service.engine.store.snapshot())
        result = self.agents('check', {'source': 'r2'})
        self.assertEqual((result['kind'], result['principal']), ('launching_principal', 'p:lead'))
        self.assertEqual(self.base.service.engine.store.snapshot(), before)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.base.ext.vqro.calls))

    def test_agents_forwarding_never_grants_restart_prepare_even_for_owner(self):
        self.base.launch()
        for principal in ('p:lead', 'p:owner'):
            with self.subTest(principal=principal), self.assertRaises(service_fixture.PolicyError):
                self.agents('prepare', self.base.fresh(source='r2', attempt='not-admitted', launcher='pi'), principal)

    def test_spoofed_agents_label_on_another_connection_is_not_preview_authority(self):
        self.base.launch()
        with self.assertRaises(service_fixture.PolicyError):
            self.agents('check', {'source': 'r2'}, author='client:boot:other')

    def test_read_only_preview_does_not_accept_a_body_forwarding_override(self):
        self.base.launch()
        with self.assertRaises(service_fixture.PolicyError):
            self.agents('check', {'source': 'r2', 'allow_agents': True})

    def restarted_parent(self):
        self.base.launch()
        reservation = self.base.reserve('r1')
        self.base.replace('r1', 'r3', 'r13')
        self.base.witness(reservation, 'r13')
        self.base.attest(reservation, 'r3')
        return self.base.command('notice.parent', {}, 'p:lead', 'client:boot:lead')

    def test_attested_current_parent_reports_same_conversation_restarted_read_only(self):
        result = self.restarted_parent()
        before = copy.deepcopy(self.base.service.engine.store.snapshot())
        self.assertEqual(result['continuity']['meaning'], 'same conversation, restarted')
        self.assertEqual((result['continuity']['predecessor'], result['continuity']['successor']), ('r1', 'r3'))
        self.assertEqual(result['continuity']['state'], 'confirmed')
        self.assertEqual(self.base.command('notice.parent', {}, 'p:lead', 'client:boot:lead')['continuity'], result['continuity'])
        self.assertEqual(self.base.service.engine.store.snapshot(), before)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.base.ext.vqro.calls))

    def test_an_ordinary_matching_session_is_not_protected_restart_continuity(self):
        self.base.launch()
        result = self.base.command('notice.parent', {}, 'p:lead', 'client:boot:lead')
        self.assertNotEqual(result.get('continuity', {}).get('state'), 'confirmed')
        self.assertNotIn('same conversation, restarted', str(result))

    def test_current_native_pin_change_cannot_keep_confirmed_lineage_wording(self):
        self.restarted_parent()
        self.base.ext.resources['r3']['data']['agent']['epoch'] = 'different-native-epoch'
        result = self.base.command('notice.parent', {}, 'p:lead', 'client:boot:lead')
        self.assertNotEqual(result.get('continuity', {}).get('state'), 'confirmed')
        self.assertNotIn('same conversation, restarted', str(result))


class ContextLineageProjectionTests(unittest.TestCase):
    setUp = context_fixture.ContextTests.setUp
    command = context_fixture.ContextTests.command
    query = context_fixture.ContextTests.query

    def test_protected_resolver_summary_is_explanation_not_generic_identity_qualification(self):
        summary = {'state': 'confirmed', 'meaning': 'same conversation, restarted',
                   'predecessor': 'r1', 'successor': 'r3', 'lineage': 'protected-ref'}
        observed = {'state': 'bound', 'parent': {'id': 'r3'}, 'continuity': summary}
        with mock.patch.object(self.core, 'invoke', return_value=observed):
            result = self.query()
        self.assertEqual(result['continuity'], summary)
        self.assertEqual(result['qualification'], 'unknown')
        self.assertEqual(result['binding'], 'unknown')

    def test_missing_optional_resolver_leaves_continuity_unknown(self):
        with mock.patch.object(self.core, 'invoke', side_effect=RuntimeError('no optional resolver')):
            result = self.query()
        self.assertEqual(result.get('continuity', {}).get('state'), 'unknown')
        self.assertNotIn('same conversation, restarted', str(result))


if __name__ == '__main__':
    unittest.main()
