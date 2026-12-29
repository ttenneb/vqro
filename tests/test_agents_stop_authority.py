"""Stop permission regressions using fake RPC only: no program, socket or live stop."""
import copy
import unittest
from unittest import mock

import test_agents
from vqro_ext import Extension, VqroError


class StopAuthorityTests(unittest.TestCase):
    def setUp(self):
        test_agents.AgentV0Tests.setUp(self)
        # Match the existing public SDK API without changing the shared installed fixture asset.
        self.core.refuse = Extension.refuse.__get__(self.core, type(self.core))

    command = test_agents.AgentV0Tests.command
    native = test_agents.AgentV0Tests.native

    def caller(self, principal='p:other'):
        self.core.caller_record = dict(author='client:stop-unit', actor=principal,
                                       principal=principal, initiator=principal)

    def bind_self(self):
        self.caller('p:self')
        row = self.core.resources['r2']
        row.update(principal='p:self', incarnation='native-i', instance='runtime-i', provider_generation=1)
        row['data']['agent'].update(principal='p:self', session={'id': 's-self'})
        self.core.providers['v0'].update(connected=True, synced=True, generation=1, instance='runtime-i')

    def grant(self, target='r2', principal='p:other'):
        self.core.entries['doc/agents/grants/stop-unit'] = {'version': 1, 'value': {
            'who': principal, 'on': 'agent:' + target, 'can': ['stop']}}

    def refused(self, **args):
        before = copy.deepcopy(self.core.live)
        self.core.calls.clear()
        with self.assertRaises(VqroError) as caught:
            self.command('stop', resource='r2', **args)
        self.assertEqual(caught.exception.kind, 'not_authorized')
        self.assertIn('was started by someone else', str(caught.exception))
        self.assertEqual(caught.exception.data['next']['text'], 'ask its owner or launcher to stop it')
        self.assertEqual(caught.exception.data['outcome'], 'rejected')
        self.assertFalse(self.native())
        self.assertEqual(self.core.live, before, 'refusal must not open or publish a stop popup')

    def test_unrelated_principal_is_refused_before_popup(self):
        self.caller()
        self.refused()

    def test_unrelated_principal_is_refused_before_confirmed_fake_effect(self):
        self.caller()
        self.refused(how='auto', confirm=True)

    def test_body_identity_and_confirmation_never_grant_permission(self):
        self.caller()
        self.refused(how='auto', confirm=True, principal='owner', owner='owner',
                     caller={'principal': 'owner'}, authorized=True)

    def test_owner_bypasses_bad_grant_parsing_and_missing_optional_coordinator(self):
        self.core.entries['doc/agents/grants/bad'] = {'version': 1, 'value': 7}
        self.core.invoke = mock.Mock(side_effect=VqroError('coordinator unavailable', 'unavailable'))
        result = self.command('stop', resource='r2', how='auto', confirm=True)
        self.assertEqual(result['outcome'], 'accepted')
        self.assertEqual(len(self.native()), 1)
        self.core.invoke.assert_not_called()

    def test_unique_current_self_is_allowed_without_a_grant(self):
        self.bind_self()
        self.assertEqual(self.command('stop', resource='r2', how='auto', confirm=True)['outcome'], 'accepted')
        self.assertEqual(len(self.native()), 1)

    def test_shared_principal_is_not_self_proof(self):
        self.bind_self()
        self.core.resources['r3'] = copy.deepcopy(self.core.resources['r2'])
        self.core.resources['r3']['id'] = 'r3'
        self.refused(how='auto', confirm=True)

    def test_contradictory_binding_is_not_self_proof(self):
        self.bind_self()
        self.core.resources['r2']['principal'] = 'p:another'
        self.refused(how='auto', confirm=True)

    def test_unknown_provider_inventory_is_not_self_proof(self):
        self.bind_self()
        self.core.providers['v0']['synced'] = False
        self.refused(how='auto', confirm=True)

    def test_exact_explicit_stop_grant_allows_the_selected_target(self):
        self.caller()
        self.grant()
        self.assertEqual(self.command('stop', resource='r2', how='auto', confirm=True)['outcome'], 'accepted')
        self.assertEqual(len(self.native()), 1)

    def test_stop_grant_for_another_agent_does_not_apply(self):
        self.caller()
        self.grant('r3')
        self.refused(how='auto', confirm=True)

    def test_expired_stop_grant_does_not_apply(self):
        self.caller()
        self.grant()
        self.core.entries['doc/agents/grants/stop-unit']['value']['until_ms'] = 1
        self.refused(how='auto', confirm=True)

    def test_confirmation_rechecks_revoked_permission_not_popup_consent(self):
        self.caller()
        self.grant()
        opened = self.command('stop', resource='r2')
        action = next(row['args'] for row in self.core.live[opened['client']['popup']['view']]['items']
                      if row.get('command') == 'agents.stop')
        del self.core.entries['doc/agents/grants/stop-unit']
        before = copy.deepcopy(self.core.live)
        self.core.calls.clear()
        with self.assertRaises(VqroError) as caught:
            self.command('stop', **action)
        self.assertEqual(caught.exception.kind, 'not_authorized')
        self.assertFalse(self.native())
        self.assertEqual(before, self.core.live)

    def test_permission_is_checked_again_after_capability_read_before_effect(self):
        self.caller()
        self.grant()
        original = self.agents.endpoint
        def revoke(*args, **kwargs):
            self.core.entries.pop('doc/agents/grants/stop-unit', None)
            return original(*args, **kwargs)
        with mock.patch.object(self.agents, 'endpoint', side_effect=revoke):
            self.refused(how='auto', confirm=True)

    def test_launcher_preview_must_be_exact_and_never_a_generic_ok_reply(self):
        self.caller('p:launcher')
        # FakeCore's ordinary default returns {ok:true}; that is not authority.
        self.refused(how='auto', confirm=True)

    def test_protected_launcher_preview_can_authorize_without_an_explicit_grant(self):
        from coordination_launch_notices import binding, pin
        self.caller('p:launcher')
        row = self.core.resources['r2']
        row.update(incarnation='native-i', instance='runtime-i', provider_generation=1)
        row['data']['agent']['session'] = {'id': 'selected-session'}
        def preview(name, args):
            self.assertEqual(name, 'coordination.notice.restart.check')
            self.assertEqual(args, {'source': 'r2'})
            return {'kind': 'launching_principal', 'principal': 'p:launcher',
                    'receipt': 'protected-unit-receipt',
                    'child_pin': pin(self.core.resources, binding(self.core.resources, 'r2'), None)}
        with mock.patch.object(self.core, 'invoke', side_effect=preview) as checked:
            self.assertEqual(self.command('stop', resource='r2', how='auto', confirm=True)['outcome'], 'accepted')
        self.assertGreaterEqual(checked.call_count, 2, 'preview and last pre-effect cuts are distinct')
        self.assertEqual(len(self.native()), 1)

    def test_unknown_provider_generation_is_not_self_proof(self):
        self.bind_self()
        self.core.providers['v0'].pop('generation')
        self.core.resources['r2'].pop('provider_generation')
        self.refused(how='auto', confirm=True)

    def test_former_owner_cache_never_supplies_implicit_owner_stop_right(self):
        original = self.core.call
        def current_owner(method, args):
            if method == 'workspace.get' and args.get('key') == 'doc/principals/owner':
                return {'version': 2, 'value': 'new-owner'}
            return original(method, args)
        with mock.patch.object(self.core, 'call', side_effect=current_owner):
            self.refused(how='auto', confirm=True)

    def test_explicit_grant_does_not_fix_a_mismatched_original_initiator(self):
        self.caller()
        self.grant()
        self.core.caller_record['initiator'] = 'different-origin'
        self.refused(how='auto', confirm=True)

    def shared_host(self):
        self.caller()
        self.grant()
        self.core.resources['r1'] = {'id': 'r1', 'kind': 'terminal', 'state': 'live',
            'available': True, 'provider': 'herdr'}
        self.core.providers['herdr'] = {'name': 'herdr', 'capabilities': {'terminal.kill': {}}}
        self.core.resources['r2']['host'] = 'r1'
        del self.core.resources['r2']['data']['agent']['caps']['agent.stop']
        self.core.resources['r3'] = copy.deepcopy(self.core.resources['r2'])
        self.core.resources['r3']['id'] = 'r3'

    def test_host_kill_popup_requires_stop_authority_for_collateral_peer(self):
        self.shared_host()
        self.refused()

    def test_graceful_choice_remains_but_collateral_kill_choice_is_not_offered(self):
        self.shared_host()
        self.core.resources['r2']['data']['agent']['caps']['agent.stop'] = {'covers': ['foreground']}
        result = self.command('stop', resource='r2')
        choices = [row['args']['how'] for row in self.core.live[result['client']['popup']['view']]['items']
                   if row.get('command') == 'agents.stop']
        self.assertEqual(choices, ['graceful'])
        self.assertFalse(self.native())

    def malformed_neighbor(self):
        self.core.resources['r90'] = {'id': 'r90', 'kind': 'terminal', 'available': True,
            'state': 'live', 'principal': 'p:neighbor-host'}
        self.core.resources['r3'] = {'id': 'r3', 'kind': 'agent', 'available': True,
            'host': 'r90', 'principal': 'p:neighbor-agent', 'data': {'agent': ['malformed-native']}}

    def test_malformed_neighbor_does_not_break_a_valid_explicit_target_grant(self):
        self.caller()
        self.grant()
        self.malformed_neighbor()
        self.assertEqual(self.command('stop', resource='r2', how='auto', confirm=True)['outcome'], 'accepted')
        self.assertEqual(len(self.native()), 1)

    def test_malformed_neighbor_keeps_plain_unauthorized_refusal(self):
        self.caller()
        self.malformed_neighbor()
        self.refused(how='auto', confirm=True)

    def test_collateral_added_at_popup_authorization_cut_is_not_offered(self):
        self.shared_host()
        self.core.resources.pop('r3')
        self.core.resources['r2']['data']['agent']['caps']['agent.stop'] = {'covers': ['foreground']}
        entered, added = [], []
        original_popup, original_fresh = self.agents.stop_popup, self.core.fresh
        def popup(*args, **kwargs):
            entered.append(True)
            try:
                return original_popup(*args, **kwargs)
            finally:
                entered.pop()
        def fresh():
            if entered and not added:
                row = copy.deepcopy(self.core.resources['r2'])
                row['id'] = 'r3'
                self.core.resources['r3'] = row
                added.append('r3')
            return original_fresh()
        with mock.patch.object(self.agents, 'stop_popup', side_effect=popup), mock.patch.object(self.core, 'fresh', side_effect=fresh):
            result = self.command('stop', resource='r2')
        choices = [row['args']['how'] for row in self.core.live[result['client']['popup']['view']]['items']
                   if row.get('command') == 'agents.stop']
        self.assertEqual(added, ['r3'])
        self.assertEqual(choices, ['graceful'])
        self.assertFalse(self.native())

    def selected_popup_cut(self, change, expected_kind):
        self.shared_host()
        self.core.resources.pop('r3')
        self.core.resources['r2']['data']['agent']['caps']['agent.stop'] = {'covers': ['foreground']}
        entered, changed = [], []
        original_popup, original_fresh = self.agents.stop_popup, self.core.fresh
        def popup(*args, **kwargs):
            entered.append(True)
            try:
                return original_popup(*args, **kwargs)
            finally:
                entered.pop()
        def fresh():
            if entered and not changed:
                change()
                changed.append(True)
            return original_fresh()
        before = copy.deepcopy(self.core.live)
        with mock.patch.object(self.agents, 'stop_popup', side_effect=popup), mock.patch.object(self.core, 'fresh', side_effect=fresh):
            with self.assertRaises(VqroError) as caught:
                self.command('stop', resource='r2')
        self.assertEqual(caught.exception.kind, expected_kind)
        self.assertEqual(changed, [True])
        self.assertEqual(self.core.live, before)
        self.assertFalse(self.native())

    def test_selected_grant_revoked_at_popup_cut_cannot_offer_graceful(self):
        self.selected_popup_cut(lambda: self.core.entries.pop('doc/agents/grants/stop-unit'), 'not_authorized')

    def test_selected_identity_lost_at_popup_cut_cannot_offer_graceful(self):
        self.selected_popup_cut(lambda: self.core.resources.pop('r2'), 'stale')

    def test_confirmed_host_kill_requires_stop_authority_for_collateral_peer(self):
        self.shared_host()
        self.refused(how='host_kill', confirm=True, host='r1', serves=['r2', 'r3'])


if __name__ == '__main__':
    unittest.main()
