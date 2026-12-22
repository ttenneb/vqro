// Native generic popup/menu context parity. No core, backend or agent is started.
import assert from "node:assert/strict";
import {createTestRenderer} from "@opentui/core/testing";
import {App,Screen,Top} from "../src/app";
const context={options_title:"Send again “Please compare the two queue layouts.”?",options_description:"It may already have arrived. Sending again may run it twice."};
const receipts:any[]=[];
for(const width of [80,40]) {
  const setup=await createTestRenderer({width,height:24,exitOnCtrlC:false,useMouse:true}),{renderer}=setup;
  const screen=new Screen(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:0}),top=new Top(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:10});
  renderer.root.add(screen);renderer.root.add(top);const a=new App(renderer,screen,"unused");screen.app=a;top.app=a;top.onMouse=e=>a.onMouse(e);
  const calls:any[]=[];a.peer={closed:false,call:async(method:string,params:any)=>{calls.push({method,params});return {};},tell(){}} as any;
  const choices=[{text:"Don't send again",command:"fixture.confirm",args:{value:false}},{text:"Send again anyway (may duplicate)",command:"fixture.confirm",args:{value:true}}];
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",{view:"background"});a.ws.entries.set("view/background",{kind:"panel",items:Array.from({length:24},()=>({type:"text",text:"B".repeat(width)}))});
  const flush=async()=>{a.redraw();await setup.flush();};
  const key=async(name:string,sequence:string)=>{a.onKey({name,sequence,ctrl:false,meta:false,shift:false} as any);await flush();};
  const open=(title=context.options_title,description=context.options_description)=>{
    a.ws.entries.set("view/confirm",{kind:"panel",title,items:[{type:"text",wrap:true,text:description},...choices]});
    a.pstate.delete("@popup");a.overlay={kind:"popup",view:"confirm",width:72,ctx:{}};
  };
  const save=async(scene:string)=>{
    const text=setup.captureCharFrame();
    if(process.env.POPUP_CAPTURE_DIR){const p=`${process.env.POPUP_CAPTURE_DIR}/opentui-${width}-${scene}`;await Bun.write(p+".txt",text);const raw=setup.captureSpans(),color=(v:any)=>({intent:v.intent,slot:v.slot,rgba:v.toInts()});await Bun.write(p+".spans.json",JSON.stringify({...raw,lines:raw.lines.map((line:any)=>({...line,spans:line.spans.map((s:any)=>({...s,fg:color(s.fg),bg:color(s.bg)}))}))},null,2));}
    return text;
  };
  const inside=(frame:string)=>{
    const lines=frame.split("\n"),y=lines.findIndex(l=>l.indexOf("┌",1)>=0),x=lines[y].indexOf("┌",1),right=lines[y].indexOf("┐",x),bottom=lines.findIndex((l,i)=>i>y&&l[x]==="└");
    assert(bottom>y);return lines.slice(y+1,bottom).map(l=>l.slice(x+1,right).trim()).join(" ").replace(/\s+/g," ");
  };
  try {
    open();await flush();const frame=await save("confirmation"),body=inside(frame);
    assert(body.includes(context.options_description));
    if(width===40)assert(body.includes(context.options_title),"long title must wrap inside the popup, with the entire subject");
    else assert(frame.includes(context.options_title),"short fitting title keeps its border placement");
    assert(body.includes("Don't send again")&&body.includes("Send again anyway (may duplicate)"));
    assert(calls.length===0,"painting context never invokes a command");
    await key("return","\r");assert(calls.at(-1)?.params.args.value===false,"Enter retains the first, negative choice");
    open();await flush();await key("down","\x1b[B");await key("return","\r");assert(calls.at(-1)?.params.args.value===true,"affirmative choice requires explicit navigation");
    open(context.options_title,"It may already have arrived. Inspect all expected changes and preserve the existing checks before finishing safely.");await flush();assert(inside(await save("long-description")).includes("finishing safely."),"wrapped description expands the dialog when it fits");
    open("Send again “"+"subject ".repeat(200)+"”?");await flush();assert(inside(await save("bounded-title")).includes("…"),"over-height title has an explicit marker");
    open(context.options_title,"context ".repeat(500));await flush();assert((await save("bounded-description")).includes("…"),"height-limited body has an explicit marker");
    await key("escape","\x1b");assert(a.overlay===null);
    receipts.push({width,full_subject:true,full_description:true,default_cancel:true,explicit_confirm:true,wrapped_description_height:true,height_budget_markers:true,escape:true,native_agent_effects:0});
  } finally {a.spinner.finish();await setup.dispose();}
}
console.log(JSON.stringify(receipts,null,2));
