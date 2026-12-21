"""Current observed Pi restart values; fake native session/account facts only."""
import copy
import json
import unittest
import test_pi_restart as base
from vqro_ext import VqroError

class CurrentRestart(unittest.TestCase):
    def setUp(self):
        self.f = base.Restart()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def no_stop_or_spawn(self):
        self.assertFalse(any(name == 'fake.launch' or name == 'resource.invoke' and
                             args.get('args', {}).get('name') != 'get_state'
                             for name, args in self.f.ext.calls))

    def test_current_model_effort_provider_override_launch_values_without_mutating_record(self):
        f = self.f
        before = copy.deepcopy(f.record)
        f.ext.entries['doc/settings/pi']['value']['runtimes'][0]['argv'] += [
            '--provider', 'fake-provider', '--model', 'launch-model', '--thinking', 'low']
        f.native['session']['model'] = {'id':'current-model','label':'Current model','effort':'medium',
                                      'native':{'provider':'current-provider','api':'current-api'}}
        plan = f.prepare()
        self.assertEqual(plan['state'], 'ready')
        self.assertEqual(f.record, before, 'prepare is not a restore-record write')
        self.assertEqual(f.execute(plan['ticket'])['state'], 'restarted')
        params = next(a for name, a in f.ext.calls if name == 'fake.launch')
        for flag, expected in [('--model','current-provider/current-model'),('--thinking','medium'),
                               ('--provider','current-provider')]:
            self.assertEqual(params['argv'].count(flag), 1)
            self.assertEqual(params['argv'][params['argv'].index(flag)+1], expected)
        self.assertEqual(f.ext.value('doc/agent-restore/views/pane')['model'], f.native['session']['model'])
        self.assertEqual(sum(name == 'fake.launch' for name, _ in f.ext.calls), 1)

    def test_cosmetic_model_label_change_is_not_a_session_identity_change(self):
        self.f.native['session']['model']['label'] = 'Renamed current label'
        plan = self.f.prepare()
        self.assertEqual(self.f.execute(plan['ticket'])['state'], 'restarted')

    def test_session_id_file_cwd_and_principal_remain_exact(self):
        for field in ('id','file','cwd','principal'):
            with self.subTest(field=field):
                self.setUp();f=self.f
                if field == 'id': f.native['session']['id'] = 'different-session'
                elif field == 'file': f.native['session']['native']['file'] = '/fake/different.jsonl'
                elif field == 'cwd': f.native['session']['cwd'] = '/fake/different-work'
                else: f.native['tool_principal'] = 'p:different'
                with self.assertRaises(VqroError): f.prepare()
                self.no_stop_or_spawn()

    def account_switch(self, *, mismatch=False):
        f=self.f
        accounts=[{'id':i,'label':i.upper(),'runtime':'pi','kind':'subscription','provider':'provider-'+i,
                   'native_provider':'alias-'+i} for i in ('a','b')]
        f.ext.entries['doc/settings/accounts']={'version':7,'value':{'accounts':accounts}}
        f.record.update(account={'account':'a','ref':{'native_provider':'alias-a'},'revision':7},
                        account_observation={'account':{'id':'a','native_provider':'alias-a'},'credential':{},'login_ref':None})
        f.native['account']={'id':'b','provider':'provider-b','native_provider':'wrong-alias' if mismatch else 'alias-b'}
        f.native['session']['model']['native']['provider']='alias-b'
        f.ext.entries['doc/settings/pi']['value']['runtimes'][0]['argv'] += ['--provider','provider-a']

    def test_positive_current_account_binding_uses_existing_switch_validation(self):
        self.account_switch()
        plan=self.f.prepare()
        self.assertEqual(self.f.execute(plan['ticket'])['state'],'restarted')
        params=next(a for name,a in self.f.ext.calls if name=='fake.launch')
        self.assertEqual(json.loads(params['env']['VQRO_PI_ACCOUNT'])['native_provider'],'alias-b')
        self.assertEqual(params['argv'][params['argv'].index('--provider')+1],'provider-b')
        self.assertEqual(params['argv'][params['argv'].index('--model')+1],'custom')

    def test_unconfirmed_account_switch_never_guesses_a_credential_binding(self):
        self.account_switch(mismatch=True)
        with self.assertRaises(VqroError):self.f.prepare()
        self.no_stop_or_spawn()

    def unknown_queue(self, mode='empty'):
        f=self.f;f.native['queue']=None
        f.native['commands'].append({'name':'get_state'})
        call=f.ext.call
        def observed(method,args):
            if method=='resource.invoke' and args.get('args',{}).get('name')=='get_state':
                if mode=='missing':
                    f.ext.calls.append((method,copy.deepcopy(args)))
                    raise VqroError('native state unavailable','unavailable')
                reply=call(method,args)
                if mode=='busy':reply['data']['idle']=False
                if mode=='queued':reply['data']['queue_empty']=False
                if mode=='stale':reply['data']['epoch']='stale'
                if mode=='wrong-session':reply['data']['session']='different-session'
                if mode=='changed':f.native['session']['model']['effort']='low'
                if mode=='empty':f.native['queue']=[]
                return reply
            return call(method,args)
        f.ext.call=observed

    def test_unknown_queue_can_refresh_only_from_positive_current_native_read(self):
        self.unknown_queue()
        f=self.f;plan=f.prepare()
        self.no_stop_or_spawn()
        self.assertEqual(plan['state'],'waiting')
        self.assertEqual(f.flow.inspect({'ticket':plan['ticket']})['state'],'ready')
        self.assertEqual(f.execute(plan['ticket'])['state'],'restarted')
        reads=[a for name,a in f.ext.calls if name=='resource.invoke' and a.get('args',{}).get('name')=='get_state']
        self.assertEqual(len(reads),1)
        self.assertEqual(sum(name=='fake.launch' for name,_ in f.ext.calls),1)

    def test_busy_unknown_or_changed_native_read_never_earns_empty_queue(self):
        for mode in ('missing','busy','queued','stale','wrong-session','changed','unpublished'):
            with self.subTest(mode=mode):
                self.setUp();self.unknown_queue(mode);f=self.f;plan=f.prepare()
                try:
                    self.assertEqual(f.flow.inspect({'ticket':plan['ticket']})['state'],'waiting')
                except VqroError:
                    pass
                with self.assertRaises(VqroError):f.execute(plan['ticket'])
                self.no_stop_or_spawn()
                self.assertIsNone(f.native['queue'])

if __name__=='__main__':unittest.main()
