// Native OpenTUI qualification, deliberately separate from model tests which mock @opentui/core.
// Run with: bun tests/stack-renderer.ts (from this client directory). No core, backend or sessions.
import assert from "node:assert/strict";
import { createTestRenderer } from "@opentui/core/testing";
import {MouseEvent} from "@opentui/core";
import { App, Screen, Top } from "../src/app";

const setup=await createTestRenderer({width:48,height:26,exitOnCtrlC:false,useMouse:true});
const {renderer}=setup;
const screen=new Screen(renderer,{width:"100%",height:"100%",position:"absolute",left:0,top:0,zIndex:0});
const top=new Top(renderer,{width:"100%",height:"100%",position:"absolute",left:0,top:0,zIndex:10});
renderer.root.add(screen);renderer.root.add(top);
const app=new App(renderer,screen,"unused");screen.app=app;top.app=app;
top.onMouse=e=>app.onMouse(e);
renderer.keyInput.on("keypress",k=>app.onKey(k));
const calls:{method:string;params:any}[]=[];let stream=10;
app.peer={closed:false,call:async(method:string,params:any)=>{calls.push({method,params});return method==="resource.attach"?{stream:stream++}:method==="stream.resize"?{outcome:"dispatched"}:{};},
  tell:(method:string,params:any)=>calls.push({method,params})} as any;
const root={presentation:"stack",id:"s",title:"Helpers",tabs:[
  {id:"shell",title:"Shell",size:{cells:8},min_rows:4,node:{view:"term"}},
  {id:"panel",title:"Agent",size:{cells:8},min_rows:6,node:{view:"panel"}},
  {id:"collapsed",title:"Settings",expanded:false,node:{view:"settings"}}]};
app.ws.entries.set("workspace/active",{layout:"main"});app.ws.entries.set("layout/main",root);app.ws.versions.set("layout/main",7);
app.ws.entries.set("view/term",{kind:"terminal",resource:"r",title:"Shell"});
app.ws.resources.set("r",{kind:"terminal",state:"live",available:true});
app.ws.entries.set("view/panel",{kind:"panel",title:"Agent",title_right:"● running",title_right_style:"accent",items:[{id:"content",type:"text",wrap:true,text:"Ordinary panel output\nPANEL TWO\nPANEL THREE\nPANEL FOUR\nPANEL FIVE\nPANEL SIX\nPANEL SEVEN\nPANEL EIGHT"}]});
app.ws.entries.set("view/settings",{kind:"panel",items:[]});
try {
  await setup.flush();await setup.waitFor(()=>calls.some(c=>c.method==="resource.attach"));
  const attached=calls.find(c=>c.method==="resource.attach")!;
  assert.equal(attached.params.rows,8);assert.equal(attached.params.cols,48);
  app.terminals.onStream("stream.data",{stream:10,data:Buffer.from("\x1b[2J\x1b[HROW ONE\r\nROW TWO\r\nROW THREE\r\nROW FOUR\r\nROW FIVE\r\nROW SIX\r\nROW SEVEN\r\nROW EIGHT").toString("base64")});
  app.redraw();await setup.flush();
  const initial=setup.captureCharFrame();
  assert(initial.includes("ROW ONE"));assert(initial.includes("ROW EIGHT"));assert(initial.includes("Ordinary panel output"));
  const initialStack=app.stacks.get("s")!;assert.equal(initialStack.list.y,1,"one pinned heading row");
  assert(initial.split("\n")[initialStack.list.y+initialStack.geometry.handle_rows[0]!].startsWith("└"),"handle immediately follows assigned terminal content");
  const shell=app.leaves.find(leaf=>leaf.view==="term")!;
  const bgAt=(x:number,y:number)=>{let column=0;for(const span of setup.captureSpans().lines[y].spans){if(x<column+span.width)return span.bg;column+=span.width;}throw new Error("missing captured cell");};
  assert.equal(bgAt(shell.inner.x+20,shell.inner.y+1).intent,app.pal.bg.intent,"default terminal cells keep the surrounding terminal palette intent");
  app.terminals.onStream("stream.data",{stream:10,data:Buffer.from("\u001b[1;30H\u001b[40mX\u001b[0m").toString("base64")});await setup.flush();
  assert.notEqual(bgAt(shell.inner.x+29,shell.inner.y).intent,app.pal.bg.intent,"explicit ANSI background is not made transparent");
  assert(bgAt(shell.inner.x+29,shell.inner.y).a>0,"explicit ANSI background stays opaque");
  app.terminals.onStream("stream.data",{stream:10,data:Buffer.from("\u001b[1;30H \u001b[H").toString("base64")});await setup.flush();
  const before=calls.filter(c=>c.method==="stream.resize").length;
  app.clientCommand("client.stack",{action:"scroll",by:4,stack_id:"s"},{});app.redraw();await setup.flush();
  assert.equal(calls.filter(c=>c.method==="stream.resize").length,before,"outer scroll never resizes PTY");
  assert.equal(calls.filter(c=>c.method==="resource.attach").length,1,"outer scroll never reattaches");
  // This layout does not overflow at 26 rows; shrink the window and exercise true clipping.
  setup.resize(48,10);await setup.flush();
  app.clientCommand("client.stack",{action:"scroll",by:4,stack_id:"s"},{});app.redraw();await setup.flush();
  assert.equal(calls.filter(c=>c.method==="stream.resize").length,before+1,"overflow rail changes width once, not assigned body height");
  assert(calls.filter(c=>c.method==="stream.resize").every(c=>c.params.rows===8));
  const clipped=setup.captureCharFrame();
  assert(clipped.startsWith(" Helpers"),"terminal clipping cannot overwrite pinned heading");
  const leaf=app.leaves.find(l=>l.view==="term")!;app.focus=app.leaves.indexOf(leaf);
  const sent=calls.filter(c=>c.method==="stream.input").length;
  app.onKey({name:"x",sequence:"x",ctrl:false,meta:false,shift:false} as any);await setup.flush();
  assert.equal(calls.filter(c=>c.method==="stream.input").length,sent,"first hidden-target key is consumed, never replayed");
  assert(app.message.includes("Cannot fit terminal context"));
  app.clientCommand("client.stack",{action:"scroll",by:100,stack_id:"s"},{});app.redraw();await setup.flush();
  assert(setup.captureCharFrame().startsWith(" Helpers"),"clipped normal panel cannot overwrite pinned heading");
  setup.resize(48,14);await setup.flush();
  app.clientCommand("client.stack",{action:"scroll",by:-100,stack_id:"s"},{});
  app.clientCommand("client.stack",{action:"scroll",by:4,stack_id:"s"},{});app.redraw();await setup.flush();
  app.onKey({name:"x",sequence:"x",ctrl:false,meta:false,shift:false} as any);await setup.flush();
  assert.equal(calls.filter(c=>c.method==="stream.input").length,sent,"Reveal consumes the first key");
  app.onKey({name:"x",sequence:"x",ctrl:false,meta:false,shift:false} as any);
  await setup.waitFor(()=>calls.filter(c=>c.method==="stream.input").length===sent+1);
  assert.equal(calls.find(c=>c.method==="stream.input")!.params.data,Buffer.from("x").toString("base64"));
  // Preview changes presentation only; Escape cancels without a transaction or PTY resize.
  const handle=app.stackHandles.find(h=>h.entryId==="shell")!;
  const at={x:Math.floor(handle.rect.w/2),y:handle.rect.y};
  const resizes=calls.filter(c=>c.method==="stream.resize").length;
  app.onMouse({type:"down",button:0,...at,modifiers:{}} as any);
  app.onMouse({type:"drag",button:0,x:at.x,y:at.y+3,modifiers:{}} as any);await setup.flush();
  assert.equal(calls.filter(c=>c.method==="stream.resize").length,resizes,"drag preview cannot resize terminal");
  app.onKey({name:"escape",sequence:"\u001b",ctrl:false,meta:false,shift:false} as any);await setup.flush();
  assert(!calls.some(c=>c.method==="workspace.apply"),"Escape leaves structure untouched");
  app.clientCommand("client.stack",{action:"collapse",stack_id:"s",entry_id:"shell"},{});app.redraw();await setup.flush();
  assert.equal(calls.filter(c=>c.method==="stream.close").length,0,"collapse preserves ordered terminal stream");
  assert.equal(calls.filter(c=>c.method==="stream.resize").length,before+1,"collapse sends no zero-size resize");
  assert(!setup.captureCharFrame().includes("ROW ONE"));
  app.clientCommand("client.stack",{action:"zoom",stack_id:"s",entry_id:"panel"},{});app.redraw();await setup.flush();
  assert.equal(calls.filter(c=>c.method==="stream.close").length,0,"zoom hiding preserves sibling streams");
  assert(app.stacks.has("s"),"same-occurrence recovery keeps current Stack context while zoomed");
  app.clientCommand("client.zoom",{},{});app.redraw();await setup.flush();
  app.clientCommand("client.stack",{action:"reveal",stack_id:"s",entry_id:"shell"},{});app.redraw();await setup.flush();
  app.terminals.onStream("stream.data",{stream:10,data:Buffer.from("\u001b[?1000h").toString("base64")});await setup.flush();
  const target=app.leaves.find(l=>l.view==="term")!,press={x:target.inner.x+2,y:target.inner.y+1};
  const inputsBeforeCapture=calls.filter(c=>c.method==="stream.input").length;
  app.onMouse(new MouseEvent(null,{type:"down",button:0,...press,modifiers:{shift:false,alt:false,ctrl:false}}));
  await setup.waitFor(()=>calls.filter(c=>c.method==="stream.input").length===inputsBeforeCapture+1);
  app.clientCommand("client.palette",{},{});
  assert.equal(app.overlay,null,"ordinary palette is refused during actual program capture");
  assert.equal((app as any).mouseOwner,app.keyOf(target),"refused palette preserves the captured gesture");
  app.clientCommand("client.stack",{action:"collapse",stack_id:"s",entry_id:"shell"},{});
  assert.equal(app.stacks.get("s")!.state.expanded.get("shell"),true,"a controlled collapse is refused during terminal capture");
  setup.resize(48,10);await setup.flush();
  assert(app.message.includes("capture ended locally"),"unavoidable clipping ends capture locally");
  app.onMouse(new MouseEvent(null,{type:"up",button:0,...press,modifiers:{shift:false,alt:false,ctrl:false}}));await setup.flush();
  assert.equal(calls.filter(c=>c.method==="stream.input").length,inputsBeforeCapture+1,"cut-context release is not forwarded or replayed");
  setup.resize(48,14);await setup.flush();app.clientCommand("client.stack",{action:"reveal",stack_id:"s",entry_id:"shell"},{});app.redraw();await setup.flush();
  // An exact event barrier holds one accepted input while another waits behind it; reset retires the latter.
  const originalCall=app.peer.call;let entered!:()=>void,release!:()=>void;
  const started=new Promise<void>(r=>entered=r),held=new Promise<void>(r=>release=r);
  app.peer.call=(async(method:string,params:any)=>{const result=await originalCall(method,params);if(method==="stream.input"){entered();await held;}return result;}) as any;
  const key=app.keyOf(app.leaves.find(l=>l.view==="term")!),oldInputs=calls.filter(c=>c.method==="stream.input").length;
  app.terminals.key(key,{name:"a",sequence:"a",ctrl:false,meta:false,shift:false} as any);await started;
  app.terminals.key(key,{name:"b",sequence:"b",ctrl:false,meta:false,shift:false} as any);app.terminals.reset();release();
  await (app.terminals as any).terms.get(key).queue;app.peer.call=originalCall;
  assert.equal(calls.filter(c=>c.method==="stream.input").length,oldInputs+1,"queued input is never replayed after reset");
  // The approved small editor uses the ordinary composer identity and one shaded, rule-free surface.
  const compactRoot={presentation:"stack",id:"compact",title:"Helpers",tabs:[{id:"worker",title:"worker",size:{cells:6},node:{view:"panel"}}]};
  app.ws.entries.set("layout/main",compactRoot);
  app.ws.entries.set("view/panel",{kind:"panel",title:"not a second title",title_right:"● running",title_right_style:"accent",adaptive:{below_rows:18,below_cols:72,tail_rows:3,tail_group:"output"},items:[
    {id:"output",type:"text",wrap:true,group:"output",text:"Tool: inspect fixture\nSynthetic fixture loaded\nNo performance measurements"},
    {id:"coverage",type:"text",text:"Earlier output not shown",style:"dim",essential:true},
    {id:"draft",type:"composer",command:"test.native_send",args:{target:"exact"},clear_on_submit:true,rows:2,prefill:"Please report p95 and the fixture path.",autofocus:true,pin:"bottom",essential:true,send_button:false,controls:[{type:"select",arg:"mode",value:"boundary",options:[{value:"boundary",label:"Steer"}]}]}]});
  app.reconcileStackDeclarations();app.reconcileComposers();app.focus=0;app.titleFocus=null;setup.resize(48,12);app.redraw();await setup.flush();
  const compact=setup.captureCharFrame();
  assert(compact.includes("Enter send"));assert(compact.includes("Alt-Enter line"));assert(!compact.includes("─"));
  assert(!compact.includes("not a second title"));assert(compact.split("\n")[app.stacks.get("compact")!.list.y+app.stacks.get("compact")!.geometry.handle_rows[0]!].startsWith("└"),"no breathing row between editor content and child handle");
  app.onKey({name:"return",sequence:"\r",ctrl:false,meta:false,shift:false} as any);
  await setup.waitFor(()=>calls.some(c=>c.method==="command.invoke"&&c.params.name==="test.native_send"));
  const sentCompact=calls.find(c=>c.method==="command.invoke"&&c.params.name==="test.native_send")!;
  assert.equal(sentCompact.params.args.target,"exact");assert.equal(sentCompact.params.args.mode,"boundary");
  assert.equal(sentCompact.params.args.text,"Please report p95 and the fixture path.");
  // Joined e2e: expanding a local draft must not discard the following literal keys before a frame.
  app.ws.entries.set("layout/main",{view:"local"});app.ws.entries.set("view/local",{kind:"panel",title:"Compose",items:[{text:"conversation row"},{id:"c1",type:"composer",text:"Message Pi",pin:"bottom",autofocus:true,command:"test.local_send",args:{resource:"r2"}}]});
  app.zoomed=null;app.titleFocus=null;app.reconcileStackDeclarations();app.reconcileComposers();setup.resize(48,20);app.redraw();await setup.flush();
  const typeLocal=(value:string)=>{for(const ch of value)app.onKey({name:ch===" "?"space":ch,sequence:ch,ctrl:false,meta:false,shift:false} as any);};
  typeLocal("hello there");app.onKey({name:"return",sequence:"\r",meta:true,ctrl:false,shift:false} as any);typeLocal("second line");
  assert.equal(app.state("local").composers.get("c1")!.editor.string(),"hello there\nsecond line");
  app.onKey({name:"return",sequence:"\r"} as any);assert(!calls.some(c=>c.method==="command.invoke"&&c.params.name==="test.local_send"),"unpainted growth still refuses native submit");
  await setup.flush();assert(setup.captureCharFrame().includes("second line"));app.onKey({name:"return",sequence:"\r"} as any);
  await setup.waitFor(()=>calls.some(c=>c.method==="command.invoke"&&c.params.name==="test.local_send"));assert.equal(calls.find(c=>c.method==="command.invoke"&&c.params.name==="test.local_send")!.params.args.text,"hello there\nsecond line");
  console.log("PASS native Stack: real terminal and panel, corner row, clipping, overflow, input guard, collapse retention, local multiline editing");
  if(process.env.STACK_CAPTURE) await Bun.write(process.env.STACK_CAPTURE,JSON.stringify({initial,clipped,compact,calls},null,2));
} finally {app.spinner.finish();await setup.dispose();}
