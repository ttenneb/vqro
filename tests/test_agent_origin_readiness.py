"""Powerless controls for panel publication before agents.send registration."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest


class AgentOriginReadiness(unittest.TestCase):
    def load(self, rpc, sleep):
        source = Path(__file__).with_name('e2e_agent_origin.py')
        tree = ast.parse(source.read_text())
        helper = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'wait_send_ready')
        namespace = {'rpc': rpc, 'time': SimpleNamespace(sleep=sleep)}
        exec(compile(ast.Module(body=[helper], type_ignores=[]), str(source), 'exec'), namespace)
        return namespace['wait_send_ready']

    def test_panel_published_before_command_registration(self):
        observations = []
        released = False
        def rpc(sock, calls):
            method, _ = calls[0]
            observations.append(method)
            if method == 'resource.list':
                result = {'resources': [{'kind': 'agent', 'id': 'r1'}]}
            elif method == 'workspace.snapshot':
                result = {'entries': {'view/agents-r1': {}}}
            elif method == 'command.list':
                result = {'commands': [{'name': 'agents.send', 'available': released}]}
            else:
                self.fail('readiness must not invoke or retry an effect')
            return [{'result': result}]
        def release_registration(seconds):
            nonlocal released
            self.assertEqual(seconds, .1)
            self.assertEqual(observations[-1], 'command.list')
            released = True
        ready = self.load(rpc, release_registration)
        self.assertEqual(ready('private-socket'), 'r1')
        self.assertEqual(observations.count('command.list'), 2)

    def test_unavailable_command_exhausts_existing_budget_without_send(self):
        sleeps = []
        def rpc(sock, calls):
            method, _ = calls[0]
            return [{'result': {'resource.list': {'resources': [{'kind': 'agent', 'id': 'r1'}]},
                                'workspace.snapshot': {'entries': {'view/agents-r1': {}}},
                                'command.list': {'commands': [{'name': 'agents.send', 'available': False}]}}[method]}]
        ready = self.load(rpc, sleeps.append)
        self.assertIsNone(ready('private-socket'))
        self.assertEqual(sleeps, [.1] * 200)

    def test_resource_without_panel_does_not_pass(self):
        def rpc(sock, calls):
            method, _ = calls[0]
            return [{'result': {'resource.list': {'resources': [{'kind': 'agent', 'id': 'r1'}]},
                                'workspace.snapshot': {'entries': {}}}[method]}]
        self.assertIsNone(self.load(rpc, lambda _: None)('private-socket'))


if __name__ == '__main__':
    unittest.main()
