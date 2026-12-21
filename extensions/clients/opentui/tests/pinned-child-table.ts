// Generic native regression for text table controls and compact bottom-pinned siblings; no core/backend/agent.
import assert from "node:assert/strict";
import {createTestRenderer} from "@opentui/core/testing";
import {App,Screen,Top} from "../src/app";
const fixture=await Bun.file(new URL("../../../../tests/fixtures/client/child-table-text-pinned.json",import.meta.url)).json();
const receipts:any[]=[];
for(const width of [80,40]) {
  const setup=await createTestRenderer({width,height:30,exitOnCtrlC:false,useMouse:true}),{renderer}=setup;
  const screen=new Screen(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:0}),top=new Top(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:10});renderer.root.add(screen);renderer.root.add(top);
  const app=new App(renderer,screen,"unused");screen.app=app;top.app=app;top.onMouse=e=>app.onMouse(e);
  const calls:any[]=[];app.peer={closed:false,call:async(method:string,params:any)=>{calls.push({method,params});return {};},tell(){}} as any;
  app.ws.entries.set("workspace/active",{layout:"main"});app.ws.entries.set("layout/main",{view:"fixture"});app.ws.entries.set("view/fixture",structuredClone(fixture));
  const flush=async()=>{app.redraw();await setup.flush();};
  try {
    await flush();const folded=setup.captureCharFrame();assert(folded.includes("▸ Queue · 2"));assert(folded.includes("Retained draft."));
    const rows=folded.split("\n"),y=rows.findIndex(line=>line.includes("Queue · 2")),x=rows[y].indexOf("Queue · 2");
    await setup.mockMouse.click(x,y);await flush();const expanded=setup.captureCharFrame();
    assert(expanded.includes("▾ Queue · 2")&&expanded.includes("Action"));
    if(width===80){assert(expanded.includes("[Edit]")&&expanded.includes("[Send again…]"));}
    else {assert(expanded.includes("Keep th"));assert(!expanded.includes("17:20"));}
    assert(expanded.includes("Retained draft."));assert(!calls.some(c=>c.method==="command.invoke"&&(c.params.name??c.params.command)==="fixture.send"));
    receipts.push({width,folded_visible:true,expanded_visible:true,draft_retained:true,no_send:true});
  } finally {app.spinner.finish();await setup.dispose();}
}
console.log(JSON.stringify(receipts,null,2));
