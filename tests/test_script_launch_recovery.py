"""Post-spawn script recovery retains observed effects; continuation never replays spawn."""
import copy
import time
import unittest
from unittest.mock import patch

from agent_fixture import FakeCore
import pi
from agent_launch import membership_failed
import test_script_pilots as pilots
from vqro_ext import VqroError


class ScriptLaunchRecovery(unittest.TestCase):
    def test_helpers_conflict_after_spawn_returns_evidence_without_recovery_popup(self):
        core = FakeCore('pi')
        pi.Pi(core)
        core._command_context.interaction = 'script'
        captured = {'_helpers': {'owner': {'principal':'p:parent','identity':{'resource':'parent'}},
            'layout':'main','expect':1,'path':[0],'stack_id':None}}
        original = core.invoke
        def invoke(name, args=None):
            if name == 'collections.observe':
                raise VqroError('launch destination changed', 'conflict')
            return original(name, args)
        with patch('collections_state.prepare_launch', return_value=captured), \
             patch.object(core, 'invoke', side_effect=invoke), patch('agent_restore.record_launch'):
            result = core.handlers['pi.new']({'account':'normal'})
        self.assertEqual(sum(method == 'resource.spawn' for method, _ in core.calls), 1)
        self.assertEqual(result['outcome'], 'observed')
        self.assertEqual(result['state'], 'indeterminate')
        self.assertFalse(result['ready'])
        self.assertEqual(result['membership']['state'], 'failed')
        self.assertEqual(result['next']['text'], 'inspect the original delivery; do not resend.')
        self.assertFalse(result.get('client', {}).get('popup'))
        self.assertFalse(any(key.startswith('launch-membership-recovery-') for key in core.live))
        self.assertFalse(any(key.startswith('view/launch-membership-recovery-') for key in core.entries))

    def test_terminal_recovery_is_structured_in_script_and_remains_popup_interactively(self):
        core = FakeCore('pi')
        core._command_context.interaction = 'script'
        result = membership_failed(core, 'host', VqroError('not observed', 'unavailable'), terminal_view=True)
        self.assertEqual(result['resource'], 'host')
        self.assertEqual(result['state'], 'indeterminate')
        self.assertEqual(result['next']['argv'][:3], ['vqro', 'call', 'resource.list'])
        self.assertEqual((core.transactions, core.calls, core.notices, core.live), ([], [], [], {}))
        core._command_context.interaction = 'interactive'
        result = membership_failed(core, 'host', VqroError('not observed', 'unavailable'), terminal_view=True)
        self.assertIn('popup', result['client'])
        self.assertTrue(core.live)

    def test_cached_interactive_popup_is_not_returned_by_script_finisher(self):
        core = FakeCore('pi')
        app = pi.Pi(core)
        core._command_context.interaction = 'script'
        host = {'id':'r1','kind':'terminal','state':'live','available':True}
        core.resources['r1'] = host
        record = {'host':copy.deepcopy(host), 'stage':'set_up', 'answer':{
            'outcome':'observed','ready':True,'client':{'popup':{'view':'prior-interactive-recovery'}}}}
        answer = core._agent_launches.completed_reply(record, 'r1', time.monotonic()+10)
        self.assertEqual(answer['outcome'], 'observed')
        self.assertEqual(answer['state'], 'already_set_up')
        self.assertFalse(answer['client'].get('popup'))
        self.assertTrue(answer['popup_omitted'])
        self.assertIn('next', answer)
        self.assertIn('popup', record['answer']['client'], 'reading must not rewrite the original receipt')
        self.assertFalse(any(method == 'resource.spawn' for method, _ in core.calls))

    def test_starting_reply_names_a_qualified_pi_finish_chain(self):
        core = FakeCore('pi')
        pi.Pi(core)
        core._command_context.interaction = 'script'
        with patch('agent_launch_wait.SETUP_RESERVE', 1000000):
            result = core.handlers['pi.new']({'account':'normal'})
        self.assertEqual(result['state'], 'starting')
        self.assertEqual(core.command_metadata['pi.finish_launch']['execution'], {'script':True})
        fixture = pilots.ScriptSend()
        fixture.setUp()
        self.assertEqual(fixture.core.command_metadata['agents.finish_launch']['execution'], {'script':True})
        self.assertEqual(result['next']['argv'][:3], ['vqro','run','agents.finish_launch'])
        self.assertEqual(sum(method == 'resource.spawn' for method, _ in core.calls), 1)


if __name__ == '__main__':
    unittest.main()
