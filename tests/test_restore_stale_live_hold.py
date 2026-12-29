"""Relay167 UI-only handback; real Restore and Agents.bind, entirely fake Core/native facts."""
import copy
import unittest

import test_agent_restore as restore_fixture
from agent_restore import PREFIX
from agents import Agents
from vqro_ext import VqroError

VIEW = 'agents-r2'
RID = 'r2'
KEY = 'view/' + VIEW
RECORD = PREFIX + VIEW


class StaleLiveHoldTests(unittest.TestCase):
    def setUp(self):
        fixture = restore_fixture.Tests(methodName='runTest')
        fixture.setUp()
        self.fixture, self.ext, self.policy, self.attempts = fixture, fixture.ext, fixture.policy, fixture.attempts
        self.ext.entries['doc/principals/owner'] = {'version': 1, 'value': self.ext.owner()}
        self.ext.caller = lambda: {'principal': self.ext.actor, 'initiator': self.ext.actor}
        self.ext.fresh = lambda: None
        record = self.ext.value(RECORD)
        record.update(resource=RID, runtime='pi', pause_reason='restart', account_unknown=False)
        self.ext.entries[RECORD]['version'] = 4
        self.warning = [{'type': 'text', 'text': 'Testing setup needs review', 'style': 'warn'}]
        self.ext.entries[KEY] = {'version': 7, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': RID, 'agent_binding': True,
            'publication_paused': True, 'title': 'Existing alias', 'agent_notice': copy.deepcopy(self.warning),
            'items': [{'type': 'text', 'text': 'This agent pane is paused.'}]}}
        self.ext.resources[RID]['data']['agent'].update(epoch='bridge-fixture.e1', lifecycle='live')
        self.attempts.put(VIEW, {'epoch': 'historical-core', 'resource': RID, 'source': 'old-fixture',
            'session': 's1', 'confirmed_restore': True, 'binding_version': 7,
            'reason': 'paused for restart; pause could not be recorded'})
        fixture.scope_gates[RID] = {'open': True, 'reason': 'owner reopen', 'principal': self.ext.owner(), 'receipt': 'fixture-open'}
        self.original_marker = copy.deepcopy(self.attempts.get(VIEW))
        self.before_write = self.after_write = None
        self.gate_reads = 0
        self.post_gate_error = False
        self.owners = {VIEW: 'restore'}
        self.policy.cards.add(VIEW)
        def publish(author, view, content):
            if self.owners.get(view) not in (None, author):
                raise VqroError('Live content owned by another publisher', 'conflict')
            if content is None:
                self.owners.pop(view, None)
            else:
                self.owners[view] = author
            self.ext.published.append((view, copy.deepcopy(content)))
        self.ext.publish = lambda view, content: publish('restore', view, content)
        # Keep the actual generic bind/CAS implementation; only its renderer is a fixture.
        self.binder = object.__new__(Agents)
        self.binder.ext = self.ext
        self.binder.published_aliases = {}
        self.binder.agent = lambda args, inspect=False: copy.deepcopy(self.ext.resources[args['resource']])
        self.binder.publish = lambda view, content: publish('agents', view, content)
        self.binder.publish_panel = lambda resource: publish('agents', VIEW, {'items': [{'text': 'live fixture'}]}) \
            if self.ext.value(KEY).get('resource') == resource['id'] else None
        original_apply = self.ext.apply
        def apply(ops, note, *, preconditions=None):
            if self.before_write:
                self.before_write(ops)
            result = original_apply(ops, note, preconditions=preconditions)
            if self.after_write:
                self.after_write(ops)
            return result
        self.ext.apply = apply
        original_invoke = fixture.invoke
        def invoke(name, args):
            if name == 'agents.bind':
                fixture.invokes.append((name, copy.deepcopy(args)))
                return self.binder.bind(args)
            if name == 'coord.scope' and args.get('action') == 'inspect':
                self.gate_reads += 1
                if self.post_gate_error and self.gate_reads > 1:
                    raise VqroError('Current gate unavailable', 'unavailable')
                result = original_invoke(name, args)
                result['expect'].update(control_epoch=self.ext.epoch + ':owner:fixture', control_revision=1)
                return result
            return original_invoke(name, args)
        self.ext.invoke = invoke
        self.ext.writes.clear()
        self.ext.published.clear()

    def act(self):
        try:
            return self.policy.unpause({'view': VIEW})
        except VqroError as error:
            return {'state': 'refused', 'kind': error.kind, 'message': str(error)}

    def released(self):
        return [op for op in self.ext.writes if op['key'] == KEY and op.get('value', {}).get('publication_paused') is False]

    def no_native_or_gate_effects(self):
        self.assertEqual(self.fixture.launches + self.fixture.pauses + self.fixture.resumes + self.ext.effects, [])
        self.assertTrue(all(args.get('action') == 'inspect' for name, args in self.fixture.invokes if name == 'coord.scope'))

    def test_matching_historical_open_releases_presentation_not_native_history(self):
        result = self.act()
        self.assertEqual(result.get('state'), 'pane_hold_released', result)
        self.assertFalse(self.ext.value(KEY)['publication_paused'])
        self.assertEqual(self.ext.value(KEY)['agent_notice'], self.warning)
        self.assertEqual(self.attempts.get(VIEW), self.original_marker)
        self.assertGreaterEqual(self.gate_reads, 2)
        self.no_native_or_gate_effects()

    def test_matching_current_epoch_open_also_releases_without_resuming(self):
        self.attempts.rows[VIEW]['epoch'] = self.ext.epoch
        self.assertEqual(self.act().get('state'), 'pane_hold_released')
        self.assertFalse(self.ext.value(KEY)['publication_paused'])
        self.no_native_or_gate_effects()

    def test_pause_during_release_restores_paused_card_and_preserves_warning(self):
        def after(ops):
            if any(op['key'] == KEY and op.get('value', {}).get('publication_paused') is False for op in ops):
                self.fixture.scope_gates[RID] = {'open': False, 'reason': 'owner pause', 'principal': self.ext.owner()}
        self.after_write = after
        result = self.act()
        self.assertTrue(self.released(), result)
        self.assertEqual(result.get('state'), 'paused', result)
        self.assertTrue(self.ext.value(KEY)['publication_paused'])
        self.assertEqual(self.ext.value(KEY)['agent_notice'], self.warning)
        self.assertTrue(any((body or {}).get('data', {}).get('paused') for _, body in self.ext.published))
        self.no_native_or_gate_effects()

    def test_unknown_post_release_gate_reholds_instead_of_reporting_success(self):
        self.post_gate_error = True
        result = self.act()
        self.assertTrue(self.released(), result)
        self.assertEqual(result.get('state'), 'paused', result)
        self.assertTrue(self.ext.value(KEY)['publication_paused'])
        self.no_native_or_gate_effects()

    def test_negative_identity_authority_and_held_gate_controls_leave_hold(self):
        cases = ('owner_pause', 'default_closed', 'missing_gate', 'non_owner', 'non_owner_initiator',
                 'owner_changed', 'record_resource', 'session', 'file', 'missing_file', 'not_live',
                 'unavailable', 'stale', 'account_unknown', 'later_binding', 'uncertain', 'unconfirmed')
        for case in cases:
            with self.subTest(case=case):
                self.setUp()
                if case in ('owner_pause', 'default_closed'):
                    self.fixture.scope_gates[RID] = {'open': False, 'reason': case, 'principal': self.ext.owner() if case == 'owner_pause' else None}
                elif case == 'missing_gate': self.fixture.scope_gates.pop(RID)
                elif case == 'non_owner': self.ext.actor = 'p:other-fixture'
                elif case == 'non_owner_initiator': self.ext.caller = lambda: {'principal': self.ext.owner(), 'initiator': 'p:other-fixture'}
                elif case == 'owner_changed': self.ext.entries['doc/principals/owner']['value'] = 'p:other-fixture'
                elif case == 'record_resource': self.ext.value(RECORD)['resource'] = 'other-fixture'
                elif case == 'session': self.ext.resources[RID]['data']['agent']['session']['id'] = 'different-fixture'
                elif case == 'file': self.ext.resources[RID]['data']['agent']['session']['native']['file'] = '/other-fixture'
                elif case == 'missing_file': self.ext.resources[RID]['data']['agent']['session']['native'].pop('file')
                elif case == 'not_live': self.ext.resources[RID]['state'] = 'finished'
                elif case == 'unavailable': self.ext.resources[RID]['available'] = False
                elif case == 'stale': self.ext.resources[RID]['stale'] = True
                elif case == 'account_unknown': self.ext.value(RECORD)['account_unknown'] = True
                elif case == 'later_binding': self.ext.entries[KEY]['version'] += 1
                elif case == 'uncertain': self.attempts.rows[VIEW]['state'] = 'unknown'
                elif case == 'unconfirmed': self.attempts.rows[VIEW]['confirmed_restore'] = False
                self.act()
                self.assertEqual(self.released(), [])
                self.assertTrue(self.ext.value(KEY)['publication_paused'])
                self.no_native_or_gate_effects()

    def test_saved_record_change_at_actual_bind_commit_is_CAS_fenced(self):
        def before(ops):
            if any(op['key'] == KEY and op.get('value', {}).get('publication_paused') is False for op in ops):
                self.ext.entries[RECORD]['version'] += 1
        self.before_write = before
        result = self.act()
        self.assertFalse(self.released(), result)
        self.assertTrue(self.ext.value(KEY)['publication_paused'])
        self.no_native_or_gate_effects()

    def test_compensated_hold_can_be_released_after_a_fresh_owner_reopen(self):
        def after(ops):
            if any(op['key'] == KEY and op.get('value', {}).get('publication_paused') is False for op in ops):
                self.fixture.scope_gates[RID] = {'open': False, 'reason': 'owner pause'}
        self.after_write = after
        self.assertEqual(self.act().get('state'), 'paused')
        self.assertEqual(self.attempts.get(VIEW)['epoch'], self.original_marker['epoch'])
        self.assertEqual(self.attempts.get(VIEW)['binding_version'], self.original_marker['binding_version'])
        self.after_write = None
        self.fixture.scope_gates[RID] = {'open': True}
        self.assertEqual(self.act().get('state'), 'pane_hold_released')
        self.assertFalse(self.ext.value(KEY)['publication_paused'])
        self.no_native_or_gate_effects()

    def test_foreign_or_malformed_current_gate_cut_never_releases(self):
        for variant in ('foreign_epoch', 'missing_epoch', 'missing_gates', 'string_open', 'wrong_target', 'unavailable'):
            with self.subTest(variant=variant):
                self.setUp()
                original = self.ext.invoke
                def invoke(name, args):
                    result = original(name, args)
                    if name == 'coord.scope':
                        if variant == 'foreign_epoch': result['expect']['control_epoch'] = 'other-core:owner:fixture'
                        elif variant == 'missing_epoch': result['expect'].pop('control_epoch')
                        elif variant == 'missing_gates': result.pop('gates')
                        elif variant == 'string_open': result['gates'][RID]['open'] = 'true'
                        elif variant == 'wrong_target': result['targets'] = ['other-fixture']
                        else: raise VqroError('Gate unavailable', 'unavailable')
                    return result
                self.ext.invoke = invoke
                self.act()
                self.assertFalse(self.released())
                self.assertTrue(self.ext.value(KEY)['publication_paused'])
                self.no_native_or_gate_effects()

    def test_native_lifecycle_or_epoch_unknown_does_not_release(self):
        for changes in ({'lifecycle': 'ended'}, {'epoch': None}):
            with self.subTest(changes=changes):
                self.setUp()
                self.ext.resources[RID]['data']['agent'].update(changes)
                self.act()
                self.assertFalse(self.released())
                self.assertTrue(self.ext.value(KEY)['publication_paused'])

    def test_owner_version_change_with_same_owner_is_still_CAS_fenced(self):
        def before(ops):
            if any(op['key'] == KEY and op.get('value', {}).get('publication_paused') is False for op in ops):
                self.ext.entries['doc/principals/owner']['version'] += 1
        self.before_write = before
        self.assertEqual(self.act().get('state'), 'refused')
        self.assertFalse(self.released())
        self.no_native_or_gate_effects()

    def test_later_resource_binding_is_preserved_when_compensation_is_needed(self):
        def after(ops):
            if any(op['key'] == KEY and op.get('value', {}).get('publication_paused') is False for op in ops):
                self.ext.entries[KEY]['version'] += 1
                self.ext.value(KEY).update(resource='later-fixture', title='Owner replacement')
                self.ext.entries[RECORD]['version'] += 1
                self.ext.value(RECORD)['resource'] = 'later-fixture'
                self.fixture.scope_gates[RID] = {'open': False, 'reason': 'owner pause'}
        self.after_write = after
        result = self.act()
        self.assertTrue(self.released())
        self.assertNotEqual(result.get('state'), 'pane_hold_released')
        self.assertIn('unconfirmed', result.get('message', ''))
        self.assertEqual(self.ext.value(KEY)['resource'], 'later-fixture')
        self.assertEqual(self.ext.value(KEY)['title'], 'Owner replacement')
        self.assertEqual(self.attempts.get(VIEW), self.original_marker)
        self.no_native_or_gate_effects()

    def test_compensation_CAS_loss_preserves_later_writer_and_reports_uncertainty(self):
        def after(ops):
            if any(op['key'] == KEY and op.get('value', {}).get('publication_paused') is False for op in ops):
                self.fixture.scope_gates[RID] = {'open': False}
        def before(ops):
            if any(op['key'] == KEY and op.get('value', {}).get('publication_paused') is True for op in ops):
                self.ext.entries[KEY]['version'] += 1
                self.ext.value(KEY)['resource'] = 'later-fixture'
        self.after_write, self.before_write = after, before
        result = self.act()
        self.assertEqual(result.get('state'), 'refused')
        self.assertIn('unconfirmed', result.get('message', ''))
        self.assertEqual(self.ext.value(KEY)['resource'], 'later-fixture')
        self.no_native_or_gate_effects()

    def test_later_already_paused_owner_presentation_is_not_rewritten(self):
        def after(ops):
            if any(op['key'] == KEY and op.get('value', {}).get('publication_paused') is False for op in ops):
                self.ext.entries[KEY]['version'] += 1
                self.ext.value(KEY).update(publication_paused=True, title='Later owner hold')
                self.fixture.scope_gates[RID] = {'open': False}
        self.after_write = after
        self.assertEqual(self.act().get('state'), 'paused')
        self.assertEqual(self.ext.value(KEY)['title'], 'Later owner hold')
        self.assertEqual(self.attempts.get(VIEW), self.original_marker)
        self.no_native_or_gate_effects()

    def test_only_selected_alias_is_released(self):
        other = copy.deepcopy(self.ext.entries[KEY])
        self.ext.entries['view/other-fixture-alias'] = other
        self.assertEqual(self.act().get('state'), 'pane_hold_released')
        self.assertTrue(self.ext.value('view/other-fixture-alias')['publication_paused'])
        self.assertEqual(self.ext.entries['view/other-fixture-alias'], other)
        self.no_native_or_gate_effects()

    def test_bind_rejects_non_list_preconditions_before_any_write(self):
        for invalid in (None, {}, 'not-workspace-fences'):
            with self.subTest(invalid=invalid):
                before = copy.deepcopy(self.ext.entries)
                with self.assertRaises(VqroError):
                    self.binder.bind({'view': VIEW, 'resource': RID, 'expect': 7, 'preconditions': invalid})
                self.assertEqual(self.ext.entries, before)

    def test_adopted_lost_release_reply_is_not_replayed_and_can_be_reheld(self):
        def after(ops):
            if any(op['key'] == KEY and op.get('value', {}).get('publication_paused') is False for op in ops):
                self.fixture.scope_gates[RID] = {'open': False}
                raise VqroError('Adopted binding reply unconfirmed', 'durability_unconfirmed')
        self.after_write = after
        self.assertEqual(self.act().get('state'), 'paused')
        self.assertEqual(len(self.released()), 1)
        self.assertTrue(self.ext.value(KEY)['publication_paused'])
        self.no_native_or_gate_effects()


if __name__ == '__main__':
    unittest.main()
