"""Relay145 OFFLINE placement/phantom/pre-dispatch recovery regressions; no native proof."""
import copy
import unittest

import test_agent_restore as fixture
import test_agent_restore_reopen as reopen_fixture
from agent_restore import PREFIX, agent_restore_views, record_fingerprint, record_launch
from vqro_ext import VqroError, views_in


class RestoreLayoutAndPhantoms(unittest.TestCase):
    setUp = fixture.Tests.setUp
    invoke = fixture.Tests.invoke
    done = fixture.Tests.done
    public_binding_harness = fixture.Tests.public_binding_harness
    human_rebind = fixture.Tests.human_rebind
    unrecorded = fixture.Tests.unrecorded

    def layouts(self, original='agents-r2'):
        self.ext.entries['layout/main'] = {'version': 2, 'value': {'tabs': [
            {'title': 'Scratch', 'node': {'view': 'scratch'}}], 'active': 0}}
        self.ext.entries['layout/ws-coop'] = {'version': 8, 'value': {'tabs': [
            {'title': 'Before', 'node': {'view': 'before'}},
            {'title': 'Original', 'node': {'view': original}},
            {'title': 'After', 'node': {'view': 'after'}}], 'active': 1}}
        self.ext.entries['workspace/active'] = {'version': 1, 'value': {'layout': 'main'}}

    def test_rescue_visible_adjacent_original_in_original_not_active_workspace(self):
        controller, _ = self.public_binding_harness()
        self.layouts()
        self.resumed = True
        original = self.ext.invoke
        def invoke(name, args):
            if name == 'pi.restore':
                self.human_rebind(controller)
            return original(name, args)
        self.ext.invoke = invoke
        scratch = copy.deepcopy(self.ext.entries['layout/main'])
        self.done()
        self.policy.reconcile()
        rescued = next(v for v in agent_restore_views(self.ext) if v.startswith('restored-'))
        tabs = self.ext.value('layout/ws-coop')['tabs']
        self.assertEqual([t['node']['view'] for t in tabs], ['before', 'agents-r2', rescued, 'after'])
        self.assertEqual(self.ext.entries['layout/main'], scratch)
        self.assertEqual(self.ext.value('workspace/active'), {'layout': 'main'})
        self.assertEqual(len(self.launches), 1)

    def test_rescue_creation_and_original_workspace_placement_are_one_transaction(self):
        controller, _ = self.public_binding_harness()
        self.layouts()
        self.resumed = True
        invoke = self.ext.invoke
        def selected(name, args):
            if name == 'pi.restore':
                self.human_rebind(controller)
            return invoke(name, args)
        self.ext.invoke = selected
        apply = self.ext.apply
        saw = []
        def atomic(ops, note, **kwargs):
            created = [op for op in ops if op['op'] == 'set' and op['key'].startswith('view/restored-')
                       and self.ext.version(op['key']) == 0]
            if created:
                saw.append(True)
                new_view = created[0]['key'][5:]
                self.assertTrue(any(op['op'] == 'set' and op['key'] == 'layout/ws-coop'
                                    and new_view in views_in(op['value']) for op in ops),
                                'never expose a resumed rescue view without visible placement')
            return apply(ops, note, **kwargs)
        self.ext.apply = atomic
        self.done()
        self.policy.reconcile()
        self.assertTrue(saw)
        self.assertEqual(len(self.launches), 1)

    def test_rescue_layout_cas_churn_retries_presentation_not_native_resume(self):
        controller, _ = self.public_binding_harness()
        self.layouts()
        self.resumed = True
        invoke = self.ext.invoke
        def selected(name, args):
            if name == 'pi.restore':
                self.human_rebind(controller)
            return invoke(name, args)
        self.ext.invoke = selected
        apply = self.ext.apply
        raced = []
        def changed(ops, note, **kwargs):
            if not raced and any(op['key'].startswith('view/restored-') and op['op'] == 'set'
                                 and self.ext.version(op['key']) == 0 for op in ops):
                raced.append(True)
                layout = copy.deepcopy(self.ext.value('layout/ws-coop'))
                layout['tabs'].append({'title': 'Concurrent user tab', 'node': {'view': 'user-tab'}})
                apply([{'op': 'set', 'key': 'layout/ws-coop', 'value': layout,
                        'expect': self.ext.version('layout/ws-coop')}], 'human layout change')
            return apply(ops, note, **kwargs)
        self.ext.apply = changed
        self.done()
        self.policy.reconcile()
        self.assertTrue(raced)
        rescued = next(v for v in agent_restore_views(self.ext) if v.startswith('restored-'))
        self.assertIn(rescued, views_in(self.ext.value('layout/ws-coop')))
        self.assertIn('user-tab', views_in(self.ext.value('layout/ws-coop')))
        self.assertEqual(len(self.launches), 1)

    def test_rescue_stack_placement_preserves_existing_slot_identity(self):
        self.layouts()
        root = self.ext.entries['layout/ws-coop']['value']
        root.update(presentation='stack', id='coop-stack')
        for index, tab in enumerate(root['tabs']):
            tab.update(id='slot-' + str(index), expanded=True)
        ops = self.policy.rescue_layout_ops('agents-r2', 'restored-case', 'Restored')
        value = next(op['value'] for op in ops if op['key'] == 'layout/ws-coop')
        self.assertEqual([tab['node']['view'] for tab in value['tabs']],
                         ['before', 'agents-r2', 'restored-case', 'after'])
        self.assertEqual([tab['id'] for tab in value['tabs'] if tab['node']['view'] != 'restored-case'],
                         ['slot-0', 'slot-1', 'slot-2'])
        self.assertEqual(len({tab['id'] for tab in value['tabs']}), 4)
        self.assertFalse(value['tabs'][2]['expanded'])
        self.assertFalse(self.launches)

    def test_removed_original_occurrence_uses_captured_workspace_not_active(self):
        self.layouts()
        self.attempts.put('agents-r2', {'source_placement': self.policy.source_placement('agents-r2')})
        self.ext.entries['layout/ws-coop']['value']['tabs'].pop(1)
        ops = self.policy.rescue_layout_ops('agents-r2', 'restored-case', 'Restored')
        value = next(op['value'] for op in ops if op['key'] == 'layout/ws-coop')
        self.assertIn('restored-case', views_in(value))
        self.assertFalse(any(op['key'] == 'layout/main' for op in ops))
        self.assertFalse(self.launches)

    def test_deleted_original_workspace_is_not_recreated(self):
        self.layouts()
        self.attempts.put('agents-r2', {'source_placement': self.policy.source_placement('agents-r2')})
        self.ext.entries.pop('layout/ws-coop')
        ops = self.policy.rescue_layout_ops('agents-r2', 'restored-case', 'Restored')
        self.assertFalse(any(op['key'] == 'layout/ws-coop' for op in ops))
        self.assertTrue(any(op['key'] == 'layout/main' and 'restored-case' in views_in(op['value']) for op in ops))
        self.assertFalse(self.launches)

    def test_unplaced_canonical_phantom_cannot_win_launch_over_placed_original(self):
        old_view, original_view = 'agents-r2', 'agents-r20'
        for prefix in ('view/', PREFIX):
            self.ext.entries[prefix + original_view] = copy.deepcopy(self.ext.entries[prefix + old_view])
        self.layouts(original_view)
        fixture.ended_source(self.ext)
        self.resumed = True
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.launches[0]['view'], original_view)
        self.assertEqual(self.ext.value('view/' + original_view)['resource'], 'r3')
        self.assertFalse(any(v.startswith('restored-') for v in agent_restore_views(self.ext)))

    def test_in_place_rebind_retains_new_canonical_restart_metadata(self):
        fixture.ended_source(self.ext)
        self.resumed = True
        original = self.ext.invoke
        def invoke(name, args):
            result = original(name, args)
            if name == 'pi.restore':
                # The ordinary launcher records its canonical new view before restore rebinds.
                self.ext.entries['view/agents-r3'] = {'version': 1, 'value': {
                    'kind': 'panel', 'owner': 'agents', 'resource': 'r3', 'agent_binding': True}}
                record_launch(self.ext, self.ext.resources['r3'], 'agents-r3', 'pi',
                              {'configuration': 'selected', 'account': None})
            return result
        self.ext.invoke = invoke
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.ext.value('view/agents-r2')['resource'], 'r3')
        self.assertIn(PREFIX + 'agents-r3', self.ext.entries,
                      'retain the descriptor: unseen new layout keys can already reference this alias')
        self.assertEqual(self.ext.value(PREFIX + 'agents-r3')['restore_via'], 'agents-r2')
        self.assertEqual(self.ext.value(PREFIX + 'agents-r2')['configuration'], 'selected',
                         'preserve the richer acknowledged launcher metadata before retiring its duplicate')

    def test_canonical_with_unknown_native_attempt_keeps_record_and_protected_claim(self):
        fixture.ended_source(self.ext)
        self.resumed = True
        original = self.ext.invoke
        prior = {'epoch': self.ext.epoch, 'state': 'unknown', 'source': 'r2'}
        def invoke(name, args):
            result = original(name, args)
            if name == 'pi.restore':
                record_launch(self.ext, self.ext.resources['r3'], 'agents-r3', 'pi')
                self.attempts.put('agents-r3', prior)
            return result
        self.ext.invoke = invoke
        self.done()
        self.policy.reconcile()
        self.assertIn(PREFIX + 'agents-r3', self.ext.entries)
        self.assertEqual(self.attempts.get('agents-r3'), prior)
        self.assertEqual(len(self.launches), 1)

    def test_unplaced_canonical_is_not_re_adopted_when_an_exact_bound_record_exists(self):
        saved = copy.deepcopy(self.ext.value(PREFIX + 'agents-r2'))
        self.unrecorded()
        self.ext.entries[PREFIX + 'agents-r20'] = {'version': 1, 'value': saved}
        self.ext.entries['view/agents-r20'] = {'version': 1, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': 'r2', 'agent_binding': True}}
        self.policy.reconcile()
        self.assertNotIn(PREFIX + 'agents-r2', self.ext.entries)
        self.assertIn(PREFIX + 'agents-r20', self.ext.entries)
        self.assertFalse(self.launches)

    def test_placed_canonical_can_be_adopted_as_an_intentional_alias(self):
        saved = copy.deepcopy(self.ext.value(PREFIX + 'agents-r2'))
        self.unrecorded()
        self.ext.entries[PREFIX + 'agents-r20'] = {'version': 1, 'value': saved}
        self.ext.entries['view/agents-r20'] = {'version': 1, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': 'r2', 'agent_binding': True}}
        self.layouts()
        self.policy.reconcile()
        self.assertIn(PREFIX + 'agents-r2', self.ext.entries)
        self.assertIn(PREFIX + 'agents-r20', self.ext.entries)
        self.assertFalse(self.launches)

    def test_source_generates_durable_pre_dispatch_proof_without_native_call(self):
        self.ext.entries['view/agents-r2']['value']['agent_binding'] = True
        fixture.ended_source(self.ext)
        original = self.policy.binding_snapshot
        injected = []
        def binding(view, record, expected_version=None):
            if not injected and (self.attempts.get(view) or {}).get('dispatch_phase') == 'not_started':
                injected.append(True)
                from agent_restore import ViewSuperseded
                raise ViewSuperseded()
            return original(view, record, expected_version)
        self.policy.binding_snapshot = binding
        self.done()
        self.policy.reconcile()
        proof = self.attempts.get('agents-r2')
        self.assertTrue(injected)
        self.assertEqual(proof['state'], 'superseded')
        self.assertEqual(proof['dispatch_phase'], 'not_started')
        self.assertNotIn('resource', proof)
        self.assertTrue(self.policy.pre_dispatch_reopen('agents-r2', self.ext.entries[PREFIX + 'agents-r2'],
            self.ext.entries['view/agents-r2'], proof, self.ext.epoch))
        self.assertFalse(self.launches)

    def test_native_dispatch_is_durably_marked_before_invoke(self):
        fixture.ended_source(self.ext)
        self.resumed = True
        original = self.ext.invoke
        observed = []
        def invoke(name, args):
            if name == 'pi.restore':
                marker = self.attempts.get(args['view'])
                self.assertEqual(marker['dispatch_phase'], 'dispatched')
                self.assertEqual(marker['record_fingerprint'], record_fingerprint(args['record']))
                self.assertTrue(marker['binding_identity']['publication_paused'])
                observed.append(copy.deepcopy(marker))
            return original(name, args)
        self.ext.invoke = invoke
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(observed), 1)
        self.assertEqual(len(self.launches), 1)

    def test_placed_alias_restore_record_is_not_pruned_as_a_phantom(self):
        fixture.ended_source(self.ext)
        self.resumed = True
        self.layouts()
        original = self.ext.invoke
        def invoke(name, args):
            result = original(name, args)
            if name == 'pi.restore':
                self.ext.entries['view/agents-r3'] = {'version': 1, 'value': {
                    'kind': 'panel', 'owner': 'agents', 'resource': 'r3', 'agent_binding': True}}
                record_launch(self.ext, self.ext.resources['r3'], 'agents-r3', 'pi',
                              {'configuration': 'selected', 'account': None})
                layout = copy.deepcopy(self.ext.value('layout/ws-coop'))
                layout['tabs'].append({'node': {'view': 'agents-r3'}})
                self.ext.apply([{'op': 'set', 'key': 'layout/ws-coop', 'value': layout,
                                 'expect': self.ext.version('layout/ws-coop')}], 'human opens alias')
            return result
        self.ext.invoke = invoke
        self.done()
        self.policy.reconcile()
        self.assertIn(PREFIX + 'agents-r3', self.ext.entries)
        self.assertEqual(self.ext.value('view/agents-r3')['resource'], 'r3')
        self.assertEqual(len(self.launches), 1)


class PreDispatchReopen(unittest.TestCase):
    setUp = reopen_fixture.ReopenTests.setUp
    call = reopen_fixture.ReopenTests.call
    prepare = reopen_fixture.ReopenTests.prepare

    def paused_pre_dispatch(self, phase='not_started'):
        self.ext.entries['view/' + self.view] = {'version': 51, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': self.record['resource'],
            'agent_binding': True, 'publication_paused': True,
            'items': [{'type': 'text', 'text': 'This agent pane is paused.'}]}}
        layout = self.ext.value('layout/main')
        layout['tabs'].append({'node': {'view': self.view}})
        proof = {'state': 'superseded', 'epoch': self.ext.epoch, 'source': self.record['resource'],
                 'dispatch_phase': phase, 'record_fingerprint': record_fingerprint(self.record),
                 'record_version': self.ext.version(self.key),
                 'binding_identity': self.policy.binding_identity(self.ext.value('view/' + self.view)),
                 'reason': 'pane changed before dispatch'}
        self.attempts.put(self.view, proof)
        return proof

    def test_owner_reopens_proven_pre_dispatch_superseded_existing_paused_card_once(self):
        proof = self.paused_pre_dispatch()
        layout = copy.deepcopy(self.ext.entries['layout/main'])
        _, args = self.prepare()
        self.assertEqual(self.attempts.get(self.view), proof, 'preview never clears the old journal')
        result = self.policy.reopen_confirm(args)
        self.assertEqual(result['state'], 'resumed')
        self.assertEqual(len(self.base.launches), 1)
        self.assertEqual(self.ext.value('view/' + self.view)['resource'], 'r3')
        self.assertEqual(self.ext.entries['layout/main'], layout, 'reuse the original pane, no new tab')
        from agent_restore import reopen_key
        retained = self.attempts.get(reopen_key(self.view, proof['record_version']))
        self.assertEqual(retained['previous_attempt'], proof, 'retain original proof in protected one-shot intent')
        with self.assertRaises(VqroError):
            self.policy.reopen_confirm(args)
        self.assertEqual(len(self.base.launches), 1)

    def test_post_dispatch_or_ambiguous_supersede_stays_refused(self):
        for phase in ('dispatched', 'unknown', None):
            with self.subTest(phase=phase):
                self.setUp()
                proof = self.paused_pre_dispatch(phase)
                if phase is None:
                    proof.pop('dispatch_phase')
                    self.attempts.put(self.view, proof)
                with self.assertRaises(VqroError):
                    self.prepare()
                self.assertEqual(self.attempts.get(self.view), proof)
                self.assertFalse(self.base.launches)

    def test_current_human_retarget_is_not_stolen_by_pre_dispatch_reopen(self):
        proof = self.paused_pre_dispatch()
        self.ext.entries['view/' + self.view]['value']['resource'] = 'human-selection'
        with self.assertRaises(VqroError):
            self.prepare()
        self.assertEqual(self.attempts.get(self.view), proof)
        self.assertFalse(self.base.launches)

    def test_pre_dispatch_proof_refuses_changed_restore_token_or_collections_binding(self):
        for field in ('restore_token', 'collections_binding'):
            with self.subTest(field=field):
                self.setUp()
                self.paused_pre_dispatch()
                self.ext.entries['view/' + self.view]['value'][field] = {'changed': True}
                with self.assertRaises(VqroError):
                    self.prepare()
                self.assertFalse(self.base.launches)

    def test_pre_dispatch_proof_cannot_follow_a_changed_record(self):
        self.paused_pre_dispatch()
        self.ext.entries[self.key]['value']['session']['id'] = 'other-session'
        with self.assertRaises(VqroError):
            self.prepare()
        self.assertFalse(self.base.launches)


if __name__ == '__main__':
    unittest.main()
