// Pure DTO/native-context fakes. No Pi process, user config, credential, core or model request.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import net from 'node:net';
import childProcess from 'node:child_process';
import {installedCandidates, stateForEvent} from '../integrations/pi/vqro-plugin.ts';

const binding = runtime => ({v:1,kind:'package',profile:'pi-test',profile_revision:3,
  package_id:'vqro.'+runtime,asset_revision:'measured-fixture',selection:'installed'});
const features = ['identity_restore','state','inbox','testing','accounts','shared_tasks'];
const projected = runtime => features.map(feature => ({profile:'pi-test',profile_revision:3,runtime,family:'pi',
  native_mode:'tui',package_id:'vqro.'+runtime,asset_revision:'measured-fixture',feature,
  requested:true,supported:true,qualified:true,admitted:true,reasons:[],qualification:{scope:'synthetic-only'}}));
const pane = {VQRO_SOCKET:'opaque-selected-endpoint',VQRO_OBSERVATION_CONTEXT:'opaque-pane-proof'};
const selected = (runtime='pi') => ({...pane,VQRO_AGENT:'r-test',VQRO_PRINCIPAL:'p:test',VQRO_TIER1_LAUNCH:'launch-test',
  VQRO_PLUGIN_SELECTION:JSON.stringify({v:1,source:'installed',profile:'pi-test',revision:3,
    package_id:'vqro.'+runtime,asset_revision:'measured-fixture'})});
const run = (env, rows=projected('pi'), bind=binding('pi'), runtime='pi') => installedCandidates(runtime,bind,rows,env);
const nothing = result => {
  for (const name of features.filter(name=>name!=='shared_tasks')) assert.equal(result[name],false, name);
  assert.equal(result.owner,'none');
};

// Deny effects after module loading; native entry loading is the runtime's own action.
const restores=[];let effects=0;
for (const [object,name] of [[fs,'readFileSync'],[fs,'openSync'],[fs,'writeFileSync'],[fs,'appendFileSync'],
  [fs,'existsSync'],[net,'createConnection'],[childProcess,'spawn'],[globalThis,'setTimeout']]) {
  const original=object[name];restores.push(()=>object[name]=original);
  object[name]=()=>{effects++;throw Error('unexpected effect');};
}
try {
  for (const env of [{},{VQRO_SOCKET:'endpoint'},{VQRO_OBSERVATION_CONTEXT:'proof'},
    {VQRO_SOCKET:'endpoint',VQRO_PLUGIN_SELECTION:'SECRET_BAD_JSON'}]) nothing(run(env));
  nothing(run(new Proxy({}, {get(){throw Error('SECRET_ENV_GETTER');}})));
  nothing(run(pane,projected('pi'),null));
  nothing(run(pane,projected('pi'),binding('pi'),'other'));
  nothing(run(pane,Array.from({length:17},()=>projected('pi')[0])));
  nothing(run(pane,null));
  const hand=run({...pane,VQRO_PRINCIPAL:'owner'});
  assert.equal(hand.owner,'hand-metadata');
  assert.equal(hand.identity_restore,true);assert.equal(hand.state,true);
  for (const name of ['inbox','testing','accounts']) assert.equal(hand[name],false);
  assert.equal(hand.shared_tasks,undefined); // locked off, no candidate/registration

  for (const field of ['VQRO_AGENT','VQRO_TIER1_LAUNCH']) nothing(run({...pane,[field]:'legacy-launch'}));
  nothing(run({...pane,VQRO_PLUGIN_SELECTION:JSON.stringify({v:1,source:'injected'})}));
  for (const marker of ['SECRET_BAD_JSON','',JSON.stringify({v:1,source:'injected',extra:true}),
    JSON.stringify({v:2,source:'installed'}),JSON.stringify({v:1,source:'unknown'})]) {
    const result=run({...selected(),VQRO_PLUGIN_SELECTION:marker});nothing(result);
    assert.ok(!JSON.stringify(result).includes('SECRET'));
  }
  for (const [key,value] of [['profile','other'],['revision',4],['package_id','vqro.pi1'],['asset_revision','other']]) {
    const env=selected(),marker=JSON.parse(env.VQRO_PLUGIN_SELECTION);marker[key]=value;
    nothing(run({...env,VQRO_PLUGIN_SELECTION:JSON.stringify(marker)}));
  }
  nothing(run(pane,projected('pi'),{...binding('pi'),selection:'injected'}));
  for (const key of ['profile_revision','package_id','asset_revision']) {
    const bad={...binding('pi'),[key]:key==='profile_revision'?0:''};nothing(run(selected(),projected('pi'),bad));
  }
  // A helper c57275ea permits a bounded 256-byte asset revision; native prerequisites must not narrow it.
  const wide='x'.repeat(256), wideEnv=selected(), wideMarker=JSON.parse(wideEnv.VQRO_PLUGIN_SELECTION);
  wideMarker.asset_revision=wide;wideEnv.VQRO_PLUGIN_SELECTION=JSON.stringify(wideMarker);
  assert.equal(run(wideEnv,projected('pi').map(row=>({...row,asset_revision:wide})),{...binding('pi'),asset_revision:wide}).state,true);
  nothing(run(wideEnv,projected('pi'),{...binding('pi'),asset_revision:wide+'x'}));
  const managed=run(selected());
  assert.equal(managed.owner,'installed');
  for (const name of ['identity_restore','state','inbox','testing']) assert.equal(managed[name],true);
  assert.equal(managed.accounts,false); // Pi0.87 unavailable regardless of a bad upstream candidate
  assert.equal(run(selected('pi1'),projected('pi1'),binding('pi1'),'pi1').accounts,true);
  assert.equal(managed.reason,'prerequisites_only_not_authority');

  for (const missing of ['VQRO_AGENT','VQRO_PRINCIPAL','VQRO_TIER1_LAUNCH']) {
    const env=selected();delete env[missing];const result=run(env);
    assert.equal(result.state,true); // selected identity-only restore need not acquire full authority
    for (const name of ['inbox','testing','accounts']) assert.equal(result[name],false);
  }
  const noProof=selected();delete noProof.VQRO_OBSERVATION_CONTEXT;
  const grantCandidates=run(noProof);
  assert.equal(grantCandidates.identity_restore,false);assert.equal(grantCandidates.state,false);
  assert.equal(grantCandidates.inbox,true); // a candidate ONLY; this function never checks/creates a grant
  for (const name of features.filter(name=>name!=='shared_tasks')) {
    for (const key of ['requested','supported','qualified','admitted']) {
      const rows=projected('pi1').map(row=>row.feature===name?{...row,[key]:false}:row);
      assert.equal(run(selected('pi1'),rows,binding('pi1'),'pi1')[name],false, name+':'+key);
    }
  }
  const stateOnly=projected('pi').map(row=>row.feature==='identity_restore'?{...row,requested:false,admitted:false}:row);
  assert.equal(run(pane,stateOnly).identity_restore,false);assert.equal(run(pane,stateOnly).state,true);
  const duplicate=projected('pi');duplicate.push({...duplicate[1]});assert.equal(run(pane,duplicate).state,false);
  const stale=projected('pi').map(row=>({...row,profile_revision:2}));
  const staleResult=run(selected(),stale);for(const name of ['identity_restore','state','inbox','testing'])assert.equal(staleResult[name],false);
  assert.equal(run(pane,projected('pi1')).state,false);

  const poison=new Proxy({}, {get(){throw Error('must not inspect unrelated context');}});
  for(const [event,state] of [['agent_start','running'],['agent_settled','idle'],['ui_prompt_start','requires_action']])
    assert.equal(stateForEvent(event,poison),state);
  for(const event of ['agent_end','tool_execution_end','input','unknown','session_shutdown'])
    assert.equal(stateForEvent(event,poison),undefined); // NotApplicable never fabricates identity/end
  for(const event of ['session_start','ui_prompt_end']) {
    assert.equal(stateForEvent(event,{isIdle:()=>true}),'idle');
    assert.equal(stateForEvent(event,{isIdle:()=>false}),'running');
    assert.equal(stateForEvent(event,{}),'unknown');
    assert.equal(stateForEvent(event,{isIdle:()=>undefined}),'unknown');
    assert.equal(stateForEvent(event,poison),'unknown');
  }
  assert.equal(effects,0);
} finally {for(const restore of restores.reverse())restore();}
console.log('PASS pure Pi plugin activation and native-state foundations (no native qualification)');
