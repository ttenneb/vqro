"""Actual outer AgentRestore planner -> Tier1 dispatcher, FAKE backend only."""
import copy
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import test_identity_restore_policy as fixtures
from package_restore_fixture import installed_cut
import identity_restore
from agent_restore import PREFIX


class OuterRouting(unittest.TestCase):
    def test_all_four_package_families_use_outer_terminal_route_once_without_authority(self):
        for runtime in ('pi', 'pi1', 'claude', 'codex'):
            with self.subTest(runtime=runtime):
                f = fixtures.Policy(); f.setUp(); self.addCleanup(f.doCleanups)
                temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
                cut, state = installed_cut(Path(temp.name).resolve(), runtime)
                f.cut = cut
                f.ext.entries[PREFIX + 'pane']['value'] = identity_restore.launch_record(f.ext.resources['old'], cut)
                launcher = f.actual_launcher()
                # Provider/D23 guard is separately covered; use the private fixture root here.
                launcher.restore_context = mock.Mock(return_value=(state, {'resources': [], 'entries': {}}))
                with mock.patch.object(identity_restore, 'decision', return_value=copy.deepcopy(f.cut)), \
                     mock.patch.object(f.policy, 'restore_view', side_effect=AssertionError('not generic/managed agent routing')):
                    f.policy._run_pass({'epoch': f.ext.epoch, 'views': ['pane']})
                    f.policy._run_pass({'epoch': f.ext.epoch, 'views': ['pane']})
                self.assertEqual(len(f.fixture.shells), 1)
                params = f.fixture.shells[0]
                self.assertIn('argv', params)
                self.assertEqual(params['argv'][-1], cut['selection']['session']['file'] if runtime in ('pi', 'pi1')
                                 else cut['selection']['session']['id'])
                self.assertNotIn('VQRO_PRINCIPAL', params['env']); self.assertNotIn('VQRO_AGENT', params['env'])
                self.assertEqual(f.fixture.attempts.get('pane')['state'], 'unknown')
                self.assertFalse(any(name.startswith('coord.') for name, _ in f.effects))


if __name__ == '__main__': unittest.main()
