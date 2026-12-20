"""Only the function-local observed spawn reply reaches launch receipt registration."""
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
        self.failure = None
    def call(self, method, params):
        result = super().call(method, params)
        if method == 'resource.spawn': result['effect'] = 'e:actual-spawn'
        return result
    def invoke(self, name, args=None):
        if name.startswith('coordination.'):
            self.calls.append((name, copy.deepcopy(args)))
            if name.endswith('window'): return {'epoch': 'window'}
            if self.failure: raise VqroError('refused', self.failure)
            if name == 'coordination.notice.launch': return {'state': 'recorded', 'receipt': 'l:actual-child'}
            raise AssertionError(name)
        if name == 'agent-notices.setup':
            self.calls.append((name, copy.deepcopy(args))); return {'state': 'armed'}
        return super().invoke(name, args)


class LaunchTests(unittest.TestCase):
    def run_launch(self, core, **kwargs):
        return launch(core, {'bridge': True, 'argv': ['never-run']}, brand='Pi', initialize_route=lambda _: None, **kwargs)
    def test_agent_launcher_attests_only_local_child_spawn_and_effect_never_parent_argument(self):
        core = Core(); core.caller_record = dict.fromkeys(('principal', 'actor', 'initiator'), 'p:parent')
        result = self.run_launch(core, placement_args={'placement': {'where': 'popup'}})
        self.assertEqual(result['notices']['state'], 'armed')
        sent = [args for name, args in core.calls if name == 'coordination.notice.launch']
        self.assertEqual(len(sent), 1)
        self.assertEqual({k: v for k, v in sent[0].items() if k != 'op'},
                         {'child': 'r2', 'spawn': 'r1', 'effect': 'e:actual-spawn'})
        self.assertFalse(any(name.endswith('grants') for name, _ in core.calls))
        self.assertEqual(len([1 for name, _ in core.calls if name == 'resource.spawn']), 1)
    def test_owner_launch_uses_same_receipt_path_and_never_mints_a_grant(self):
        core = Core(); result = self.run_launch(core)
        self.assertEqual(result['notices']['receipt'], 'l:actual-child')
        self.assertNotIn('notice_permission', result)
        self.assertFalse(any(name.endswith('grants') for name, _ in core.calls))
    def test_refused_conflicted_or_unknown_receipt_never_replays_spawn_or_registration(self):
        for failure in ('no_grant', 'conflict', 'timeout'):
            core = Core(); core.failure = failure; result = self.run_launch(core)
            self.assertEqual(result['agent'], 'r2')
            self.assertEqual(result['notices']['state'], 'not set up')
            self.assertIn(failure, result['notices']['reason'])
            self.assertEqual(len([1 for name, _ in core.calls if name == 'resource.spawn']), 1)
            self.assertEqual(len([1 for name, _ in core.calls if name == 'coordination.notice.launch']), 1)
            self.assertFalse(any(name == 'agent-notices.setup' for name, _ in core.calls))
            self.assertTrue(any('not set up:' in text for text, _ in core.notices))
    def test_restore_presenter_still_registers_new_observed_spawn_not_old_document(self):
        core = Core(); self.run_launch(core, show_agent=lambda _: {}, show_terminal=lambda _: {})
        sent = [args for name, args in core.calls if name == 'coordination.notice.launch']
        self.assertEqual(len(sent), 1); self.assertEqual(sent[0]['spawn'], 'r1')
        self.assertEqual(sent[0]['effect'], 'e:actual-spawn')


if __name__ == '__main__': unittest.main()
