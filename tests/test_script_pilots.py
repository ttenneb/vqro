"""Script-aware required-choice paths refuse before popup publication or choice-dependent effects."""
import copy
import unittest
from unittest.mock import patch

import test_agent_send_queue as send_fixture
import test_agent_restart as restart_fixture
from test_resource_views import load
import test_coordination_bootstrap as coordination_fixture
import test_pi_launch_overrides as pi_fixture
import pi
from vqro_ext import VqroError


class ScriptPi(unittest.TestCase):
    account_fixture = pi_fixture.PiOverrideTests.account_fixture

    def test_layout_context_cannot_open_runtime_or_account_choosers_in_script(self):
        for args, expected in [({'context': {'layout': 'main'}}, 'runtime required'),
                               ({'runtime': 'opus', 'context': {'layout': 'main'}}, 'account required')]:
            core, _ = self.account_fixture()
            core._command_context.interaction = 'script'
            before = copy.deepcopy((core.entries, core.live, core.transactions, core.notices))
            with self.assertRaises(VqroError) as caught:
                core.handlers['pi.new'](args)
            self.assertIn(expected, str(caught.exception))
            self.assertEqual(caught.exception.data['outcome'], 'rejected')
            self.assertEqual(caught.exception.data['next']['argv'][:3], ['vqro', 'run', 'pi.new'])
            self.assertEqual((core.entries, core.live, core.transactions, core.notices), before)
            self.assertFalse(any(method == 'resource.spawn' for method, _ in core.calls))

    def test_omitted_control_remains_interactive_without_layout_convention(self):
        core, app = self.account_fixture()
        self.assertEqual(app.new({})['client']['popup']['view'], 'pi-runtimes')
        self.assertEqual(app.new({'runtime': 'opus'})['client']['popup']['view'], 'accounts-choice-pi-new')


class ScriptDeclarations(unittest.TestCase):
    def test_coordination_custom_registration_retains_narrow_script_qualifications(self):
        ext = coordination_fixture.LifecycleExtension()
        service = coordination_fixture.CoordinationService(ext, defer_bootstrap=True)
        self.addCleanup(service.pool.shutdown, wait=True)
        calls = []
        original = ext.vqro.call
        def call(method, params=None):
            if method == 'command.register':
                calls.append(copy.deepcopy(params))
            return original(method, params)
        with patch.object(ext.vqro, 'call', side_effect=call):
            service.register()
        # Repair is chooser-free but still verified-Pi/original-initiator-or-owner
        # authorized by the handler; scriptability is not a general authority grant.
        supported = {'inbox.window', 'request_route', 'notice.launch', 'notice.list', 'notice.arm', 'notice.parent', 'notice.repair'}
        for row in calls:
            local = row['name'].split('.', 1)[1]
            self.assertEqual(row.get('execution'), {'script': True} if local in supported else None, row['name'])
        self.assertEqual(len(calls), 2 * len(coordination_fixture.COMMANDS))


class ScriptSend(unittest.TestCase):
    setUp = send_fixture.SendQueueTests.setUp
    feed = send_fixture.SendQueueTests.feed

    def test_missing_auto_busy_and_changed_caps_never_open_a_chooser_or_send(self):
        for extra in ({}, {'mode': 'auto'}, {'mode': 'start', 'caps_rev': -1}):
            with self.subTest(extra=extra):
                self.core._command_context.interaction = 'script'
                self.resource['data']['agent']['state'] = 'working'
                before = copy.deepcopy((self.core.live, self.core.transactions, self.core.notices))
                with patch.object(self.agents, 'choose_mode', side_effect=AssertionError('script chooser')), \
                     patch.object(self.agents, 'send_mode', side_effect=AssertionError('native send')):
                    with self.assertRaises(VqroError) as caught:
                        self.core.handlers['agents.send']({'resource': 'r2', 'text': 'literal', **extra})
                self.assertEqual(caught.exception.data['outcome'], 'rejected')
                self.assertIn('next', caught.exception.data)
                self.assertEqual((self.core.live, self.core.transactions, self.core.notices), before)

    def test_explicit_mode_still_sends_once_and_returns_original_receipt(self):
        self.core._command_context.interaction = 'script'
        self.core.calls.clear()
        result = self.core.handlers['agents.send']({'resource': 'r2', 'text': 'literal', 'mode': 'start'})
        self.assertEqual(result['outcome'], 'accepted')
        self.assertEqual(sum(method == 'resource.invoke' for method, _ in self.core.calls), 1)


class ScriptRestart(unittest.TestCase):
    setUp = restart_fixture.Bulk.setUp
    execute = restart_fixture.Bulk.execute

    def test_single_and_bulk_refuse_before_reservation_job_or_native_prepare(self):
        self.ext._command_context.interaction = 'script'
        before = copy.deepcopy((self.ext.live, self.ext.transactions))
        for command, args in [('agents.restart', {'resource': 'r1'}), ('agents.restart_all', {})]:
            with self.subTest(command=command), self.assertRaises(VqroError) as caught:
                self.ext.handlers[command](args)
            self.assertEqual(caught.exception.data['outcome'], 'rejected')
            self.assertIn('nothing restarted', str(caught.exception))
            self.assertEqual(self.flow.reservations, {})
            self.assertEqual(self.flow.jobs, {})
            self.assertEqual(self.calls, [])
            self.assertEqual((self.ext.live, self.ext.transactions), before)


class ScriptClose(unittest.TestCase):
    def test_script_popup_placement_is_refused_before_any_view_or_layout_write(self):
        module, core = load('tabs')
        core._command_context.interaction = 'script'
        before = copy.deepcopy((core.live, core.transactions, core.calls))
        with self.assertRaises(VqroError) as caught:
            module['show_cmd']({'view': 'literal', 'placement': {'where': 'popup'}})
        self.assertEqual(caught.exception.data['outcome'], 'rejected')
        self.assertEqual((core.live, core.transactions, core.calls), before)

    def test_running_program_refuses_a_required_choice_but_explicit_stop_executes_as_main(self):
        module, core = load('tabs')
        core.resources.pop('r2')
        core.resources['r1']['argv'] = ['cargo', 'test']
        core.apply([
            {'op': 'set', 'key': 'view/term-r1', 'value': {'kind': 'terminal', 'resource': 'r1'}},
            {'op': 'set', 'key': 'layout/main', 'value': {'tabs': [
                {'title': 'build', 'node': {'view': 'term-r1'}}, {'title': 'other', 'node': {'view': 'other'}}], 'active': 0}},
        ], 'fixture')
        core._command_context.interaction = 'script'
        before = copy.deepcopy((core.live, core.transactions, core.calls))
        selection = {'context': {'layout': 'main', 'tab_path': [], 'tab_index': 0}}
        with self.assertRaises(VqroError) as caught:
            module['close_tab'](selection)
        self.assertEqual(caught.exception.data['outcome'], 'rejected')
        self.assertIn('keep', str(caught.exception.data['next']))
        self.assertEqual((core.live, core.transactions, core.calls), before)
        result = module['close_tab'](dict(selection, stop=True))
        self.assertFalse((result or {}).get('client', {}).get('popup'))
        self.assertEqual(sum(method == 'resource.kill' for method, _ in core.calls), 1)
        self.assertEqual(sum(method == 'resource.spawn' for method, _ in core.calls), 0)


if __name__ == '__main__':
    unittest.main()
