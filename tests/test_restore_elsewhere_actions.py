"""Fake-only projection and action tests: navigation/confirmation, never direct stop or resume."""
import copy
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from agent_restore import Restore, PREFIX, elsewhere_refusal
from test_agent_restore import Fake, MemoryAttempts
from test_restore_elsewhere import live
from vqro_ext import VqroError


class ElsewhereActions(unittest.TestCase):
    def setUp(self):
        self.ext = Fake()
        self.view = 'here'
        self.record = {'resource': 'old', 'runtime': 'pi', 'session': {'id': 'native'},
                       'principal': 'p:old', 'configuration': 'pi', 'title': 'Saved'}
        self.other = dict(live(), name='Remote Pi', host='host-other', provider='remote')
        self.ext.resources = {'other': self.other, 'host-other': {
            'id': 'host-other', 'kind': 'terminal', 'state': 'live', 'name': 'Remote host', 'provider': 'remote'}}
        self.ext.entries = {PREFIX+self.view: {'version': 1, 'value': copy.deepcopy(self.record)},
            'view/here': {'version': 2, 'value': {'kind': 'panel', 'owner': 'agents', 'resource': None, 'publication_paused': True}},
            'view/there': {'version': 3, 'value': {'kind': 'panel', 'owner': 'agents', 'resource': 'other'}},
            'layout/main': {'version': 4, 'value': {'tabs': [{'title': 'Work', 'node': {'view': 'there'}}], 'active': 0}}}
        self.attempts = MemoryAttempts()
        self.claim = {'epoch': self.ext.epoch, 'source': 'old', 'binding_version': 2, 'reason': 'attempted'}
        self.attempts.put(self.view, self.claim)
        self.policy = Restore(self.ext, self.attempts, asynchronous=False)
        self.calls = []
        old_call = self.ext.call
        def call(name, args=None):
            if name == 'workspace.snapshot':
                return {'epoch': self.ext.epoch, 'seq': 1, 'entries': copy.deepcopy(self.ext.entries),
                        'resources': copy.deepcopy(list(self.ext.resources.values())), 'providers': {}}
            return old_call(name, args or {})
        self.ext.call = call
        self.ext.invoke = lambda name, args: self.calls.append((name, copy.deepcopy(args))) or {'client': {'popup': {'view': 'normal-stop'}}}

    def block(self):
        refusal = elsewhere_refusal(self.record, [self.other])
        return self.policy.record_elsewhere(self.view, self.record, 1, self.claim, refusal)

    def test_card_names_resource_tab_pane_host_and_provider(self):
        self.assertTrue(self.block())
        card = self.policy.card(self.view, self.record, 'blocked')
        self.assertTrue(any(a.get('text') == 'Details' for row in card['items'] for a in row.get('actions', [])))
        text = str(self.policy._diagnostic_card(self.view, self.record, 'blocked'))
        for expected in ('Remote Pi', 'other', 'Work', 'Remote host', 'remote', 'Switch to it', 'Stop it and resume here'):
            self.assertIn(expected, text)
        self.assertFalse(self.calls)
        self.assertFalse(self.ext.effects)

    def test_switch_uses_existing_navigation_not_stop_launch_or_binding(self):
        self.block()
        self.policy.elsewhere_action({'view': self.view, 'resource': 'other', 'action': 'switch'})
        self.assertEqual(self.calls[0][0], 'tabs.show')
        self.assertEqual(self.calls[0][1]['view'], 'there')
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.ext.effects)

    def test_stop_opens_existing_agent_confirmation_and_never_auto_resumes(self):
        self.block()
        result = self.policy.elsewhere_action({'view': self.view, 'resource': 'other', 'action': 'stop'})
        name, args = self.calls[0]
        self.assertEqual(name, 'agents.stop')
        self.assertEqual(args['resource'], 'other')
        self.assertEqual(args['selected_resource'], 'other')
        self.assertNotIn('confirm', args)
        self.assertEqual(args['expect_identity']['session'], 'native')
        self.assertIn('popup', result['client'])
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.ext.effects)

    def test_changed_native_session_or_record_refuses_stale_stop(self):
        self.block()
        self.other['data']['agent']['session']['id'] = 'different'
        with self.assertRaises(VqroError):
            self.policy.elsewhere_action({'view': self.view, 'resource': 'other', 'action': 'stop'})
        self.assertFalse(self.calls)
        self.assertFalse(self.ext.effects)

    def test_nonowner_cannot_open_destructive_flow(self):
        self.block(); self.ext.actor = 'p:agent'
        with self.assertRaises(VqroError):
            self.policy.elsewhere_action({'view': self.view, 'resource': 'other', 'action': 'stop'})
        self.assertFalse(self.calls)

    def test_unbound_agent_uses_existing_open_command(self):
        self.block(); self.ext.entries.pop('layout/main')
        self.policy.elsewhere_action({'view': self.view, 'resource': 'other', 'action': 'switch'})
        self.assertEqual(self.calls[0][0], 'agents.show')

    def test_terminal_card_preserves_original_view_and_reuses_confirmed_close(self):
        self.record['runtime'] = 'tier1-pi'
        self.ext.entries[PREFIX + self.view]['value'] = copy.deepcopy(self.record)
        original = {'kind': 'terminal', 'resource': 'old', 'custom': 'preserve'}
        self.ext.entries['view/here']['value'] = copy.deepcopy(original)
        self.other['kind'] = 'terminal'
        self.ext.entries['view/there']['value'] = {'kind': 'terminal', 'resource': 'other'}
        self.ext.entries['doc/agents/terminals/other'] = {'version': 1, 'value': {'session': {'id': 'native'}}}
        self.attempts.put('session-claim', {'epoch': self.ext.epoch, 'view': self.view, 'source': 'old', 'state': 'claimed'})
        refusal = elsewhere_refusal(self.record, [self.other], self.ext.entries)
        self.assertTrue(self.policy.record_elsewhere(self.view, self.record, 1, self.claim, refusal, session_claim='session-claim'))
        marker = self.attempts.get(self.view)
        self.assertEqual(marker['terminal_view'], original)
        self.assertEqual(self.attempts.get('session-claim')['refusal_token'], marker['refusal_token'])
        self.assertEqual(self.policy.binding_snapshot(self.view, self.record)['value']['owner'], 'agent-restore')
        self.policy.elsewhere_action({'view': self.view, 'resource': 'other', 'action': 'stop'})
        name, args = self.calls[0]
        self.assertEqual(name, 'panes.close')
        self.assertTrue(args['ask'])
        self.assertEqual(args['context']['view'], 'there')
        self.assertEqual(args['context']['path'], [0])
        self.assertEqual(args['_close_targets']['identities']['other']['session'], 'native')
        self.assertNotIn('stop', args)
        self.assertIn('closes that pane', str(self.policy.card(self.view, self.record, 'blocked')))
        self.assertFalse(self.ext.effects)
        self.ext.entries.pop('layout/main')
        self.policy.elsewhere_action({'view': self.view, 'resource': 'other', 'action': 'switch'})
        self.assertEqual(self.calls[-1], ('tabs.show', {'resource': 'other'}))

    def test_direct_stack_terminal_withholds_unsupported_close_recovery(self):
        self.record['runtime'] = 'tier1-pi'
        self.ext.entries[PREFIX + self.view]['value'] = copy.deepcopy(self.record)
        self.ext.entries['view/here']['value'] = {'kind': 'terminal', 'resource': 'old'}
        self.other['kind'] = 'terminal'
        self.ext.entries['view/there']['value'] = {'kind': 'terminal', 'resource': 'other'}
        self.ext.entries['doc/agents/terminals/other'] = {'version': 1, 'value': {'session': {'id': 'native'}}}
        self.ext.entries['layout/main']['value'] = {'presentation': 'stack', 'id': 's', 'title': 'Stack',
            'tabs': [{'id': 'e', 'title': 'Other', 'node': {'view': 'there'}}]}
        refusal = elsewhere_refusal(self.record, [self.other], self.ext.entries)
        self.assertTrue(self.policy.record_elsewhere(self.view, self.record, 1, self.claim, refusal))
        card = str(self.policy._diagnostic_card(self.view, self.record, 'blocked'))
        self.assertIn('Switch to it', card)
        self.assertNotIn('Stop it (closes that pane)', card)
        self.assertIn('Stack', card)
        with self.assertRaises(VqroError):
            self.policy.elsewhere_action({'view': self.view, 'resource': 'other', 'action': 'stop'})
        self.assertFalse(self.calls)
        self.assertFalse(self.ext.effects)

    def test_direct_stack_terminal_switch_reaches_public_show_without_duplicate(self):
        from test_workspace_tabs import Core, load
        self.record['runtime'] = 'tier1-pi'
        self.ext.entries[PREFIX + self.view]['value'] = copy.deepcopy(self.record)
        self.ext.entries['view/here']['value'] = {'kind': 'terminal', 'resource': 'old'}
        self.other['kind'] = 'terminal'
        self.ext.entries['view/there']['value'] = {'kind': 'terminal', 'resource': 'other'}
        self.ext.entries['doc/agents/terminals/other'] = {'version': 1, 'value': {'session': {'id': 'native'}}}
        root = {'presentation': 'stack', 'id': 's', 'title': 'Stack', 'tabs': [
            {'id': 'e', 'title': 'Other', 'node': {'view': 'there'}}]}
        self.ext.entries['layout/main']['value'] = copy.deepcopy(root)
        refusal = elsewhere_refusal(self.record, [self.other], self.ext.entries)
        self.assertTrue(self.policy.record_elsewhere(self.view, self.record, 1, self.claim, refusal))
        core = Core()
        core.entries, core.resources = copy.deepcopy(self.ext.entries), copy.deepcopy(self.ext.resources)
        tabs = load(core, 'tabs')['tabs']
        self.ext.invoke = lambda name, args: tabs['show_cmd'](args) if name == 'tabs.show' else self.fail(name)
        result = self.policy.elsewhere_action({'view': self.view, 'resource': 'other', 'action': 'switch'})
        selector = {'entries': [{'stack_id': 's', 'stack_entry_id': 'e'}], 'view': 'there'}
        self.assertEqual(result['client']['focus'], {'view': 'there', 'occurrence': selector})
        self.assertEqual(result['client']['reveal'], {'occurrence': selector})
        self.assertEqual(core.value('layout/main'), dict(root, active=0))
        self.assertIsNone(core.value('view/term-other'))
        self.assertFalse(core.calls)
        self.assertFalse(self.ext.effects)

    def test_stop_end_or_new_epoch_never_automatically_dispatches_resume(self):
        self.block()
        self.other['state'] = 'finished'
        self.ext.epoch = 'new-core'
        self.policy.restore_view(self.view, self.record, 1, self.ext.entries['view/here'],
                                 {'epoch': self.ext.epoch}, set())
        terminal = dict(self.record, runtime='tier1-pi')
        self.policy.restore_terminal(self.view, terminal, 1, self.ext.entries['view/here'],
                                     {'epoch': self.ext.epoch}, set(), {})
        self.assertFalse(self.calls)
        self.assertFalse(self.ext.effects)
        self.assertFalse(self.policy.terminal_pending(self.view, self.ext.epoch))

    def test_forged_terminal_panel_without_protected_blocked_token_is_not_a_restore_binding(self):
        from agent_restore import ViewSuperseded
        self.record['runtime'] = 'tier1-pi'
        self.ext.entries['view/here']['value'] = {'kind': 'panel', 'owner': 'agent-restore', 'restore_token': 'forged'}
        with self.assertRaises(ViewSuperseded): self.policy.binding_snapshot(self.view, self.record)

    def test_post_dispatch_or_changed_claim_never_becomes_retryable(self):
        refusal = elsewhere_refusal(self.record, [self.other])
        refusal['phase'] = 'post_dispatch'
        self.assertFalse(self.policy.record_elsewhere(self.view, self.record, 1, self.claim, refusal))
        self.assertEqual(self.attempts.get(self.view), self.claim)
        refusal['phase'] = 'pre_dispatch'
        self.attempts.put(self.view, dict(self.claim, state='unknown'))
        self.assertFalse(self.policy.record_elsewhere(self.view, self.record, 1, self.claim, refusal))
        self.assertFalse(self.calls)


if __name__ == '__main__': unittest.main()
