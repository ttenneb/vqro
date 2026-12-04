"""Existing Stop/close confirmations pin the selected native identity; pure fake endpoints."""
import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from agents import Agents
from agent_fixture import FakeCore
from test_resource_views import load
from vqro_ext import VqroError
from vqro_views import resource_identity, close_targets


class StopGuards(unittest.TestCase):
    def test_agent_dialog_carries_selected_resource_and_identity_through_confirmation(self):
        core = FakeCore(); core.add_agent(); core.epoch = 'core-a'
        core.resources['r2']['data']['agent'] = {'session': {'id': 'native'}}
        core.resources['r1'] = {'id': 'r1', 'kind': 'terminal', 'state': 'live', 'provider': 'test'}
        core.providers['test'] = {'capabilities': {'terminal.kill': {}}}
        obj = Agents(core)
        guard = resource_identity(core.resources['r2'], core.entries, core.epoch)
        result = obj.stop({'resource': 'r2', 'selected_resource': 'r2', 'expect_identity': guard})
        popup = core.live[result['client']['popup']['view']]
        button = next(row for row in popup['items'] if row.get('args', {}).get('confirm'))
        self.assertEqual(button['args']['selected_resource'], 'r2')
        self.assertEqual(button['args']['expect_identity'], guard)
        core.resources['r2']['data']['agent']['session']['id'] = 'different'
        core.calls.clear()
        with self.assertRaises(VqroError): obj.stop(button['args'])
        self.assertFalse(any(name in ('resource.kill', 'resource.invoke') for name, _ in core.calls))

    def test_observation_guard_changes_with_qualified_host_scope_or_incarnation(self):
        resource = {'id': 'r2', 'kind': 'agent', 'provider': 'runtime', 'instance': 'instance-a',
                    'incarnation': '', 'backend_ref': 'endpoint', 'data': {'agent': {'session': {'id': 'native'},
                    'host': {'resource': 'host', 'id': 'process', 'provider': 'host-provider', 'instance': 'host-instance',
                             'incarnation': '', 'kind': 'process', 'owns_lifecycle': True}}}}
        guard = resource_identity(resource, {}, 'core-a')
        for key, value in (('owns_lifecycle', False), ('resource', 'other-host'), ('instance', 'other-instance'), ('incarnation', 'new')):
            old = resource['data']['agent']['host'][key]
            resource['data']['agent']['host'][key] = value
            self.assertNotEqual(guard, resource_identity(resource, {}, 'core-a'))
            resource['data']['agent']['host'][key] = old
        resource['incarnation'] = 'new'
        self.assertNotEqual(guard, resource_identity(resource, {}, 'core-a'))

    def terminal(self):
        module, core = load('panes'); core.epoch = 'core-a'
        core.resources.pop('r2')
        core.resources['r1'].update(argv=['/bin/bash'], available=True)
        core.apply([{'op': 'set', 'key': 'view/there', 'value': {'kind': 'terminal', 'resource': 'r1'}},
                    {'op': 'set', 'key': 'doc/agents/terminals/r1', 'value': {'session': {'id': 'native'}}},
                    {'op': 'set', 'key': 'layout/main', 'value': {'split': 'h', 'children': [
                        {'view': 'there'}, {'view': 'safe'}]}}], 'terminal fixture')
        context = {'layout': 'main', 'layout_version': core.version('layout/main'), 'path': [0], 'view': 'there'}
        core.calls.clear()
        return module, core, context

    def test_plain_shell_terminal_still_asks_before_conflict_stop(self):
        module, core, context = self.terminal()
        targets = close_targets(core, ['there'], {'_close_identity': True})
        result = module['close']({'context': context, '_close_targets': targets, 'ask': True})
        self.assertIn('popup', result['client'])
        self.assertFalse(any(name in ('resource.kill', 'resource.spawn') for name, _ in core.calls))
        button = next(row for row in core.live[result['client']['popup']['view']]['items']
                      if row.get('args', {}).get('stop'))
        self.assertEqual(button['args']['context'], context)

    def test_changed_terminal_native_identity_refuses_before_any_stop(self):
        module, core, context = self.terminal()
        targets = close_targets(core, ['there'], {'_close_identity': True})
        core.apply([{'op': 'set', 'key': 'doc/agents/terminals/r1', 'value': {'session': {'id': 'different'}}}], 'native changed')
        core.calls.clear()
        with self.assertRaises(VqroError):
            module['close']({'context': context, '_close_targets': targets, 'ask': True, 'stop': True})
        self.assertFalse(any(name in ('resource.kill', 'resource.spawn') for name, _ in core.calls))


if __name__ == '__main__': unittest.main()
