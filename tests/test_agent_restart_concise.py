"""Only the popup headline/action is visible; diagnostics stay collapsed."""
import unittest
import test_agent_restart as base
from vqro_ext import VqroError

class ConciseRestart(unittest.TestCase):
    def setUp(self):
        self.f=base.Bulk();self.f.setUp()

    def compact(self, panel):
        items=panel['items']
        self.assertEqual(sum(row.get('type')=='text' for row in items),1)
        controls = [row for row in items if row.get('command')]
        if any(row.get('id') == 'agents-restart-cancel' for row in controls):
            self.assertEqual(controls[0]['command'], 'agents.restart.cancel')
            self.assertLessEqual(len(controls), 2)  # explicit Cancel plus one intended action
        else:
            self.assertLessEqual(len(controls), 1)  # reports retain their compact recovery surface
        details=next(row for row in items if row.get('text')=='Details' or row.get('display_hint') == 'status')
        self.assertFalse(details.get('expanded',True))
        self.assertTrue(details.get('children'))
        self.assertLessEqual(len({row['style'] for row in items if row.get('style')}),1)
        return items

    def test_positive_busy_and_unconfirmed_native_death_stay_plain_not_hidden(self):
        for reason, stopped in (('r1 is busy; nothing stopped.', False),
                                ('vqro could not confirm r1 stopped; nothing started. Check it before trying again.', True)):
            with self.subTest(reason=reason):
                self.setUp()
                self.f.flow.executor = lambda row: {'state': 'failed' if stopped else 'skipped',
                    'reason': reason + (' Local admission stays closed.' if stopped else ''), 'stop_requested': stopped}
                plan = self.f.flow.prepare({'resource': 'r1'})
                self.f.flow.confirm({'job': plan['job']})
                self.assertEqual(self.f.ext.live['agents-restart-report']['items'][0]['text'], reason)

    def test_forced_human_stop_keeps_plain_outcome_and_signal_details(self):
        plan = self.f.flow.prepare({'resource': 'r1'})
        self.f.flow.confirm({'job': plan['job']})
        row = self.f.flow.jobs[plan['job']]['agents'][0]
        row.update(forced_stop=True, native_exit={'code': None}, stop_actor='extension:agents')
        self.f.flow.publish(plan['job'])
        panel = self.f.ext.live['agents-restart-report']
        self.assertEqual(panel['items'][0]['text'], 'r1 was stopped forcibly; its saved session was kept.')
        self.f.flow.report({'job': plan['job'], 'details': True})
        self.assertIn('Native exit: signal (signal number unavailable).', str(self.f.ext.live['agents-restart-details']))

    def test_failed_prepare_unknown_reason_keeps_full_diagnostics_reachable(self):
        original=self.f.ext.invoke
        reason='specific new provider refusal XYZ'
        def invoke(name,args):
            if name=='pi.restart.prepare' and args['resource']=='r1':raise VqroError(reason,'conflict')
            return original(name,args)
        self.f.ext.invoke=invoke
        result=self.f.flow.prepare({})
        panel=self.f.ext.live['agents-restart-confirm'];self.compact(panel)
        details=next(row for row in panel['items'] if row.get('text')=='Details')
        action=next((row for row in details['children'] if row.get('text')=='Full diagnostics'),None)
        self.assertIsNotNone(action)
        self.assertEqual(action['command'],'agents.restart.report')
        self.assertEqual(action['args'],{'job':result['job'],'details':True})
        full=self.f.flow.report(action['args'])
        self.assertIn(reason,str(self.f.ext.live[full['client']['popup']['view']]))
        self.assertNotIn(reason,str(details['children']))

    def test_fixed_launcher_refusal_has_specific_plain_headline_and_exact_full_diagnostics(self):
        original = self.f.ext.invoke
        reason = 'fresh work refuses resume, prompt-bearing or unrecognized native argv'
        def refuse(name, args):
            if name == 'pi.restart.prepare':
                raise VqroError(reason, 'unsupported')
            return original(name, args)
        self.f.ext.invoke = refuse
        result = self.f.flow.prepare({'resource': 'r1'})
        items = self.compact(self.f.ext.live['agents-restart-confirm'])
        self.assertIn('its launcher has a fixed session or unsupported startup arguments', items[0]['text'])
        self.assertNotIn(reason, items[0]['text'])
        details = next(row for row in items if row.get('text') == 'Details')
        action = next(row for row in details['children'] if row.get('text') == 'Full diagnostics')
        self.assertEqual(action['args'], {'job': result['job'], 'details': True})
        reply = self.f.flow.report(action['args'])
        self.assertIn(reason, str(self.f.ext.live[reply['client']['popup']['view']]))

    def test_confirmation_discloses_all_alias_panes_follow(self):
        self.f.ext.entries['view/alias'] = {'version': 1, 'value': {'kind': 'panel', 'owner': 'agents', 'resource': 'r1'}}
        self.f.ext.entries['doc/agent-restore/views/alias'] = {'version': 1, 'value': {'runtime': 'pi', 'resource': 'r1'}}
        self.f.ext.entries['layout/alias'] = {'version':1,'value':{'view':'alias'}}
        self.f.flow.prepare({'resource': 'r1'})
        panel = self.f.ext.live['agents-restart-confirm']
        self.compact(panel)
        self.assertIn('All its panes follow the restarted agent', str(panel))
        self.assertNotIn('left unchanged', str(panel))
        self.assertNotIn('only pane', str(panel))

    def test_current_model_confirmation_has_safe_cancel_then_restart_and_collapsed_details(self):
        invoke=self.f.ext.invoke
        def current(name,args):
            reply=invoke(name,args)
            if name=='pi.restart.prepare':reply.update(current_model={'id':'gpt-6.2-sol','label':'GPT-6.2 Sol','effort':'high'},values_changed=['model'])
            return reply
        self.f.ext.invoke=current
        result=self.f.flow.prepare({'resource':'r1'})
        panel=self.f.ext.live['agents-restart-confirm'];items=self.compact(panel)
        self.assertIn('GPT-6.2 Sol',items[0]['text']);self.assertIn('high',items[0]['text'])
        self.assertNotIn('Protected',items[0]['text'])
        self.assertEqual([row['command'] for row in items if row.get('command')],
                         ['agents.restart.cancel', 'agents.restart.confirm'])
        self.assertIn('No earlier input',str(panel))
        self.assertEqual(result['client']['popup']['view'],'agents-restart-confirm')

    def test_unverified_account_is_honest_without_fake_action_and_explains_owner_options(self):
        invoke=self.f.ext.invoke
        def refusal(name,args):
            if name=='pi.restart.prepare':raise VqroError('Current account could not be verified.','conflict',data={'restart_reason':'account_changed','launch_account_name':'Original A'})
            return invoke(name,args)
        self.f.ext.invoke=refusal
        self.f.flow.prepare({'resource':'r1'})
        items=self.compact(self.f.ext.live['agents-restart-confirm'])
        self.assertIn("account can't be confirmed",items[0]['text'])
        self.assertEqual(items[0]['style'],'warn')
        self.assertEqual([item['command'] for item in items if item.get('command')], ['agents.restart.cancel'])
        self.assertNotIn('accounts.offer',str(items))
        details=next(item for item in items if item.get('text')=='Details')
        explanation=str(details['children'])
        self.assertIn('You can keep using this agent.',explanation)
        self.assertIn('Original A',explanation)
        self.assertIn('then choose Restart again',explanation)
        self.assertIn('still check',explanation)
        self.assertNotIn('safe to restart',explanation.lower())

    def test_all_skipped_has_a_real_refresh_action_and_no_verbose_top_level_fallback(self):
        self.f.flow.prepare({'resource':'r3'})
        items=self.compact(self.f.ext.live['agents-restart-confirm'])
        self.assertNotIn('Nothing can',items[0]['text'])
        self.assertTrue(any(x.get('command') for x in items))

    def test_report_keeps_recovery_primary_and_all_other_controls_in_details(self):
        plan=self.f.flow.prepare({'resource':'r1'})
        row=self.f.flow.jobs[plan['job']]['agents'][0]
        row.update(state='restarted',resumed=True,bound=False,binding_attempted=True,
                   reconnection_unconfirmed=True,running_agent='r9',
                   final_message='Agent restarted and is running; reconnection of this pane was not confirmed.')
        reply=self.f.flow.report({'job':plan['job']})
        items=self.compact(self.f.ext.live['agents-restart-report'])
        actions=[x for x in items if x.get('command')]
        self.assertEqual(len(actions),1);self.assertEqual(actions[0]['command'],'agents.show')
        self.assertEqual(actions[0]['args']['resource'],'r9')
        self.assertNotIn('failed',items[0]['text'].lower())
        self.assertEqual(reply['client']['popup']['view'],'agents-restart-report')

    def test_bulk_missing_guard_risk_is_visible_before_accepting_it(self):
        from agent_restart_text import compact_panel, EXTERNAL_PATH, LEGACY_PATH, EXTERNAL_RISK
        for weak in (EXTERNAL_PATH, LEGACY_PATH):
            with self.subTest(path=weak):
                job={'job':'bulk','agents':[{'resource':'r1','state':'waiting','path':weak},
                                           {'resource':'r2','state':'waiting','path':'native guarded'}]}
                panel=compact_panel(job,[{'type':'text','style':'warn','text':EXTERNAL_RISK},
                    {'text':'Confirm restart','command':'agents.restart.confirm',
                     'args':{'job':'bulk','older_confirmed':weak==EXTERNAL_PATH}}],confirmation=True)
                items=self.compact(panel)
                self.assertIn('A message could be cut off',items[0]['text'])
                self.assertEqual(items[0]['style'],'warn')
                self.assertEqual(sum(bool(row.get('command')) for row in items),1)

    def test_semantic_field_refusal_names_the_request_error_not_current_session(self):
        invoke=self.f.ext.invoke
        def refuse(name,args):
            if name=='pi.restart.prepare':
                raise VqroError('restart command has unexpected or missing semantic fields','invalid')
            return invoke(name,args)
        self.f.ext.invoke=refuse
        self.f.flow.prepare({'resource':'r1'})
        items=self.compact(self.f.ext.live['agents-restart-confirm'])
        self.assertIn("the restart request wasn't understood",items[0]['text'])
        self.assertNotIn('current session details',str(items))

    def test_confirmation_details_use_plain_short_safety_text_not_protocol_internals(self):
        self.f.flow.prepare({'resource':'r1'})
        items=self.compact(self.f.ext.live['agents-restart-confirm'])
        details=next(row for row in items if row.get('text')=='Details')
        body=str(details['children'])
        for jargon in ('Protected launch-notice','attested same-session','resource.invoke','native guarded'):
            self.assertNotIn(jargon,body)
        self.assertIn('No earlier input',body)
        self.assertIn('cancel',body.lower())

    def test_known_runtime_and_stale_confirmation_refusals_are_specific(self):
        from agent_restart_text import compact_panel
        cases=[('Native restart for this runtime is not supported yet.',"this type of agent doesn't support restart"),
               ('Restart ticket is absent, cancelled or already attempted; never replay.','restart confirmation expired'),
               ('Restart configuration or pane changed; nothing stopped.','settings or pane changed'),
               ('Native session/account/model or endpoint changed; nothing stopped.','conversation or settings changed')]
        for reason,plain in cases:
            with self.subTest(reason=reason):
                items=self.compact(compact_panel({'job':'fixture','agents':[{'resource':'r1','state':'skipped','reason':reason}]},
                    [{'type':'text','text':'Restart details: '+reason}]))
                self.assertIn(plain,items[0]['text'])

    def test_known_pre_stop_refusal_catalogue_has_a_plain_reason(self):
        from agent_restart_text import refusal_text
        reasons=[
            'Arming accepts only its prepared ticket.',
            'Human confirmation accepts only this prepared agent ticket.',
            'This per-agent confirmation requires the selected older agent to be reported idle.',
            'Owned send admission is unconfirmed; nothing stopped.',
            'More than 128 agents; select an agent individually. Nothing restarted.',
            'Confirm the disclosed missing-safe-restart-check risk for this run.',
            'recorded account binding unavailable or changed',
            'recorded credential reference changed',
            'recorded Pi configuration unavailable',
            'recorded backend cannot spawn required bridge environment',
            'only the verified admitted Pi launcher may continue this restart',
            'restart intent requires the live owner callback, direct or verified Pi forwarding',
            'notice restart continuity supports Pi first',
            'source principal is not evidenced',
            'source changed from the owner-confirmed restart selection',
        ]
        for reason in reasons:
            with self.subTest(reason=reason):self.assertIsNotNone(refusal_text(reason))
        self.assertIsNone(refusal_text('a genuinely new refusal not yet classified'))
        self.assertIsNone(refusal_text(None))

    def test_relay105_partial_restart_status_reports_observed_stop_only(self):
        from agent_restart_text import compact_panel
        for stopped in (False, True):
            job = {'job': 'partial', 'agents': [{'resource': 'r1', 'finish_host': 'host', 'stopped': stopped,
                    'reason': 'private protocol internals', 'resumed': False, 'bound': False}]}
            action = {'text': 'Finish restart', 'command': 'agents.restart.finish', 'args': {'job': 'partial', 'resource': 'r1'}}
            panel = compact_panel(job, [action, {'text': 'Details', 'command': 'agents.restart.report',
                                               'args': {'job': 'partial', 'details': True}}])
            self.assertEqual(len(panel['items']), 1, 'no second notice block below replies')
            item = panel['items'][0]
            self.assertEqual(item['display_hint'], 'status')
            self.assertEqual(item['id'], 'agents:r1:restart')
            self.assertEqual(item['text'], 'Restart unfinished — stopped' if stopped else 'Restart not confirmed')
            self.assertLessEqual(len(item['text']), 28, 'headline must fit the narrow 40-column popup')
            self.assertEqual(item['style'], 'error' if stopped else 'warn')
            self.assertEqual(item['actions'][0]['text'], 'Finish restart')
            self.assertEqual(item['actions'][0]['style'], 'control')
            self.assertFalse(item['expanded'])
            self.assertNotIn('requires', item, 'old clients still render an ordinary inline item')
            self.assertIn('does not start another copy', str(item['children']))
            self.assertIn('Full diagnostics', str(item['children']))
            self.assertNotIn('private protocol internals', str(item))

    def test_relay105_completed_restart_does_not_keep_the_old_stop_problem(self):
        from agent_restart_text import compact_panel
        panel = compact_panel({'job': 'done', 'agents': [{'resource': 'r1', 'state': 'restarted',
            'stopped': True, 'stop_requested': True, 'resumed': True, 'bound': True}]}, [])
        self.assertFalse(any(row.get('display_hint') == 'status' for row in panel['items']))
        self.assertEqual(panel['items'][0]['text'], '✓ Restarted · same conversation')
        self.assertIn('Re-sent: nothing', str(panel['items'][1:]))

    def test_recovery_card_tolerates_missing_presentation_state_without_inventing_success(self):
        from agent_restart_text import compact_panel
        panel=compact_panel({'job':'partial','agents':[{'resource':'r1','finish_host':'host'}]},
            [{'type':'text','text':'Observed startup is pending.'},
             {'text':'Finish restart','command':'agents.restart.finish','args':{'job':'partial','resource':'r1'}}])
        items=self.compact(panel)
        self.assertEqual('Restart not confirmed',items[0]['text'])
        self.assertNotIn('restarted.',items[0]['text'])
        self.assertEqual(next(row for row in items if row.get('command'))['command'],'agents.restart.finish')

if __name__=='__main__':unittest.main()
