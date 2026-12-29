"""Deterministic OFFLINE restore publication/CAS races; never native qualification."""
import copy
import unittest

import test_agent_restore as fixture
from agent_restore import PREFIX, agent_restore_views
from vqro_ext import VqroError


class PublicationRaces(unittest.TestCase):
    setUp = fixture.Tests.setUp
    invoke = fixture.Tests.invoke
    done = fixture.Tests.done
    public_binding_harness = fixture.Tests.public_binding_harness
    human_rebind = fixture.Tests.human_rebind
    assert_human_binding_preserved = fixture.Tests.assert_human_binding_preserved

    def publish_items(self, view):
        key = 'view/' + view
        value = copy.deepcopy(self.ext.value(key))
        value['items'] = [{'type': 'text', 'text': 'This agent pane is paused.'}]
        self.ext.apply([{'op': 'set', 'key': key, 'value': value,
                         'expect': self.ext.version(key)}], 'agents: contribute')

    def assert_original_completed_once(self):
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.ext.value('view/agents-r2')['resource'], 'r3')
        self.assertFalse(self.ext.value('view/agents-r2')['publication_paused'])
        self.assertEqual(self.attempts.get('agents-r2')['state'], 'resumed')
        self.assertFalse(any(view.startswith('restored-') for view in agent_restore_views(self.ext)))
        self.assertFalse(self.resumes)

    def test_missing_bind_ack_is_unavailable_not_matching_readback_success(self):
        for malformed in (None, {}):
            with self.subTest(reply=malformed):
                self.setUp()
                record = copy.deepcopy(self.ext.value(PREFIX + 'agents-r2'))
                binding = copy.deepcopy(self.ext.entries['view/agents-r2'])
                original = self.ext.invoke
                def invoke(name, args):
                    result = original(name, args)
                    return malformed if name == 'agents.bind' else result
                self.ext.invoke = invoke
                with self.assertRaises(VqroError) as caught:
                    self.policy.bind_presentation('agents-r2', record, binding, None)
                self.assertEqual(caught.exception.kind, 'unavailable')
                self.assertFalse(self.launches)

    def test_own_paused_items_after_claim_before_dispatch_do_not_supersede(self):
        fixture.ended_source(self.ext)
        self.resumed = True
        original = self.ext.invoke
        fired = []
        def invoke(name, args):
            result = original(name, args)
            if name == 'agents.bind' and args.get('resource') is None and not fired:
                fired.append(True)
                self.publish_items(args['view'])
            return result
        self.ext.invoke = invoke
        self.done()
        self.policy.reconcile()
        self.assertTrue(fired)
        self.assert_original_completed_once()

    def test_own_items_during_one_native_resume_keep_original_binding(self):
        fixture.ended_source(self.ext)
        self.resumed = True
        original = self.ext.invoke
        def invoke(name, args):
            result = original(name, args)
            if name == 'pi.restore':
                self.publish_items(args['view'])
            return result
        self.ext.invoke = invoke
        self.done()
        self.policy.reconcile()
        self.assert_original_completed_once()

    def test_own_items_between_final_read_and_atomic_binding_cas_retry_only_ui(self):
        fixture.ended_source(self.ext)
        self.resumed = True
        original = self.ext.apply
        fired = []
        def apply(ops, note, **kwargs):
            if note == 'agent-restore: commit observed runtime and view binding' and not fired:
                fired.append(True)
                self.publish_items('agents-r2')
            return original(ops, note, **kwargs)
        self.ext.apply = apply
        self.done()
        self.policy.reconcile()
        self.assertTrue(fired)
        self.assert_original_completed_once()

    def test_rescue_own_items_before_bind_complete_handoff_and_owner_unpause(self):
        controller, _ = self.public_binding_harness()
        self.resumed = True
        original = self.ext.invoke
        fired = []
        def invoke(name, args):
            if name == 'pi.restore':
                self.human_rebind(controller)  # genuine original retarget must win
            if name == 'agents.bind' and args['view'].startswith('restored-') and not fired:
                fired.append(args['view'])
                self.publish_items(args['view'])  # actual v195/196 -> publisher v197 shape
            return original(name, args)
        self.ext.invoke = invoke
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.ext.value('view/agents-r2')['resource'], 'r8')
        self.assertEqual(len(fired), 1)
        view = fired[0]
        self.assertEqual(self.ext.value('view/' + view)['resource'], 'r3')
        self.assertFalse(self.ext.value('view/' + view)['publication_paused'])
        result = self.policy.unpause({'view': view})
        self.assertTrue(any(row.get('agent') == 'r3' and row.get('state') == 'unpaused'
                            for row in result['members']))
        self.assertEqual(len(self.resumes), 1)
        self.assertEqual(len(self.launches), 1)  # presentation retry is never native retry

    def test_real_retarget_before_native_dispatch_still_prevents_launch(self):
        controller, core = self.public_binding_harness()
        original = self.ext.invoke
        fired = []
        def invoke(name, args):
            result = original(name, args)
            if name == 'agents.bind' and args.get('resource') is None and not fired:
                fired.append(True)
                self.human_rebind(controller)
            return result
        self.ext.invoke = invoke
        self.done()
        self.policy.reconcile()
        self.assertFalse(self.launches)
        self.assert_human_binding_preserved(core)

    def test_real_rescue_retarget_is_not_overwritten_by_ui_retry(self):
        controller, _ = self.public_binding_harness()
        self.resumed = True
        original = self.ext.invoke
        changed = []
        def invoke(name, args):
            if name == 'pi.restore':
                self.human_rebind(controller)
            if name == 'agents.bind' and args['view'].startswith('restored-') and not changed:
                changed.append(args['view'])
                controller.bind({'view': args['view'], 'resource': 'r8'})
            return original(name, args)
        self.ext.invoke = invoke
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.ext.value('view/' + changed[0])['resource'], 'r8')
        self.assertFalse(self.resumes)

    def test_semantic_binding_changes_during_resume_still_supersede(self):
        for field, value in (('resource', 'r8'), ('owner', 'other-extension'),
                             ('agent_binding', False), ('publication_paused', False)):
            with self.subTest(field=field):
                self.setUp()
                self.public_binding_harness()
                self.resumed = True
                original = self.ext.invoke
                def invoke(name, args):
                    result = original(name, args)
                    if name == 'pi.restore':
                        key = 'view/' + args['view']
                        changed = copy.deepcopy(self.ext.value(key))
                        changed[field] = value
                        self.ext.apply([{'op': 'set', 'key': key, 'value': changed,
                                         'expect': self.ext.version(key)}], 'human binding change')
                    return result
                self.ext.invoke = invoke
                self.done()
                self.policy.reconcile()
                self.assertEqual(len(self.launches), 1)
                self.assertEqual(self.ext.value('view/agents-r2')[field], value)
                self.assertEqual(self.attempts.get('agents-r2')['state'], 'superseded')
                self.assertFalse(self.resumes)


if __name__ == '__main__':
    unittest.main()
