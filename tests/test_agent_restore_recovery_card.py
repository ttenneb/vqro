"""Paused cards offer only real recovery, using existing owner-confirmed restart."""
import copy
import unittest

import test_agent_restore as fixture
from agent_restore import PREFIX
from vqro_ext import VqroError


class RecoveryCard(unittest.TestCase):
    invoke = fixture.Tests.invoke

    def setUp(self):
        fixture.Tests.setUp(self)
        self.view = 'agents-r2'
        self.record = copy.deepcopy(self.ext.value(PREFIX + self.view))
        self.ext.entries['doc/principals/owner'] = {'version': 1, 'value': self.ext.owner()}
        self.ext.fresh = lambda: None
        self.ext.caller = lambda: {'principal': self.ext.actor, 'initiator': self.ext.actor}

    def held_rescue(self, rid='r3', view='restored-rescue'):
        live = dict(copy.deepcopy(self.agent), id=rid, available=True)
        live['data']['agent']['lifecycle'] = 'live'
        self.ext.resources = {rid: live}
        saved = dict(copy.deepcopy(self.record), resource=rid, pause_reason='restart', testing_enabled=False)
        self.ext.entries[PREFIX + view] = {'version': 1, 'value': saved}
        self.ext.entries['view/' + view] = {'version': 1, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': rid,
            'agent_binding': True, 'publication_paused': True}}
        self.attempts.put(view, {'state': 'resumed', 'resource': rid,
            'source': self.record['resource'], 'session': self.record['session']['id'], 'epoch': 'previous-core'})
        return live, saved

    def actions(self):
        return [action for row in self.policy.card(self.view, self.record, 'No confirmed restored runtime')['items']
                for action in row.get('menu', []) if action.get('command')]

    def test_unimplemented_fresh_has_no_action_or_registration(self):
        self.assertNotIn('agent-restore.fresh', [row['command'] for row in self.actions()])
        from pathlib import Path
        import agent_restore
        source = Path(agent_restore.__file__).read_text()
        self.assertNotIn("('fresh', 'Start fresh agent'", source)

    def test_exact_held_rescue_has_owner_recovery_action(self):
        self.held_rescue()
        row = next(row for row in self.actions() if row['command'] == 'agent-restore.restart_paused')
        self.assertEqual(row['text'], 'Restart this paused saved Pi as owner…')
        self.assertEqual(row['args'], {'view': self.view, 'target_view': 'restored-rescue', 'resource': 'r3'})

    def test_other_or_unknown_session_and_unheld_or_ambiguous_targets_have_no_action(self):
        for changed in ('id', 'file', 'cwd', 'held', 'owner', 'runtime', 'unavailable', 'duplicate'):
            with self.subTest(changed=changed):
                self.setUp()
                live, saved = self.held_rescue()
                if changed == 'id': live['data']['agent']['session']['id'] = 'other'
                elif changed == 'file': live['data']['agent']['session']['native']['file'] = '/other'
                elif changed == 'cwd': live['data']['agent']['session']['cwd'] = '/other'
                elif changed == 'held': self.ext.value('view/restored-rescue')['publication_paused'] = False
                elif changed == 'owner': self.ext.value('view/restored-rescue')['owner'] = 'other'
                elif changed == 'runtime': saved['runtime'] = 'codex'
                elif changed == 'unavailable': live['available'] = False
                else: self.held_rescue('r4', 'restored-second'); self.ext.resources['r3'] = live
                self.assertNotIn('agent-restore.restart_paused', [row['command'] for row in self.actions()])

    def test_refusal_names_recovery_for_this_conversation_or_close(self):
        for rescue in (False, True):
            with self.subTest(rescue=rescue):
                if rescue: self.held_rescue()
                with self.assertRaises(VqroError) as caught:
                    self.policy.unpause_restored({'view': self.view})
                message = str(caught.exception)
                self.assertNotIn('Start fresh', message)
                self.assertIn('— next: ', message)
                self.assertIn('Restart this paused saved Pi as owner' if rescue else 'Close this card', message)
                if rescue: self.assertIn('r3', message)

    def test_all_card_refusals_have_a_working_next_step(self):
        for reason in ('Session already reserved by another pane', 'Account binding unknown after a switch',
                       'Native session reference was not observed', 'Native resume was not confirmed'):
            card = self.policy.card(self.view, self.record, reason)
            self.ext.live[self.view] = card
            popup = self.policy.details({'view': self.view})
            published_view, content = self.ext.published[-1]
            self.assertEqual(published_view, popup['client']['popup']['view'])
            detail = str(content['items'])
            self.assertIn(reason, detail)
            self.assertIn('— next: Close this card', detail)
            self.assertFalse(any(row.get('children') for row in content['items']),
                             'the one Details popup has no nested technical tree')

    def test_non_owner_and_borrowed_initiator_refuse_before_any_effect(self):
        self.held_rescue()
        for caller in ({'principal': 'p:agent', 'initiator': 'p:agent'},
                       {'principal': self.ext.owner(), 'initiator': 'p:agent'}):
            with self.subTest(caller=caller):
                self.ext.caller = lambda: caller
                before = copy.deepcopy(self.ext.writes)
                with self.assertRaises(VqroError):
                    self.policy.restart_paused({'view': self.view, 'target_view': 'restored-rescue', 'resource': 'r3'})
                self.assertEqual(self.ext.writes, before)
                self.assertFalse(self.invokes)

    def test_action_rechecks_target_and_places_before_existing_restart_preview(self):
        self.held_rescue()
        def invoke(name, args):
            self.invokes.append((name, copy.deepcopy(args)))
            if name == 'tabs.show_unplaced':
                self.ext.entries['layout/main'] = {'version': 1, 'value': {'tabs': [
                    {'title': 'Recovered Pi', 'node': {'view': args['view']}}], 'active': 0}}
                return {'view': args['view']}
            if name == 'agents.restart_paused': return {'client': {'popup': {'view': 'agents-restart-confirm'}}}
            raise AssertionError(name)
        self.ext.invoke = invoke
        result = self.policy.restart_paused({'view': self.view, 'target_view': 'restored-rescue', 'resource': 'r3',
                                           'context': {'layout': 'main'}})
        self.assertEqual([name for name, _ in self.invokes], ['tabs.show_unplaced', 'agents.restart_paused'])
        self.assertEqual(self.invokes[-1][1]['view'], 'restored-rescue')
        self.assertEqual(self.invokes[-1][1]['resource'], 'r3')
        self.assertEqual(result['client']['popup']['view'], 'agents-restart-confirm')
        self.assertFalse(self.launches)

    def test_stale_button_does_not_select_a_different_resource(self):
        live, _ = self.held_rescue()
        live['data']['agent']['session']['id'] = 'other'
        with self.assertRaises(VqroError):
            self.policy.restart_paused({'view': self.view, 'target_view': 'restored-rescue', 'resource': 'r3'})
        self.assertFalse(self.invokes)


if __name__ == '__main__':
    unittest.main()
