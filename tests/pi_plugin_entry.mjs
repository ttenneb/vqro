// Source-only rendered fixture with injected modules/API; never placed in native config or loaded by Pi.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import unrendered from '../integrations/pi/vqro-plugin-entry.ts';
import * as policy from '../integrations/pi/vqro-plugin.ts';
import {PiMetadataScopes} from '../integrations/pi/vqro-plugin-metadata.ts';
const root=fs.mkdtempSync(path.join(os.tmpdir(),'vqe-'));
const source=fs.readFileSync(new URL('../integrations/pi/vqro-plugin-entry.ts',import.meta.url),'utf8');
const config={v:1,runtime:'pi1',binding:{v:1,kind:'package',profile:'pi-test',profile_revision:3,package_id:'vqro.pi1',asset_revision:'asset-test',selection:'installed'},
 requested:{identity_restore:true,state:true,inbox:true,testing:false,accounts:false,shared_tasks:false}};
const packageRoot=path.join(root,'immutable-root');
const native={mode:'rpc',cwd:'/native/cwd',isIdle:()=>true,sessionManager:{getSessionId:()=>'native-id',getSessionFile:()=>'/native/exact.jsonl',getCwd:()=>'/native/cwd'}};
let loads=[],packets=[],factories=[],version='1.5.2',versionReads=0,clients=[],accountFailure=false,testingFailure=false,mutateTestingEnv=false;
class Scopes extends PiMetadataScopes{constructor(...args){super(...args);factories.push(args);}}
class Wire{publish(...args){packets.push(args);}}
const load=async specifier=>{
 loads.push(specifier);
 if(specifier.startsWith('node:'))return import(specifier);
 if(specifier.endsWith('/integrations/pi/vqro-plugin.ts'))return policy;
 if(specifier.endsWith('/integrations/pi/vqro-plugin-metadata.ts'))return{PiMetadataScopes:Scopes,PiMetadataWire:Wire};
 if(specifier==='@earendil-works/pi-coding-agent')return{get VERSION(){versionReads++;return version;}};
 if(specifier.endsWith('/extensions/pi_accounts/index.mjs'))return{default(){clients.push('accounts');if(accountFailure)throw Error('fixture optional failure');}};
 if(specifier.endsWith('/integrations/pi/vqro-pull.ts'))return{createPlugin(hooks,writers){assert.deepEqual(hooks,{});assert.deepEqual(writers,{identity_restore:false,state:false});return()=>clients.push('inbox');}};
 if(specifier.endsWith('/integrations/pi/vqro-testing.ts')){
  if(mutateTestingEnv){process.env.VQRO_TESTING_EXTENSIONS_DIR='/forbidden/changed';process.env.VQRO_TESTING_STATE_DIR='/forbidden/changed-state';process.env.VQRO_TESTING_SOCKET='/forbidden/changed-socket';}
  return{default(_pi,context){clients.push({testing:context});if(testingFailure)throw Error('fixture unavailable');}};
 }
 throw Error('unexpected module');
};
const keys=['VQRO_SOCKET','VQRO_OBSERVATION_CONTEXT','VQRO_PLUGIN_SELECTION','VQRO_AGENT','VQRO_PRINCIPAL','VQRO_TIER1_LAUNCH','VQRO_TESTING_EXTENSIONS_DIR','VQRO_TESTING_STATE_DIR','VQRO_TESTING_SOCKET','VQRO_EXTENSIONS_DIR','VQRO_STATE_DIR'];
const original=Object.fromEntries(keys.map(key=>[key,process.env[key]]));
const clear=()=>{for(const key of keys)delete process.env[key];loads=[];packets=[];factories=[];clients=[];};
const api=()=>{const hooks=new Map();return{hooks,on:(name,callback)=>{assert.ok(!hooks.has(name));hooks.set(name,callback);}};};
try{
 assert.equal(source.split('/* VQRO_PLUGIN_CONFIG */ null').length,2);
 assert.equal(source.split('/* VQRO_PLUGIN_PACKAGE_ROOT */ null').length,2);
 const fixture=path.join(root,'rendered-fixture.ts');
 fs.writeFileSync(fixture,source.replace('/* VQRO_PLUGIN_CONFIG */ null',JSON.stringify(config)).replace('/* VQRO_PLUGIN_PACKAGE_ROOT */ null',JSON.stringify(packageRoot)));
 const entry=(await import(pathToFileURL(fixture).href)).default;
 clear();let pi=api();await entry(pi,load);assert.equal(loads.length,0);assert.equal(pi.hooks.size,0);
 process.env.VQRO_SOCKET='/private/fake-endpoint';process.env.VQRO_OBSERVATION_CONTEXT='fixture-proof';
 await unrendered(pi,load);assert.equal(loads.length,0);assert.equal(pi.hooks.size,0);
 // Launch without package selection belongs to the legacy owner: no native SDK or metadata factory import.
 process.env.VQRO_AGENT='fixture-agent';await entry(pi,load);
 assert.ok(!loads.includes('@earendil-works/pi-coding-agent'));assert.equal(pi.hooks.size,0);
 clear();process.env.VQRO_SOCKET='/private/fake-endpoint';process.env.VQRO_OBSERVATION_CONTEXT='fixture-proof';
 pi=api();await entry(pi,load);assert.equal(pi.hooks.size,6);assert.equal(versionReads,1);
 assert.equal(factories[0][3],'1.5.2');
 pi.hooks.get('session_start')({reason:'startup'},native);
 assert.equal(packets[0][0].length,2);
 for(const row of packets[0][0]){assert.equal(row.payload.native_version,'1.5.2');assert.equal(row.payload.native_mode,'rpc');}
 pi.hooks.get('session_shutdown')({reason:'quit'},native);assert.equal(packets[1][3],true);
 // Missing SDK value remains null in actual planner packets; no installation/config version is substituted.
 version=undefined;pi=api();await entry(pi,load);pi.hooks.get('session_start')({reason:'startup'},native);
 for(const row of packets.at(-1)[0])assert.equal(row.payload.native_version,null);
 assert.equal(versionReads,2);assert.ok(loads.every(spec=>spec.startsWith('node:')||spec==='@earendil-works/pi-coding-agent'||spec.startsWith(pathToFileURL(packageRoot).href)));
 // Selected installed launch + baked requests: clients can operate with BOTH metadata lanes OFF.
 const selected=cfg=>{
  process.env.VQRO_PLUGIN_SELECTION=JSON.stringify({v:1,source:'installed',profile:cfg.binding.profile,revision:cfg.binding.profile_revision,package_id:cfg.binding.package_id,asset_revision:cfg.binding.asset_revision});
  process.env.VQRO_AGENT='fixture-agent';process.env.VQRO_PRINCIPAL='p:fixture';process.env.VQRO_TIER1_LAUNCH='fixture-launch';
 };
 let number=0;const render=async cfg=>{const name=path.join(root,'rendered-'+(++number)+'.ts');fs.writeFileSync(name,source.replace('/* VQRO_PLUGIN_CONFIG */ null',JSON.stringify(cfg)).replace('/* VQRO_PLUGIN_PACKAGE_ROOT */ null',JSON.stringify(packageRoot)));return(await import(pathToFileURL(name).href)).default;};
 const clientConfig={...config,requested:{...config.requested,identity_restore:false,state:false,accounts:true}};
 version='1.5.2';clear();process.env.VQRO_SOCKET='/private/fake-endpoint';selected(clientConfig);
 await(await render(clientConfig))(api(),load);assert.deepEqual(clients,['accounts','inbox']);
 assert.ok(!loads.some(spec=>spec.endsWith('/vqro-plugin-metadata.ts')));
 // Hand metadata gets NO launch clients even when requests are baked true.
 clear();process.env.VQRO_SOCKET='/private/fake-endpoint';process.env.VQRO_OBSERVATION_CONTEXT='fixture-proof';
 await(await render({...config,requested:{...config.requested,accounts:true}}))(api(),load);assert.deepEqual(clients,[]);
 // Optional account failure does not disable metadata or the independent inbox factory.
 clear();process.env.VQRO_SOCKET='/private/fake-endpoint';process.env.VQRO_OBSERVATION_CONTEXT='fixture-proof';selected(config);
 accountFailure=true;pi=api();await(await render({...config,requested:{...config.requested,accounts:true}}))(pi,load);
 assert.equal(pi.hooks.size,6);assert.deepEqual(clients,['accounts','inbox']);accountFailure=false;
 // Unknown SDK version prevents launch clients, but metadata publishes explicit unknown evidence.
 clear();process.env.VQRO_SOCKET='/private/fake-endpoint';process.env.VQRO_OBSERVATION_CONTEXT='fixture-proof';selected(config);version=undefined;
 pi=api();await entry(pi,load);assert.deepEqual(clients,[]);pi.hooks.get('session_start')({reason:'startup'},native);
 for(const row of packets.at(-1)[0])assert.equal(row.payload.native_version,null);
 // Pi0 never loads account code; no shim. OFF requests do not load feature modules.
 const pi0={...clientConfig,runtime:'pi',binding:{...clientConfig.binding,package_id:'vqro.pi'}};
 clear();process.env.VQRO_SOCKET='/private/fake-endpoint';selected(pi0);version='0.87.0';
 await(await render(pi0))(api(),load);assert.deepEqual(clients,['inbox']);assert.ok(!loads.some(spec=>spec.endsWith('/pi_accounts/index.mjs')));
 clear();process.env.VQRO_SOCKET='/private/fake-endpoint';selected(config);
 await(await render({...config,requested:Object.fromEntries(Object.keys(config.requested).map(key=>[key,false]))}))(api(),load);
 assert.deepEqual(loads,[]);assert.deepEqual(clients,[]);
 // Only C's THREE explicit selectors select testing. Generic live roots never fill a missing field.
 const testingConfig={...clientConfig,requested:{...clientConfig.requested,inbox:false,accounts:false,testing:true}};
 const selectors=()=>{
  process.env.VQRO_TESTING_EXTENSIONS_DIR='/selected/backend';process.env.VQRO_TESTING_STATE_DIR='/selected/state';
  process.env.VQRO_TESTING_SOCKET=process.env.VQRO_SOCKET;
 };
 for(const missing of ['VQRO_TESTING_EXTENSIONS_DIR','VQRO_TESTING_STATE_DIR','VQRO_TESTING_SOCKET']){
  clear();version='1.5.2';process.env.VQRO_SOCKET='/private/fake-endpoint';selected(testingConfig);selectors();delete process.env[missing];
  process.env.VQRO_EXTENSIONS_DIR='/forbidden/live-root';process.env.VQRO_STATE_DIR='/forbidden/live-state';
  await(await render(testingConfig))(api(),load);assert.deepEqual(clients,[]);assert.ok(!loads.some(spec=>spec.endsWith('/vqro-testing.ts')));
 }
 clear();process.env.VQRO_SOCKET='/private/fake-endpoint';selected(testingConfig);selectors();process.env.VQRO_TESTING_SOCKET='/wrong/socket';
 await(await render(testingConfig))(api(),load);assert.deepEqual(clients,[]);
 clear();process.env.VQRO_SOCKET='/private/fake-endpoint';selected(testingConfig);selectors();process.env.VQRO_TESTING_STATE_DIR='relative';
 await(await render(testingConfig))(api(),load);assert.deepEqual(clients,[]);
 clear();process.env.VQRO_SOCKET='/private/fake-endpoint';selected(testingConfig);selectors();mutateTestingEnv=true;
 await(await render(testingConfig))(api(),load);mutateTestingEnv=false;
 assert.deepEqual(clients,[{testing:{extensions_dir:'/selected/backend',state_dir:'/selected/state',socket:'/private/fake-endpoint'}}]);
 // OFF/plain/hand paths have no testing factory, even when selectors are inherited.
 for(const owner of ['off','plain','hand']){
  clear();process.env.VQRO_SOCKET='/private/fake-endpoint';process.env.VQRO_OBSERVATION_CONTEXT='fixture-proof';selected(testingConfig);selectors();
  if(owner==='plain')delete process.env.VQRO_PLUGIN_SELECTION;
  if(owner==='hand'){delete process.env.VQRO_AGENT;delete process.env.VQRO_PRINCIPAL;delete process.env.VQRO_TIER1_LAUNCH;delete process.env.VQRO_PLUGIN_SELECTION;}
  const cfg=owner==='off'?{...testingConfig,requested:{...testingConfig.requested,testing:false}}:testingConfig;
  await(await render(cfg))(api(),load);assert.deepEqual(clients,[]);assert.ok(!loads.some(spec=>spec.endsWith('/vqro-testing.ts')));
 }
 // Missing testing module/factory never disables the independent metadata or invokes a fallback.
 clear();process.env.VQRO_SOCKET='/private/fake-endpoint';process.env.VQRO_OBSERVATION_CONTEXT='fixture-proof';selected(testingConfig);selectors();testingFailure=true;
 pi=api();await(await render({...testingConfig,requested:{...testingConfig.requested,identity_restore:true,state:true}}))(pi,load);testingFailure=false;
 assert.equal(pi.hooks.size,6);assert.equal(clients.length,1);
 console.log('PASS inert Pi entry template controls (NOT native qualification or config activation)');
}finally{
 for(const key of keys){if(original[key]===undefined)delete process.env[key];else process.env[key]=original[key];}
 fs.rmSync(root,{recursive:true,force:true});
}
