// Private callback/lifetime fixture, not native runtime qualification.
import net from 'node:net';
import {EventEmitter} from 'node:events';
import {performance} from 'node:perf_hooks';
import {createObserver} from '../extensions/vqro-session.ts';

const kind=process.argv[2];
if(!['startup','shutdown'].includes(kind))throw Error('expected startup or shutdown');
process.env.VQRO_SOCKET='private-fake';
process.env.VQRO_OBSERVATION_CONTEXT='synthetic-private-proof';
const handlers=new Map(),packets=[];
let done;const acked=new Promise(resolve=>done=resolve);
class Socket extends EventEmitter {
  destroyed=false;connecting=false;writable=true;writableEnded=false;readableEnded=false;writableLength=0;writableNeedDrain=false;
  unref(){} destroy(){this.destroyed=true;} end(){this.writableEnded=true;}
  write(wire){
    const row=JSON.parse(wire);
    if(row.id===1)queueMicrotask(()=>this.emit('data',Buffer.from(JSON.stringify({id:1,result:{
      provides:['ability/vqro.terminal-observation@1'],observation:{verified:true,resource:'r',provider:'p',
        terminal_incarnation:'t',context_id:'c',epoch:'e'}}})+'\n')));
    else if(row.id===2){
      packets.push(row.params.payload);
      queueMicrotask(()=>{this.emit('data',Buffer.from(JSON.stringify({id:2,result:{outcome:'observed',seq:1}})+'\n'));done();});
    }else if(row.id===3)packets.push(row.params.payload);
    return true;
  }
}
net.createConnection=()=>{const socket=new Socket();queueMicrotask(()=>socket.emit('connect'));return socket;};
createObserver({profile:'p',profile_revision:1,activation_path:process.env.OBSERVER_MARKER})({on:(name,fn)=>handlers.set(name,fn)});
const ctx={mode:'tui',cwd:'/private',sessionManager:{getSessionId:()=> 'synthetic-session',getSessionFile:()=>undefined}};
let callback_ms;
if(kind==='startup'){
  process.env.OBSERVER_SLOW_OPEN='1';const began=performance.now();
  handlers.get('session_start')({reason:'startup'},ctx);callback_ms=performance.now()-began;
}else{
  process.env.OBSERVER_SLOW_OPEN='0';handlers.get('session_start')({reason:'startup'},ctx);await acked;
  process.env.OBSERVER_SLOW_OPEN='1';const began=performance.now();
  handlers.get('session_shutdown')({reason:'quit'},ctx);callback_ms=performance.now()-began;
}
process.on('exit',()=>console.log(JSON.stringify({kind,callback_ms,events:packets.map(p=>p.event),native_execution:'fixture-only'})));
