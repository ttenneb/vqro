// O7: real OpenTUI attach/resize lifecycle, held by explicit RPC barriers. No core/provider/sessions.
import assert from "node:assert/strict";
import {createTestRenderer} from "@opentui/core/testing";
import {MouseEvent} from "@opentui/core";
import {App,Screen,Top} from "../src/app";

function gate<T>() {let resolve!:(value:T)=>void;const promise=new Promise<T>(done=>resolve=done);return {promise,resolve};}
const captures:any[]=[];
for(const outcome of ["dispatched","refused","unknown"]) {
  const setup=await createTestRenderer({width:48,height:20,exitOnCtrlC:false,useMouse:true}),{renderer}=setup;
  const screen=new Screen(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:0});
  const top=new Top(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:10});renderer.root.add(screen);renderer.root.add(top);
  const app=new App(renderer,screen,"unused");screen.app=app;top.app=app;
  const attached=gate<any>(),resized=gate<any>(),calls:{method:string;params:any}[]=[];
  app.peer={closed:false,call:(method:string,params:any)=>{calls.push({method,params});return method==="resource.attach"?attached.promise:method==="stream.resize"?resized.promise:Promise.resolve({outcome:"dispatched"});},tell:(method:string,params:any)=>calls.push({method,params})} as any;
  app.ws.entries.set("workspace/active",{layout:"main"});
  app.ws.entries.set("layout/main",{presentation:"stack",id:"s",title:"Stack",tabs:[{id:"shell",title:"Shell target",size:{cells:6},node:{view:"t"}}]});
  app.ws.entries.set("view/t",{kind:"terminal",resource:"r"});app.ws.resources.set("r",{kind:"terminal",state:"live",available:true});
  const input=()=>calls.filter(call=>call.method==="stream.input");
  const offer=async()=>{
    app.onKey({name:"x",sequence:"x",ctrl:false,meta:false,shift:false} as any);app.onPaste({bytes:new TextEncoder().encode("paste")} as any);
    const leaf=app.leaves[0];app.onMouse(new MouseEvent(null,{type:"down",button:0,x:leaf.inner.x+1,y:leaf.inner.y+1,modifiers:{shift:false,alt:false,ctrl:false}}));
    const term=(app.terminals as any).terms.get(app.keyOf(leaf));await term.queue;
  };
  try {
    await setup.flush();assert.equal(calls.filter(call=>call.method==="resource.attach").length,1);
    const request=calls.find(call=>call.method==="resource.attach")!;assert.equal(request.params.cols,48);assert.equal(request.params.rows,6);
    setup.resize(64,20);await setup.flush();assert.equal(app.leaves[0].inner.w,64);
    await offer();assert.equal(input().length,0,"pending attach never accepts input");
    attached.resolve({stream:10,initial:"repaint"});await attached.promise;
    app.terminals.onStream("stream.data",{stream:10,data:Buffer.from("\x1b[2J\x1b[HNEW SCREEN\x1b[?1000h").toString("base64")});await setup.flush();
    await offer();assert.equal(input().length,0,`${outcome}: old attach size must not qualify new local frame`);
    const requests=calls.filter(call=>call.method==="stream.resize");assert.equal(requests.length,1);assert.deepEqual(requests[0].params,{stream:10,cols:64,rows:6});
    resized.resolve({outcome});await resized.promise;
    await offer();assert.equal(input().length,0,`${outcome}: dispatch alone cannot qualify before the new paint`);
    await setup.flush();await offer();assert.equal(input().length,outcome==="dispatched"?3:0,`${outcome}: key/paste/program mouse qualification`);
    await setup.flush();assert.equal(calls.filter(call=>call.method==="stream.resize").length,1,"no blind retry on refused/unknown resize");
    if(outcome!=="dispatched")assert.match(setup.captureCharFrame(),/Input paused/);
    captures.push({outcome,frame:setup.captureCharFrame(),calls});
  } finally {app.spinner.finish();await setup.dispose();}
}
console.log("PASS native O7: held attach reconciles latest size; pending/refused/unknown block keys, paste and program mouse until dispatched + painted");
if(process.env.STACK_ATTACH_CAPTURE)await Bun.write(process.env.STACK_ATTACH_CAPTURE,JSON.stringify(captures,null,2));
