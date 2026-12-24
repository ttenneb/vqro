"""Cheap producer guards only; mocked PID/socket facts are never native qualification."""
import ast
import copy
import inspect
import json
import os
import struct
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

import e2e_upgrade as upgrade
from test_stack_collapsed_restart import DurableCore, GenerationStopped, MARKER, PLAN, child, collections, stack


class RewriteProducer(unittest.TestCase):
    def test_focused_mode_is_explicit_and_default_keeps_full_upgrade(self):
        parser = upgrade.argument_parser()
        ordinary = parser.parse_args(['--receipt', 'private.json'])
        focused = parser.parse_args(['--receipt', 'private.json', '--collections-rewrite-only'])
        self.assertFalse(ordinary.collections_rewrite_only)
        self.assertTrue(focused.collections_rewrite_only)

    def test_focused_result_is_computed_after_cleanup_like_full_mode(self):
        tree = ast.parse(inspect.getsource(upgrade.main))
        owned = next(node for node in ast.walk(tree) if isinstance(node, ast.Try) and
                     any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == 'finish'
                         for row in node.finalbody for call in ast.walk(row)))
        self.assertFalse(any(isinstance(node, ast.Return) for row in owned.body for node in ast.walk(row)),
                         'an early focused return would hide later cleanup failures')

    def test_wrapper_compiles_without_executing_or_loading_a_runtime(self):
        path = upgrade.REPO / 'tests/fixtures/collections_marker_barrier.py'
        compile(path.read_text(), str(path), 'exec')

    def test_controlled_case_requires_positive_exit_and_restores_private_state(self):
        for exits, peer_pid, reported_generation, actor in ((True, 11, 3, 'extension:collections'),
                (False, 11, 3, 'extension:collections'), (True, 99, 3, 'extension:collections'),
                (True, 11, 4, 'extension:collections'), (True, 11, 3, 'owner')):
            with self.subTest(exits=exits, peer_pid=peer_pid, generation=reported_generation, actor=actor), tempfile.TemporaryDirectory() as directory:
                core = DurableCore()
                spec = {'enabled': True, 'argv': ['python3', '/private/agent_collections.py']}
                core.apply([{'op': 'set', 'key': 'view/upgrade-sidebar', 'value': {'kind': 'panel'}},
                            {'op': 'set', 'key': 'extension/collections', 'value': spec},
                            {'op': 'set', 'key': 'layout/original', 'value': stack('original', dict(child('a', expanded=False),
                                                                                                           node={'view': 'upgrade-sidebar'}))}], 'seed')
                collections.migrate_collapsed_defaults(core)
                original_values = {key: copy.deepcopy(row['value']) for key, row in core.entries.items()}
                fixture = object.__new__(upgrade.Upgrade)
                fixture.root = fixture.evidence = Path(directory)
                fixture.step = {}
                epoch = 'f' * 32
                fixture.snapshot = lambda: {'entries': copy.deepcopy(core.entries), 'epoch': epoch}
                # Public extension DTO deliberately has NO pid; bind the private peer in the OS.
                checks, history, state = [], [], {'generation': 3, 'spec_version': 0, 'running': True}
                fixture.check = lambda name, ok, *detail: checks.append((name, ok))
                fixture.capture_public_history = lambda phase: history.append(phase)
                def apply(ops):
                    core.apply(ops, 'private seed/cleanup')
                    replacement = next((op['value'] for op in ops if op['key'] == 'extension/collections'
                                        and op['op'] == 'set'), None)
                    if replacement and replacement != spec:
                        state['spec_version'] = core.version('extension/collections')
                        def hold(rows, note):
                            if any(row['key'] == MARKER for row in rows):
                                core.after_commit = None
                                raise GenerationStopped()
                        core.after_commit = hold
                        try:
                            collections.migrate_collapsed_defaults(core)
                        except GenerationStopped:
                            pass
                fixture.apply = apply
                def call(method, params=None):
                    if method == 'extension.list':
                        return {'extensions': {'collections': copy.deepcopy(state)}}
                    self.assertEqual(method, 'workspace.apply')
                    self.assertEqual([row['key'] for row in params['ops']], ['extension/collections'])
                    core.apply(params['ops'], params['note'])
                    state.update(generation=5, spec_version=core.version('extension/collections'))
                    collections.migrate_collapsed_defaults(core)
                    return {'txn': 1}
                fixture.call = call
                connection = Mock()
                pending = []
                def receive(count):
                    if not pending:
                        payload = json.dumps({'pid': 11, 'birth': 'fixture-birth',
                            'actual_author': 'client:' + epoch + ':18446744073709551615',
                            'actor': actor, 'principal': actor, 'epoch': epoch,
                            'generation': reported_generation, 'spec_version': state['spec_version']}).encode() + b'\n'
                        if actor == 'extension:collections':
                            self.assertGreater(len(payload), 256, 'exercise the complete diagnostic+principal frame')
                        pending.append(payload)
                    part, pending[0] = pending[0][:min(count, 64)], pending[0][min(count, 64):]
                    return part
                connection.recv.side_effect = receive
                connection.getsockopt.return_value = struct.pack('3i', peer_pid, os.getuid(), os.getgid())
                listener = Mock()
                listener.accept.return_value = (connection, None)
                poll = Mock()
                poll.select.return_value = [object()] if exits else []
                context = Mock()
                context.__enter__ = Mock(return_value=poll)
                context.__exit__ = Mock(return_value=False)
                with patch.object(upgrade.socket, 'socket', return_value=listener), \
                     patch.object(upgrade, 'identity', return_value='fixture-birth'), \
                     patch.object(upgrade.os, 'pidfd_open', return_value=4242), \
                     patch.object(upgrade.os, 'close') as close, \
                     patch.object(upgrade.selectors, 'DefaultSelector', return_value=context):
                    binding_ok = peer_pid == 11 and reported_generation == 3 and actor == 'extension:collections'
                    if not binding_ok:
                        expected = 'peer process identity' if peer_pid != 11 else 'not current supervised generation'
                        with self.assertRaisesRegex(AssertionError, expected):
                            fixture.collection_migration_rewrite()
                        close.assert_not_called()
                    elif exits:
                        fixture.collection_migration_rewrite()
                        self.assertEqual(len(checks), 4)
                        self.assertTrue(all(ok for _, ok in checks))
                        self.assertEqual(history, ['collections-declaration-rewrite'])
                    else:
                        with self.assertRaisesRegex(AssertionError, 'did not exit'):
                            fixture.collection_migration_rewrite()
                        self.assertFalse(any('finishes durable plan' in name for name, _ in checks))
                    if binding_ok:
                        close.assert_called_once_with(4242)
                boundary = json.loads((fixture.evidence / 'collections-rewrite-boundary.json').read_text())
                self.assertEqual(boundary['owned_old_exit_observed'], exits and binding_ok)
                if binding_ok:
                    self.assertEqual(boundary['held_marker'], {'version': 1})
                    self.assertEqual(boundary['held_plan']['status'], 'pending')
                    self.assertEqual(boundary['final_generation']['generation'], 5)
                    self.assertEqual(boundary['peer_pid'], boundary['held_process']['pid'])
                    self.assertIs(boundary['final_probe']['tabs'][0]['expanded'], False)
                self.assertNotIn('pid', boundary['final_generation'])
                self.assertEqual({key: row['value'] for key, row in core.entries.items()}, original_values)
                self.assertEqual(listener.close.call_count, 1)
                self.assertEqual(connection.close.call_count, 1)


if __name__ == '__main__':
    unittest.main()
