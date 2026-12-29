// D31: native 40-column caption-only degradation. No core/backend/agent, no production implementation.
import assert from "node:assert/strict";
import {createTestRenderer} from "@opentui/core/testing";
import {App,Screen,Top} from "../src/app";
const fixture=await Bun.file(new URL("../../../../tests/fixtures/client/terminal-transcript.json",import.meta.url)).json();
const setup=await createTestRenderer({width:40,height:24,exitOnCtrlC:false,useMouse:true}),{renderer}=setup;
const screen=new Screen(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:0});
const top=new Top(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:10});
renderer.root.add(screen);renderer.root.add(top);
const app=new App(renderer,screen,"unused");screen.app=app;top.app=app;top.onMouse=e=>app.onMouse(e);
const calls:any[]=[];
app.peer={closed:false,call:async(method:string,params:any)=>{calls.push({method,params});return {};},tell(){}} as any;
app.ws.entries.set("workspace/active",{layout:"main"});
app.ws.entries.set("layout/main",{view:"background"});
app.ws.entries.set("view/background",{kind:"panel",items:[{type:"text",text:"Background"}]});
app.ws.entries.set("view/transcript",{...structuredClone(fixture.panel),kind:"panel"});
app.overlay={kind:"popup",view:"transcript",width:72,ctx:{}};
const flush=async()=>{app.redraw();await setup.flush();};
try {
  await flush();
  const frame=setup.captureCharFrame();
  assert(frame.includes("Saved bash transcript"),"unknown row draws its short plain caption");
  assert(!frame.includes("./check-example")&&!frame.includes("fixture check failed"),"nested transcript is not rendered by the paused client");
  assert(!frame.includes("Copy command"),"paused client does not fabricate rich-row actions");
  // Existing contracts: activate forwards item.command (app.ts:674–691); run refuses absent names (:713–714).
  app.onKey({name:"return",sequence:"\r",ctrl:false,meta:false,shift:false} as any);await flush();
  assert.equal(calls.length,0,"command metadata is nested and cannot be dispatched as a row action");
  if(process.env.TRANSCRIPT_CAPTURE_DIR) {
    await Bun.write(`${process.env.TRANSCRIPT_CAPTURE_DIR}/opentui-40-caption.txt`,frame);
    const raw=setup.captureSpans(),color=(v:any)=>({intent:v.intent,slot:v.slot,rgba:v.toInts()});
    await Bun.write(`${process.env.TRANSCRIPT_CAPTURE_DIR}/opentui-40-caption.spans.json`,JSON.stringify({...raw,lines:raw.lines.map((line:any)=>({...line,spans:line.spans.map((s:any)=>({...s,fg:color(s.fg),bg:color(s.bg)}))}))},null,2));
  }
  app.onKey({name:"escape",sequence:"\x1b",ctrl:false,meta:false,shift:false} as any);await flush();
  assert.equal(app.overlay,null);
  console.log(JSON.stringify({width:40,caption_only:true,no_command_dispatch:true,escape:true,agent_effects:0}));
} finally {app.spinner.finish();await setup.dispose();}
