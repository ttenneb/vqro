"""Powerless controls for the real e2e harness wait/startup reporting, without executing its main."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace
import unittest


SOURCE = Path(__file__).with_name('e2e_coordination_review.py')
TREE = ast.parse(SOURCE.read_text())
DEFINITIONS = [node for node in TREE.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))
               and node.name in ('RPCError', 'error_detail', 'wait')]
STARTUP = next(node for node in ast.walk(TREE) if isinstance(node, ast.Try) and node.body
               and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Call)
               and isinstance(node.body[0].value.func, ast.Name) and node.body[0].value.func.id == 'wait'
               and isinstance(node.body[0].value.args[0], ast.Name) and node.body[0].value.args[0].id == 'connect')


class StartupReportingTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        def sleep(seconds):
            self.now += seconds
        self.ns = {'json': json, 'time': SimpleNamespace(monotonic=lambda: self.now, sleep=sleep),
                   'core': SimpleNamespace(poll=lambda: None)}
        exec(compile(ast.Module(body=DEFINITIONS, type_ignores=[]), str(SOURCE), 'exec'), self.ns)

    def test_last_connection_error_is_chained_without_changing_retry_budget(self):
        errors = [self.ns['RPCError']({'message': 'not owner', 'data': {'kind': 'forbidden'}}),
                  ConnectionRefusedError(111, 'refused')]
        calls = []
        def connect():
            calls.append(True)
            raise errors[len(calls) - 1]
        with self.assertRaises(TimeoutError) as failure:
            self.ns['wait'](connect, .1, label='startup connect')
        self.assertEqual(len(calls), 2)
        self.assertIs(failure.exception.__cause__, errors[-1])
        self.assertIn('startup connect', str(failure.exception))
        self.assertIn('ConnectionRefusedError', str(failure.exception))
        self.assertIn('refused', str(failure.exception))

    def test_rpc_kind_and_message_reach_the_actual_startup_report(self):
        error = self.ns['RPCError']({'message': 'owner hello refused', 'data': {'kind': 'forbidden'}})
        def connect(deadline=None):
            raise error
        self.ns.update(connect=connect, OUT={'cases': {}})
        with self.assertRaises(TimeoutError):
            exec(compile(ast.Module(body=[STARTUP], type_ignores=[]), str(SOURCE), 'exec'), self.ns)
        detail = self.ns['OUT']['startup_error']
        self.assertEqual(detail['last_error'], {'type': 'RPCError', 'message': 'owner hello refused', 'kind': 'forbidden'})
        self.assertIn('startup connect', detail['message'])
        self.assertEqual(self.ns['OUT']['cases'], {})

    def test_hello_timeout_is_not_lost_as_an_oserror_subclass(self):
        error = TimeoutError('{"method":"hello","elapsed_s":20}')
        def connect():
            raise error
        with self.assertRaises(TimeoutError) as failure:
            self.ns['wait'](connect, .1, label='startup connect')
        self.assertIs(failure.exception.__cause__, error)
        self.assertIn('hello', str(failure.exception))

    def test_transient_failure_then_success_does_not_report_a_failure(self):
        values = iter([OSError('not listening'), object()])
        def connect(deadline=None):
            value = next(values)
            if isinstance(value, Exception):
                raise value
            return value
        self.ns.update(connect=connect, OUT={})
        exec(compile(ast.Module(body=[STARTUP], type_ignores=[]), str(SOURCE), 'exec'), self.ns)
        self.assertNotIn('startup_error', self.ns['OUT'])

    def test_false_predicate_and_unexpected_exception_keep_their_semantics(self):
        with self.assertRaisesRegex(TimeoutError, '^settle$') as failure:
            self.ns['wait'](lambda: False, .1)
        self.assertIsNone(failure.exception.__cause__)
        error = AssertionError('bug')
        def probe():
            raise error
        with self.assertRaises(AssertionError) as failure:
            self.ns['wait'](probe, .1)
        self.assertIs(failure.exception, error)

    def test_error_text_is_bounded_and_key_errors_are_visible(self):
        detail = self.ns['error_detail'](KeyError('x' * 10000))
        self.assertEqual(detail['type'], 'KeyError')
        self.assertEqual(len(detail['message']), 2048)


if __name__ == '__main__':
    unittest.main()
