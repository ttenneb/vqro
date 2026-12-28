// D31: one 40-column label-only degradation smoke; no hint implementation here.
import assert from "node:assert/strict";
import {createTestRenderer} from "@opentui/core/testing";
import {App, Screen, Top} from "../src/app";
const setup=await createTestRenderer({width:40,height:20,exitOnCtrlC:false,useMouse:true});
const {renderer}=setup;
const screen=new Screen(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:0});
const top=new Top(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:10});
renderer.root.add(screen);renderer.root.add(top);
const app=new App(renderer,screen,"unused");screen.app=app;top.app=app;top.onMouse=event=>app.onMouse(event);
const calls:any[]=[];
app.peer={closed:false,call:async(method:string,params:any)=>{calls.push({method,params});return {};},tell(){}} as any;
const choice={type:"select",text:"Send option",options_title:"When to send",command:"fixture.pick",args:{keep:"yes"},options:[
  {label:"Auto",value:"auto",hint:"send now or after work"},
  {label:"Steer",value:"steer",hint:"after current tool"},
  {label:"Queue",value:"queue",hint:"after it finishes"}]};
try {
  app.ws.entries.set("workspace/active",{layout:"main"});app.ws.entries.set("layout/main",{view:"background"});
  app.ws.entries.set("view/background",{kind:"panel",items:[]});
  app.ws.entries.set("view/choose",{kind:"panel",title:"Send",items:[choice]});
  app.overlay={kind:"popup",view:"choose",width:38,ctx:{}};
  app.activate(choice,{});app.redraw();await setup.flush();
  const frame=setup.captureCharFrame();
  assert(frame.includes("Auto")&&frame.includes("Steer")&&frame.includes("Queue"));
  assert(!frame.includes("after current tool")&&!frame.includes("after it finishes"),"unaware client keeps labels only");
  assert.equal(calls.length,0,"opening/painting is not a pick");
  if(process.env.HINT_CAPTURE_DIR){
    await Bun.write(process.env.HINT_CAPTURE_DIR+"/opentui-40-hint-degrade.txt",frame);
    const raw=setup.captureSpans(),color=(value:any)=>({intent:value.intent,slot:value.slot,rgba:value.toInts()});
    await Bun.write(process.env.HINT_CAPTURE_DIR+"/opentui-40-hint-degrade.spans.json",JSON.stringify({...raw,lines:raw.lines.map((line:any)=>({...line,spans:line.spans.map((span:any)=>({...span,fg:color(span.fg),bg:color(span.bg)}))}))}));
  }
  app.onKey({name:"down",sequence:"\x1b[B",ctrl:false,meta:false,shift:false} as any);
  app.onKey({name:"return",sequence:"\r",ctrl:false,meta:false,shift:false} as any);
  await setup.flush();
  const picked=calls.find(call=>call.method==="command.invoke");
  assert.equal(picked?.params.name,"fixture.pick");
  assert.deepEqual(picked?.params.args,{keep:"yes",value:"steer",context:{layout:"main",layout_version:null}});
  console.log(JSON.stringify({result:"PASS",width:40,label_only:true,correct_pick:true,native_effects:0}));
} finally {app.spinner.finish();await setup.dispose();}
