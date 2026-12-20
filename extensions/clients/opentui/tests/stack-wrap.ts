// Native joined probe: changing one child must not re-wrap an unchanged sibling. No core/provider/sessions.
import assert from "node:assert/strict";
import {spyOn} from "bun:test";
import {createTestRenderer} from "@opentui/core/testing";
import {App,Screen,Top} from "../src/app";
import * as model from "../src/model";
let siblingWraps=0;const original=model.wrapPlainText;
const spy=spyOn(model,"wrapPlainText").mockImplementation((text,width)=>{if(text.includes("UNCHANGED-SIBLING"))siblingWraps++;return original(text,width);});
const setup=await createTestRenderer({width:80,height:30,exitOnCtrlC:false,useMouse:true}),{renderer}=setup;
const screen=new Screen(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:0}),top=new Top(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:10});renderer.root.add(screen);renderer.root.add(top);
const app=new App(renderer,screen,"unused");screen.app=app;top.app=app;app.peer={closed:false,call:async()=>({}),tell(){}} as any;
app.ws.epoch="fixture";app.ws.entries.set("workspace/active",{layout:"main"});app.ws.entries.set("layout/main",{presentation:"stack",id:"s",title:"Stack",tabs:[{id:"a",title:"Changing",size:{cells:8},node:{view:"a"}},{id:"b",title:"Unchanged",size:{cells:8},node:{view:"b"}}]});
app.ws.entries.set("view/a",{kind:"panel",items:[{id:"output",type:"text",wrap:true,text:"BEFORE"}]});app.ws.entries.set("view/b",{kind:"panel",items:[{id:"output",type:"text",wrap:true,text:"UNCHANGED-SIBLING "+"same text ".repeat(50)}]});
try {
  app.reconcileStackDeclarations();app.reconcileComposers();app.redraw();await setup.flush();const initial=siblingWraps;assert(initial>0,"observe production wrapper on initial paint");siblingWraps=0;
  app.onNotify("event",{epoch:"fixture",seq:1,type:"view.content",data:{view:"a",content:{kind:"panel",items:[{id:"output",type:"text",wrap:true,text:"AFTER"}]}}});await setup.flush();assert(setup.captureCharFrame().includes("AFTER"));
  const receipt={initial_sibling_wrap_calls:initial,sibling_wrap_calls_after_a_only_update:siblingWraps,required_zero_sibling_reflows:siblingWraps===0};console.log(JSON.stringify(receipt));
  if(process.env.STACK_WRAP_RECEIPT)await Bun.write(process.env.STACK_WRAP_RECEIPT,JSON.stringify(receipt,null,2));
  assert.equal(siblingWraps,0,"unchanged sibling must not be re-wrapped");
} finally {spy.mockRestore();app.spinner.finish();await setup.dispose();}
