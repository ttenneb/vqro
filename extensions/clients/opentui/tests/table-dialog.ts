// Generic native table/menu/dialog coverage; no core, backend or agent is started.
import assert from "node:assert/strict";
import {createTestRenderer} from "@opentui/core/testing";
import {App,Screen,Top} from "../src/app";
const panel=await Bun.file(new URL("../../../../tests/fixtures/client/child-table-parity.json",import.meta.url)).json();
const receipts:any[]=[];
for(const width of [80,40]) {
  const setup=await createTestRenderer({width,height:24,exitOnCtrlC:false,useMouse:true}),{renderer}=setup;
  const screen=new Screen(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:0});
  const top=new Top(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:10});renderer.root.add(screen);renderer.root.add(top);
  const a=new App(renderer,screen,"unused");screen.app=a;top.app=a;top.onMouse=e=>a.onMouse(e);
  const calls:any[]=[];a.peer={closed:false,call:async(method:string,params:any)=>{calls.push({method,params});return {};},tell(){}} as any;
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",{view:"fixture"});a.ws.entries.set("view/fixture",panel);
  const save=async(name:string)=>{const text=setup.captureCharFrame();if(process.env.TABLE_CAPTURE_DIR){const p=`${process.env.TABLE_CAPTURE_DIR}/opentui-${width}-${name}`;await Bun.write(p+".txt",text);const raw=setup.captureSpans(),color=(v:any)=>({intent:v.intent,slot:v.slot,rgba:v.toInts()});await Bun.write(p+".spans.json",JSON.stringify({...raw,lines:raw.lines.map((line:any)=>({...line,spans:line.spans.map((s:any)=>({...s,fg:color(s.fg),bg:color(s.bg)}))}))},null,2));}return text;};
  const flush=async()=>{a.redraw();await setup.flush();};
  const key=async(name:string,sequence:string)=>{a.onKey({name,sequence,ctrl:false,meta:false,shift:false} as any);await flush();};
  try {
    await flush();const table=await save("table");
    assert(table.includes("Tool")&&table.includes("Target")&&table.includes("Next ›"));
    assert(table.includes("Not confirmed")&&table.includes("Send again…"));
    assert(!table.includes("read · src/main.rs"),"native child_table must not paint the fallback join");
    const action=panel.items.find((r:any)=>r.id==="queue").children.find((r:any)=>r.id==="unknown").column_actions[3];
    const linesBefore=table.split("\n"),actionY=linesBefore.findIndex(line=>line.includes("Send again…"));
    await setup.mockMouse.click(linesBefore[actionY].indexOf("Send again…")+1,actionY);await flush();const confirmation=await save("confirmation");
    const menuLines=confirmation.split("\n"),menuTop=menuLines.findIndex(line=>line.indexOf("┌",1)>=0),left=menuLines[menuTop].indexOf("┌",1),right=menuLines[menuTop].indexOf("┐",left),menuBottom=menuLines.findIndex((line,i)=>i>menuTop&&line[left]==="└");
    const normalized=menuLines.slice(menuTop+1,menuBottom).map(line=>line.slice(left+1,right).trim()).join(" ").replace(/\s+/g," ");
    assert(normalized.includes("Send again:")&&normalized.includes("existing tests.”?"));
    assert(normalized.includes("already have been delivered."));
    assert(normalized.includes("Send again anyway (may duplicate)"));
    assert(a.overlay?.kind==="menu"&&a.overlay.sel===0);
    await key("return","\r");assert(calls.at(-1)?.params.args.value===false,"Enter defaults to cancellation");
    a.activate(action,{});await flush();await key("down","\x1b[B");await key("return","\r");
    assert(calls.at(-1)?.params.args.value===true,"affirmative action needs explicit selection");
    a.ws.entries.set("view/fixture",{kind:"panel",items:Array.from({length:24},()=>({type:"text",text:"B".repeat(width)}))});
    a.ws.entries.set("view/dialog",{kind:"panel",title:"Dialog",items:[{text:"Choice"}]});
    a.overlay={kind:"popup",view:"dialog",width:60,ctx:{}};await flush();const dialog=await save("dialog");
    assert(dialog.includes("Esc close"));
    const area=a.paintedPanels.get("@popup")!.area,lines=dialog.split("\n");
    for(let y=area.y;y<area.y+area.h;y++)assert(!lines[y].slice(area.x,area.x+area.w).includes("B"),"dialog fully covers background glyphs");
    await key("escape","\x1b");assert(a.overlay===null);
    receipts.push({width,table:true,subject:true,default_cancel:true,explicit_confirm:true,opaque_dialog:true,close_hint:true});
  } finally {a.spinner.finish();await setup.dispose();}
}
console.log(JSON.stringify(receipts,null,2));
