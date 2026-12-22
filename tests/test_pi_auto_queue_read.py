"""Sanitized real Pi1.5.2 error/unknown-queue shape; no native processes."""
import copy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock
EXT=Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR',Path(__file__).resolve().parents[1]/'extensions'))
sys.path[:0]=[str(EXT),str(Path(__file__).resolve().parent)]
from accounts import Accounts
from accounts_pi import eligible_error,error_inference
import test_accounts_pi as pi_fixture


class QueueObservation(unittest.TestCase):
    def setUp(self):
        fixture=pi_fixture.PiPrepare();fixture.setUp();self.core=fixture.core
        self.row=fixture.row;self.row['state']='live';native=self.row['data']['agent']
        native.update(requests=[],queue=None)
        native['commands'].append({'name':'get_state'})
        # Exact sanitized native1.5.2 error envelope, not a guessed substring.
        native['completion']['error']['message']='429 {"type":"error","error":{"type":"rate_limit_error","message":"Request rate limit reached"},"request_id":"req_fixture"}'
        native['account']['provider']='anthropic'
        native['session']['model']={'id':'claude-opus-5-5','effort':'medium','native':{'provider':'alias-a','api':'anthropic-messages'}}
        self.core.entries['doc/settings/accounts']['value']['accounts'][0]['provider']='anthropic'
        self.core.entries['doc/settings/accounts']['value']['accounts'][1]['provider']='anthropic'
        self.app=Accounts(self.core);self.app.alternatives=Mock(return_value=([fixture.b],7,{},[]))
        self.app.dispatch.execute=Mock();self.reads=[];self.publish=True;self.answer_change={};self.callback=None
        original=self.core.call
        def call(method,params=None):
            if method=='resource.invoke':
                self.reads.append(copy.deepcopy(params));self.assertEqual(params['op'],'agent.command')
                self.assertEqual(params['args']['name'],'get_state')
                if self.callback:self.callback()
                model=native['session']['model']
                data={'source':'native.get_state','epoch':'epoch-1','session':native['session']['id'],'idle':True,'queue_empty':True,
                      'model':{'id':model['id'],'provider':model['native']['provider'],'api':model['native']['api'],'thinking':model['effort']}}
                data.update(self.answer_change)
                if self.publish:native['queue']=[]
                return {'outcome':'observed','data':data}
            return original(method,params)
        self.core.call=call

    def test_real_shape_schedules_read_without_dispatch_on_listener(self):
        self.assertIsNotNone(error_inference(self.row));self.assertFalse(eligible_error(self.row))
        self.app.changed('resource',{'id':'r1'})
        self.assertEqual(self.app.pending,{'r1'})
        self.assertEqual(self.reads,[]);self.app.dispatch.execute.assert_not_called()

    def test_worker_uses_one_read_then_positive_runtime_publication(self):
        self.app.handle_blocked('r1')
        self.assertEqual(len(self.reads),1);self.app.dispatch.execute.assert_called_once()
        self.assertEqual(self.reads[0]['args']['guard'],{'session':self.row['data']['agent']['session']['id']})

    def test_positive_rpc_without_publication_never_fabricates_queue(self):
        self.publish=False;self.app.handle_blocked('r1');self.app.handle_blocked('r1')
        self.assertEqual(len(self.reads),1);self.assertIsNone(self.row['data']['agent']['queue'])
        self.app.dispatch.execute.assert_not_called()
        self.app.show({});details=str(self.core.live['accounts'])
        self.assertIn("vqro could not confirm r1's queue is empty; no automatic switch.",details)
        # Later genuine publication uses the existing event path, not another probe.
        self.row['data']['agent']['queue']=[];self.app.changed('resource',{'id':'r1'});self.app.handle_blocked('r1')
        self.assertEqual(len(self.reads),1);self.app.dispatch.execute.assert_called_once()

    def test_reply_identity_model_idle_and_queue_proofs_are_all_required(self):
        for change in ({'epoch':'foreign'},{'session':'foreign'},{'idle':False},{'queue_empty':False},{'model':{}},{'source':'snapshot'}):
            with self.subTest(change=change):
                self.setUp();self.publish=False;self.answer_change=change
                self.app.handle_blocked('r1');self.app.handle_blocked('r1')
                self.assertEqual(len(self.reads),1);self.app.dispatch.execute.assert_not_called()

    def test_authoritative_failed_episode_cannot_bypass_older_cache(self):
        for cached_queue in (None, []):
            with self.subTest(cached_queue=cached_queue):
                self.setUp();cached=copy.deepcopy(self.row);cached['data']['agent']['queue']=cached_queue
                actual=copy.deepcopy(self.row);actual['data']['agent']['completion']['native']['timestamp']+=1
                self.core.resources['r1']=cached
                def lost_reply():
                    actual['data']['agent']['queue']=[]
                    raise TimeoutError('synthetic response lost after publication')
                self.callback=lost_reply
                original=self.core.call
                def call(method,params=None):
                    if method=='resource.list' and params.get('id')=='r1':return {'resources':[copy.deepcopy(actual)]}
                    return original(method,params)
                self.core.call=call
                if cached_queue==[]:
                    # Establish a failed authoritative episode with a scheduling
                    # cache that initially names unknown work, then lags behind.
                    cached['data']['agent']['queue']=None
                self.app.handle_blocked('r1');self.app.dispatch.execute.assert_not_called()
                cached['data']['agent']['queue']=cached_queue
                self.app.handle_blocked('r1');self.assertEqual(len(self.reads),1)
                self.app.dispatch.execute.assert_not_called()

    def test_failed_reply_with_later_publication_stays_inert_for_same_error(self):
        self.answer_change={'epoch':'foreign'};self.app.handle_blocked('r1')
        self.assertEqual(self.row['data']['agent']['queue'],[])
        self.app.changed('resource',{'id':'r1'});self.app.handle_blocked('r1')
        self.assertEqual(len(self.reads),1);self.app.dispatch.execute.assert_not_called()

    def test_timeout_does_not_retry_after_snapshot_or_settings_event(self):
        def fail():raise TimeoutError('synthetic read timeout')
        self.callback=fail;self.app.handle_blocked('r1')
        self.app.changed('missed',{});self.app.handle_blocked('r1')
        self.assertEqual(len(self.reads),1);self.app.dispatch.execute.assert_not_called()
        self.assertIsNone(self.row['data']['agent']['queue'])

    def test_new_error_record_gets_its_own_single_read(self):
        self.publish=False;self.app.handle_blocked('r1')
        self.row['data']['agent']['completion']['native']['timestamp']+=1
        self.publish=True;self.app.handle_blocked('r1')
        self.assertEqual(len(self.reads),2);self.app.dispatch.execute.assert_called_once()

    def test_native_rpc_holds_neither_cache_nor_pending_lock(self):
        import threading
        def check():
            acquired=[]
            def reader():
                with self.core.cache_lock,self.app.pending_lock:acquired.append(True)
            thread=threading.Thread(target=reader);thread.start();thread.join(timeout=1)
            self.assertEqual(acquired,[True],'native RPC blocked the event reader')
        self.callback=check;self.app.handle_blocked('r1')
        self.app.dispatch.execute.assert_called_once()

    def test_binding_change_during_read_never_switches(self):
        self.callback=lambda:self.row.update(incarnation='new-incarnation')
        self.app.handle_blocked('r1');self.assertEqual(len(self.reads),1);self.app.dispatch.execute.assert_not_called()

    def test_no_probe_of_running_pending_nonempty_or_notify_only(self):
        for change in ({'state':'running'},{'requests':[{'id':'pending'}]},{'queue':[{'id':'native-owned'}]}):
            with self.subTest(change=change):
                self.setUp();self.row['data']['agent'].update(change);self.app.handle_blocked('r1')
                self.assertEqual(self.reads,[]);self.app.dispatch.execute.assert_not_called()
        self.setUp();self.core.entries['doc/settings/accounts-policy']['value']['blocked']='notify'
        self.app.handle_blocked('r1');self.assertEqual(self.reads,[])


if __name__=='__main__':unittest.main()
