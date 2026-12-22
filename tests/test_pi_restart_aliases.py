"""Every presentation of an exact restarted endpoint follows one guarded replacement."""
import copy
import unittest
from unittest.mock import patch
import test_pi_restart as fixture
from vqro_ext import VqroError


class RestartAliases(unittest.TestCase):
    def case(self):
        case = fixture.Restart()
        case.setUp()
        self.addCleanup(case.doCleanups)
        for view in ('alias', 'unplaced'):
            case.ext.entries['view/' + view] = copy.deepcopy(case.ext.entries['view/pane'])
            case.ext.entries['doc/agent-restore/views/' + view] = copy.deepcopy(case.ext.entries['doc/agent-restore/views/pane'])
            case.ext.entries['doc/agent-restore/views/' + view]['value']['title'] = view
        case.ext.entries['layout/main']['value'] = {'tabs': [
            {'title': 'Original', 'node': {'view': 'pane'}},
            {'title': 'Alias', 'node': {'view': 'alias'}},
            {'title': 'Again', 'node': {'view': 'alias'}}], 'active': 1}
        return case

    def test_shown_views_records_and_repeated_occurrences_follow_atomically(self):
        case = self.case()
        before = copy.deepcopy(case.ext.value('layout/main'))
        ticket = case.prepare()['ticket']
        result = case.execute(ticket)
        self.assertTrue(result['bound'])
        for view in ('pane', 'alias'):
            self.assertEqual(case.ext.value('view/' + view)['resource'], 'new')
            self.assertEqual(case.ext.value('doc/agent-restore/views/' + view)['resource'], 'new')
        self.assertEqual(case.ext.value('view/unplaced')['resource'], 'old')
        self.assertEqual(case.ext.value('doc/agent-restore/views/unplaced')['resource'], 'old')
        self.assertEqual(case.ext.value('doc/agent-restore/views/alias')['title'], 'alias')
        self.assertEqual(case.ext.value('layout/main'), before)
        operations = case.ext.transactions[-1]
        self.assertTrue({'view/pane', 'view/alias'} <= {op['key'] for op in operations})
        self.assertNotIn('view/unplaced', {op['key'] for op in operations})
        self.assertTrue(all('expect' in op for op in operations))

    def test_transient_hints_clear_in_same_transaction_but_unrelated_end_stays(self):
        case = self.case()
        root = case.ext.entries['layout/main']['value']
        root['tabs'].append({'title': 'Really ended', 'state': 'gone', 'node': {'view': 'done'}})
        case.ext.entries['view/done'] = {'version': 1, 'value': {'kind': 'terminal', 'resource': 'done'}}
        launch = case.launch
        def ended_hints(*args, **kwargs):
            answer = launch(*args, **kwargs)
            for tab in root['tabs'][:3]: tab['state'] = 'ended'
            case.ext.entries['layout/main']['version'] += 1
            return answer
        ticket = case.prepare()['ticket']
        with patch('pi_restart.launch', side_effect=ended_hints):
            result = case.flow.restart({'ticket': ticket})
        self.assertTrue(result['bound'])
        final = case.ext.value('layout/main')
        self.assertTrue(all('state' not in tab for tab in final['tabs'][:3]))
        self.assertEqual(final['tabs'][3]['state'], 'gone')
        self.assertEqual(final['active'], 1)
        self.assertIn('layout/main', {op['key'] for op in case.ext.transactions[-1]})

    def test_changed_alias_refuses_entire_set_before_stop(self):
        for key in ('view/alias', 'doc/agent-restore/views/alias'):
            with self.subTest(key=key):
                case = self.case(); ticket = case.prepare()['ticket']
                case.ext.entries[key]['version'] += 1
                with self.assertRaises(VqroError): case.execute(ticket)
                self.assertFalse(any(method == 'resource.invoke' for method, _ in case.ext.calls))

    def test_added_alias_after_prepare_refuses_before_stop(self):
        case = self.case(); ticket = case.prepare()['ticket']
        case.ext.entries['view/late'] = copy.deepcopy(case.ext.entries['view/alias'])
        case.ext.entries['layout/late'] = {'version':1,'value':{'view':'late'}}
        with self.assertRaises(VqroError): case.execute(ticket)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in case.ext.calls))

    def test_changed_or_added_alias_during_launch_never_partially_rebinds(self):
        for change in ('view', 'record', 'added'):
            with self.subTest(change=change):
                case = self.case(); ticket = case.prepare()['ticket']; launch = case.launch
                def concurrent(*args, **kwargs):
                    answer = launch(*args, **kwargs)
                    if change == 'added':
                        case.ext.entries['view/late'] = copy.deepcopy(case.ext.entries['view/alias'])
                        case.ext.entries['layout/late'] = {'version':1,'value':{'view':'late'}}
                    else: case.ext.entries['view/alias' if change == 'view' else 'doc/agent-restore/views/alias']['version'] += 1
                    return answer
                with patch('pi_restart.launch', side_effect=concurrent):
                    result = case.flow.restart({'ticket': ticket})
                self.assertFalse(result['bound'])
                self.assertTrue(result['resumed'])
                for view in ('pane', 'alias', 'unplaced'):
                    self.assertEqual(case.ext.value('view/' + view)['resource'], 'old')

    def test_held_alias_keeps_explicit_hold_and_missing_record_stays_missing(self):
        case = self.case()
        case.ext.entries['view/alias']['value']['publication_paused'] = True
        del case.ext.entries['doc/agent-restore/views/alias']
        ticket = case.prepare()['ticket']; result = case.execute(ticket)
        self.assertTrue(result['bound'])
        self.assertEqual(case.ext.value('view/alias')['resource'], 'new')
        self.assertTrue(case.ext.value('view/alias')['publication_paused'])
        self.assertEqual(case.ext.value('view/unplaced')['resource'], 'old')
        self.assertNotIn('doc/agent-restore/views/alias', case.ext.entries)

    def test_same_session_on_a_different_resource_is_not_an_alias(self):
        case = self.case()
        case.ext.entries['view/elsewhere'] = copy.deepcopy(case.ext.entries['view/alias'])
        case.ext.entries['view/elsewhere']['value']['resource'] = 'another'
        case.ext.entries['layout/elsewhere'] = {'version':1,'value':{'view':'elsewhere'}}
        # No second runtime writer: this is only an unrelated saved presentation.
        result = case.execute(case.prepare()['ticket'])
        self.assertTrue(result['bound'])
        self.assertEqual(case.ext.value('view/elsewhere')['resource'], 'another')

    def test_old_empty_incarnation_pin_never_attaches_to_a_new_native_launch(self):
        case = self.case()
        case.source['incarnation'] = ''
        ticket = case.prepare()['ticket']
        case.source['incarnation'] = 'new-native-launch'
        with self.assertRaises(VqroError):case.execute(ticket)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in case.ext.calls))
        self.assertEqual(case.ext.value('view/alias')['resource'], 'old')

    def test_source_incarnation_change_refuses_before_stop(self):
        case = self.case(); ticket = case.prepare()['ticket']
        case.source['incarnation'] = 'changed'
        with self.assertRaises(VqroError): case.execute(ticket)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in case.ext.calls))

    def test_layout_cas_conflict_refuses_aliases_together(self):
        case = self.case(); original = case.ext.apply
        def concurrent_layout(ops, note, **kwargs):
            if note.startswith('pi: exact-session restart'):
                case.ext.entries['layout/main']['version'] += 1
            return original(ops, note, **kwargs)
        launch = case.launch
        def hints(*args, **kwargs):
            answer = launch(*args, **kwargs)
            case.ext.entries['layout/main']['value']['tabs'][0]['state'] = 'ended'
            return answer
        case.ext.apply = concurrent_layout
        with patch('pi_restart.launch', side_effect=hints):
            result = case.flow.restart({'ticket': case.prepare()['ticket']})
        self.assertFalse(result['bound'])
        self.assertEqual(case.ext.value('view/pane')['resource'], 'old')
        self.assertEqual(case.ext.value('view/alias')['resource'], 'old')
        self.assertEqual(case.ext.value('layout/main')['tabs'][0]['state'], 'ended')

    def test_fresh_launcher_recovers_whole_set_by_readback_without_another_write(self):
        import test_pi_restart_continuity as protected_fixture
        from pi_restart import PiRestarts
        case = protected_fixture.PiContinuityPipelineTests()
        case.setUp(); self.addCleanup(case.doCleanups)
        case.ext.entries['view/alias'] = copy.deepcopy(case.ext.entries['view/pane'])
        case.ext.entries['doc/agent-restore/views/alias'] = copy.deepcopy(case.ext.entries['doc/agent-restore/views/pane'])
        case.ext.entries['layout/alias'] = {'version':1,'value':{'view':'alias'}}
        original = case.ext.apply
        attempts = []
        def lost(ops, note, **kwargs):
            answer = original(ops, note, **kwargs)
            if note.startswith('pi: exact-session restart'):
                attempts.append(copy.deepcopy(ops))
                raise VqroError('reply lost', 'disconnected')
            return answer
        case.ext.apply = lost
        case.flow.binding_readback = lambda *_: False  # first observer cannot establish commit
        first = case.execute(case.prepare()['ticket'])
        self.assertFalse(first['bound'])
        case.flow = PiRestarts(case.pi)
        result = case.flow.finish({'reservation': first['notices']['reservation']})
        self.assertTrue(result['bound'], result)
        self.assertEqual(case.ext.value('view/alias')['resource'], 'r2')
        self.assertEqual(case.ext.value('doc/agent-restore/views/alias')['resource'], 'r2')
        self.assertEqual(len(attempts), 1)
        self.assertEqual(sum(method == 'fake.launch' for method, _ in case.ext.calls), 1)

    def test_alias_added_after_final_scan_is_disclosed_without_whole_set_success(self):
        case = self.case(); original = case.ext.apply
        def concurrent(ops, note, **kwargs):
            if note.startswith('pi: exact-session restart'):
                case.ext.entries['view/late'] = copy.deepcopy(case.ext.entries['view/alias'])
                case.ext.entries['layout/late'] = {'version':1,'value':{'view':'late'}}
            return original(ops, note, **kwargs)
        case.ext.apply = concurrent
        result = case.execute(case.prepare()['ticket'])
        self.assertTrue(result['resumed'])
        self.assertFalse(result['bound'])
        self.assertTrue(result['bindings_committed'])
        self.assertEqual(result['remaining_views'], ['late'])
        self.assertIn('1 other pane still shows the old agent', result['final_message'])
        self.assertEqual(case.ext.value('view/pane')['resource'], 'new')
        self.assertEqual(case.ext.value('view/late')['resource'], 'old')
        from agent_restart import AgentRestarts
        from agents import Agents
        refreshed = []
        driver = AgentRestarts(case.ext, asynchronous=False, publish_resource=refreshed.append)
        driver.jobs['race'] = {'job': 'race', 'state': 'confirmed', 'agents': [dict(result, label='Original')]}
        driver.publish('race')
        self.assertEqual(refreshed, ['new'])
        panel = Agents.binding_content({'items': [{'text': 'Original reply'}]}, {'resource': 'new'}, driver)
        self.assertEqual(panel['items'][0]['text'], 'Original reply')
        status = panel['items'][-1]
        self.assertEqual(status['display_hint'], 'status')
        self.assertEqual(status['short'], '1 stale pane')
        self.assertLessEqual(len(status['short']), 16)
        self.assertFalse(status['expanded'])
        self.assertNotIn('late', status['text'])
        self.assertEqual(status['children'][0]['text'], 'Details')
        driver.publish_details('race')
        self.assertIn('Panes still showing the old agent: late', str(case.ext.live['agents-restart-details']))
        for count in (3, 9999, 10000):
            for key in [key for key in case.ext.entries if key.startswith('view/label-test-')]:
                del case.ext.entries[key]
            for index in range(count - 1):
                case.ext.entries['view/label-test-' + str(index)] = {'version': 1, 'value': {'resource': 'old'}}
            case.ext.entries['layout/label-test'] = {'version':1,'value':{'tabs':[
                {'node':{'view':'label-test-'+str(index)}} for index in range(count-1)]}}
            short = driver.pane_warning('new')[0]['short']
            self.assertLessEqual(len(short), 16)
            self.assertIn('stale panes', short)

    def test_busy_fresh_recovery_keeps_stale_alias_disclosure(self):
        import test_pi_restart_continuity as protected_fixture
        from pi_restart import PiRestarts
        case = protected_fixture.PiContinuityPipelineTests()
        case.setUp(); self.addCleanup(case.doCleanups)
        original = case.ext.apply
        def concurrent(ops, note, **kwargs):
            if note.startswith('pi: exact-session restart'):
                case.ext.entries['view/late'] = copy.deepcopy(case.ext.entries['view/pane'])
                case.ext.entries['layout/late'] = {'version':1,'value':{'view':'late'}}
            return original(ops, note, **kwargs)
        case.ext.apply = concurrent
        first = case.execute(case.prepare()['ticket'])
        case.ext.resources['r2']['data']['agent']['state'] = 'working'
        case.flow = PiRestarts(case.pi)
        recovered = case.flow.finish({'reservation': first['notices']['reservation']})
        self.assertFalse(recovered['bound'])
        self.assertEqual(recovered['state'], 'pending')
        self.assertTrue(recovered['bindings_committed'])
        self.assertEqual(recovered['remaining_views'], ['late'])
        self.assertIn('1 other pane still shows', recovered['binding_notice'])
        self.assertEqual(sum(method == 'fake.launch' for method, _ in case.ext.calls), 1)

    def test_warning_report_survives_eviction_until_actual_stale_bindings_are_resolved(self):
        from agent_restart import AgentRestarts
        case = self.case(); original = case.ext.apply
        def concurrent(ops, note, **kwargs):
            if note.startswith('pi: exact-session restart'):
                case.ext.entries['view/late'] = copy.deepcopy(case.ext.entries['view/pane'])
                case.ext.entries['layout/late'] = {'version':1,'value':{'view':'late'}}
            return original(ops, note, **kwargs)
        case.ext.apply = concurrent
        result = case.execute(case.prepare()['ticket'])
        driver = AgentRestarts(case.ext, asynchronous=False)
        driver.jobs['warning'] = {'job': 'warning', 'state': 'confirmed', 'agents': [
            dict(result, label='Original', reservation='completed-reservation')]}
        for index in range(7):
            driver.jobs[str(index)] = {'job': str(index), 'state': 'confirmed', 'agents': []}
        self.assertTrue(driver.pane_warning('new'))
        driver.prepare({'resource': 'new'})
        self.assertIn('warning', driver.jobs)
        self.assertTrue(driver.pane_warning('new'))
        # No stale row rewrite or new restart is needed to clear a repaired condition.
        del case.ext.entries['view/late']
        self.assertFalse(driver.pane_warning('new'))
        driver.prepare({'resource': 'new'})
        self.assertNotIn('warning', driver.jobs)

    def test_clean_affected_layout_is_fenced_against_a_late_ended_hint(self):
        case = self.case(); original = case.ext.apply
        def concurrent(ops, note, **kwargs):
            if note.startswith('pi: exact-session restart'):
                case.ext.entries['layout/main']['value']['tabs'][1]['state'] = 'ended'
                case.ext.entries['layout/main']['version'] += 1
            return original(ops, note, **kwargs)
        case.ext.apply = concurrent
        result = case.execute(case.prepare()['ticket'])
        self.assertFalse(result['bound'])
        self.assertEqual(case.ext.value('view/pane')['resource'], 'old')
        self.assertEqual(case.ext.value('view/alias')['resource'], 'old')

    def test_lost_apply_reply_reads_back_whole_set_without_replaying(self):
        case = self.case(); original = case.ext.apply
        def lost(ops, note, **kwargs):
            answer = original(ops, note, **kwargs)
            if note.startswith('pi: exact-session restart'): raise VqroError('reply lost', 'disconnected')
            return answer
        case.ext.apply = lost
        result = case.execute(case.prepare()['ticket'])
        self.assertTrue(result['bound'])
        self.assertEqual(case.ext.value('view/alias')['resource'], 'new')
        self.assertEqual(sum(method == 'fake.launch' for method, _ in case.ext.calls), 1)


if __name__ == '__main__': unittest.main()
