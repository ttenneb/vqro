"""Run the actual pane-basics warning stage with held layout/native publications; no sockets or clocks."""
import ast
import importlib.util
import queue
import threading
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

import e2e_barriers

SOURCE = Path(__file__).with_name('e2e_tui_pane_basics.py').read_text()


def warning_stage():
    body = next(node for node in ast.parse(SOURCE).body if isinstance(node, ast.Try)).body
    start = next(i for i, node in enumerate(body) if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                 and isinstance(node.value.func, ast.Name) and node.value.func.id == 'check'
                 and node.value.args and isinstance(node.value.args[0], ast.Constant)
                 and node.value.args[0].value == 'the core sees the agent working') + 1
    end = next(i for i, node in enumerate(body) if i >= start and isinstance(node, ast.Expr)
               and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
               and node.value.func.id == 'print' and node.value.args and isinstance(node.value.args[0], ast.BinOp))
    return ast.fix_missing_locations(ast.Module(body=body[start:end], type_ignores=[]))


def run_stage(*, hold_layout=False, hold_status=False, stale_frame=False):
    state = {'active': 0 if hold_status else 1, 'status': 'working', 'frame': stale_frame, 'clock': 0.0}
    trace, budgets, checks = [], [], []

    def prefix(key):
        assert key == '1'
        state['queued_layout'] = True
        trace.append('input queued')

    def emit(*_):
        trace.append('emit blocked')
        state['queued_status'] = True
        return SimpleNamespace(close=lambda: None)

    def wait(predicate, timeout=15):
        budgets.append(timeout)
        for _ in range(5):
            if predicate():
                return True
            if state.get('queued_layout'):
                if hold_layout:
                    state['clock'] += timeout
                    return None
                state['queued_layout'] = False
                state['active'] = 0
                trace.append('layout publication')
            elif state.get('queued_status'):
                if hold_status:
                    state['clock'] += timeout
                    return None
                state['queued_status'] = False
                state['status'] = 'blocked'
                trace.append('native publication')
            else:
                state['frame'] = True
                trace.append('warning frame')
            state['clock'] += 1
        return None

    namespace = {'prefix': prefix, 'gate': '/fixture/release', 'open': emit, 'send_status': emit,
                 'wait': wait, 'tabs': lambda: {'active': state['active']},
                 'status': lambda: {'state': state['status']},
                 'bar': lambda: 'MYTITLE₂ ⚠' if state['frame'] else 'MYTITLE₂',
                 'check': lambda name, ok, detail='': checks.append(bool(ok))}
    if hasattr(e2e_barriers, 'held_status_mark'):
        namespace['held_status_mark'] = e2e_barriers.held_status_mark
    with mock.patch.object(e2e_barriers, 'time', SimpleNamespace(monotonic=lambda: state['clock'])):
        exec(compile(warning_stage(), '<pane-basics warning stage>', 'exec'), namespace)
    return SimpleNamespace(trace=trace, budgets=budgets, checks=checks, seconds=state['clock'])


class PaneMarkBarrier(unittest.TestCase):
    def test_blocked_is_not_released_until_first_tab_layout_publication(self):
        result = run_stage()
        self.assertLess(result.trace.index('layout publication'), result.trace.index('emit blocked'), result.trace)
        self.assertLess(result.trace.index('native publication'), result.trace.index('warning frame'), result.trace)
        self.assertEqual(result.checks, [True])

    def test_held_layout_never_releases_blocked(self):
        result = run_stage(hold_layout=True)
        self.assertNotIn('emit blocked', result.trace)
        self.assertEqual(result.checks, [False])

    def test_stale_warning_frame_does_not_substitute_for_exact_held_native_state(self):
        result = run_stage(hold_status=True, stale_frame=True)
        self.assertEqual(result.checks, [False])
        self.assertNotIn('native publication', result.trace)

    def test_all_three_barriers_share_the_original_ten_second_budget(self):
        result = run_stage()
        self.assertEqual(result.budgets, [10, 9, 8])
        self.assertLessEqual(result.seconds, 10)

    def test_one_reporter_stays_alive_until_each_phase_and_exit_is_explicitly_released(self):
        path = Path(__file__).parent / 'fixtures' / 'held_status.py'
        spec = importlib.util.spec_from_file_location('held_status_fixture', path)
        reporter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reporter)
        control, reports = queue.Queue(), queue.Queue()
        output = SimpleNamespace(write=lambda text: reports.put((threading.get_ident(), text)), flush=lambda: None)
        thread = threading.Thread(target=lambda: reporter.run(iter(control.get, None), output))
        thread.start()
        identities = []
        try:
            for state in ('working', 'blocked', 'done'):
                if state != 'working':
                    control.put(state + '\n')
                ident, text = reports.get(timeout=2)
                identities.append(ident)
                self.assertEqual(text, f'\x1b]7501;state={state}:app=e2e\x07')
                self.assertTrue(thread.is_alive(), 'a report is not process completion')
            control.put('exit\n')
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(len(set(identities)), 1)
        finally:
            control.put('exit\n')
            thread.join(2)


if __name__ == '__main__':
    unittest.main()
