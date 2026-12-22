"""Pilot impact is shared by script refusal and UI consent; safe Cancel is selected explicitly."""
import copy
import json
import unittest

from test_resource_views import load
import test_agent_restart as restart_fixture
import test_agent_restart_account as account_fixture
from pi_new_real_e2e import cancel_action
from vqro_ext import VqroError


def close_fixture(count=1):
    module, core = load('tabs')
    core.resources.pop('r2')
    core.resources['r1']['argv'] = ['/bin/sh']
    rows = [{'title':'Worker','node':{'view':'term-r1'}}]
    if count > 1:
        rows.append({'title':'Other','node':{'view':'other'}})
    core.apply([
        {'op':'set','key':'view/term-r1','value':{'kind':'terminal','resource':'r1'}},
        {'op':'set','key':'layout/main','value':{'tabs':rows,'active':0}},
    ], 'fixture')
    return module, core, {'context':{'layout':'main','tab_path':[],'tab_index':0}}


class CloseImpact(unittest.TestCase):
    def test_last_tab_keep_script_refuses_before_replacement_spawn_or_layout_write(self):
        module, core, args = close_fixture()
        core._command_context.interaction = 'script'
        before = copy.deepcopy((core.entries, core.live, core.transactions, core.calls))
        with self.assertRaises(VqroError) as caught:
            module['close_tab'](dict(args, keep=True))
        self.assertEqual(caught.exception.data['outcome'], 'rejected')
        self.assertIn('replacement shell', caught.exception.data['impact'])
        self.assertEqual((core.entries, core.live, core.transactions, core.calls), before)

    def test_keep_alternative_is_fenced_to_observed_layout_version(self):
        module, core, args = close_fixture(count=2)
        core._command_context.interaction = 'script'
        with self.assertRaises(VqroError) as caught:
            module['close_tab'](args)
        alternative = json.loads(caught.exception.data['next']['argv'][-1])
        self.assertEqual(alternative['context']['layout_version'], core.version('layout/main'))
        core.apply([{'op':'set','key':'layout/main','value':core.value('layout/main')}], 'competing write')
        before = copy.deepcopy((core.entries, core.transactions, core.calls))
        with self.assertRaisesRegex(VqroError, 'layout changed'):
            module['close_tab'](alternative)
        self.assertEqual((core.entries, core.transactions, core.calls), before)

    def test_script_and_interactive_show_same_impact_and_cancel_keeps_everything(self):
        module, core, args = close_fixture()
        core._command_context.interaction = 'script'
        with self.assertRaises(VqroError) as caught:
            module['close_tab'](args)
        impact = caught.exception.data['impact']
        self.assertIn('stop r1', impact)
        self.assertIn('replacement shell', impact)
        core._command_context.interaction = 'interactive'
        before = copy.deepcopy((core.entries, core.transactions, core.calls))
        popup = module['close_tab'](args)['client']['popup']
        items = core.live[popup['view']]['items']
        self.assertEqual(items[0]['text'], impact)
        cancel = next(row for row in items if row.get('command'))
        self.assertEqual(cancel['text'], 'Cancel')
        self.assertEqual(popup['reveal'], cancel['id'])
        module['close_tab'](dict(args, **cancel['args']))
        self.assertEqual((core.entries, core.transactions, core.calls), before)


class RestartImpact(unittest.TestCase):
    setUp = restart_fixture.Bulk.setUp
    execute = restart_fixture.Bulk.execute

    def test_native_probe_cancel_identity_skips_existing_account_selector(self):
        fixture = account_fixture.AccountPopup()
        fixture.setUp()
        reply = fixture.f.flow.prepare({'resource':'r1'})
        popup = reply['client']['popup']
        items = fixture.f.ext.live[popup['view']]['items']
        selector = next(item for item in items if item.get('command'))
        self.assertEqual(selector['command'], 'agents.restart.account')
        cancel = cancel_action(items, popup)
        self.assertEqual(cancel['command'], 'agents.restart.cancel')
        self.assertEqual(popup['reveal'], cancel['id'])
        fixture.f.flow.cancel(cancel['args'])
        self.assertEqual(fixture.f.executed, [])

    def test_same_selected_scope_disclosure_and_cancel_before_restart(self):
        self.ext._command_context.interaction = 'script'
        with self.assertRaises(VqroError) as caught:
            self.flow.prepare({'resource':'r1'})
        impact = caught.exception.data['impact']
        self.ext._command_context.interaction = 'interactive'
        reply = self.flow.prepare({'resource':'r1'})
        panel = self.ext.live['agents-restart-confirm']
        self.assertIn(impact, panel['items'][0]['text'])
        controls = [row for row in panel['items'] if row.get('command')]
        self.assertEqual(controls[0]['command'], 'agents.restart.cancel')
        self.assertEqual(controls[1]['command'], 'agents.restart.confirm')
        self.assertEqual(reply['client']['popup']['reveal'], controls[0]['id'])
        self.flow.cancel(controls[0]['args'])
        self.assertEqual(self.executed, [])


if __name__ == '__main__':
    unittest.main()
