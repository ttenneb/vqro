"""Independent raw-quota controls retained verbatim; pure policy/fake config only."""
import copy,json,unittest
import test_coordination_policy as pf
import test_coordination_engine as ef
import coordination_policy as cp

class Protected(pf.Fixture):
 def bads(self,n):
  for i in range(n):self.entries[cp.GRANTS+str(i)]=pf.entry({'who':'p:a','can':['answer','future.right'],'on':'*'})
 def test_every_supported_right_is_denied_whole_when_mixed_with_unknown(self):
  for right in sorted(cp.RIGHTS):
   with self.subTest(right=right):
    self.setUp();target='project:p' if right in cp.TASK_RIGHTS else 'agent:r2'
    self.entries[cp.GRANTS+'bad']=pf.entry({'who':'p:a','can':[right,'future.right'],'on':target})
    self.entries[cp.GRANTS+'good']=pf.entry({'who':'p:b','can':[right],'on':target})
    p=self.policy();check=(lambda who:p.has_task(who,right,'p')) if right in cp.TASK_RIGHTS else (lambda who:p.has(who,right,'r2'))
    self.assertFalse(check('p:a'));self.assertTrue(check('p:b'));self.assertEqual(p.grant_error_count,1)
 def test_raw_quota_constructor_includes_invalid_and_mixed_rows(self):
  self.bads(cp.MAX_GRANTS);p=self.policy();self.assertEqual(p.grant_error_count,cp.MAX_GRANTS);self.assertTrue(p.has('p:owner','resume','r2'))
  self.entries[cp.GRANTS+'extra']=pf.entry({'who':'p:b','can':['stop'],'on':'*'})
  with self.assertRaises(cp.PolicyError) as caught:self.policy()
  self.assertEqual(caught.exception.kind,'quota')
 def test_new_issuance_at_raw_limit_cannot_use_filtered_capacity(self):
  self.bads(cp.MAX_GRANTS);p=self.policy();before=copy.deepcopy(self.entries)
  with self.assertRaises(cp.PolicyError) as caught:p.grant_ops('p:owner','new',{'who':'p:b','can':['answer'],'on':'*'},expect=0)
  self.assertEqual(caught.exception.kind,'quota');self.assertEqual(self.entries,before)
 def test_existing_valid_row_update_at_full_raw_quota_stays_allowed(self):
  self.bads(cp.MAX_GRANTS-1);self.entries[cp.GRANTS+'occupied']=pf.entry({'who':'p:b','can':['answer'],'on':'*'});p=self.policy();ops=p.grant_ops('p:owner','occupied',{'who':'p:b','can':['stop'],'on':'*'},expect=1);self.assertEqual(len(ops),1);self.assertEqual(ops[0]['key'],cp.GRANTS+'occupied');self.assertEqual(ops[0]['expect'],1)
 def test_occupied_null_key_at_full_raw_quota_is_not_a_new_row(self):
  self.bads(cp.MAX_GRANTS);self.entries[cp.GRANTS+'0']=pf.entry(None);p=self.policy();ops=p.grant_ops('p:owner','0',{'who':'p:b','can':['answer'],'on':'*'},expect=1);self.assertEqual(len(ops),1);self.assertEqual(ops[0]['key'],cp.GRANTS+'0');self.assertEqual(ops[0]['expect'],1);after=copy.deepcopy(self.entries);after[ops[0]['key']]=pf.entry(ops[0]['value'],2);self.assertEqual(len(after),len(self.entries));self.assertTrue(cp.Policy(after,self.resources,1000).has('p:b','answer','r2'))
 def test_public_fake_config_action_rejects_new_row_at_raw_quota(self):
  f=ef.EngineTests();f.setUp();applied=[]
  for i in range(cp.MAX_GRANTS):f.config[cp.GRANTS+str(i)]=pf.entry({'who':'p:x','can':['future.right'],'on':'*'})
  def apply(ops,context):
   applied.extend(copy.deepcopy(ops))
   for op in ops:
    self.assertEqual(op['expect'],f.config.get(op['key'],{}).get('version',0))
    f.config[op['key']]=pf.entry(op['value'])
   return {'applied':True}
  f.engine.config_apply=apply
  with self.assertRaises(cp.PolicyError) as caught:f.engine.config_action('grants',{'op':f.op(),'id':'new','value':{'who':'p:a','can':['answer'],'on':'*'},'expect':0},ef.OWNER)
  self.assertEqual(caught.exception.kind,'quota');self.assertEqual(applied,[]);self.assertEqual(f.ledger,[])
 def test_valid_team_project_addition_and_expiry_unchanged(self):
  self.entries.update({cp.GRANTS+'team':pf.entry({'who':'team:r1','can':['answer'],'on':'team:r2'}),cp.GRANTS+'task':pf.entry({'who':'project:p','can':['task.work'],'on':'project:p'}),cp.GRANTS+'expiry':pf.entry({'who':'p:a','can':['stop'],'on':'agent:r4','until_ms':1001}),cp.GRANTS+'bad':pf.entry({'who':'*','can':['resume','future.right'],'on':'*'})})
  p=self.policy();self.assertTrue(p.has('p:b','answer','r3'));self.assertFalse(p.has('p:b','answer','r1'));self.assertFalse(p.has('p:d','answer','r2'));self.assertTrue(p.has_task('p:b','task.work','p'));self.assertFalse(p.has_task('p:d','task.work','p'));self.assertFalse(p.has_task('p:b','task.work','q'));self.assertTrue(p.has('p:a','stop','r4'));self.assertFalse(cp.Policy(self.entries,self.resources,1001).has('p:a','stop','r4'));self.assertFalse(p.has('p:b','resume','r2'))
 def test_strict_new_write_and_unrelated_config_errors_stay_typed(self):
  self.bads(1);p=self.policy();base={'who':'p:b','can':['answer'],'on':'*'}
  for row in [None,[],{},dict(base,can=['answer','future.right']),dict(base,can=['answer','answer']),dict(base,until_ms=True),dict(base,on='bogus:scope')]:
   if row is None:continue # None is the existing delete action, not a new grant.
   with self.subTest(row=row):
    with self.assertRaises(cp.PolicyError) as caught:p.grant_ops('p:owner','new',row,expect=0)
    self.assertEqual(caught.exception.kind,'invalid')
  self.entries[cp.NAMES+'@broken']=pf.entry(7)
  with self.assertRaises(cp.PolicyError) as caught:self.policy()
  self.assertEqual(caught.exception.kind,'invalid')
 def test_encoded_diagnostics_budget_count_payload_and_snapshot_immutability(self):
  for count in [0,1,8,9,40]:
   for width in [1,700,950,1000,1100]:
    for atom in ['x','名','"\\']:
     with self.subTest(count=count,width=width,atom=atom):
      self.setUp()
      for i in range(count):self.entries[cp.GRANTS+(atom*width)+str(i)]=pf.entry({'who':'p:a','can':['future.SECRET_PAYLOAD'],'on':'*','private':'SECRET_PAYLOAD'})
      before=copy.deepcopy((self.entries,self.resources));p=self.policy();wire=json.dumps(p.grant_errors,ensure_ascii=False,allow_nan=False,separators=(',',':'),sort_keys=True).encode();self.assertLessEqual(len(wire),8192);self.assertLessEqual(len(p.grant_errors),8);self.assertEqual(p.grant_error_count,count);self.assertEqual(p.grant_errors_incomplete,count>len(p.grant_errors));self.assertNotIn('SECRET_PAYLOAD',wire.decode());self.assertEqual((self.entries,self.resources),before);self.assertEqual(set(p.grant_errors[0]) if p.grant_errors else set(),{'key','kind','message'} if p.grant_errors else set())
 def test_actual_owner_recovery_and_forged_body_denial(self):
  f=ef.EngineTests();f.setUp();original=copy.deepcopy(f.config)
  for i,row in enumerate([None,[],{},7,{'who':'*','can':['resume','future.right'],'on':'*'}]):f.config[cp.GRANTS+str(i)]=pf.entry(row)
  raw=copy.deepcopy(f.config);self.assertEqual(f.engine.scope_preview('workspace')['targets'],['r1']);self.assertEqual(f.resume(action='pause')['state'],'accepted');self.assertFalse(f.engine.gate_open('r1'));self.assertEqual(f.resume(action='resume')['state'],'accepted');self.assertTrue(f.engine.gate_open('r1'));self.assertEqual(f.ledger,[]);self.assertEqual(f.config,raw)
  preview=f.engine.scope_preview('workspace')
  with self.assertRaises(cp.PolicyError) as caught:f.engine.scope({'op':f.op(),'action':'resume','scope':'workspace','expect':preview['expect'],'principal':'p:owner'},ef.WORKER)
  self.assertEqual(caught.exception.kind,'no_grant');status=f.engine.configuration_status();self.assertEqual(status['grant_error_count'],5);self.assertFalse(status['grants_valid']);self.assertTrue(status['membership_valid']);self.assertEqual(f.ledger,[])

if __name__=='__main__':
 unittest.main()
