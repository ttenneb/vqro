"""Launch side effects stay one-shot even if optional notice setup fails."""
import copy
import os
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))))
from agent_fixture import FakeCore
from agent_launch import launch
from vqro_ext import VqroError


class Core(FakeCore):
    def __init__(self):
        super().__init__('pi')
        self.resources['r3'] = {'id': 'r3', 'kind': 'agent', 'principal': 'p:parent', 'available': True}
        self.logs = []
        self.failure = None
    def log(self, *args): self.logs.append(args)
    def invoke(self, name, args=None):
        if name.startswith('coordination.'):
            self.calls.append((name, copy.deepcopy(args)))
            if name.endswith('window'): return {'epoch': 'window'}
            if self.failure: raise VqroError('refused', self.failure)
            return {'state': 'accepted'}
        if name == 'agent-notices.setup':
            self.calls.append((name, copy.deepcopy(args)))
            return {'state': 'armed'}
        return super().invoke(name, args)


class LaunchTests(unittest.TestCase):
    def run_launch(self, core):
        return launch(core, {'bridge': True, 'argv': ['never-run']}, brand='Pi', initialize_route=lambda _: None)
    def test_agent_launcher_is_recorded_and_never_attempts_to_issue_grants(self):
        core = Core(); core.caller_record = dict.fromkeys(('principal', 'actor', 'initiator'), 'p:parent')
        result = self.run_launch(core)
        record = core.value('doc/agent-restore/views/agents-r2')
        self.assertEqual(record['notice_parent']['agent'], 'r3')
        self.assertEqual(result['notices']['state'], 'armed')
        self.assertFalse(any(name.endswith('grants') for name, _ in core.calls))
        self.assertEqual(len([1 for name, _ in core.calls if name == 'resource.spawn']), 1)
    def test_owner_launch_allows_future_children_to_notify_new_agent(self):
        core = Core(); result = self.run_launch(core)
        grants = [args for name, args in core.calls if name.endswith('grants')]
        self.assertEqual(len(grants), 1)
        self.assertEqual(grants[0]['value'], {'who': 'extension:agent-notices', 'can': ['send:start'], 'on': 'agent:r2'})
        self.assertEqual(result['notice_permission']['state'], 'allowed')
    def test_refused_conflicted_or_unknown_grant_never_replays_spawn_or_setup(self):
        for failure in ('no_grant', 'conflict', 'timeout'):
            core = Core(); core.failure = failure
            result = self.run_launch(core)
            self.assertEqual(result['agent'], 'r2')
            self.assertEqual(result['notice_permission']['state'], 'not set up')
            self.assertIn(failure, result['notice_permission']['reason'])
            self.assertEqual(len([1 for name, _ in core.calls if name == 'resource.spawn']), 1)
            self.assertEqual(len([1 for name, _ in core.calls if name.endswith('grants')]), 1)
            self.assertTrue(any('not set up:' in text for text, _ in core.notices))


if __name__ == '__main__': unittest.main()
