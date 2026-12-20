"""Trusted shared-launch hook timing; private event core, no native runtime."""
import unittest
from unittest.mock import patch
from test_agent_launch_events import EventCore
from codex import Codex
from agent_launch import launch
from vqro_ext import VqroError


class RestartSpawnWitnessTests(unittest.TestCase):
    def run_launch(self, hook):
        core = EventCore()
        Codex(core)
        core.before_spawn_reply = core.register_agent
        original = core.call
        def call(method, args=None):
            result = original(method, args)
            if method == 'resource.spawn': result['effect'] = 'actual-local-spawn'
            return result
        core.call = call
        with patch('agent_notices_setup.finish_launch') as ordinary:
            answer = launch(core, {'provider':'fixture','argv':['fake-bridge']}, brand='Restart fixture',
                initialize_route=lambda _rid: {}, show_agent=lambda _rid: {}, show_terminal=lambda _rid: {},
                expected_agents=1, restart_witness=hook)
            ordinary.assert_not_called()
        return core, answer

    def test_immediate_local_reply_is_the_only_witness_input_and_no_fresh_receipt(self):
        witnessed = []
        core, answer = self.run_launch(lambda reply: witnessed.append(reply) or {'state':'witnessed'})
        self.assertEqual(len(witnessed), 1)
        self.assertEqual(witnessed[0]['effect'], 'actual-local-spawn')
        self.assertEqual(witnessed[0]['resource']['id'], answer['host'])
        self.assertTrue(answer['ready'])
        self.assertEqual(sum(name == 'resource.spawn' for name, _ in core.calls), 1)

    def test_failed_witness_still_reports_the_observed_host_and_never_respawns(self):
        def failed(_reply): raise VqroError('witness acknowledgement lost', 'indeterminate')
        core, answer = self.run_launch(failed)
        self.assertEqual(answer['host'], 'r1')
        self.assertEqual(answer['notices']['state'], 'unconfirmed')
        self.assertEqual(sum(name == 'resource.spawn' for name, _ in core.calls), 1)


if __name__ == '__main__': unittest.main()
