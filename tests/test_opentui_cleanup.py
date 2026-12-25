"""Standalone OpenTUI teardown shares group custody and cannot skip later cleanup."""
import ast
import contextlib
import io
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


def source_tree():
    return ast.parse((Path(__file__).parent / 'e2e_opentui.py').read_text())


class OpenTuiCleanup(unittest.TestCase):
    def test_standalone_delegates_to_the_same_owned_group_helper(self):
        source = source_tree()
        node = next(n for n in source.body if isinstance(n, ast.FunctionDef) and n.name == 'stop_bun_clients')
        stop = Mock(return_value=[])
        namespace = {'stop_ui_groups': stop, 'json': json}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'e2e_opentui.py', 'exec'), namespace)
        groups = [{'group': 'owned fixture'}]
        namespace['stop_bun_clients'](groups)
        stop.assert_called_once_with(groups)
        final = next(n for n in source.body if isinstance(n, ast.Try)).finalbody
        self.assertTrue(any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'stop_bun_clients'
                            for statement in final for n in ast.walk(statement)))

    def test_permission_exit_note_is_printed_without_changing_teardown_outcome(self):
        node = next(n for n in source_tree().body if isinstance(n, ast.FunctionDef) and n.name == 'stop_bun_clients')
        notes = [{'group': 123, 'outcome': 'native exit proven after permission denial'}]
        namespace = {'stop_ui_groups': Mock(return_value=notes), 'json': json}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'e2e_opentui.py', 'exec'), namespace)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            namespace['stop_bun_clients']([{'group': 123}])
        self.assertEqual(output.getvalue().strip(), 'NOTE owned UI native exit: ' + json.dumps(notes))

    def test_capture_precedes_tmux_exit_and_stop_precedes_other_teardown(self):
        events, results = self.run_finally()
        self.assertEqual(events[:4], ['capture groups', 'tmux stop', 'stop groups', 'serve stop'])
        self.assertIn('backend stop', events)
        self.assertTrue(all(results))

    def test_capture_or_survivor_error_stays_failure_but_later_cleanup_runs(self):
        for stage in ('capture groups', 'stop groups'):
            with self.subTest(stage=stage):
                events, results = self.run_finally(failed=stage)
                self.assertIn('tmux stop', events)
                self.assertIn('serve stop', events)
                self.assertIn('serve reap', events)
                self.assertIn('backend stop', events)
                self.assertIn('nothing left running', events)
                self.assertFalse(all(results), 'later emptiness cannot launder a failed group teardown')

    def run_finally(self, failed=None):
        events, results = [], []
        groups = [{'group': 'owned fixture'}]
        def action(name):
            events.append(name)
            if name == failed:
                raise AssertionError('injected ' + name)
        def capture(bun, env):
            action('capture groups')
            self.assertEqual(bun, '/exact/bun')
            return groups
        def stop(captured):
            action('stop groups')
            self.assertEqual(captured, [] if failed == 'capture groups' else groups)
        def run(argv, **kwargs):
            action('tmux stop' if argv[0] == 'private-tmux' else 'backend stop')
        def check(name, passed, detail=''):
            events.append(name)
            results.append(bool(passed))
        namespace = {'capture_bun_groups': capture, 'BUN': '/exact/bun', 'ENV': {'HOME': '/private/home'},
                     'HARNESS': ['private-tmux'], 'HC': 'private-hc', 'stop_bun_clients': stop,
                     'core': SimpleNamespace(terminate=lambda: action('serve stop'),
                                             wait=lambda timeout: action('serve reap')),
                     'subprocess': SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
                     'check': check, 'R': '/private/fixture', 'results': results,
                     'os': SimpleNamespace(listdir=lambda _: [], environ={'E2E_KEEP': '1'}),
                     'time': SimpleNamespace(sleep=lambda _: None)}
        final = next(n for n in source_tree().body if isinstance(n, ast.Try)).finalbody
        with contextlib.redirect_stdout(io.StringIO()):
            exec(compile(ast.Module(body=final, type_ignores=[]), 'e2e_opentui.py', 'exec'), namespace)
        return events, results


if __name__ == '__main__':
    unittest.main()
