// Native generic first-action/overflow qualification; in-memory recorder, no backend or agent.
import assert from "node:assert/strict";
import {createTestRenderer} from "@opentui/core/testing";
import {App,Screen,Top} from "../src/app";
const fixture=await Bun.file(new URL("../../../../tests/fixtures/client/first-inline-action.json",import.meta.url)).json();
const cases=process.env.ACTION_PUBLICATIONS?(await Bun.file(process.env.ACTION_PUBLICATIONS).json()).cases:[{name:"generic",value:fixture,expected:{40:[1,1,2,0],80:[2,1,0,0]}}];
const receipts:any[]=[];
for(const c of cases)for(const width of [80,40]) {
  const setup=await createTestRenderer({width,height:36,exitOnCtrlC:false,useMouse:true}),{renderer}=setup;
  const screen=new Screen(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:0}),top=new Top(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:10});renderer.root.add(screen);renderer.root.add(top);
  const a=new App(renderer,screen,"unused");screen.app=a;top.app=a;top.onMouse=e=>a.onMouse(e);const calls:any[]=[];
  a.peer={closed:false,call:async(method:string,params:any)=>{calls.push({method,params});return {};},tell(){}} as any;
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",{view:"fixture"});a.ws.entries.set("view/fixture",structuredClone(c.value));
  const flush=async()=>{a.redraw();await setup.flush();};
  const save=async(scene:string)=>{const text=setup.captureCharFrame();if(process.env.ACTION_CAPTURE_DIR){const p=`${process.env.ACTION_CAPTURE_DIR}/${c.name}-opentui-${width}-${scene}`;await Bun.write(p+".txt",text);const raw=setup.captureSpans(),color=(v:any)=>({intent:v.intent,slot:v.slot,rgba:v.toInts()});await Bun.write(p+".spans.json",JSON.stringify({...raw,lines:raw.lines.map((l:any)=>({...l,spans:l.spans.map((s:any)=>({...s,fg:color(s.fg),bg:color(s.bg)}))}))},null,2));}return text;};
  try {
    await flush();const group=c.value.items.find((r:any)=>r.child_table);
    if(!group.expanded){const folded=await save("folded"),lines=folded.split("\n"),y=lines.findIndex(l=>l.includes(group.text)),x=lines[y].indexOf("▸");assert(x>=0);await setup.mockMouse.click(x,y);await flush();}
    const expanded=await save("expanded"),count=(s:string)=>expanded.split(s).length-1;
    assert.deepEqual([count("[Edit]"),count("[Send again…]"),count("+1"),count("+2")],c.expected[width],expanded);
    if(c.draft)assert(expanded.includes(c.draft));
    assert(!calls.some(v=>v.method==="command.invoke"),"expansion never invokes agent effects");
    receipts.push({case:c.name,width,counts:c.expected[width],draft_retained:!!c.draft,command_invocations:0});
  } finally {a.spinner.finish();await setup.dispose();}
}
console.log(JSON.stringify(receipts,null,2));
