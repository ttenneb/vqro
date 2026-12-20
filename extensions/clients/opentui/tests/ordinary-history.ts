// relay-102: production ordinary/Stack own-history admission, private in-memory RPC only.
import assert from "node:assert/strict";
import {createTestRenderer} from "@opentui/core/testing";
import {App,Screen,Top} from "../src/app";
const receipts:any[]=[];
const cases:[number,number,string][]=[[50,40,"ordinary"],[180,50,"ordinary"],[50,40,"stack-history"],[180,50,"stack-history"],[50,40,"stack-safety"],[50,5,"ordinary-tiny"]];
for(const [width,height,mode] of cases) {
  const setup=await createTestRenderer({width,height,exitOnCtrlC:false,useMouse:true}),{renderer}=setup;
  const screen=new Screen(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:0}),top=new Top(renderer,{width:"100%",height:"100%",position:"absolute",zIndex:10});renderer.root.add(screen);renderer.root.add(top);
  const app=new App(renderer,screen,"unused");screen.app=app;top.app=app;const calls:any[]=[];app.peer={closed:false,call:async(method:string,params:any)=>{calls.push({method,params});return {};},tell(){}} as any;
  app.ws.entries.set("workspace/active",{layout:"main"});app.ws.entries.set("layout/main",mode.startsWith("stack")?{presentation:"stack",id:"s",title:"Stack",tabs:[{id:"a",title:"Agent target",size:{cells:height-4},node:{view:"agent"}}]}:{view:"agent"});
  for(let i=0;i<32;i++)app.ws.entries.set(`layout/ordinary-${i}`,{view:`other-${i}`});
  for(let i=0;i<50;i++)app.ws.entries.set(`view/other-${i}`,{kind:"panel",items:[]});
  app.ws.entries.set("view/agent",{kind:"panel",title:"Ordinary agent target",follow:true,adaptive:{below_rows:18,below_cols:72,tail_rows:10,tail_group:"agent-output"},items:[
    {id:"send-history-gap",type:"text",style:"dim",essential:true,text:"earlier sends before the restart are not shown"},
    ...Array.from({length:100},(_,i)=>({id:`history-${i}`,type:"message",text:`Historical message ${i}`,body:"Settled historical output",...(i===30?{style:"warn"}:{}),fold:4,group:"agent-output"})),
    ...(mode==="stack-safety"?[{id:"current-safety",type:"message",text:"Current send safety",body:"Required send warning\n".repeat(40),style:"warn",essential:true,pin:"bottom"}]:[]),
    {id:"compose-session-1",type:"composer",text:"Current session",prefill:"ordinary draft",command:"test.send",args:{target:"session-1"},autofocus:true,pin:"bottom",essential:true}
  ]});
  try {
    app.redraw();await setup.flush();const frame=setup.captureCharFrame(),key=app.keyOf(app.leaves[0]),gap=app.rowSurfaces.get(key)?.get("send-history-gap"),composer=app.rowSurfaces.get(key)?.get("compose-session-1");
    app.onKey({name:"return",sequence:"\r",ctrl:false,meta:false,shift:false} as any);
    receipts.push({source_pin:process.env.SOURCE_PIN,mode,expected_sends:mode==="stack-safety"||mode==="ordinary-tiny"?0:1,columns:width,rows:height,layout_count:[...app.ws.entries.keys()].filter(k=>k.startsWith("layout/")).length,view_count:[...app.ws.entries.keys()].filter(k=>k.startsWith("view/")).length,stack_count:app.stacks.size,composer_visible:frame.includes("ordinary draft"),gap_rect:gap??null,composer_rect:composer??null,native_sends:calls.filter(c=>c.method==="command.invoke").length,message:app.message,provider_execution:false});
  } finally {app.spinner.finish();await setup.dispose();}
}
console.log(JSON.stringify(receipts,null,2));if(process.env.RELAY_102_RECEIPT)await Bun.write(process.env.RELAY_102_RECEIPT,JSON.stringify(receipts,null,2));
assert(receipts.every(row=>row.native_sends===row.expected_sends&&(row.expected_sends===0||row.composer_visible)),"own scroll-away history must not lock current input; pinned safety and truly tiny inputs stay refused");
