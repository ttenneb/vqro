"""Real launch completion must not swallow account presentation uncertainty."""
import copy
import threading
import time
import unittest
from unittest.mock import patch
import agent_launch
from agent_launch_wait import Launches
import test_pi_resume_bindings as fixtures
from agent_restart import AgentRestarts
from pi import Pi
from vqro_ext import VqroError


class ObservedLaunch:
    """Replace only native spawn/wait; run the actual shared completion callback."""
    describe = staticmethod(Launches.describe)

    def __init__(self, core):
        self.core=core
        self.changed=threading.Condition()
    def reserve(self):return 'private-presentation-ticket'
    def cancel_reservation(self, ticket):pass
    def add(self, host, complete, failure, **kwargs):
        self.complete=complete
        return {'cancel':threading.Event(),'progress':{},'setup_deadline':time.monotonic()+60}
    def wait(self, record):return self.complete(self.core.resources['new'],deferred=False)


class PresentationRefusal(unittest.TestCase):
    def launch(self, core, frontend, token, *, after_spawn=None, journal_failure=False):
        fixture=fixtures.ResumeBindings();call=core.call
        def spawned(method, params=None):
            if method=='resource.spawn':
                fixture.native(core,core.resources['r1'])
                if after_spawn:after_spawn()
                return {'outcome':'observed','resource':core.resources['new-host']}
            result=call(method,params)
            if (journal_failure and method=='operational.apply' and params.get('domain')=='pi-restart'
                    and params['ops'][0]['value'].get('binding_observed')):
                raise VqroError('lost observation reply','disconnected')
            return result
        core.call=spawned
        frontend.initialize_request_route=lambda _rid:{'confirmed':True}
        frontend.terminal=lambda _host:{}
        with patch('pi.launch',agent_launch.launch),patch('agent_launch_wait.install',return_value=ObservedLaunch(core)), \
                patch('agent_notices_setup.finish_launch',return_value={
                    'notices':{'state':'not set up','reason':'fixture: no launch attestation'}}):
            return frontend.resume({'_claim':token})

    def assert_disclosed(self, core, result):
        self.assertEqual(result['agent'],'new')
        self.assertFalse(result['bound']);self.assertFalse(result['setup_confirmed'])
        self.assertFalse(result['presentation_confirmed'])
        self.assertEqual(result['remaining_views'],['alias','selected'])
        self.assertEqual(core.value('view/selected')['resource'],'r1')
        self.assertEqual(core.value('view/alias')['resource'],'r1')
        self.assertEqual(AgentRestarts(core,asynchronous=False).pane_warning('new')[0]['short'],'2 stale panes')
        core.live.pop('agent-resume-bindings')
        replacement=Pi(core)
        self.assertEqual(AgentRestarts(core,asynchronous=False).pane_warning('new')[0]['short'],'2 stale panes')
        before=copy.deepcopy(core.transactions)
        with patch('pi.launch') as native_launch:
            recovered=replacement.resume_presentations.finish({'attempt':result['binding_attempt']})
        self.assertFalse(recovered['bound']);self.assertEqual(recovered['remaining_views'],['alias','selected'])
        self.assertEqual(core.transactions,before);native_launch.assert_not_called()
        core.entries.pop('view/selected');core.entries.pop('view/alias')
        self.assertEqual(AgentRestarts(core,asynchronous=False).pane_warning('new'),[])

    def test_post_spawn_title_edit_refuses_whole_set_and_retains_warning_and_details(self):
        core,_journal,frontend,token=fixtures.ResumeBindings().fixture()
        def edit():
            core.entries['view/alias']['version']+=1
            core.entries['view/alias']['value']['title']='Retitled after native spawn'
        result=self.launch(core,frontend,token,after_spawn=edit)
        value=next(iter(core.physical_entries.values()))['value']
        self.assertTrue(value['binding_observed']);self.assertFalse(value.get('binding_attempted',False))
        self.assert_disclosed(core,result)

    def test_post_spawn_configuration_edit_is_not_copied_or_rebound(self):
        core,_journal,frontend,token=fixtures.ResumeBindings().fixture()
        def edit():
            source=core.entries['doc/agent-restore/views/selected']
            source['version']+=1
            source['value'].update(configuration='human-edited-unverified',testing_enabled=True)
        result=self.launch(core,frontend,token,after_spawn=edit)
        self.assert_disclosed(core,result)
        value=next(iter(core.physical_entries.values()))['value']
        self.assertTrue(value['binding_observed']);self.assertFalse(value.get('binding_attempted',False))
        self.assertNotIn('doc/agent-restore/views/agents-new',core.entries)
        self.assertNotIn('configuration',core.value('doc/agent-restore/views/alias'))
        self.assertEqual(core.value('doc/agent-restore/views/selected')['configuration'],'human-edited-unverified')

    def test_unknown_observation_reply_cannot_dispatch_and_remains_disclosed(self):
        core,_journal,frontend,token=fixtures.ResumeBindings().fixture()
        result=self.launch(core,frontend,token,journal_failure=True)
        value=next(iter(core.physical_entries.values()))['value']
        self.assertTrue(value['binding_observed']);self.assertFalse(value.get('binding_attempted',False))
        self.assert_disclosed(core,result)

    def test_native_successor_mismatch_is_observation_only_not_binding_authority(self):
        core,_journal,frontend,token=fixtures.ResumeBindings().fixture()
        def mismatch():core.resources['new']['data']['agent']['tool_principal']='p:wrong'
        result=self.launch(core,frontend,token,after_spawn=mismatch)
        value=next(iter(core.physical_entries.values()))['value']
        self.assertFalse(value.get('binding_attempted',False))
        self.assert_disclosed(core,result)

    def test_late_alias_after_successful_transaction_is_not_clean_setup(self):
        core,_journal,frontend,token=fixtures.ResumeBindings().fixture();apply=core.apply
        def late(ops,note,**kwargs):
            result=apply(ops,note,**kwargs)
            if any(op['key']=='view/selected' and op['value'].get('resource')=='new' for op in ops):
                core.entries['view/late']={'version':1,'value':{'owner':'agents','kind':'panel','resource':'r1'}}
                core.entries['layout/late']={'version':1,'value':{'view':'late'}}
            return result
        core.apply=late
        result=self.launch(core,frontend,token)
        self.assertFalse(result['bound']);self.assertFalse(result['setup_confirmed'])
        self.assertEqual(result['remaining_views'],['late'])
        self.assertTrue(result['bindings_committed'])


if __name__=='__main__':unittest.main()
