// Private fake principal peer and Pi hooks. No runtime, actual grants, registry, model or credential work.
import assert from 'node:assert/strict';
import net from 'node:net';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
const root=fs.mkdtempSync(path.join(os.tmpdir(),'vqpw-'));
process.env.VQRO_SOCKET=process.platform==='win32'?`\\\\.\\pipe\\${path.basename(root)}`:path.join(root,'s');
process.env.VQRO_AGENT='fixture-agent';process.env.VQRO_PRINCIPAL='p:fixture';
const {createPlugin}=await import('../integrations/pi/vqro-pull.ts');
const sockets=new Set();let requests=[];
const server=net.createServer(socket=>{
 sockets.add(socket);socket.on('error',()=>{});socket.on('close',()=>sockets.delete(socket));let buffer='';
 socket.on('data',chunk=>{buffer+=chunk;let n;while((n=buffer.indexOf('\n'))>=0){
  const row=JSON.parse(buffer.slice(0,n));buffer=buffer.slice(n+1);requests.push(row);
  let result={};if(row.method==='workspace.get')result={version:1,value:{launch:'fixture',app:'pi'}};
  if(row.method==='command.invoke')result={epoch:'fixture',state:'reconciled'};
  socket.write(JSON.stringify({id:row.id,result})+'\n');
 }});
});
await new Promise(resolve=>server.listen(process.env.VQRO_SOCKET,resolve));
try{
 for(const writers of [{identity_restore:false,state:false},{identity_restore:false,state:true},{identity_restore:true,state:false}]){
  requests=[];let fileReads=0,factReads=0;const hooks=new Map();
  const options={...writers},factory=createPlugin({},options);
  // Loaded source options stay loaded, even if a caller later mutates its request object.
  options.identity_restore=!options.identity_restore;options.state=!options.state;
  factory({on:(name,handler)=>hooks.set(name,handler)});
  const ctx={cwd:'/native/cwd',isIdle:()=>false,getContextUsage:()=>{factReads++;return undefined;},
   sessionManager:{getSessionId:()=>'native-id',getEntries:()=>[],getSessionFile:()=>{fileReads++;return'/native/exact.jsonl';}}};
  try{
   await hooks.get('session_start')({},ctx);
   // Reconciliation still operates while the package's observer independently owns identity and state.
   assert.ok(requests.some(row=>row.method==='command.invoke'&&row.params.name==='coord.inbox.reconcile'));
   if(writers.state)await new Promise(resolve=>setImmediate(resolve));
  }finally{
   const closed=[...sockets].map(socket=>new Promise(resolve=>socket.once('close',resolve)));
   await hooks.get('session_shutdown')({});await Promise.all(closed);
  }
  assert.equal(requests.filter(row=>row.method==='workspace.apply').length,writers.identity_restore?1:0);
  assert.equal(fileReads,writers.identity_restore?1:0);
  assert.equal(requests.some(row=>row.method==='workspace.get'),writers.identity_restore);
  assert.equal(requests.some(row=>row.method==='command.invoke'&&row.params.name==='agents.status'),writers.state);
  assert.equal(factReads>0,writers.state);
 }
 console.log('PASS Pi package pull metadata-writer isolation (private API/wire fakes only)');
}finally{
 for(const socket of sockets)socket.destroy();await new Promise(resolve=>server.close(resolve));fs.rmSync(root,{recursive:true,force:true});
}
