// Public API registration only: no native Pi, core, checker process, auth or model request.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import childProcess from 'node:child_process';
import {syncBuiltinESMExports} from 'node:module';
import testing from '../integrations/pi/vqro-testing.ts';
const savedExists=fs.existsSync,savedSpawn=childProcess.spawn;
const saved=Object.fromEntries(['VQRO_EXTENSIONS_DIR','VQRO_STATE_DIR','VQRO_SOCKET'].map(key=>[key,process.env[key]]));
let effects=0;
fs.existsSync=()=>{effects++;throw Error('backend discovery forbidden');};
childProcess.spawn=()=>{effects++;throw Error('checker execution forbidden');};
syncBuiltinESMExports();
const api=()=>{const hooks=[],tools=[],commands=[];return{hooks,tools,commands,on:(name,callback)=>hooks.push([name,callback]),
 registerTool:tool=>tools.push(tool),registerCommand:(name,command)=>commands.push([name,command])};};
try{
 process.env.VQRO_EXTENSIONS_DIR='/forbidden/live-root';process.env.VQRO_STATE_DIR='/forbidden/live-state';process.env.VQRO_SOCKET='/forbidden/live-socket';
 const pi=api();testing(pi,{extensions_dir:'/selected/backend',state_dir:'/selected/state',socket:'/selected/socket'});
 assert.equal(pi.tools.length,1);assert.equal(pi.commands.length,1);assert.ok(pi.hooks.some(([name])=>name==='session_start'));
 // DO NOT emit session_start/tools here: those would intentionally invoke the checker in a real native run.
 for(const context of [null,{}, {extensions_dir:'/selected/backend',state_dir:'/selected/state'},
  {extensions_dir:'relative',state_dir:'/selected/state',socket:'/selected/socket'},
  {extensions_dir:'/selected/backend',state_dir:'relative',socket:'/selected/socket'},
  {extensions_dir:'/selected/backend',state_dir:'/selected/state',socket:'bad\nselector'}]){
  const invalid=api();assert.throws(()=>testing(invalid,context),/explicit selected testing context/);
  assert.equal(invalid.tools.length,0);assert.equal(invalid.hooks.length,0);
 }
 assert.equal(effects,0);
 console.log('PASS explicit Pi testing context registration (no discovery/checker execution)');
}finally{
 fs.existsSync=savedExists;childProcess.spawn=savedSpawn;syncBuiltinESMExports();
 for(const [key,value]of Object.entries(saved)){if(value===undefined)delete process.env[key];else process.env[key]=value;}
}
