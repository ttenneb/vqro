// The TypeScript client model against the shared base-profile fixtures (D29), the same files the Rust model
// (tests/client_conformance.rs) and the Python model (tests/test_client_conformance.py) pass. `bun test`.
import { expect, mock, test } from "bun:test";
import { join } from "path";
import { EventEmitter } from "node:events";
import * as m from "./model";
import "./stack.test";

const dir = join(import.meta.dir, "../../../../tests/fixtures/client");
const fixture = async (name: string) => JSON.parse(await Bun.file(join(dir, name)).text());
const workspace = (snap: any) => { const ws = new m.Workspace(); ws.load(snap); return ws; };

test("fixed-cell split sizes use the shared wide/narrow allocation contract", async () => {
  for (const c of (await fixture("split-sizes.json")).cases) {
    expect(m.splitSizes(c.sizes, c.span), c.name).toEqual(c.want);
  }
});

test("status chip lifts only for capable clients and preserves narrow conditions", async () => {
  const f = await fixture("status-chip.json");
  expect(m.statusItems(f.panel).map(i => i.id)).toEqual(f.order);
  expect(m.rows(f.panel,0,"",{},[...m.BASE_FEATURES,"status_chip@1"]).map(r=>r.id)).toEqual(f.inline);
  expect(m.rows(f.panel).map(r=>r.id)).toEqual(f.legacy);
  const popup=m.rows(m.statusPanel(m.statusItems(f.panel)));
  expect(popup.some(r=>r.item.text==="[Open testing]")).toBe(true);
  expect(popup.filter(r=>r.item.text==="Details").every(r=>r.has_children&&!r.expanded)).toBe(true);
  expect(m.rows(m.inlineStatus(f.panel),0,"",{},[...m.BASE_FEATURES,"status_chip@1"]).map(r=>r.id)).toEqual(f.legacy);
  expect(m.statusLabel(f.panel.items[1],2,40,"⚠",Bun.stringWidth)).toBe("⚠ Tests unavailable +2");
  expect(m.statusLabel(f.panel.items[1],2,19,"⚠",Bun.stringWidth)).toBe("⚠ Tests unavailable");
  expect(m.statusLabel(f.panel.items[1],2,16,"⚠",Bun.stringWidth)).toBe("⚠ Tests unavail.");
  expect(m.statusLabel(f.panel.items[1],2,15,"⚠",Bun.stringWidth)).toBeNull();
});

test("status contract resolves scoped fallbacks before collection and activation",async()=>{
  const f=await fixture("status-fallbacks.json");
  for(const c of f.cases){
    const items=m.statusItems(c.panel,0,f.features);
    expect(items.map(i=>i.text),c.name).toEqual(c.lifted);
    expect(items.map(m.statusAction).filter(Boolean).map(i=>i!.command),c.name).toEqual(c.actions);
    expect(m.rows(m.statusPanel(items),0,"",{},f.features).filter(r=>r.item.command).map(r=>r.item.command),c.name).toEqual(c.actions);
    expect(m.rows(c.panel,0,"",{},f.features).map(r=>r.item.text),c.name).toEqual(c.inline);
    expect(items.every(i=>typeof i.id==="string"),c.name).toBe(true);
  }
});

test("status contract commandless single opens expanded Details only",()=>{
  const item={text:"Condition",children:[{type:"text",text:"Evidence"}]};
  expect(m.rows(m.statusPanel([item])).find(r=>r.item.text==="Details")?.expanded).toBe(true);
  expect(m.rows(m.statusPanel([item,item])).filter(r=>r.item.text==="Details").every(r=>!r.expanded)).toBe(true);
});

test("panels", async () => {
  const doc = await fixture("panels.json");
  expect(doc.base_features).toEqual(m.BASE_FEATURES);
  for (const c of doc.cases) {
    const s = c.state, p = c.panel;
    const features = c.features ?? m.BASE_FEATURES;
    const got = m.rows(p, s.page ?? 0, s.filter ?? "", s.open ?? {}, features, s.facets ?? {}, s.sort ?? null).map((r) => ({
      id: r.id, depth: r.depth, text: r.item.text ?? null, type: m.kind(r.item), has_children: r.has_children, expanded: r.expanded,
      pinned: r.pinned, selectable: m.selectable(r.item), bottom: r.bottom, chips: "chips" in r.item ? r.item.chips.map((x: any) => x.text ?? null) : null,
    }));
    const enhancement = p.list_detail && typeof p.list_detail === "object" ? m.missingFor(p.list_detail, m.BASE_FEATURES).length === 0 : null;
    const want: any = { rows: got, missing: m.missingFor(p, m.BASE_FEATURES), list_detail: enhancement };
    const looks = m.rows(p, s.page ?? 0, s.filter ?? "", s.open ?? {}, features, s.facets ?? {}, s.sort ?? null)
      .filter((r) => m.kind(r.item) === "message").map((r) => { const [card, frame] = m.messageLook(r.item, features); return { id: r.id, card, frame }; });
    if (looks.length) want.looks = looks;
    if (s.search !== undefined) want.search = m.search(p, s.search, s.page ?? 0, s.filter ?? "", c.features ?? m.BASE_FEATURES).map(([id, open]) => ({ id, open }));
    const counts = m.facetCounts(p, s.page ?? 0, s.filter ?? "", s.facets ?? {}, features);
    if (counts.length) want.facets = counts;
    const label = features.includes("sort") ? m.sortLabel(p, s.page ?? 0, s.sort ?? null) : null;
    if (label) want.sort = label;
    const spec = m.declared(p, s.page ?? 0, "columns");
    if (spec && features.includes("columns") && c.width != null)
      want.column_widths = m.columnWidths(spec, m.rows(p, s.page ?? 0, s.filter ?? "", s.open ?? {}, features, s.facets ?? {}, s.sort ?? null), c.width);
    expect(want, c.name).toEqual(c.expect);
  }
});

test("real unattributed agent source has unknown sender captions and no retired history axis", async () => {
  const panel = await fixture("agent-adaptive.json");
  expect(panel.presentation).toBeUndefined();
  expect(panel.view_modes.values).toEqual({thinking: "hide", tools: "summary", system: "show"});
  const rows = m.rows(panel, 0, "", {}, m.BASE_FEATURES);
  expect(rows.find(row => row.id === "m:question")?.item.text).toBe("unknown sender?");
  const enhanced = m.rows(panel, 0, "", {}, [...m.BASE_FEATURES, "message", "card", "fold"]);
  expect(enhanced.find(row => row.id === "m:question")?.item.title).toBe("unknown sender?");
  for (const features of [m.BASE_FEATURES, [...m.BASE_FEATURES, "message", "card", "fold"]]) {
    const rendered = m.rows(panel, 0, "", {}, features);
    expect(rendered.find(row => row.id === "m:question")?.item.style).toBe("plain");
    const message = rendered.find(row => row.id === "m:question");
    const details = (message?.item.menu ?? []).filter((action: m.Json) => action.label === "Copy details");
    expect(details).toHaveLength(1);
    expect(details[0].command).toBe("client.copy");
    expect(rendered.some(row => row.item.text?.startsWith("Sender not recorded"))).toBe(false);
    const copied = JSON.parse(details[0].args.text);
    expect(copied).toEqual({sender_status: "Sender not recorded"});
  }
  expect(JSON.stringify(panel)).not.toContain("retained history");
  expect(rows.filter(row => row.id === "conversation-gap")).toHaveLength(0);
});

test("real producer axis matrix keeps ordinary and Stack summaries collapsed with attached pagination", async () => {
  const f = await fixture("agent-view-modes.json");
  const features = [...m.BASE_FEATURES, "message", "card", "fold", "markdown", "columns", "column_actions", "actions", "pin", "composer"];
  const adaptive = await import("./adaptive");
  for (const c of f.cases) {
    expect(c.panel.presentation, c.name).toBeUndefined();
    const panel = adaptive.project(c.panel, 45, 160, [{"agent-view":"doc/stack"}],
      () => ({values:{thinking:"show",tools:"show"}}), features).value;
    const rows = m.rows(panel, 0, "", {}, features);
    const ids = rows.filter(row => ["t:","th:","g:","thinking:"].some(prefix => row.id.startsWith(prefix))).map(row => row.id);
    expect(ids, c.name).toEqual(c.expected);
    if (c.lazy) {
      const row = rows.find(row => row.id === c.lazy);
      expect(row?.item.on_toggle?.command).toBe("agents.thinking_detail");
      expect(row?.item.presentation).toBeUndefined();
    }
    if (c.pager) {
      expect(rows.some(row => row.id === c.pager)).toBe(false);
      const opened = m.rows(panel, 0, "", c.open, features);
      const pager = opened.findIndex(row => row.id === c.pager), reply = opened.findIndex(row => row.id === c.reply);
      expect(pager).toBeGreaterThan(-1);
      expect(pager).toBeLessThan(reply);
      expect(opened[pager].item.type).toBe("chips");
    }
  }
});

test("optional group-local tables retain readable tree fallback", () => {
  const panel = {items: [
    {type: "text", text: "Pi · 14:00"},
    {text: "Activity · 1 tool", expanded: true,
      child_table: {columns: [{width: 12}, {width: "fill"}], max_width: 80},
      children: [{text: "✓ read   src/main.rs", columns: ["read", "src/main.rs"], copy: "result"}]},
    {type: "text", text: "Done."}]};
  expect(m.missingFor(panel, m.BASE_FEATURES)).toEqual([]);
  const rows = m.rows(panel, 0, "", {}, m.BASE_FEATURES);
  expect(rows.map(r => r.item.text)).toEqual(["Pi · 14:00", "Activity · 1 tool", "✓ read   src/main.rs", "Done."]);
  expect(rows[2].item.copy).toBe("result");
});

test("option confirmation wraps its declared subject and description at forty columns", async () => {
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  a.activate({options_title:"Send again: “Keep the existing tests.”?",options_description:"This message may already have been delivered.",command:"fixture.send",options:[{label:"Don't send again",value:"no"},{label:"Send again anyway (may duplicate)",value:"yes"}]},{});
  const writes:string[]=[];screen.overlays({drawText(s:string){writes.push(s);},fillRect(){}} as any,40,24);
  expect(writes.join(" ")).toContain("existing tests.”?");
  expect(writes.join(" ")).toContain("already have been delivered.");
  expect(writes.join(" ")).toContain("Don't send again");
  a.closeOverlay();a.activate({text:"Choice",description:"Row description only",command:"fixture.pick",options:[{label:"One",value:1}]},{});
  expect(a.overlay?.kind==="menu"&&a.overlay.title).toBe("Choice");
  expect(a.overlay?.kind==="menu"&&a.overlay.description).toBeUndefined();
});

test("options-panel popup wraps the complete confirmation context at forty columns", async () => {
  mockRenderer();const {App,Screen}=await import("./app"),screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  const context={options_title:"Send again “Please compare the two queue layouts.”?",options_description:"It may already have arrived. Sending again may run it twice."};
  a.ws.entries.set("view/confirm",{kind:"panel",title:context.options_title,items:[{type:"text",wrap:true,text:context.options_description},{text:"Don't send again"},{text:"Send again anyway (may duplicate)"}]});
  a.overlay={kind:"popup",view:"confirm",width:72,ctx:{}};
  const writes:{s:string,x:number,y:number}[]=[];screen.overlays({drawText(s:string,x:number,y:number){writes.push({s,x,y});},fillRect(){}} as any,40,24);
  const text=writes.map(w=>w.s).join(" ").replace(/\s+/g," ");
  expect(text).toContain("two queue layouts.”?");
  expect(text).toContain("It may already have arrived. Sending again may run it twice.");
  expect(writes.filter(w=>w.s.includes("Send again “"))[0].s).not.toContain("…");
  expect(text).toContain("Don't send again");expect(text).toContain("Esc close");
});

test("popup context uses wrapped height and marks only height-budget overflow", async () => {
  mockRenderer();const {App,Screen}=await import("./app");
  for(const clipped of ["none","title","description"]) {
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    const title=clipped==="title"?"Send again “"+"subject ".repeat(100)+"”?":"Send again “Please compare the two queue layouts.”?";
    const description=clipped==="description"?"context ".repeat(100):"It may already have arrived. Inspect all expected changes and preserve the existing checks before finishing safely.";
    a.ws.entries.set("view/confirm",{kind:"panel",title,items:[{type:"text",wrap:true,text:description},{text:"Don't send again"},{text:"Send again anyway (may duplicate)"}]});
    a.overlay={kind:"popup",view:"confirm",width:72,ctx:{}};
    const writes:{s:string,y:number}[]=[],height=clipped==="none"?24:12;
    screen.overlays({drawText(s:string,_x:number,y:number){writes.push({s,y});},fillRect(){}} as any,40,height);
    expect(writes.some(w=>w.s.trim()==="…")).toBe(clipped!=="none");
    expect(writes.every(w=>w.y>=0&&w.y<height)).toBe(true);
    if(clipped==="none")expect(writes.map(w=>w.s).join(" ")).toContain("finishing safely.");
  }
});

test("modal and menu expose close and selection hints without background glyphs", async () => {
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  a.ws.entries.set("view/dialog",{kind:"panel",title:"Dialog",items:[{text:"Choice"}]});
  for(const overlay of [{kind:"popup",view:"dialog",width:60,ctx:{}},{kind:"menu",title:"Choose",items:[{label:"Alpha"}],ctx:{},sel:0}]) {
    a.overlay=overlay as any;const writes:string[]=[];screen.overlays({drawText(s:string){writes.push(s);},fillRect(){}} as any,40,24);
    expect(writes.join(" ")).toContain("Esc close");
    if(overlay.kind==="menu")expect(writes.join(" ")).toContain("Enter select");
  }
});

test("first declared table action survives before overflow", async () => {
  mockRenderer();const {App,drawValue}=await import("./app"),value=await fixture("first-inline-action.json");
  for(const [state,w,edit,retry] of [[6,32,true,false],[6,38,true,true],[13,32,false,false],[13,38,true,false],[6,78,true,true],[13,78,true,true]] as const) {
    const a=new App({requestRender(){}} as any,{} as any,"unused"),writes:{s:string,x:number,y:number}[]=[],panel=structuredClone(value);
    panel.items[0].child_table.columns[0].width=state;
    drawValue(a,{drawText(s:string,x:number,y:number){writes.push({s,x,y});},fillRect(){}} as any,{x:0,y:0,w,h:10},"p",panel,false);
    expect(writes.some(v=>v.s==="[Edit]")).toBe(edit);expect(writes.some(v=>v.s==="[Send again…]")).toBe(retry);
    if(w<78) {expect(writes.filter(v=>v.s==="+1").length).toBe(Number(edit)+Number(retry));expect(writes.filter(v=>v.s==="+2").length).toBe(2-Number(edit)-Number(retry));}
    else expect(writes.some(v=>v.s.startsWith("+"))).toBe(false);
    expect(writes.filter(v=>v.s.startsWith("[")||v.s.startsWith("+")).every(v=>v.x+Bun.stringWidth(v.s)<=w)).toBe(true);
  }
});

test("r105 followup pinned group before composer uses blank separator", async () => {
  mockRenderer();const {App,drawValue}=await import("./app");
  for(const w of [38,78]) for(const group of [true,false]) for(const composer of [true,false]) for(const expanded of [false,true]) {
    const pinned:any={id:"g",text:"Pinned group",pin:"bottom",expanded};if(group)pinned.children=[{text:"Child"}];
    const items:any[]=[{type:"text",text:"Conversation"},pinned];if(composer)items.push({type:"composer",id:"c",text:"Message",pin:"bottom",send_button:false});
    const a=new App({requestRender(){}} as any,{} as any,"unused"),writes:{s:string,y:number}[]=[];
    drawValue(a,{drawText(s:string,_x:number,y:number){writes.push({s,y});},fillRect(){}} as any,{x:0,y:0,w,h:24},"p",{items},false);
    const y=writes.find(v=>v.s.includes("Pinned group"))!.y;
    const hasRule=writes.some(v=>v.y===y-1&&v.s==="─".repeat(w));
    expect(hasRule,`${w}: group=${group}, composer=${composer}, expanded=${expanded}`).toBe(!(group&&composer));
    if(composer)expect(writes.filter(v=>v.s==="─".repeat(w)).length).toBe(group?2:3);
  }
});

test("pinned text child tables keep folded controls in compact layouts", async () => {
  mockRenderer();const {App,drawValue}=await import("./app"),value=await fixture("child-table-text-pinned.json"),a=new App({requestRender(){}} as any,{} as any,"unused");
  const writes:string[]=[];
  drawValue(a,{drawText(s:string){writes.push(s);},fillRect(){}} as any,{x:0,y:0,w:38,h:30},"p",value,false);
  expect(writes.some(s=>s.includes("Queue · 2"))).toBe(true);
  expect(a.rowSurfaces.get("p")?.has("group")).toBe(true);
  expect(a.rowSurfaces.get("p")?.get("input")?.h).toBeGreaterThanOrEqual(2);
});

test("pinned text child tables align their expanders and keep actions", async () => {
  mockRenderer();const {App,drawValue}=await import("./app"),fixtureValue=await fixture("child-table-text-pinned.json");
  for(const w of [80,40]) {
    const value=structuredClone(fixtureValue),a=new App({requestRender(){}} as any,{} as any,"unused");
    const writes:{s:string,x:number,y:number}[]=[],buf={drawText(s:string,x:number,y:number){writes.push({s,x,y});},fillRect(){}};
    const draw=()=>{writes.length=0;drawValue(a,buf as any,{x:0,y:0,w:w-2,h:30},"p",value,false);};
    draw();
    expect(writes.some(v=>v.s.includes("Queue · 2")),`${w}: folded bottom-pinned control remains visible`).toBe(true);
    expect(a.rowSurfaces.get("p")?.has("group")).toBe(true);
    a.state("p").open.group=true;draw();
    const head=writes.find(v=>v.s.includes("State"))!,body=writes.find(v=>v.s.includes("Not confirmed"))!;
    expect(head).toBeDefined();expect(body).toBeDefined();
    expect(head.x+head.s.indexOf("State")).toBe(body.x+body.s.indexOf("Not confirmed"));
    if(w===80)expect(writes.some(v=>v.s==="[Edit]")).toBe(true);
    else {expect(writes.some(v=>v.s.includes("Keep th"))).toBe(true);expect(writes.some(v=>v.s.includes("17:20"))).toBe(false);}
  }
});

test("shared child table fixture has Rust cell positions, palette roles and group-local sorting", async () => {
  mockRenderer();const {App,drawValue}=await import("./app"),value=await fixture("child-table-parity.json");
  const a=new App({requestRender(){}} as any,{} as any,"unused");
  for(const w of [40,80]) {
    a.pstate.clear();a.hits=[];const writes:{s:string,x:number,y:number,fg:any}[]=[];
    const buf={drawText(s:string,x:number,y:number,fg:any){writes.push({s,x,y,fg});},fillRect(){}};
    drawValue(a,buf as any,{x:0,y:0,w,h:16},"p",value,false);
    const body=writes.find(v=>v.s.includes("src/main.rs"))!,head=writes.find(v=>v.s.includes("Target"))!;
    expect(body.x+body.s.indexOf("src/main.rs")).toBe(head.x+head.s.indexOf("Target"));
    expect(writes.some(v=>v.s==="read"&&v.fg===a.pal.color("ok"))).toBe(true);
    expect(writes.some(v=>v.s==="Not confirmed"&&v.fg===a.pal.color("warn"))).toBe(true);
    const summary=writes.find(v=>v.s.includes("Tool Use"))!,button=writes.find(v=>v.s==="[Table]")!;
    expect(button.x).toBeLessThanOrEqual(summary.x+Bun.stringWidth(summary.s)+2);
    expect(writes.find(v=>v.s.includes("Next ›"))!.y).toBeLessThan(writes.find(v=>v.s.includes("Queue ·"))!.y);
    // relay-146: a multi-line cell (a bash command) stays on its own row as "pwd⏎…", never a stray line.
    const cmd=writes.find(v=>v.s.includes("pwd⏎"))!;
    expect(cmd.y).toBe(writes.find(v=>v.s.includes("bash"))!.y);
    expect(writes.some(v=>v.s.trimStart().startsWith("echo"))).toBe(false);
    const note=writes.find(v=>v.s.startsWith("↳ exit 2"))!;
    expect(note.y).toBe(cmd.y+1);
    expect(note.x).toBe(head.x+head.s.indexOf("Target"));
    expect(writes.find(v=>v.s.includes("‹ Prev"))!.y).toBe(cmd.y+2);
    const st=a.state("p");st.sel=4;
    const hit=a.hits.find(h=>h.rect.y===head.y&&h.rect.x===head.x+head.s.indexOf("Tool"))!;
    expect(hit).toBeDefined();hit.act({button:0} as any);writes.length=0;
    drawValue(a,buf as any,{x:0,y:0,w,h:16},"p",value,false);
    expect(a.listed.get("p")!.rows[st.sel].id).toBe("bash");
    expect(a.listed.get("p")!.rows.filter(r=>r.parent===1).map(r=>r.id)).toEqual(["tool-head","bash","read","tool-pager"]);
  }
});

test("child tables align only immediate children, style cells and keep the pager attached", async () => {
  mockRenderer(); const {App,drawValue,FEATURES}=await import("./app");
  expect(FEATURES).toContain("child_table");
  const standins={items:[{text:"Open table stand-in",requires_absent:["child_table"]},{type:"chips",chips:[{text:"Table stand-in",requires_absent:["child_table"]}]}]};
  expect(JSON.stringify(m.rows(standins,0,"",{},FEATURES))).not.toContain("stand-in");
  expect(JSON.stringify(m.rows(standins))).toContain("stand-in");
  const a=new App({requestRender(){}} as any,{} as any,"unused");
  const value={items:[{id:"group",text:"Tool Use",expanded:true,child_table:{columns:[{width:8},{width:"fill",min_width:8},{width:6,align:"right"}],max_width:52},children:[
    {id:"head",type:"header",text:"fallback header",columns:["Tool","Message","Time"],table_header:true},
    {id:"row",text:"fallback row",columns:["read","src/main.rs","2s"],column_styles:["ok",null,"dim"],children:[{type:"text",text:"nested untouched"}],expanded:true},
    {id:"pager",type:"chips",chips:[{text:"Prev",disabled:true},{text:"1–6 of 12"},{text:"Next",command:"next"}]}]},
    {type:"text",text:"conversation untouched"}]};
  const writes:{s:string,x:number,y:number,fg:any}[]=[];
  drawValue(a,{drawText(s:string,x:number,y:number,fg:any){writes.push({s,x,y,fg});},fillRect(){}} as any,{x:0,y:0,w:80,h:20},"p",value,false);
  const row=writes.find(w=>w.s.includes("src/main.rs")),header=writes.find(w=>w.s.includes("Message"));
  expect(row).toBeDefined();expect(header).toBeDefined();
  expect(row!.x+row!.s.indexOf("src/main.rs")).toBe(header!.x+header!.s.indexOf("Message"));
  expect(writes.some(w=>w.s==="read"&&w.fg===a.pal.color("ok"))).toBe(true);
  expect(writes.find(w=>w.s.includes("Next"))!.y).toBeGreaterThan(row!.y);
  expect(writes.some(w=>w.s==="nested untouched")).toBe(true);
  expect(writes.some(w=>w.s==="conversation untouched")).toBe(true);
  expect(value.items[0].children![1].text).toBe("fallback row");
});

test("column sorting cycles, keeps fixed rows and subtrees, and ignores absent capability", () => {
  const panel = { columns: [{ label: "Value", sortable: true }], items: [
    { id: "ten", text: "ten", columns: ["10"], expanded: true, children: [{ id: "child", text: "child" }] },
    { id: "header", text: "header", columns: ["Value"], table_header: true },
    { id: "two", text: "two", columns: ["2"] },
    { id: "tie", text: "tie", columns: ["two"], column_sort: [2] },
    { id: "null", text: "null", columns: ["ignored"], column_sort: [null] },
    { id: "missing", text: "missing", columns: [] },
    { id: "pin", text: "pin", columns: ["0"], pin: "bottom" },
  ] };
  const features = [...m.BASE_FEATURES, "columns", "column_sort", "pin"];
  const rows = (by: m.ColumnSort, fs = features) => m.rows(panel, 0, "", {}, fs, {}, null, by);
  const ids = (by: m.ColumnSort, fs = features) => rows(by, fs).map(r => r.id);
  let by = m.nextColumnSort(null, 0);
  expect(ids(by)).toEqual(["two", "header", "tie", "ten", "child", "null", "missing", "pin"]);
  expect(rows(by)[4].parent).toBe(3);
  by = m.nextColumnSort(by, 0);
  expect(ids(by)).toEqual(["ten", "child", "header", "two", "tie", "null", "missing", "pin"]);
  by = m.nextColumnSort(by, 0);
  expect(by).toBeNull();
  expect(ids(by)).toEqual(ids(null));
  expect(ids([0, false], features.filter(f => f !== "column_sort"))).toEqual(ids(null));
  expect(m.nextColumnSort([0, true], 1)).toEqual([1, false]);
});

test("column text keys compare case-insensitively with stable ties", () => {
  const panel = {columns: [{sortable: true}], items: [
    {id: "z", text: "z", columns: ["Zebra"]},
    {id: "a", text: "a", columns: ["alpha"]},
    {id: "a2", text: "a2", columns: ["Alpha"]},
  ]};
  expect(m.rows(panel, 0, "", {}, ["columns", "column_sort"], {}, null, [0, false]).map(r => r.id)).toEqual(["a", "a2", "z"]);
});

test("views", async () => {
  const doc = await fixture("views.json");
  const entries = new Map(Object.entries(doc.entries)), live = new Map(Object.entries(doc.live));
  for (const c of doc.cases) {
    const [shown, chain] = m.shownView(c.view, (v) => m.merged(v, entries, live), (v) => m.renders(v, doc.kinds, m.BASE_FEATURES));
    expect({ shown, chain }, c.name).toEqual(c.expect);
  }
});

test("contributions", async () => {
  for (const c of (await fixture("contributions.json")).cases) {
    const ws = workspace(c.snapshot);
    const menus = Object.fromEntries(Object.entries(c.places).map(([place, ctx]) => [place, ws.menuEntries(place, ctx).map((e) => e.label ?? null)]));
    const cands = ws.keyCandidates(c.ctx);
    const keys = Object.fromEntries([...m.resolve(cands)].map(([k, i]) => [k, cands[i][1].command === "client.none" ? null : cands[i][0]]));
    const gestures = Object.fromEntries(c.gesture_queries.map(([key, place]: [string, string]) => [`${key} ${place}`, ws.gesture(key, place)?.command ?? null]));
    const got: any = { menus, keys, gestures };
    if (c.scoped) got.scoped = c.scoped.map(([k, sc, ctx]: [string, string, any]) => ws.scopedBinding(k, sc, ctx)?.command ?? null);
    expect(got, c.name).toEqual(c.expect);
  }
});

test("recovery", async () => {
  for (const c of (await fixture("recovery.json")).cases) {
    const ws = workspace(c.snapshot);
    const prefix = m.prefixRows(ws, c.ctx).map((r) => ({ key: r.key, label: r.label, command: r.binding.command ?? null, args: r.binding.args ?? null }));
    const chooser = ws.safeMode ? m.safeChooser(ws, new Set(c.selected ?? [])) : null;
    expect({ prefix, safe_mode_chooser: chooser }, c.name).toEqual(c.expect);
  }
});

test("window", async () => {
  for (const c of (await fixture("window.json")).cases) {
    const ws = workspace(c.snapshot), win = new m.Window(), got: any[] = [];
    for (const step of c.steps) {
      let out: any;
      switch (step.do) {
        case "start": out = { settled: win.settle(ws) }; break;
        case "event": ws.apply(step.event); out = { settled: win.settle(ws) }; break;
        case "show": case "client.layout": {
          const [ok, r] = step.do === "show" ? win.show(ws, step.layout) : win.clientLayout(ws, step.args);
          out = ok ? { ok: r } : { error: r };
          break;
        }
        case "reply": { const hinted = m.replyLayout(step.command, step.reply); if (hinted) win.show(ws, hinted); out = { reply_layout: hinted }; break; }
        case "invoke": out = { ctx: win.invocationContext(ws, step.ctx) }; break;
        case "context": out = { context: win.context(ws) }; break;
        case "mark": out = { panel: m.markCurrent(step.panel, win.shown(ws)) }; break;
        default: throw new Error(`unknown step ${step.do}`);
      }
      out.shown = win.shown(ws);
      got.push(out);
    }
    expect(got, c.name).toEqual(c.expect);
  }
});

test("key names follow the spec", () => {
  for (const [raw, want] of [["C-space", "C-Space"], ["Ctrl-Shift-Left", "C-S-Left"], ["C-Q", "C-q"], ["S-a", null], ["Hyper-x", null],
    ["f12", "F12"], ["F13", null], ["C--", "C--"], ["M-x", "M-x"], [" ", "Space"], ["BackTab", "BackTab"]] as [string, string | null][]) {
    expect(m.normalize(raw), raw).toBe(want);
  }
});

test("embedded views are read-only, cycle-bounded and never attach terminals", () => {
  const entries = new Map<string, any>([
    ["view/root", { kind: "panel", items: [{ type: "view", view: "source", readonly: true }] }],
    ["view/source", { kind: "panel", items: [] }],
    ["view/term", { kind: "terminal", resource: "r1" }],
    ["view/odd", { kind: "x.odd", fallback: "plain" }],
    ["view/plain", { kind: "panel", items: [{ text: "via fallback" }] }]]);
  const live = new Map<string, any>([["source", { items: [
    { text: "native", command: "forbidden", args: {}, children: [{ text: "nested", command: "bad" }] },
    { type: "view", view: "root" }, { type: "view", view: "term", text: "no terminals here" }, { type: "view", view: "odd" }] }]]);
  const [panel, deps] = m.compose("root", entries, live, [...m.BASE_FEATURES, "embedded_views"]);
  expect(panel.items[0].text).toBe("native");
  expect(panel.items[0].command).toBeUndefined();
  expect(panel.items[0].children[0].command).toBeUndefined();
  expect(panel.items[1].text).toBe("Referenced panel unavailable or unsupported.");  // the cycle back to root
  expect(panel.items[2].text).toBe("no terminals here");
  expect(panel.items[3].text).toBe("via fallback");
  expect([...deps].sort()).toEqual(["odd", "plain", "root", "source", "term"]);
});

test("tab bar", async () => {
  for (const c of (await fixture("tabbar.json")).cases) expect(m.tabBar(c.setting, c.titles, c.active), c.name).toEqual(c.expect);
});

test("tab strip active window matches shared geometry",async()=>{
  for(const c of (await fixture("tabstrip.json")).cases)expect(m.tabLayout(c.widths,c.active,c.width,c.gap),c.name).toEqual(c.expect);
  for(let n=1;n<20;n++)for(const gap of [0,1])for(let width=1;width<70;width++)for(const active of [0,Math.floor(n/2),n-1]) {
    const widths=Array.from({length:n},(_,i)=>3+(i*7)%29),chips=m.tabLayout(widths,active,width,gap);
    const shown=chips.filter(c=>c.index!==null).map(c=>c.index!);
    expect(shown.includes(active)).toBe(true);
    expect(chips.every(c=>c.width>0&&c.x+c.width<=width)).toBe(true);
    expect(shown.slice(1).every((i,k)=>i===shown[k]+1)).toBe(true);
    expect(chips.slice(1).every((c,k)=>c.x===chips[k].x+chips[k].width+gap)).toBe(true);
  }
});

test("tab strip paints the active recovery tab and exact visible hits at80/40",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const c of (await fixture("tabstrip.json")).cases.filter((c:any)=>c.titles&&c.active===3)) {
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    const root={active:3,tabs:c.titles.map((title:string)=>({title,node:{view:"p"}}))};
    a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);a.ws.versions.set("layout/main",1);
    const writes:{s:string,x:number,y:number}[]=[];
    const buf={drawText(s:string,x:number,y:number){writes.push({s,x,y});},fillRect(){}};
    (screen as any).walk(buf,root,{x:3,y:2,w:c.width,h:8},[],[]);
    expect(writes.some(w=>w.s.includes("Recovered 0₄")),c.name).toBe(true);
    expect(writes.every(w=>w.x>=3&&w.x+Bun.stringWidth(w.s)<=3+c.width),c.name).toBe(true);
    const tabs=(a.hits as any[]).filter(h=>h.tabIndex!==undefined),overflow=(a.hits as any[]).filter(h=>h.tabOverflow);
    expect(tabs.map(h=>h.tabIndex),c.name).toEqual(c.expect.filter((cell:any)=>cell.index!==null).map((cell:any)=>cell.index));
    expect(a.hits.every(h=>h.rect.w>0&&h.rect.x>=3&&h.rect.x+h.rect.w<=3+c.width)).toBe(true);
    for(const cell of c.expect) {
      const hit=cell.index===null?overflow.find(h=>h.rect.x===3+cell.x):tabs.find(h=>h.tabIndex===cell.index);
      expect(hit.rect).toEqual({x:3+cell.x,y:2,w:cell.width,h:1});
    }
    if(c.width===40) {
      const calls:any[]=[];a.peer={call:async(method:string,args:any)=>{calls.push({method,args});return {};}} as any;
      overflow[0].act({button:0} as any);
      expect(a.overlay?.kind).toBe("menu");
      if(a.overlay?.kind==="menu") {
        expect(a.overlay.title).toBe("Tabs");expect(a.overlay.items.length).toBe(5);expect(a.overlay.ctx.tab_path).toEqual([]);
        expect(a.overlay.at).toEqual({x:overflow[0].rect.x,y:3});
        a.activate(a.overlay.items[4],a.overlay.ctx);
        expect(calls[0].method).toBe("workspace.apply");expect(calls[0].args.ops[0].value.active).toBe(4);
      }
    } else expect(overflow).toEqual([]);
  }
});

test("tab strip clips a wide active label and keeps contributed buttons fit-only",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const columns of [1,4,12,40,80])for(const chips of [false,true]) {
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    a.ws.entries.set(m.TABS_ENTRY,{chips});
    a.ws.menuEntries=((where:string)=>where==="tabbar"?[{label:"+",command:"client.none"}]:[]) as any;
    const root={active:1,tabs:[{title:"Before",node:{view:"p"}},{title:"漢字".repeat(80),node:{view:"p"}},{title:"After",node:{view:"p"}}]};
    (screen as any).walk({drawText(){},fillRect(){}},root,{x:5,y:2,w:columns,h:8},[],[]);
    const tabs=(a.hits as any[]).filter(h=>h.tabIndex!==undefined);expect(tabs.map(h=>h.tabIndex)).toEqual([1]);
    expect(a.hits.every(h=>h.rect.w>0&&h.rect.x>=5&&h.rect.x+h.rect.w<=5+columns)).toBe(true);
    expect((a.hits as any[]).some(h=>h.tabbar)).toBe(false);
  }
});

test("nested overflow hits clip with their strip, never the pinned Stack heading",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  const tabs={active:3,tabs:Array.from({length:5},(_,i)=>({title:`Long tab ${i}`,node:{view:"p"}}))};
  const root={presentation:"stack",id:"s",title:"Pinned heading",tabs:[
    {id:"nested",title:"Nested",size:{cells:6},node:tabs},{id:"last",title:"Last",size:{cells:8},node:{view:"p"}}]};
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);
  const buf={drawText(){},fillRect(){},pushScissorRect(){},popScissorRect(){}},draw=()=>{a.hits=[];(screen as any).walk(buf,root,{x:0,y:0,w:40,h:14},[],[]);};
  draw();expect(a.hits.some(h=>h.tabOverflow)).toBe(true);
  a.stacks.get("s")!.state.scroll=3;draw();expect(a.hits.some(h=>h.tabOverflow)).toBe(false);
  a.onMouse({type:"down",button:0,x:5,y:0,modifiers:{}} as any);
  expect(a.overlay?.kind).toBe("menu");if(a.overlay?.kind==="menu")expect(a.overlay.title).toBe("Pinned heading");
});

test("tab marks", async () => {
  for (const c of (await fixture("tabmark.json")).cases) expect(m.tabMark(c.setting, c.now, c.seen, c.reached), c.name).toEqual(c.expect);
});

test("snapshot adoption keeps a covered finish (review P2) and prunes gone resources (P3)", () => {
  const snap = (seq: number, rs: any[]) => ({ epoch: "e", seq, entries: {}, resources: rs });
  const r1 = (state: string) => [{ id: "r1", state: "live", status: { state } }];
  const ws = new m.Workspace(); ws.load(snap(0, r1("working")));
  ws.load(snap(2, r1("done")));
  ws.apply({ epoch: "e", seq: 1, type: "resource", data: r1("done")[0] });
  expect(ws.reached.get("r1")).toBe("done");
  const fresh = new m.Workspace(); fresh.load(snap(5, r1("done")));
  expect(fresh.reached.size).toBe(0);
  ws.load(snap(3, []));
  expect(ws.reached.size).toBe(0);
});

test("tab latches", async () => {
  for (const c of (await fixture("tablatch.json")).cases) {
    const ws = new m.Workspace();
    for (const step of c.steps) { if (step.load) ws.load(step.load); else ws.apply(step.event); }
    expect(Object.fromEntries(ws.reached), c.name).toEqual(c.expect);
  }
});

test("tab finishes", async () => {
  for (const c of (await fixture("tabreached.json")).cases) expect(m.reached(c.old, c.new), c.name).toEqual(c.expect);
});

test("tab states", async () => {
  for (const c of (await fixture("tabstate.json")).cases) expect(m.tabState(c.tab), c.name).toEqual(c.expect);
});

test("command labels preserve unknown and default", () => {
  for (const r of [{}, { argv: null }]) expect(m.commandLabel(r)).toBe("unknown command");
  expect(m.commandLabel({ argv: [] })).toBe("default shell");
  expect(m.commandLabel({ argv: ["/bin/sh", "-l"] })).toBe("/bin/sh");
  expect(m.tabTitle(null, "unknown command", { argv: null, title: "editor" })).toBe("editor");
});

test("tab titles", async () => {
  for (const c of (await fixture("tabtitle.json")).cases) expect(m.tabTitle(c.setting, c.title, c.resource), c.name).toEqual(c.expect);
});

test("markdown", async () => {
  for (const c of (await fixture("markdown.json")).cases) {
    expect(m.markdownLines(c.text, c.width), c.name).toEqual(c.expect);
  }
});

test("markdown paragraph layout uses the painter's presentation width without losing text", () => {
  const pair = "#\ufe0f", source = pair.repeat(3);
  const lines = m.markdownLines(source, 3).map((line) => line.map(([t]) => t).join(""));
  expect(lines).toEqual([pair, pair, pair]);
  const styled = m.markdownLines(`**#**\ufe0f${pair.repeat(2)}`, 3);
  expect(styled.map((line) => line.map(([t]) => t).join(""))).toEqual([pair, pair, pair]);
  expect(styled[0]).toEqual([[pair, "b"]]);
});

test("table grapheme cuts and padding stay within the client's width function", () => {
  for (const cell of ["#\ufe0f".repeat(3), "👩\u200d💻".repeat(3), "漢字漢字", "e\u0301".repeat(4)]) {
    for (let w = 5; w < 15; w++) {
      const lines = m.markdownLines(`| h |\n| --- |\n| ${cell} |`, w);
      const widths = lines.map((line) => m.markdownWidth(line.map(([t]) => t).join("")));
      expect(widths).toEqual([widths[0], widths[0], widths[0]]);
      expect(widths[0]).toBeLessThanOrEqual(w);
      expect(m.markdownWidth(m.markdownFit(cell, 3))).toBeLessThanOrEqual(3);
    }
  }
});

test("composer", async () => {
  for (const c of (await fixture("composer.json")).cases) {
    const comp = new m.Composer(c.row), outcomes: string[] = [];
    let args: any = null;
    for (const key of c.keys as string[]) {
      let outcome: string;
      if (key.startsWith("paste:")) outcome = comp.editor.insert(key.slice(6));
      else if (key.startsWith("set:")) { const [k, v] = key.slice(4).split("="); comp.values[k] = v; outcome = "edit"; }
      else outcome = comp.editor.key(key);
      if (outcome === "submit") args = comp.submitArgs(c.row);
      outcomes.push(outcome);
    }
    expect({ outcomes, text: comp.editor.string(), cursor: comp.editor.cursor, args }, c.name).toEqual(c.expect);
  }
});

test("composer history shared fixture", async () => {
  for(const c of (await fixture("composer.json")).history_cases) {
    const comp=new m.Composer(c.row);
    for(const text of c.history)comp.recordSubmission(text);
    if(c.oversize_history)comp.recordSubmission("x".repeat(c.oversize_history));
    const outcomes=c.keys.map((key:string)=>key==="previous"?comp.navigateHistory(-1):key==="next"?comp.navigateHistory(1):key.startsWith("paste:")?comp.insert(key.slice(6)):comp.key(key));
    expect({text:comp.editor.string(),cursor:comp.editor.cursor,...(c.expect.outcomes?{outcomes}:{})},c.name).toEqual(c.expect);
  }
});

test("composer history matches Pi and stays draft-only", () => {
  const c = new m.Composer({prefill:" draft ",clear_on_submit:true});
  c.recordSubmission(" first "); c.recordSubmission("first"); c.recordSubmission("second\nline");
  c.key("Up"); expect(c.editor.string()).toBe(" draft "); expect(c.editor.cursor).toBe(0);
  c.key("Up"); expect(c.editor.string()).toBe("second\nline"); expect(c.editor.cursor).toBe(0);
  c.key("Up"); expect(c.editor.string()).toBe("first");
  c.key("Down"); expect(c.editor.string()).toBe("second\nline"); expect(c.editor.cursor).toBe(11);
  c.key("Down"); expect(c.editor.string()).toBe(" draft "); expect(c.editor.cursor).toBe(0);
  c.navigateHistory(-1); c.insert("edited "); c.navigateHistory(1);
  expect(c.editor.string()).toBe("edited second\nline");
  c.navigateHistory(-1); expect(c.editor.string()).toBe("second\nline");
  expect(c.recoveries).toEqual([]); expect(c.sending).toBeNull();
  c.editor.maxBytes=1; expect(c.navigateHistory(-1)).toBe("refused");
  expect(c.editor.string()).toBe("second\nline");
});

test("composer layout uses shared visual rows, scalar click offsets and visual arrows", async () => {
  for (const c of (await fixture("composer.json")).layout_cases) {
    const e = new m.Editor(c.text); e.cursor = c.cursor;
    const outcomes = (c.keys ?? []).map((k: string) => e.keyWrapped(k, c.width));
    const layout = e.layout(c.width);
    expect({ rows: layout.rows, cursor: layout.cursor, offset: e.cursor, outcomes,
      clicks: (c.clicks ?? []).map(([r, col]: number[]) => layout.offset(r, col)), first: layout.firstVisible(c.height ?? 3) }, c.name).toEqual(c.expect);
  }
});

// Exercise real drawRow and Palette without installing/starting the optional native renderer.
// Opaque stand-in colours/bits check symbolic palette roles and attribute forwarding only.
const attributes = { NONE: 0, BOLD: 1, INVERSE: 2, UNDERLINE: 4, ITALIC: 8 };
function mockRenderer() {
  mock.module("@opentui/core", () => ({
    Renderable: class {}, EmbeddedTerminalRenderable: class {}, TextAttributes: attributes,
    BorderChars:{single:{bottomLeft:"└",bottomRight:"┘"}},

    RGBA: {
      fromIndex: (n: number) => `index:${n}`, fromHex: (s: string) => `hex:${s}`,
      defaultForeground: () => "foreground", defaultBackground: () => "background",
    },
  }));
}

test("OpenTUI hello binds owner or configured principal before sends", async () => {
  mockRenderer();
  const {App,Screen,PROFILES,FEATURES} = await import("./app"), {Peer} = await import("./rpc");
  const connect = Peer.connect, original = process.env.VQRO_PRINCIPAL;
  try {
    for (const principal of [undefined, "undeclared", "p:operator", ""]) {
      if (principal === undefined) delete process.env.VQRO_PRINCIPAL;
      else process.env.VQRO_PRINCIPAL = principal;
      const calls:any[]=[];
      Peer.connect = async () => ({call: async (method:string, params:any) => {
        calls.push({method,params});
        return method === "hello" ? {actual_author:"client:fixture",owner_unset:true,owner_notice:"Bootstrap owner, then reconnect."} : {};
      }}) as any;
      const screen=new Screen({} as any,{}), a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
      a.resync=async()=>{};
      await a.start();
      await a.peer.call("command.invoke",{command:"agents.send",args:{text:"owner input"}});
      expect(calls[0]).toEqual({method:"hello",params:{client:"opentui",version:"0.1.0",profiles:PROFILES,features:FEATURES,identity:principal !== undefined && principal !== "undeclared" ? {kind:"principal",principal} : {kind:"owner"}}});
      expect(calls[1].method).toBe("command.invoke");
      expect(a.actualAuthor).toBe("client:fixture");
      expect(a.message).toBe("Bootstrap owner, then reconnect.");
      // Snapshot refreshes and safe mode cannot retag the hello or hide owner recovery.
      a.ws.load({epoch:"boot",seq:1,entries:{}});a.ws.safeMode=true;a.message="another message";
      const drawn:string[]=[];
      (screen as any).status({fillRect(){},drawText:(s:string)=>drawn.push(s)} as any,{x:0,y:0,w:160,h:1});
      expect(drawn.join(" ")).toContain("OWNER UNSET: bootstrap + reconnect");
      expect(calls.filter(c=>c.method==="hello")).toHaveLength(1);
      // Only a fresh hello can clear the unresolved-owner warning.
      Peer.connect=async()=>({call:async()=>({actual_author:"client:reconnected",owner_unset:false})}) as any;
      await a.start();
      expect(a.ownerUnset).toBe(false);
      expect(a.actualAuthor).toBe("client:reconnected");
    }
  } finally {
    Peer.connect=connect;
    if(original===undefined)delete process.env.VQRO_PRINCIPAL;else process.env.VQRO_PRINCIPAL=original;
  }
});

test("shipped Status prefix binding dispatches on the focused panel and leaves Enter alone",async()=>{
  mockRenderer();const {App,Screen}=await import("./app"),f=await fixture("problems-binding.json");
  for(const count of [0,1,2]){
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    const items:any[]=[{id:"ordinary",text:"Ordinary action",command:"client.palette"}];
    for(let n=0;n<count;n++)items.push({id:`condition${n}`,display_hint:"status",text:"Tests unavailable",command:"client.prefix"});
    items.push({id:"draft",type:"composer",command:"send",prefill:"retained draft"});
    a.ws.entries.set("extension/keys",{enabled:true});a.ws.entries.set("binding/keys.problems",f.binding);a.ws.entries.set("view/p",{kind:"panel",items});
    const leaf={view:"p",rect:{x:0,y:0,w:80,h:18},inner:{x:1,y:1,w:78,h:16},path:[]};a.leaves=[leaf];
    (screen as any).pane({drawText(){},fillRect(){}},leaf,0);const st=a.state("p");st.editing="draft";
    a.onKey({name:"g",sequence:"\u0007",ctrl:true} as any);
    expect(a.prefixRows().some(r=>r.label==="Status"&&r.key==="B")).toBe(true);
    a.onKey({name:"b",sequence:"B",shift:true} as any);
    expect(a.overlay?.kind??null).toBe(count===0?null:count===1?"prefix":"popup");
    a.overlay={kind:"prefix",sel:a.prefixRows().findIndex(r=>r.label==="Status")};a.onKey({name:"return",sequence:"\r"} as any);
    expect((a.overlay as {kind:string}|null)?.kind??null).toBe(count===0?null:count===1?"prefix":"popup");
    expect(st.composers.get("draft")!.editor.string()).toBe("retained draft");
    a.overlay=null;st.editing=null;st.sel=0;a.onKey({name:"return",sequence:"\r"} as any);expect((a.overlay as {kind:string}|null)?.kind).toBe("palette");
  }
  const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  a.ws.entries.set("view/t",{kind:"terminal"});a.leaves=[{view:"t",rect:{x:0,y:0,w:80,h:18},inner:{x:1,y:1,w:78,h:16},path:[]}];
  a.clientCommand("client.panel",{action:"status"},{});expect(a.overlay).toBeNull();
});

test("status contract renderer and action use resolved client features",async()=>{
  mockRenderer();const {App,Screen}=await import("./app"),f=await fixture("status-fallbacks.json");
  const cases=[...f.cases,{name:"client-specific stand-in",panel:{items:[{id:"hidden",display_hint:"status",text:"Not shown",command:"client.palette",requires_absent:["layout_stack@1"]}]},lifted:[],inline:[],actions:[]}];
  for(const c of cases)for(const w of [24,80]){
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    a.ws.entries.set("view/p",{kind:"panel",...c.panel});const leaf:any={view:"p",rect:{x:0,y:0,w,h:12},inner:{x:1,y:1,w:w-2,h:10},path:[]};a.leaves=[leaf];
    const calls:any[]=[];a.run=(...args:any[])=>{calls.push(args);return Promise.resolve(true);};
    (screen as any).pane({drawText(){},fillRect(){}},leaf,0);
    const lifted=c.lifted.length>0&&w===80;
    expect(leaf.statusLifted,c.name).toBe(lifted);
    expect(a.listed.get("p")!.rows.length,c.name).toBe(c.inline.length+(lifted?0:c.lifted.length));
    if(lifted){a.statusAction("p","p",{panel:"p",panel_view:"p"});expect(calls[0]?.[0]).toBe(c.actions[0]);}
  }
});

test("status contract intermediate frame and Stack widths never lift a clipped condition",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const stacked of [false,true])for(const w of [24,40]){
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;Object.assign(screen,{width:w,height:16});
    a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",stacked?{presentation:"stack",id:"s",tabs:[{id:"a",title:"Agent",size:{cells:6},node:{view:"p"}}]}:{view:"p"});
    a.ws.entries.set("view/p",{kind:"panel",items:[{id:"condition",display_hint:"status",text:"Lengthy condition",short:"Long condition",style:"warn",command:"fixture.open"}]});
    try{(screen as any).renderSelf({drawText(){},fillRect(){}});const key=a.keyOf(a.leaves[0]);expect(a.listed.get(key)!.rows.some(r=>r.id==="condition")).toBe(w===24);}finally{a.spinner.finish();}
  }
});

test("inline status keyboard projection matches the painted popup and narrow rows",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const popup of [false,true]){
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    a.ws.entries.set("view/p",{kind:"panel",items:[{id:"condition",display_hint:"status",text:"Tests unavailable",style:"warn",command:"fixture.open"},{id:"other",text:"Other action",command:"fixture.other"}]});
    const calls:any[]=[];a.run=(...args:any[])=>{calls.push(args);return Promise.resolve(true);};
    const key=popup?"@popup":"p";
    if(popup){a.overlay={kind:"popup",view:"p",width:40,ctx:{}};(screen as any).overlays({drawText(){},fillRect(){}},80,24);}
    else{const leaf={view:"p",rect:{x:0,y:0,w:12,h:12},inner:{x:1,y:1,w:10,h:10},path:[]};a.leaves=[leaf];(screen as any).pane({drawText(){},fillRect(){}},leaf,0);}
    expect(a.listed.get(key)!.rows[a.state(key).sel].id).toBe("condition");
    a.panelKey(key,"p","Enter",{panel:key,panel_view:"p"});expect(calls[0]?.[0]).toBe("fixture.open");
  }
});

test("status projection stays on the last paint across resize and fences effects until repaint",async()=>{
  mockRenderer();const {App,Screen,FEATURES}=await import("./app");
  for(const before of [12,80]){
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    a.ws.entries.set("view/p",{kind:"panel",items:[{id:"condition",display_hint:"status",text:"Tests unavailable",command:"fixture.open"},{id:"other",text:"Other action",command:"fixture.other"}]});
    const calls:any[]=[];a.run=(...args:any[])=>{calls.push(args);return Promise.resolve(true);};
    const paint=(w:number)=>{const leaf={view:"p",rect:{x:0,y:0,w,h:12},inner:{x:1,y:1,w:w-2,h:10},path:[]};a.leaves=[leaf];a.hits=[];(screen as any).pane({drawText(){},fillRect(){}},leaf,0);};
    paint(before);const st=a.state("p"),selected=a.listed.get("p")!.rows[st.sel].id;
    a.invalidateInput();
    expect(m.rows(a.effectiveValue("p","p"),0,"",{},FEATURES)[st.sel].id).toBe(selected);
    a.panelKey("p","p","Enter",{});expect(calls).toEqual([]);
    const after=before===12?80:12;paint(after);
    expect(a.listed.get("p")!.rows[a.state("p").sel].id).toBe(after===12?"condition":"other");
    a.panelKey("p","p","Enter",{});expect(calls[0]?.[0]).toBe(after===12?"fixture.open":"fixture.other");
  }
});

test("zoomed title offers Unzoom and Esc back at 40 and 80 columns", async () => {
  mockRenderer();const {App,Screen}=await import("./app");
  const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  a.ws.entries.set("view/p",{kind:"panel",title:"Pi",items:[{text:"Hello"}]});a.zoomed="p";
  for(const w of [20,40,80]){
    const leaf={view:"p",rect:{x:0,y:0,w,h:12},inner:{x:1,y:1,w:w-2,h:10},path:[]};a.leaves=[leaf];a.hits=[];
    const drawn:any[]=[];(screen as any).pane({drawText:(s:string,x:number,y:number)=>drawn.push({s,x,y}),fillRect(){}} as any,leaf,0);
    expect(drawn.some(d=>d.y===0&&d.s.includes("[Unzoom]"))).toBe(true);
    expect(drawn.some(d=>d.y===0&&d.s.includes("Esc back"))).toBe(w>=30);
    const control=drawn.find(d=>d.y===0&&d.s.includes("[Unzoom]"));
    a.onMouse({type:"down",button:0,x:control.x,y:control.y,modifiers:{},preventDefault(){}} as any);
    expect(a.zoomed).toBeNull();a.zoomed="p";
  }
  a.onKey({name:"escape"} as any);expect(a.zoomed).toBeNull();
});

test("status chip top-border button uses click and pane-scoped keyboard and Esc", async () => {
  mockRenderer();const {App,Screen,FEATURES}=await import("./app");
  const f=await fixture("status-chip.json");
  const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  a.ws.entries.set("view/p",{...f.panel,kind:"panel",title_right:"● idle"});
  expect(FEATURES).toContain("status_chip@1");
  const leaf={view:"p",rect:{x:0,y:0,w:40,h:12},inner:{x:1,y:1,w:38,h:10},path:[]};a.leaves=[leaf];
  const drawn:any[]=[];(screen as any).pane({drawText:(s:string,x:number,y:number)=>drawn.push({s,x,y}),fillRect(){}} as any,leaf,0);
  const chip=drawn.find(d=>d.y===0&&d.s.includes("[✗ Send failed +2]"));expect(chip).toBeDefined();
  const hit=a.hits.find(h=>h.rect.y===0&&h.rect.x===chip.x);expect(hit).toBeDefined();hit!.act({type:"down",button:0} as any);
  expect(a.overlay?.kind).toBe("popup");a.onKey({name:"escape"} as any);expect(a.overlay).toBeNull();
  a.ws.entries.set("binding/status",{scope:"pane",key:"Enter",command:"client.panel",args:{action:"status"}});
  a.onKey({name:"return"} as any);expect(a.overlay?.kind).toBe("popup");
  a.overlay=null;a.ws.entries.set("view/p",{kind:"panel",items:[{display_hint:"status",text:"One",command:"client.panel",args:{action:"last"}},{text:"a"},{text:"b"}]});
  a.clientCommand("client.panel",{action:"status"},{panel:"p",panel_view:"p"});expect(a.state("p").sel).toBe(1);expect(a.overlay).toBeNull();
});

// Ledger/identity unit cases do not run a renderer loop. Give each deliberate submission a real, fully
// painted large viewport; do not mock the guard. O1 and the native harness test unsafe/clipped frames directly.
function paintComposerViewport(a:any,Screen:any,key="p") {
  const view=a.viewForKey(key),leaf={view,rect:{x:0,y:0,w:100,h:30},inner:{x:1,y:1,w:98,h:28},path:[]};
  a.leaves=[leaf];a.rowSurfaces.clear();a.paintedPanels.clear();a.paintedLeaves.clear();
  const screen=new Screen({},{});screen.app=a;screen.pane({drawText(){},fillRect(){}},leaf,0);
}
function paintStackComposerViewport(a:any,Screen:any) {
  const root={presentation:"stack",id:"guard",title:"Guard",tabs:[{id:"entry",title:"Target",size:{cells:28},node:{view:"p"}}]};
  a.ws.entries.set("workspace/active",{layout:"guard-test"});a.ws.entries.set("layout/guard-test",root);
  const screen=new Screen({},{});screen.app=a;const buf={drawText(){},fillRect(){}},leaves:any[]=[];screen.walk(buf,root,{x:0,y:0,w:100,h:32},[],leaves);a.leaves=leaves;
  a.rowSurfaces.clear();a.paintedPanels.clear();a.paintedLeaves.clear();screen.pane(buf,leaves[0],0);return a.keyOf(leaves[0]);
}
function withComposerViewport(a:any,Screen:any) {
  const submit=a.sendComposer.bind(a);
  a.sendComposer=(key:any,row:any,composer:any,ctx:any)=>{paintComposerViewport(a,Screen,key.replace(/#detail$/,""));submit(key,row,composer,ctx);};
}

test("nested ended terminal badge survives default sidebar width and current gutter", async () => {
  mockRenderer(); const {App,drawRow}=await import("./app");
  const a=new App({requestRender(){}} as any,{} as any,"unused");
  const value={items:[{text:"Workspace",expanded:true,children:[{text:"Tab",expanded:true,children:[
    {text:"terminal-with-a-long-name",icon:{name:"terminal",text:"›"},current_when:{layout:"main"},badges:[{text:"ended",style:"dim",priority:"status"}]}
  ]}]}]};
  const row=m.rows(m.markCurrent(value,"main"))[2];
  for(const [glyph,fallback] of [[undefined,"!"],["?","?"],["!!","!"]]) for(const w of [28,14]) {
    a.ws.entries.set("doc/settings/icons",{glyphs:glyph?{blocked:glyph}:{}});
    const writes:{s:string,x:number,y:number}[]=[];
    const buf={drawText(s:string,x:number,y:number){writes.push({s,x,y});},fillRect(){}};
    drawRow(a,buf as any,{x:0,y:0,w,h:1},row,false,0,()=>{});
    if(w===28) expect(writes.some(v=>v.s.includes("ended"))).toBe(true);
    else expect(writes.some(v=>v.s===fallback)).toBe(true);
    expect(writes.every(v=>v.x>=0&&v.x+Bun.stringWidth(v.s)<=w)).toBe(true);
  }
});

test("badge priority is explicit and status precedes informational badges", async () => {
  mockRenderer();const {App,drawRow}=await import("./app");
  const a=new App({requestRender(){}} as any,{} as any,"unused");
  const paint=(priority:unknown,w:number)=>{
    const item={text:"terminal-with-a-long-name",badges:[{text:"ended",style:"dim",priority},{text:"23 working",style:"info"}]};
    const writes:{s:string,x:number}[]=[];
    const buf={drawText(s:string,x:number){writes.push({s,x});},fillRect(){}};
    drawRow(a,buf as any,{x:0,y:0,w,h:1},m.rows({items:[item]})[0],false,0,()=>{});
    return writes;
  };
  const legacy=paint(undefined,19);
  expect(paint("future",19)).toEqual(legacy);
  expect(legacy.some(v=>v.s.includes("ended"))).toBe(false);
  const status=paint("status",19);
  expect(status.some(v=>v.s.includes("ended"))).toBe(true);
  expect(status.some(v=>v.s.includes("working"))).toBe(false);
  const wide=paint("status",80);
  expect(wide.find(v=>v.s.includes("ended"))!.x).toBeLessThan(wide.find(v=>v.s.includes("working"))!.x);
});

test("constrained badge rows reserve the final badge before long warning prefixes", async () => {
  mockRenderer();const {App,drawRow}=await import("./app");
  const a=new App({requestRender(){}} as any,{} as any,"unused");
  for(const w of [12,24,36]) for(const warning of ["needs "+"dependency".repeat(20),"needs x"]) {
    const item={text:"terminal-agents",badges:[{text:warning,style:"warn"},{text:"running",style:"ok"}]};
    const row=m.rows({items:[item]})[0], writes:{s:string,x:number,y:number}[]=[];
    const buf={drawText(s:string,x:number,y:number){writes.push({s,x,y});},fillRect(){}};
    drawRow(a,buf as any,{x:0,y:0,w,h:1},row,false,0,()=>{});
    const status=writes.find(w=>w.s===" running ");
    expect(status).toBeDefined();expect(status!.x+Bun.stringWidth(status!.s)).toBe(w);
    expect(writes.every(v=>v.x>=0&&v.x+Bun.stringWidth(v.s)<=w)).toBe(true);
  }
});

test("declared sort default initializes once per shown page without resetting Given", async () => {
  mockRenderer();const {App,drawValue}=await import("./app");
  const a=new App({requestRender(){}} as any,{} as any,"unused");
  const value={kind:"panel",pages:[{title:"One",sorts:[{key:"a",default:"future"},{key:"b",default:true},{key:"c",default:true}],items:[]},
    {title:"Two",sorts:[{key:"a",default:true}],items:[]}]};
  a.ws.entries.set("view/test",value);
  const buf={drawText(){},fillRect(){}},draw=()=>drawValue(a,buf as any,{x:0,y:0,w:80,h:24},"test",value,true);
  draw();expect(a.state("test").sort).toBe(1);
  a.clientCommand("client.panel",{action:"sort"},{panel:"test",panel_view:"test"});
  draw();expect(a.state("test").sort).toBe(null);
  a.state("test").page=1;draw();expect(a.state("test").sort).toBe(0);
});

test("compact renderer keeps tabs above header, wraps controls, paints detail badge and no footer", async () => {
  mockRenderer();
  const { App, drawValue } = await import("./app");
  const value={pages:[{title:"Extensions",compact_header:{title:"Catalogue"},compact_facets:true,list_footer:false,
    list_detail:{requires:["list_detail"]},facets:[{key:"show",label:"Show"},{key:"kind",label:"Kind"},{key:"category",label:"Category"}],sorts:[{key:"name",label:"Name ↑"}],
    items:[{id:"a",text:"alpha",facets:{show:"On",kind:"runtime",category:"Agents"},detail_panel:{title:"alpha",title_right:"running",title_right_style:"ok",items:[{text:"purpose"}]}}]},
    {title:"Interface",items:[{text:"plain"}]}]};
  for(const w of [80,184]) {
    const a=new App({requestRender(){}} as any,{} as any,"unused");
    const writes:{s:string,x:number,y:number}[]=[];
    const buf={drawText(s:string,x:number,y:number){writes.push({s,x,y});},fillRect(){}};
    drawValue(a,buf as any,{x:0,y:0,w,h:24},"p",value,true);
    expect(writes.some(v=>v.y===0&&v.s.includes("Extensions"))).toBe(true);
    expect(writes.some(v=>v.y===2&&v.s==="Catalogue")).toBe(true);
    expect(writes.some(v=>v.y===2&&v.s.includes("Search /"))).toBe(true);
    expect(writes.some(v=>v.y===(w<96?4:3)&&v.s.includes("Category: All ▾"))).toBe(true);
    expect(writes.some(v=>v.s==="running")).toBe(true);
    expect(writes.some(v=>v.s.includes("Tab: details"))).toBe(false);
    expect(writes.filter(v=>v.y===2&&v.s==="1").length).toBe(1);
  }
});

test("compact popup f reaches each facet without new shortcuts", async () => {
  mockRenderer();
  const {App}=await import("./app");
  const a=new App({requestRender(){}} as any,{} as any,"unused");
  a.ws.entries.set("view/test",{kind:"panel",compact_facets:true,facets:[{key:"show",label:"Show"},{key:"kind",label:"Kind"},{key:"category",label:"Category"}],
    sorts:[{key:"name",label:"Name ↑"}],items:[{id:"b",text:"beta",facets:{show:"On",kind:"runtime",category:"Agents"},sort:{name:"beta"}},
      {id:"a",text:"alpha",facets:{show:"Off",kind:"runtime",category:"Agents"},sort:{name:"alpha"}}]});
  const ctx={panel:"@popup",panel_view:"test"};a.overlay={kind:"popup",view:"test",width:80,ctx};
  a.panelKey("@popup","test","f",ctx);
  // Methods can replace the overlay; discard the assignment's stale control-flow narrowing.
  const chooser=a.overlay as InstanceType<typeof App>["overlay"];
  expect(chooser?.kind).toBe("menu");if(chooser?.kind!=="menu") throw Error("missing chooser");
  expect(chooser.items.map(it=>it.label)).toEqual(["Show: All ▾","Kind: All ▾","Category: All ▾"]);
  const entry=chooser.items[2], context=chooser.ctx;a.closeOverlay();a.clientCommand(entry.command,entry.args,context);
  const categories=a.overlay as InstanceType<typeof App>["overlay"];
  if(categories?.kind!=="menu") throw Error("missing Category menu");
  expect(categories.items.map(it=>it.label)).toEqual(["All","Agents"]);
  const pick=categories.items[1];a.closeOverlay();a.clientCommand(pick.command,pick.args,context);
  expect(a.state("@popup").facets.category).toBe("Agents");
  a.panelKey("@popup","test","s",ctx);expect(a.state("@popup").sel).toBe(1);
});

test("Stack renders real simultaneous child viewports and title-only collapse", async () => {
  mockRenderer();
  const {App,Screen}=await import("./app"); const screen=new Screen({} as any,{});
  const app=new App({requestRender(){}} as any,screen,"unused");screen.app=app;
  app.ws.entries.set("workspace/active",{layout:"main"});
  const root={presentation:"stack",id:"helpers",title:"Helpers",tabs:[
    {id:"a",title:"Shell",size:{cells:4},node:{view:"term"}},
    {id:"b",title:"Agent",size:{cells:6},node:{view:"agent"}},
    {id:"c",title:"Settings",expanded:false,node:{view:"settings"}}]};
  app.ws.entries.set("layout/main",root);
  const writes:any[]=[],out:any[]=[];const buf={drawText(s:string,x:number,y:number){writes.push({s,x,y});},fillRect(){}};
  (screen as any).walk(buf,root,{x:0,y:0,w:40,h:25},[],out);
  expect(out.filter(l=>l.inner.h>0).map(l=>[l.view,l.inner.y,l.inner.h])).toEqual([["term",2,4],["agent",9,6]]);
  expect(writes.find(w=>w.s==="└")?.y).toBe(6);
  expect(writes.some(w=>w.s.includes("Settings"))).toBe(true);
  expect(writes.some(w=>w.s.includes("─"))).toBe(false);
});

test("Stack occurrence drafts survive collapse/reorder and retire only on declared removal",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{});
  const a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  a.ws.entries.set("workspace/active",{layout:"main"});
  const child=(id:string)=>({id,title:id,size:{cells:8},node:{view:"shared"}});
  let root={presentation:"stack",id:"leaf",title:"Helpers",tabs:[child("leaf"),child("b")]};
  a.ws.entries.set("view/shared",{kind:"panel",items:[{id:"draft",type:"composer",command:"send",autofocus:true,pin:"bottom"}]});
  const buf={drawText(){},fillRect(){}},draw=()=>{a.ws.entries.set("layout/main",root);const out:any[]=[];(screen as any).walk(buf,root,{x:0,y:0,w:40,h:24},[],out);a.leaves=out;};
  draw();const first=a.keyOf(a.leaves[0]),second=a.keyOf(a.leaves[1]);expect(first).not.toBe(second);
  a.composerCommand({panel:first,row:"draft",action:"focus"},{});a.state(first).composers.get("draft")!.editor.insert("first draft");
  a.composerCommand({panel:second,row:"draft",action:"focus"},{});a.state(second).composers.get("draft")!.editor.insert("second draft");
  a.composerCommand({panel:"shared",action:"focus"},{});expect(a.overlay?.kind).toBe("menu");a.overlay=null;
  a.clientCommand("client.stack",{action:"collapse",stack_id:"leaf",entry_id:"leaf"},{});draw();
  expect(a.leaves[0].inner.h).toBe(0);expect(a.reconcileComposers()).toBe(null);
  expect(a.state(first).composers.get("draft")!.editor.string()).toBe("first draft");
  root={...root,tabs:[root.tabs[1],root.tabs[0]]};draw();
  expect(a.keyOf(a.leaves[1])).toBe(first);expect(a.declaredOccurrenceView(first)).toBe("shared");
  root={...root,tabs:[root.tabs[0]]};a.ws.entries.set("layout/main",root);a.reconcileStackDeclarations();
  expect(a.reconcileComposers()).toContain("draft");expect(a.pstate.has(first)).toBe(false);
  expect(a.state(second).composers.get("draft")!.editor.string()).toBe("second draft");
});

test("Stack whole-row hover/drag preview cancels or makes one version-fenced body write",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{});
  const a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.versions.set("layout/main",9);
  const root={presentation:"stack",id:"s",title:"Stack",future:"keep",tabs:[{id:"a",title:"A",size:{cells:8},min_rows:4,node:{view:"p"},future:123}]};
  a.ws.entries.set("layout/main",root);a.ws.entries.set("view/p",{kind:"panel",items:[]});
  const writes:any[]=[],calls:any[]=[],buf={drawText(s:string,x:number,y:number,fg:any){writes.push({s,x,y,fg});},fillRect(){}};
  a.peer={call:async(method:string,args:any)=>{calls.push([method,args]);return {};}} as any;
  const draw=()=>{a.stackHandles=[];a.hits=[];writes.length=0;const out:any[]=[];(screen as any).walk(buf,root,{x:0,y:0,w:40,h:24},[],out);a.leaves=out;};
  const mouse=(type:string,y:number)=>a.onMouse({type,button:0,x:20,y,modifiers:{}} as any);
  draw();const y=a.stackHandles[0].rect.y;
  mouse("move",y);draw();expect(writes.some(w=>w.s==="drag to resize")).toBe(true);expect(calls.length).toBe(0);
  mouse("move",y-1);draw();expect(writes.some(w=>w.s==="drag to resize")).toBe(false);
  mouse("down",y);mouse("drag",y+4);draw();expect(a.stackDrag?.preview).toBe(12);expect(calls.length).toBe(0);
  a.onKey({name:"escape",sequence:"\u001b",ctrl:false,meta:false,shift:false} as any);expect(a.stackDrag).toBe(null);expect(calls.length).toBe(0);
  draw();mouse("down",y);mouse("drag",y+3);await a.finishStackResize();
  expect(calls.length).toBe(1);expect(calls[0][0]).toBe("workspace.apply");
  expect(calls[0][1].ops[0].expect).toBe(9);expect(calls[0][1].ops[0].value.tabs[0].size).toEqual({cells:11});
  expect(calls[0][1].ops[0].value.tabs[0].future).toBe(123);expect(root.tabs[0].size.cells).toBe(8);
  draw();mouse("down",y);mouse("drag",y+2);a.peer={call:async()=>{calls.push("refused");throw Error("conflict");}} as any;
  await a.finishStackResize();expect(calls.length).toBe(2);expect(a.message).toContain("not retried");
});

test("compact tails fit rendered lines locally while ordinary source scrolling remains available",async()=>{
  mockRenderer();const {App,drawValue}=await import("./app");const a=new App({requestRender(){}} as any,{} as any,"unused");
  const value={adaptive:{below_rows:30,tail_rows:3,tail_group:"out"},items:[{id:"output",type:"text",wrap:true,group:"out",text:"one\ntwo\nthree\nfour\nfive\nsix"},{id:"warning",type:"text",text:"Warning retained",style:"warn",essential:true}]};
  const writes:string[]=[],buf={drawText(s:string){writes.push(s);},fillRect(){}};
  const draw=()=>{writes.length=0;drawValue(a,buf as any,{x:0,y:0,w:40,h:20},"p",value,false);};
  draw();expect(writes).toContain("four");expect(writes).toContain("six");expect(writes).not.toContain("one");expect(writes).toContain("Warning retained");
  a.state("p").tailOffset=3;a.state("p").manual=true;draw();expect(writes).toContain("one");expect(writes).toContain("three");expect(writes).not.toContain("six");
  expect(value.items[0].text).toBe("one\ntwo\nthree\nfour\nfive\nsix");
});

test("agent title_right colours only the same dot in a Stack title",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  a.ws.entries.set("view/p",{kind:"panel",title_right:"● requires action",title_right_style:"warn",items:[]});
  const root={presentation:"stack",id:"s",title:"Helpers",tabs:[{id:"a",title:"plain-name",expanded:false,node:{view:"p"}}]};
  const writes:any[]=[],buf={drawText(s:string,x:number,y:number,fg:any,bg:any,attr:number){writes.push({s,x,y,fg,bg,attr});},fillRect(){}};
  (screen as any).walk(buf,root,{x:0,y:0,w:48,h:12},[],[]);
  expect(writes.find(w=>w.s==="●")?.fg).toEqual(a.pal.color("warn"));
  expect(writes.find(w=>w.s==="plain-name")?.fg).toEqual(a.pal.color("text"));
  const status=writes.find(w=>w.s.includes("requires action"));expect(status.fg).toEqual(a.pal.color("dim"));expect(status.bg).toBeUndefined();
});

test("qualified occurrence selectors route focus/zoom and profile settings without a first-view guess",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  const f=(await fixture("stack.json")).presentation;
  const container=(id:string,key:string)=>({presentation:"stack",id,title:id,profiles:{example:key},tabs:[{id:"same",title:"entry-name",size:{cells:20},node:{view:"shared"}}]});
  const root={split:"h",children:[container("a","doc/profile/a"),container("b","doc/profile/b")]};
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);a.ws.entries.set("view/shared",{kind:"panel",...f.panel});
  for(const [key,value] of Object.entries(f.records))a.ws.entries.set(key,value);
  const out:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,root,{x:0,y:0,w:160,h:26},[],out);a.leaves=out;
  const selector={entries:[{stack_id:"b",stack_entry_id:"same"}],view:"shared"};
  expect(a.ctxLeaf(1).occurrence).toEqual(selector);expect(a.stackContext("a").occurrence).toBe(null);
  expect(a.stackContext("a","same").occurrence.entries[0].stack_id).toBe("a");
  expect(a.effectiveValue(a.keyOf(out[0]),"shared").items.map((r:any)=>r.text)).toContain("Full tool output");
  expect(a.effectiveValue(a.keyOf(out[1]),"shared").items.map((r:any)=>r.text)).toContain("Tool summary");
  a.clientCommand("client.focus",{occurrence:selector},{});expect(a.focus).toBe(1);
  a.clientCommand("client.zoom",{occurrence:selector},{});expect(a.zoomed).toBe(a.keyOf(out[1]));
  a.zoomed=null;a.clientCommand("client.focus",{view:"shared"},{});expect(a.overlay?.kind).toBe("menu");a.overlay=null;
  a.peer={call:async()=>({client:{focus:{occurrence:selector}}})} as any;await a.run("focus.same",{},{});
  a.leaves.reverse();a.settleFocus();expect(a.focus).toBe(0);expect(a.leaves[a.focus].stackId).toBe("b");
});

test("numeric fold keeps retained text/message content and only hint clicks toggle",async()=>{
  mockRenderer();const {App,Screen,drawValue}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  const value={items:[{id:"t",type:"text",wrap:true,fold:1,text:"one\ntwo\nthree"},{id:"m",type:"message",look:"plain",title:"Sender",body:"alpha\nbeta\ngamma",fold:1}]};
  a.ws.entries.set("view/p",{kind:"panel",...value});const writes:string[]=[],buf={drawText(s:string){writes.push(s);},fillRect(){}};
  const draw=()=>{writes.length=0;drawValue(a,buf as any,{x:0,y:0,w:40,h:20},"p",value,true);};
  draw();expect(writes).toContain("one");expect(writes).not.toContain("two");expect(writes.filter(s=>s==="▸ 2 more lines").length).toBe(2);
  const body=a.listed.get("p")!.hits.find(h=>h.i===0&&!h.foldToggle)!;
  (screen as any).click("p","p",{button:0,x:body.x,y:body.y},{});expect(a.state("p").open.t).toBeUndefined();
  const hint=a.listed.get("p")!.hits.find(h=>h.i===0&&h.foldToggle)!;
  (screen as any).click("p","p",{button:0,x:hint.x,y:hint.y},{});draw();expect(writes).toContain("two");expect(writes).toContain("▾ less");
  a.valueKey("p",value,"Left",{});draw();expect(writes).not.toContain("two");expect(value.items[0].text).toBe("one\ntwo\nthree");
});

test("shared input event sequences drive the real Stack guard and ordered input path",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const sequence of (await fixture("stack.json")).input_sequences) {
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    const root={presentation:"stack",id:"s",title:"Stack",tabs:[{id:"e",title:"Terminal",size:{cells:6},node:{view:"t"}}]};
    a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);a.ws.entries.set("view/t",{kind:"terminal",resource:"r"});a.ws.resources.set("r",{state:"live",available:true});
    const draw=()=>{a.stackHandles=[];a.hits=[];const out:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,root,{x:0,y:0,w:40,h:14},[],out);a.leaves=out;};draw();
    const key=a.keyOf(a.leaves[0]);let forwarded=0;
    a.peer={closed:false,call:async(method:string)=>{if(method==="stream.input")forwarded++;return {};},tell(){}} as any;
    const term:any={view:key,resource:"r",stream:99,generation:0,attaching:false,resizing:false,inputBlocked:null,size:[40,6],host:{visible:true},queue:Promise.resolve(),r:{getScroll:()=>({offset:0}),encodeKey:()=>new Uint8Array([120]),encodePaste:(b:Uint8Array)=>b,forwardMouse:(e:any)=>{(a.terminals as any).send(term,new Uint8Array([109]),false);e.preventDefault();}}};
    (a.terminals as any).terms.set(key,term);
    const mouse=(type:string,handle=false)=>{const leaf=a.leaves[0],row=a.stackHandles[0]?.rect;const event:any={type,button:0,x:20,y:handle?row.y:leaf.inner.y+1,modifiers:{},defaultPrevented:false,preventDefault(){this.defaultPrevented=true;}};a.onMouse(event);};
    for(const e of sequence.events) {
      if(e.visible!==undefined) {
        if(e.visible){if(e.event==="repaint"||e.event==="zoom-same-occurrence")draw();}
        else a.leaves[0].clip={x:0,y:e.fits?3:2,w:40,h:e.fits?10:3};
      }
      switch(e.event) {
        case "key":a.onKey({name:"x",sequence:"x",ctrl:false,meta:false,shift:false} as any);break;
        case "paste":a.onPaste({bytes:new TextEncoder().encode("paste")} as any);break;
        case "mouse-press":mouse("down");break;
        case "mouse-motion":mouse("drag");break;
        case "mouse-release":mouse("up");break;
        case "outer-scroll":a.clientCommand("client.stack",{action:"scroll",stack_id:"s",by:3},{});break;
        case "collapse":a.clientCommand("client.stack",{action:"collapse",stack_id:"s",entry_id:"e"},{});if(e.expected!=="prevent-transition")draw();break;
        case "handle-drag":mouse("down",true);break;
        case "window-resize":a.recheckCapture();break;
        case "enter-body":a.clientCommand("client.stack",{action:"enter",stack_id:"s",entry_id:"e"},{});break;
        case "zoom-same-occurrence":a.clientCommand("client.zoom",{enabled:true,occurrence:{entries:[{stack_id:"s",stack_entry_id:"e"}],view:"t"}},{});draw();break;
        case "repaint":draw();break;
      }
      await term.queue;
      expect(forwarded,`${sequence.name}: ${e.event}`).toBe(e.forwarded);
      if(e.expected==="prevent-transition"){expect(a.message).toContain("Finish captured");expect(a.stackDrag).toBe(null);}
      if(e.expected==="cancel-capture-locally-notice"){expect((a as any).mouseOwner).toBe(null);expect(a.message).toContain("capture ended locally");}
      if(e.expected==="focus-title-retain-draft")expect(a.titleFocus).not.toBe(null);
    }
  }
});

test("shared occurrence contexts, reply ordering, structural menus and legacy fallback",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  const f=await fixture("stack-occurrence.json"),buf={drawText(){},fillRect(){}};
  const draw=(tree:any,name="main",version=7)=>{a.ws.entries.set("workspace/active",{layout:name});a.ws.entries.set(`layout/${name}`,tree);a.ws.versions.set(`layout/${name}`,version);a.stacks.clear();const out:any[]=[];(screen as any).walk(buf,tree,{x:0,y:0,w:80,h:24},[],out);a.leaves=out;};
  a.ws.entries.set("view/a",{kind:"panel",title:"Ignored view title",items:[]});draw(f.tree);
  for(let i=0;i<f.contexts.length;i++){const ctx=a.ctxLeaf(i);for(const [key,value] of Object.entries(f.contexts[i].expected))expect(ctx[key],key).toEqual(value);}
  for(const m of f.menu_contexts.slice(0,2)){const ctx=a.stackContext(m.context.stack_id,m.context.stack_entry_id);for(const [key,value] of Object.entries(m.context))expect(ctx[key],`${m.where}.${key}`).toEqual(value);}
  a.peer={call:async()=>({client:f.replies[0].client})} as any;await a.run("navigate",{},{});a.settleNavigation();expect(a.pendingFocus).not.toBe(null);draw(f.tree);a.settleNavigation();expect(a.leaves[a.focus].stackId).toBe("B");
  for(const reply of f.replies.slice(1)){a.peer={call:async()=>({client:reply.client})} as any;await a.run("navigate",{},{});a.settleNavigation();expect(a.zoomed!==null).toBe(reply.client.zoom.enabled);}
  draw(f.nested.tree,"nested",9);const m=f.menu_contexts[2],ctx=a.stackContext(m.context.stack_id,m.context.stack_entry_id);for(const [key,value] of Object.entries(m.context))expect(ctx[key],key).toEqual(value);
  for(const c of f.legacy_fallback) {
    const legacy=c.tree.presentation==="stack"?{...c.tree,presentation:undefined}:c.tree,out:any[]=[];
    (screen as any).walk(buf,legacy,{x:0,y:0,w:80,h:24},[],out);
    expect(out.map(l=>l.view),c.name).toEqual([c.expected_view]);expect(out[0].path,c.name).toEqual(c.expected_path);expect(legacy.tabs.length).toBe(c.expected_tab_count);expect(legacy.tabs).toBe(c.tree.tabs);
  }
});

test("O1 guards the exact root/detail composer and too-small ordinary adaptive surfaces",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const kind of ["clipped-detail","hidden-detail-warning","tiny-ordinary","hidden-second","visible-second"]) {
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    const compose=(id:string,pin?:string)=>({id,type:"composer",text:id,command:"send",args:{target:id},prefill:`${id} draft`,pin});
    const detail=kind.includes("detail"),ordinary=kind==="tiny-ordinary";
    const value=detail?{kind:"panel",list_detail:true,items:[{id:"owner",text:"Owner",detail_panel:{items:kind==="hidden-detail-warning"?[{id:"warning",type:"text",text:"Historical warning",style:"warn"},{id:"output",type:"text",text:"Output"},compose("detail","bottom")]:[compose("detail","bottom")]}}]}:
      {kind:"panel",...(ordinary?{adaptive:{below_rows:18}}:{}),items:ordinary?[compose("only")]:[compose("first"),compose("second","bottom")]};
    a.ws.entries.set("view/p",value);let leaf:any,key="p";
    if(ordinary)leaf={view:"p",rect:{x:0,y:0,w:10,h:8},inner:{x:1,y:1,w:8,h:6},path:[]};
    else {
      const root={presentation:"stack",id:"s",title:"Stack",tabs:[{id:"entry",title:"Target",size:{cells:18},node:{view:"p"}}]};
      a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);
      const out:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,root,{x:0,y:0,w:120,h:["clipped-detail","hidden-second"].includes(kind)?14:28},[],out);leaf=out[0];key=a.keyOf(leaf);
    }
    a.leaves=[leaf];
    const paint=()=>{a.rowSurfaces.clear();(screen as any).pane({drawText(){},fillRect(){}},leaf,0);};paint();
    if(kind==="hidden-detail-warning"){a.state(`${key}#detail`).manual=true;a.state(`${key}#detail`).top=1;paint();}
    if(kind==="visible-second"){a.state(key).manual=true;a.state(key).top=1;paint();}
    if(detail)a.state(key).detailFocus=true;
    const target=detail?"detail":ordinary?"only":"second",state=a.state(detail?`${key}#detail`:key);
    const calls:any[]=[];a.peer={closed:false,call:async(method:string,args:any)=>{calls.push([method,args]);return {};}} as any;
    a.composerCommand({panel:key,row:target,action:"send"},{});
    const allowed=kind==="visible-second"||kind==="hidden-detail-warning"; // own-scroll history is not current send context
    expect(calls.length,kind).toBe(allowed?1:0);
    if(!allowed)expect(state.composers.get(target)!.editor.string(),kind).toBe(`${target} draft`);
    else expect(calls[0][1].args.target).toBe(target);
  }
});

test("O1 popup submission also requires its own painted active surface",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  a.ws.entries.set("view/popup",{kind:"panel",title:"Popup target",items:[{id:"c",type:"composer",command:"send",prefill:"retained"}]});
  a.overlay={kind:"popup",view:"popup",width:60,ctx:{}};let calls=0;a.peer={closed:false,call:async()=>{calls++;return {};}} as any;
  a.composerCommand({panel:"@popup",action:"send"},{});expect(calls).toBe(0);expect(a.state("@popup").composers.get("c")!.editor.string()).toBe("retained");
  screen.overlays({drawText(){},fillRect(){}} as any,100,30);
  a.composerCommand({panel:"@popup",action:"send"},{});expect(calls,a.message).toBe(1);
});

test("O2 hidden nested tab controls cannot own the pinned heading or horizontal neighbors",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("view/a",{kind:"panel",items:[]});a.ws.entries.set("view/b",{kind:"panel",items:[]});
  a.ws.menuEntries=((where:string)=>where==="tabbar"?[{label:"Invisible action",command:"must.not.run"}]:[]) as any;
  const root={presentation:"stack",id:"s",title:"Pinned heading",tabs:[{id:"nested",title:"Nested tabs",size:{cells:6},node:{tabs:[{title:"A",node:{view:"a"}},{title:"B",node:{view:"b"}}]}},{id:"last",title:"Last",size:{cells:8},node:{view:"b"}}]};
  a.ws.entries.set("layout/main",root);const buf={drawText(){},fillRect(){},pushScissorRect(){},popScissorRect(){}},draw=()=>{a.hits=[];const out:any[]=[];(screen as any).walk(buf,root,{x:0,y:0,w:40,h:14},[],out);a.leaves=out;};draw();
  a.stacks.get("s")!.state.scroll=3;draw();
  expect(a.hits.filter(hit=>hit.rect.h>0&&hit.rect.y<2).length).toBe(1);
  const hidden=(a.hits.find(hit=>(hit as any).tabbar) as any);expect(hidden.rect.h).toBe(0);
  let calls=0;a.peer={call:async()=>{calls++;return {};}} as any;
  a.onMouse({type:"down",button:0,x:hidden.rect.x+1,y:0,modifiers:{}} as any);
  expect(calls).toBe(0);expect(a.overlay?.kind).toBe("menu");if(a.overlay?.kind==="menu")expect(a.overlay.title).toBe("Pinned heading");
  a.hits=[];(screen as any).walk(buf,{tabs:[{title:"long-name".repeat(30),node:{view:"a"}}]},{x:5,y:4,w:12,h:8},[],[]);
  expect(a.hits.filter(hit=>hit.rect.w>0).every(hit=>hit.rect.x>=5&&hit.rect.x+hit.rect.w<=17)).toBe(true);
});

test("O3 exact Reveal settles all collapsed/scrolled Stack ancestors before reply Focus",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  const root={presentation:"stack",id:"outer",title:"Outer",tabs:[{id:"prefix",title:"Prefix",size:{cells:8},node:{view:"prefix"}},
    {id:"nested",title:"Nested",size:{cells:14},node:{presentation:"stack",id:"inner",title:"Inner",tabs:[{id:"before",title:"Before",size:{cells:8},node:{view:"before"}},{id:"target",title:"Target",size:{cells:6},node:{view:"target"}}]}},
    {id:"last",title:"Last",size:{cells:8},node:{view:"last"}}]};
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);
  for(const view of ["prefix","before","target","last"])a.ws.entries.set(`view/${view}`,{kind:"panel",items:[]});
  const selector={entries:[{stack_id:"outer",stack_entry_id:"nested"},{stack_id:"inner",stack_entry_id:"target"}],view:"target"};
  const paint=()=>{a.stacks.clear();a.hits=[];const out:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,root,{x:0,y:0,w:120,h:16},[],out);a.leaves=out;a.settleNavigation();};paint();
  const originalKey=a.keyOf(a.leaves.find(leaf=>leaf.view==="target")!);
  const settle=()=>{for(let frame=0;frame<8&&(a.pendingReveal||a.pendingFocus);frame++)paint();};
  a.clientCommand("client.stack",{action:"collapse",stack_id:"outer",entry_id:"nested"},{});paint();
  a.clientCommand("client.stack",{action:"reveal",occurrence:selector},{});settle();
  expect(a.stacks.get("outer")!.state.expanded.get("nested")).toBe(true);
  expect(a.stacks.get("outer")!.state.scroll).toBeGreaterThan(0);expect(a.stacks.get("inner")!.state.scroll).toBeGreaterThan(0);
  let leaf=a.leaves.find(leaf=>leaf.view==="target")!;expect(leaf.clip!.h).toBeGreaterThan(0);expect(a.keyOf(leaf)).toBe(originalKey);
  a.clientCommand("client.stack",{action:"collapse",stack_id:"outer",entry_id:"nested"},{});paint();
  let calls=0;a.peer={call:async()=>{calls++;return {client:{reveal:{occurrence:selector},focus:{view:"target",occurrence:selector}}};}} as any;
  await a.run("explicit.navigate",{},{});paint();expect(a.pendingFocus).not.toBe(null);settle();
  leaf=a.leaves[a.focus];expect(leaf.view).toBe("target");expect(a.keyOf(leaf)).toBe(originalKey);expect(a.pendingReveal).toBe(null);expect(a.pendingFocus).toBe(null);
  expect(calls).toBe(1);expect(root.tabs.length).toBe(3);expect(a.zoomed).toBe(null);
});

test("O4 structural child titles never imply Zoom of a first descendant",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  const root={presentation:"stack",id:"s",title:"Stack",tabs:[{id:"group",title:"Two views",size:{cells:12},node:{split:"h",children:[{view:"a"},{view:"b"}]}}]};
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);for(const id of ["a","b"])a.ws.entries.set(`view/${id}`,{kind:"panel",items:[]});
  const out:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,root,{x:0,y:0,w:80,h:20},[],out);a.leaves=out;
  const ctx=a.stackContext("s","group");expect(ctx.occurrence).toBe(null);
  a.clientCommand("client.stack",{action:"zoom",stack_id:"s",entry_id:"group"},ctx);expect(a.zoomed).toBe(null);
  a.clientCommand("client.zoom",{},ctx);expect(a.zoomed).toBe(null);
  a.onMouse({type:"down",button:2,x:1,y:a.stacks.get("s")!.list.y,modifiers:{}} as any);
  expect(a.overlay?.kind).toBe("menu");if(a.overlay?.kind==="menu")expect(a.overlay.items.some(item=>item.args?.action==="zoom")).toBe(false);
  a.overlay=null;a.clientCommand("client.stack",{action:"zoom",occurrence:{entries:[{stack_id:"s",stack_entry_id:"group"}],view:"b"}},{});
  expect(a.zoomed).toBe(a.keyOf(out[1]));
});

test("O6 double-prefix forwards once to the visible terminal occurrence, never a duplicate or hidden target",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  const root={presentation:"stack",id:"s",title:"Stack",tabs:["a","b"].map(id=>({id,title:id,size:{cells:6},node:{view:"t"}}))};
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);a.ws.entries.set("view/t",{kind:"terminal",resource:"r"});a.ws.resources.set("r",{state:"live",available:true});
  const paint=()=>{const out:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,root,{x:0,y:0,w:40,h:30},[],out);a.leaves=out;a.settleNavigation();};paint();
  const calls:any[]=[],terms:any[]=[];a.peer={closed:false,call:async(method:string,args:any)=>{calls.push([method,args]);return {};}} as any;
  a.leaves.forEach((leaf,i)=>{const term={view:a.keyOf(leaf),resource:"r",stream:100+i,generation:0,resizing:false,inputBlocked:null,attaching:false,size:[40,6],queue:Promise.resolve(),r:{getScroll:()=>({offset:0}),encodeKey:()=>new Uint8Array([7])}};terms.push(term);(a.terminals as any).terms.set(term.view,term);});
  const prefix={name:"g",sequence:"\u0007",ctrl:true,meta:false,shift:false} as any;
  a.focus=1;a.onKey(prefix);expect(a.overlay?.kind).toBe("prefix");expect(calls).toEqual([]);a.onKey(prefix);await terms[1].queue;
  expect(calls.map(call=>call[1].stream)).toEqual([101]);expect(calls[0][1].data).toBe("Bw==");
  const leaf=a.leaves[1];leaf.clip={x:0,y:leaf.title!.y+1,w:40,h:20};
  a.onKey(prefix);expect(a.overlay?.kind).toBe("prefix");a.onKey(prefix);await terms[1].queue;expect(calls.length).toBe(1);
  for(let frame=0;frame<3;frame++)paint();expect(calls.length).toBe(1);
  a.focus=0;a.onKey(prefix);a.onKey(prefix);await terms[0].queue;expect(calls.map(call=>call[1].stream)).toEqual([101,100]);
});

test("O2 panel/popup page controls also stay inside their painted viewport",async()=>{
  mockRenderer();const {App,drawValue}=await import("./app");const a=new App({requestRender(){}} as any,{} as any,"unused");
  const area={x:10,y:5,w:12,h:8};drawValue(a,{drawText(){},fillRect(){}} as any,area,"@popup",{pages:[{title:"long popup page".repeat(20),items:[]},{title:"outside",items:[]}]},false);
  expect(a.hits.filter(hit=>hit.rect.w>0&&hit.rect.h>0).every(hit=>hit.rect.x>=area.x&&hit.rect.y>=area.y&&hit.rect.x+hit.rect.w<=area.x+area.w&&hit.rect.y+hit.rect.h<=area.y+area.h)).toBe(true);
});

test("T1 queued paste and key stop on hide/resize before repaint, and never resume after restoration",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const change of ["collapse","scroll","resize","hide-and-restore","overloaded-retry","zoom-and-restore","layout-and-restore","overlay-and-restore","palette-and-restore"])  {
    const renderer:any=new EventEmitter();renderer.requestRender=()=>{};const screen=new Screen({} as any,{}),a=new App(renderer,screen,"unused");screen.app=a;
    const root={presentation:"stack",id:"s",title:"Stack",tabs:[{id:"a",title:"Terminal",size:{cells:6},node:{view:"t"}},{id:"b",title:"Panel",size:{cells:8},node:{view:"p"}}]};
    a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);a.ws.entries.set("view/t",{kind:"terminal",resource:"r"});a.ws.entries.set("view/p",{kind:"panel"});a.ws.resources.set("r",{state:"live",available:true});
    const paint=()=>{const leaves:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,a.layoutRoot()??root,{x:0,y:0,w:40,h:16},[],leaves);a.leaves=leaves;};paint();
    const leaf=a.leaves[0],key=a.keyOf(leaf),calls:any[]=[];let release!:()=>void,entered!:()=>void;const held=new Promise<void>(resolve=>release=resolve),started=new Promise<void>(resolve=>entered=resolve);
    const sleep=Bun.sleep;if(change==="overloaded-retry")(Bun as any).sleep=()=>{entered();return held;};
    a.peer={closed:false,call:async(method:string,args:any)=>{calls.push([method,args]);if(calls.length===1){if(change==="overloaded-retry")throw Object.assign(new Error("refused overloaded"),{kind:"overloaded"});entered();await held;}return {};}} as any;
    const term={view:key,resource:"r",stream:71,generation:0,resizing:false,inputBlocked:null,attaching:false,size:[leaf.inner.w,leaf.inner.h],queue:Promise.resolve(),r:{getScroll:()=>({offset:0}),encodePaste:(bytes:Uint8Array)=>bytes,encodeKey:()=>new Uint8Array([120])}};
    (a.terminals as any).terms.set(key,term);try{a.terminals.paste(key,new Uint8Array(65537));await started;a.onKey({name:"x",sequence:"x"} as any);
    if(change==="resize"){renderer.width=20;renderer.height=5;renderer.emit("resize",20,5);}
    else if(change==="zoom-and-restore"){a.clientCommand("client.stack",{action:"zoom",stack_id:"s",entry_id:"b"},{});paint();a.clientCommand("client.zoom",{enabled:false},{});paint();}
    else if(change==="layout-and-restore"){a.ws.entries.set("layout/other",{view:"p"});a.ws.entries.set("workspace/active",{layout:"other"});paint();a.ws.entries.set("workspace/active",{layout:"main"});paint();}
    else if(change==="overlay-and-restore"){a.overlay={kind:"prefix",sel:0};paint();a.overlay=null;paint();}
    else if(change==="palette-and-restore"){a.clientCommand("client.palette",{},{});paint();a.onKey({name:"escape",sequence:"\u001b"} as any);paint();}
    else {a.clientCommand("client.stack",{action:change==="scroll"?"scroll":"collapse",by:3,stack_id:"s",entry_id:"a"},{});if(change==="hide-and-restore"){paint();a.clientCommand("client.stack",{action:"expand",stack_id:"s",entry_id:"a"},{});paint();}}
    release();await term.queue;expect(calls.length,change).toBe(1);expect(calls[0][0]).toBe("stream.input");
    }finally{(Bun as any).sleep=sleep;}
  }
});

test("T3 terminal resize needs dispatched plus actual current paint; refused/unknown/non-owner input stays stopped",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const outcome of ["dispatched","refused","unknown","stream-error","superseded"])  {
    const renderer:any=new EventEmitter();renderer.requestRender=()=>{};const screen=new Screen({} as any,{}),a=new App(renderer,screen,"unused");screen.app=a;
    const root={presentation:"stack",id:"s",title:"Stack",tabs:[{id:"a",title:"Terminal",size:{cells:6},node:{view:"t"}}]};
    a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);a.ws.entries.set("view/t",{kind:"terminal",resource:"r"});a.ws.resources.set("r",{state:"live",available:true});
    const paint=()=>{const leaves:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,root,{x:0,y:0,w:40,h:16},[],leaves);a.leaves=leaves;};paint();
    const key=a.keyOf(a.leaves[0]),manager:any=a.terminals,calls:any[]=[];let release!:(reply:any)=>void;const held=new Promise(resolve=>release=resolve);
    let releaseNext!:(reply:any)=>void;const heldNext=new Promise(resolve=>releaseNext=resolve);
    a.peer={closed:false,call:(method:string,args:any)=>{calls.push([method,args]);return method==="stream.resize"?(calls.filter(call=>call[0]==="stream.resize").length===1?held:heldNext):Promise.resolve({outcome:"dispatched"});}} as any;
    const term:any={view:key,resource:"r",stream:71,generation:0,resizing:false,inputBlocked:null,attaching:false,size:[40,6],resizeVersion:0,paintedVersion:0,paintedToken:a.inputToken(a.leaves[0]),host:{visible:true},queue:Promise.resolve(),r:{width:40,height:6,getScroll:()=>({offset:0}),encodeKey:()=>new Uint8Array([120]),encodePaste:(bytes:Uint8Array)=>bytes,forwardMouse:(event:any)=>{manager.send(term,new Uint8Array([109]),false);event.preventDefault();}}};
    manager.terms.set(key,term);manager.byStream.set(71,term);
    const offer=async()=>{manager.key(key,{name:"x",sequence:"x"});manager.paste(key,new Uint8Array([112]));manager.mouse(key,{type:"down",preventDefault(){}});await term.queue;};
    const pending=manager.resize(term,40,6);await offer();expect(calls.filter(call=>call[0]==="stream.input").length,outcome).toBe(0);
    if(outcome==="superseded") {
      const latest=manager.resize(term,40,6);release({outcome:"dispatched"});await pending;paint();renderer.emit("frame");await offer();expect(calls.filter(call=>call[0]==="stream.input").length,"old resize reply cannot qualify the latest assignment").toBe(0);
      releaseNext({outcome:"dispatched"});await latest;
    }else{release({outcome:outcome==="stream-error"?"dispatched":outcome});await pending;}
    await offer();expect(calls.filter(call=>call[0]==="stream.input").length,`${outcome}: before paint`).toBe(0);
    if(outcome==="stream-error")manager.onStream("stream.error",{stream:71,error:{message:"non-owner resize refused"}});
    paint();renderer.emit("frame");await offer();expect(calls.filter(call=>call[0]==="stream.input").length,`${outcome}: painted`).toBe(outcome==="dispatched"||outcome==="superseded"?3:0);
    if(outcome==="dispatched") {
      manager.onStream("stream.error",{stream:71,error:{message:"late resize refusal"}});await offer();expect(calls.filter(call=>call[0]==="stream.input").length).toBe(3);
      paint();renderer.emit("frame");await offer();expect(calls.filter(call=>call[0]==="stream.input").length).toBe(3);expect(term.inputBlocked).toBe("late resize refusal");
    }
    if(outcome!=="dispatched"&&outcome!=="superseded")expect(term.inputBlocked).not.toBe(null);expect(calls.filter(call=>call[0]==="stream.resize").length).toBe(outcome==="superseded"?2:1);
  }
});

test("T2 authored toolbar inputs survive reordering/omission, use latest args and retire Copy-only on ID replacement",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const a=new App({requestRender(){}} as any,{} as any,"unused");withComposerViewport(a,Screen);
  const row=(id:string,revision:number,prefill="")=>({id,type:"composer",command:"send",text:`Target ${id}`,prefill,args:{target:id,revision}}),optional={type:"text",text:"optional",compact:"omit"};
  const publish=(toolbar:any[])=>a.ws.entries.set("view/p",{kind:"panel",adaptive:{below_rows:35},toolbar,items:[]});publish([optional,row("A",1),row("B",1)]);
  for(const id of ["A","B"]){a.composerCommand({panel:"p",row:id,action:"focus"},{});a.state("p").composers.get(id)!.editor.insert(`draft ${id}`);}paintComposerViewport(a,Screen);
  const state=a.state("p"),A=state.composers.get("A"),B=state.composers.get("B");publish([optional,row("B",2),row("A",2)]);a.reconcileComposers();
  expect(state.composers.get("A")).toBe(A);expect(state.composers.get("B")).toBe(B);expect(A!.editor.string()).toBe("draft A");expect(B!.editor.string()).toBe("draft B");expect(a.closedDrafts).toEqual([]);
  publish([optional,row("B",3),row("new-A",1,"publisher seed")]);a.reconcileComposers();a.composerCommand({panel:"p",row:"new-A",action:"focus"},{});
  expect(state.composers.has("A")).toBe(false);expect(state.composers.get("new-A")!.editor.string()).toBe("");expect(a.closedDrafts.map(draft=>draft.text)).toEqual(["draft A"]);expect(B!.editor.string()).toBe("draft B");
  const calls:any[]=[];a.peer={closed:false,call:async(method:string,args:any)=>{calls.push([method,args]);return {};}} as any;
  a.composerCommand({panel:"p",row:"B",action:"focus"},{});a.composerCommand({panel:"p",row:"B",action:"send"},{});
  expect(calls.length,a.message).toBe(1);expect(calls[0][1].args).toMatchObject({target:"B",revision:3,text:"draft B"});
  a.composerCommand({action:"closed"},{});expect(a.overlay?.kind).toBe("menu");if(a.overlay?.kind==="menu")expect(a.overlay.items.every(item=>item.command==="client.copy"||item.args.action==="forget_closed")).toBe(true);
});

test("T4 one-leaf split/tab/nested-Stack titles remain structural, never synthesized leaf occurrences",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const node of [{split:"h",children:[{view:"p"}]},{tabs:[{title:"Only",node:{view:"p"}}]},{presentation:"stack",id:"inner",title:"Inner",tabs:[{id:"only",title:"Only",size:{cells:4},node:{view:"p"}}]}]) {
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    const root={presentation:"stack",id:"outer",title:"Outer",tabs:[{id:"group",title:"Structural",size:{cells:10},node}]};
    a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);a.ws.entries.set("view/p",{kind:"panel",resource:"r"});
    const out:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,root,{x:0,y:0,w:60,h:24},[],out);a.leaves=out;expect(out.length).toBe(1);
    const ctx=a.stackContext("outer","group");expect(ctx.occurrence).toBe(null);expect(ctx.path).toEqual([0]);expect(ctx.view).toBe(null);expect(ctx.resource).toBe(null);expect(ctx.kind).toBe(null);
    a.clientCommand("client.zoom",{},ctx);expect(a.zoomed).toBe(null);a.titleFocus={stackId:"outer",entryId:"group"};expect(a.prefixRows().some(row=>row.binding.args?.action==="zoom")).toBe(false);
  }
});

test("T7 narrow long-name Stack headings reserve publisher status text before fitting names",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const columns of [17,24,40]) {
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    const root={presentation:"stack",id:"s",title:"Stack",tabs:[{id:"e",title:"N".repeat(300),size:{cells:4},node:{view:"p"}}]};
    a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);a.ws.entries.set("view/p",{kind:"panel",title_right:"● needs answer",title_right_style:"warn"});
    const paint:any[]=[];(screen as any).walk({drawText(text:string,x:number,y:number,fg:any){paint.push({text,x,y,fg});},fillRect(){}} as any,root,{x:0,y:0,w:columns,h:12},[],[]);
    const status=paint.find(call=>call.text==="needs answer");expect(status,`${columns} cols`).not.toBe(undefined);expect(status.fg).toBe(a.pal.color("dim"));expect(status.x+12<=columns).toBe(true);
    expect(paint.filter(call=>call.text==="●").length).toBe(1);expect(paint.find(call=>call.text==="●").fg).toBe(a.pal.color("warn"));
  }
});

test("T8 Stack protected message bodies and geometry require current root/detail paint without retiring stable drafts",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const protection of ["warn","error","essential"])for(const detail of [false,true])for(const change of ["body","long-body","look","title"]) {
    const a=new App({requestRender(){}} as any,{} as any,"unused");
    const source=(changed:boolean)=>{const warning:any={id:"warning",type:"message",text:"Context",body:"old warning",...(protection==="essential"?{essential:true}:{style:protection})};
      if(changed){if(change==="body")warning.body="new warning";if(change==="long-body")warning.body="new required context\n".repeat(80);if(change==="look")warning.look="card";if(change==="title")warning.title="New required heading";}
      const value={items:[warning,{id:"c",type:"composer",command:"send",args:{revision:changed?2:1}}]};return detail?{kind:"panel",list_detail:true,items:[{id:"owner",text:"Owner",detail_panel:value}]}:{kind:"panel",...value};};
    a.ws.entries.set("view/p",source(false));const root=paintStackComposerViewport(a,Screen);if(detail)a.state(root).detailFocus=true;
    a.composerCommand({panel:"p",row:"c",action:"focus"},{});const key=detail?`${root}#detail`:root,composer=a.state(key).composers.get("c")!;composer.editor.insert("retained draft");paintStackComposerViewport(a,Screen);
    let calls=0;a.peer={closed:false,call:async()=>{calls++;return {};}} as any;a.ws.entries.set("view/p",source(true));
    a.composerCommand({panel:"p",row:"c",action:"send"},{});expect(calls,`${protection}/${detail}/${change}: before paint`).toBe(0);expect(composer.editor.string()).toBe("retained draft");expect(a.closedDrafts).toEqual([]);
    paintStackComposerViewport(a,Screen);a.composerCommand({panel:"p",row:"c",action:"send"},{});expect(calls,`${protection}/${detail}/${change}: current paint`).toBe(change==="long-body"?0:1);
    if(change==="long-body")expect(composer.editor.string()).toBe("retained draft");
  }
});

test("T8 optional transcript and opaque args churn preserve protected context and submit latest same-ID args before repaint",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const a=new App({requestRender(){}} as any,{} as any,"unused");
  const source=(revision:number)=>({kind:"panel",items:[{id:"warning",type:"message",body:"Necessary context unchanged",essential:true},{id:"optional",type:"text",text:`stream ${revision}`},{id:"c",type:"composer",command:"send",args:{revision,opaque:{value:revision}}}]});
  a.ws.entries.set("view/p",source(1));const root=paintStackComposerViewport(a,Screen);a.composerCommand({panel:"p",row:"c",action:"focus"},{});const composer=a.state(root).composers.get("c")!;composer.editor.insert("retained");paintStackComposerViewport(a,Screen);
  const calls:any[]=[];a.peer={closed:false,call:async(method:string,args:any)=>{calls.push([method,args]);return {};}} as any;a.ws.entries.set("view/p",source(2));a.reconcileComposers();a.composerCommand({panel:"p",row:"c",action:"send"},{});
  expect(calls.length,a.message).toBe(1);expect(calls[0][1].args).toMatchObject({text:"retained",revision:2,opaque:{value:2}});expect(a.state(root).composers.get("c")).toBe(composer);expect(a.closedDrafts).toEqual([]);
});

test("T9 palette open/close cannot certify nested stale geometry after outer collapse without paint",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  const root={presentation:"stack",id:"outer",title:"Outer",tabs:[{id:"group",title:"Group",size:{cells:14},node:{presentation:"stack",id:"inner",title:"Inner",tabs:[{id:"shell",title:"Shell",size:{cells:6},node:{view:"t"}}]}}]};
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);a.ws.entries.set("view/t",{kind:"terminal",resource:"r"});a.ws.resources.set("r",{state:"live",available:true});
  const paint=()=>{a.hits=[];const leaves:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,root,{x:0,y:0,w:40,h:30},[],leaves);a.leaves=leaves;};paint();
  const key=a.keyOf(a.leaves[0]),calls:any[]=[];a.peer={closed:false,call:async(method:string,args:any)=>{calls.push([method,args]);return {};}} as any;
  const term={view:key,resource:"r",stream:71,generation:0,resizing:false,inputBlocked:null,attaching:false,size:[40,6],queue:Promise.resolve(),r:{getScroll:()=>({offset:0}),encodeKey:()=>new Uint8Array([120]),encodePaste:(bytes:Uint8Array)=>bytes}};(a.terminals as any).terms.set(key,term);
  const offer=async()=>{a.onKey({name:"x",sequence:"x"} as any);a.onPaste({bytes:new Uint8Array([112])} as any);await term.queue;};
  a.clientCommand("client.stack",{action:"collapse",stack_id:"outer",entry_id:"group"},{});a.clientCommand("client.palette",{},{});a.onKey({name:"escape",sequence:"\u001b"} as any);
  await offer();expect(calls.length).toBe(0);expect(a.guardInput(a.leaves[0])).toBe(false);
  paint();await offer();expect(calls.length).toBe(0);
  a.clientCommand("client.stack",{action:"expand",stack_id:"outer",entry_id:"group"},{});await offer();expect(calls.length).toBe(0);
  expect(a.guardInput(a.leaves[0])).toBe(false);paint();expect(a.guardInput(a.leaves[0]),a.message).toBe(true);
  a.clientCommand("client.focus",{view:"t",occurrence:{entries:[{stack_id:"outer",stack_entry_id:"group"},{stack_id:"inner",stack_entry_id:"shell"}],view:"t"}},{});a.settleFocus();
  a.onKey({name:"x",sequence:"x"} as any);await term.queue;expect(calls.length,a.message).toBe(1);expect(calls[0][0]).toBe("stream.input");
});

test("T10 ordinary palette preserves active program capture; prefix recovery cancels locally without release",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  const root={presentation:"stack",id:"s",title:"Stack",tabs:[{id:"shell",title:"Shell",size:{cells:6},node:{view:"t"}}]};
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);a.ws.entries.set("view/t",{kind:"terminal",resource:"r"});a.ws.resources.set("r",{state:"live",available:true});
  const leaves:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,root,{x:0,y:0,w:40,h:16},[],leaves);a.leaves=leaves;
  const key=a.keyOf(leaves[0]),calls:any[]=[],actions:string[]=[],manager:any=a.terminals;
  a.peer={closed:false,call:async(method:string,args:any)=>{calls.push([method,args]);return {};}} as any;
  const term:any={view:key,resource:"r",stream:71,generation:0,resizing:false,inputBlocked:null,attaching:false,size:[40,6],queue:Promise.resolve(),r:{getScroll:()=>({offset:0}),forwardMouse:(event:any,action:string)=>{actions.push(action);manager.send(term,new Uint8Array([1]),false);event.preventDefault();}}};manager.terms.set(key,term);
  const mouse=(type:string)=>a.onMouse({type,button:0,x:2,y:leaves[0].inner.y+1,modifiers:{},defaultPrevented:false,preventDefault(){this.defaultPrevented=true;}} as any);
  mouse("down");await term.queue;expect((a as any).mouseOwner).toBe(key);expect(calls.length).toBe(1);
  a.clientCommand("client.palette",{},{});expect(a.overlay).toBe(null);expect((a as any).mouseOwner).toBe(key);expect(a.message).toContain("captured");
  mouse("drag");mouse("up");await term.queue;expect(actions).toEqual(["press","motion","release"]);expect(calls.length).toBe(3);expect((a as any).mouseOwner).toBe(null);
  mouse("down");await term.queue;a.onKey({name:"g",sequence:"\u0007",ctrl:true,meta:false,shift:false} as any);await term.queue;
  expect(a.overlay?.kind).toBe("prefix");expect((a as any).mouseOwner).toBe(null);expect(a.message).toContain("recovery");expect(actions).toEqual(["press","motion","release","press"]);expect(calls.length).toBe(4);
});

test("painted tiny compact composers refuse local input with a readable 50-column recovery footer",async()=>{
  mockRenderer();const {App,Screen,fit,drawValue}=await import("./app");
  const hint="Pane too small — zoom to use";
  for(const [paneWidth,height] of [[5,40],[6,40],[8,40],[50,7]])for(const surface of ["pane","value"])for(const action of ["type","paste","enter","backspace","history"])  {
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;Object.assign(screen,{width:50,height});
    a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",paneWidth===50?{view:"p"}:{split:"h",sizes:[44-paneWidth,paneWidth,6],children:[{view:"side"},{view:"p"},{view:"other"}]});
    a.ws.entries.set("view/side",{kind:"panel",items:[]});a.ws.entries.set("view/other",{kind:"panel",items:[]});
    a.ws.entries.set("view/p",{kind:"panel",adaptive:{below_rows:18,below_cols:72},items:[{id:"c",type:"composer",prefill:"retained draft",command:"test.send",autofocus:true,pin:"bottom"}]});
    a.composerCommand({panel:"p",row:"c",action:"focus"},{});a.focus=paneWidth===50?0:1;const c=a.state("p").composers.get("c")!,calls:any[]=[];a.peer={closed:false,call:async(...args:any[])=>{calls.push(args);return {};}} as any;
    a.ws.menuEntries=()=>[{label:"Status menu fills remaining footer space"}];a.toast={text:"Unrelated toast",style:"muted",until:Infinity};
    const cells=Array.from({length:height},()=>Array(50).fill(" ")),draws:any[]=[];
    const buf={fillRect(x:number,y:number,w:number,h:number){for(let row=Math.max(0,y);row<Math.min(height,y+h);row++)for(let col=Math.max(0,x);col<Math.min(50,x+w);col++)cells[row][col]=" ";},drawText(s:string,x:number,y:number,fg:any,_bg:any,attr:number){draws.push({s,x,y,fg,attr});if(y>=0&&y<height)for(const char of s){if(x>=0&&x<50)cells[y][x]=char;x++;}}};
    try {
      (screen as any).renderSelf(buf);expect(a.paintedTinyComposers.has("p")).toBe(true);
      const area=a.leaves[a.focus].inner;
      if(surface==="value"){a.paintedTinyComposers.delete("p");drawValue(a,buf as any,area,"p",a.panelValue("p"),true);expect(a.paintedTinyComposers.has("p")).toBe(true);}
      expect(cells[area.y].slice(area.x,area.x+area.w).join("").trimEnd()).toBe(fit(hint,area.w));
      const zoom=fit(area.w>=6?"[Zoom]":"Zoom",area.w),titleZoom=draws.findLast(d=>d.s==="[Zoom]"&&d.y<area.y);
      const zoomX=titleZoom?.x??area.x,zoomY=titleZoom?.y??area.y+1;
      if(!titleZoom)expect(cells[area.y+1].slice(area.x,area.x+area.w).join("").trimEnd().startsWith(zoom)).toBe(true);
      const actionPaint=draws.findLast(d=>d.s===(titleZoom?"[Zoom]":zoom)&&d.x===zoomX&&d.y===zoomY);expect(actionPaint?.fg).toBe(a.pal.color("control"));expect(actionPaint?.attr).toBe(attributes.NONE);
      c.recordSubmission("old submission");
      if(action==="history")a.composerCommand({panel:"p",row:"c",action:"previous"},{});
      else if(action==="paste")a.onPaste({bytes:new TextEncoder().encode("new text")} as any);
      else a.onKey({name:action==="enter"?"return":action==="backspace"?"backspace":"x",sequence:action==="enter"?"\r":action==="backspace"?"\x7f":"x"} as any);
      expect(c.editor.string(),`${surface}/${paneWidth}/${height}/${action}`).toBe("retained draft");expect(calls).toEqual([]);expect(a.message).toBe(hint);
      (screen as any).renderSelf(buf);expect(cells[height-1].join("")).toContain(hint);
      a.ws.safeMode=true;(screen as any).status(buf,{x:0,y:height-1,w:50,h:1});const footer=cells[height-1].join("");
      expect(footer).toContain(hint);expect(footer.indexOf("vqro")).toBeLessThan(footer.indexOf("safe mode"));expect(footer.indexOf("safe mode")).toBeGreaterThanOrEqual(0);expect(footer.indexOf("safe mode")).toBeLessThan(footer.indexOf(hint));a.ws.safeMode=false;
      expect(a.guardComposer("p","c")).toBe(false);expect(a.message).toBe(hint);
      a.onMouse({type:"down",button:0,x:zoomX,y:zoomY,modifiers:{},preventDefault(){}} as any);expect(a.zoomed).toBe("p");expect(calls).toEqual([]);
      a.onKey({name:"g",sequence:"\u0007",ctrl:true} as any);expect(a.overlay?.kind).toBe("prefix");
      if(height===40) {
        a.overlay=null;a.ws.entries.set("layout/main",{view:"p"});(screen as any).renderSelf(buf);expect(a.paintedTinyComposers.has("p")).toBe(false);
        a.onKey({name:"x",sequence:"x"} as any);expect(c.editor.string()).toBe("retained draftx");expect(calls).toEqual([]);
      }
    } finally {a.spinner.finish();}
  }
});

test("ordinary field details use Rust's right anchor before badges",async()=>{
  mockRenderer();const {App,drawValue}=await import("./app");
  for(const w of [24,40,80]) {
    const a=new App({requestRender(){}} as any,{} as any,"unused"),writes:{s:string,x:number,y:number}[]=[];
    drawValue(a,{drawText(s:string,x:number,y:number){writes.push({s,x,y});},fillRect(){}} as any,{x:2,y:3,w,h:4},"p",{kind:"panel",list_footer:false,items:[{text:"Expanded tail rows",detail:"10"},{text:"Theme",detail:"plain",badges:[{text:"new"}]}]},false);
    const field=writes.find(v=>v.s==="10")!,theme=writes.find(v=>v.s==="plain")!;
    expect(field.x).toBe(2+w-1-2);expect(theme.x).toBe(2+w-1-5);
    const badge=writes.find(v=>v.s.includes("new"))!;expect(badge.x+Bun.stringWidth(badge.s)).toBeLessThan(theme.x);
  }
});

test("Stack status chip keeps caret and dot, with one/two conditions and narrow inline fallback",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const w of [12,40,80])for(const count of [1,2]){
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;Object.assign(screen,{width:w,height:16});
    a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",{presentation:"stack",id:"s",title:"Helpers",tabs:[{id:"a",title:"Agent",size:{cells:6},node:{view:"p"}}]});
    const items:any[]=[{id:"older",display_hint:"status",text:"Tests unavailable",short:"Tests unavail.",style:"warn",command:"client.panel",args:{action:"last"}}];
    if(count===2)items.push({id:"newer",display_hint:"status",text:"Send failed",style:"error",command:"client.panel",args:{action:"last"}});
    items.push({id:"a",text:"first reply"},{id:"b",text:"last reply"});a.ws.entries.set("view/p",{kind:"panel",title_right:"● idle",items});
    const drawn:any[]=[],buf={drawText:(s:string,x:number,y:number)=>drawn.push({s,x,y}),fillRect(){}};
    try{
      (screen as any).renderSelf(buf);const key=a.keyOf(a.leaves[0]),chip=drawn.find(d=>d.y===1&&d.s.startsWith(count===1?"[⚠ Tests":"[✗ Send failed +1]"));
      expect(drawn.some(d=>d.y===1&&d.s==="●")).toBe(true);expect(drawn.some(d=>d.y===1&&d.s.includes("▾"))).toBe(true);
      if(w===12){expect(chip).toBeUndefined();expect(a.listed.get(key)!.rows.some(r=>r.id==="older")).toBe(true);continue;}
      expect(chip).toBeDefined();expect(a.listed.get(key)!.rows.some(r=>r.id==="older")).toBe(false);
      a.onMouse({type:"down",button:0,x:chip.x,y:chip.y,modifiers:{},preventDefault(){}} as any);
      if(count===1)expect(a.state(key).sel).toBe(1);else expect(a.overlay?.kind).toBe("popup");
    }finally{a.spinner.finish();}
  }
});

test("collapsed focused children retain title focus without a body guard notice",async()=>{
  mockRenderer();const {App,Screen}=await import("./app"),{occurrence}=await import("./stack");
  for(const allClosed of [true,false]) {
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;Object.assign(screen,{width:60,height:24});
    a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",{presentation:"stack",id:"helpers",title:"Helpers",tabs:[{id:"first",title:"First",expanded:false,node:{view:"p"}},{id:"second",title:"Second",expanded:!allClosed,size:{cells:8},node:{view:"q"}}]});
    a.ws.entries.set("view/p",{kind:"panel",items:[{id:"draft",type:"composer",text:"Message",prefill:"retained draft",command:"fixture.send"}]});a.ws.entries.set("view/q",{kind:"panel",items:[{text:"Other body"}]});
    a.reconcileStackDeclarations();a.reconcileComposers();
    a.composerOf(a.state(occurrence("main",["helpers","first"],[],"p")),m.rows(a.panelValue("p")).find(r=>r.id==="draft")!);
    const writes:string[]=[],paint=()=>{writes.length=0;(screen as any).renderSelf({drawText(s:string){writes.push(s);},fillRect(){}});};
    try {
      paint();expect(a.titleFocus).toEqual({stackId:"helpers",entryId:"first"});expect(a.inputWarning).toBeNull();
      expect(writes.some(s=>s.includes("Cannot fit panel context"))).toBe(false);
      const key=a.keyOf(a.leaves[0]);expect(a.state(key).composers.get("draft")!.editor.string()).toBe("retained draft");
      a.onKey({name:"right",sequence:"\x1b[C"} as any);paint();expect(a.stackStates.get(JSON.stringify(["main","helpers"]))!.expanded.get("first")).toBe(true);
    }finally{a.spinner.finish();}
  }
});

test("tiny Details uses title controls or Stack body fallback without losing the draft",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");
  for(const stacked of [false,true]){
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;Object.assign(screen,{width:40,height:12});
    a.ws.entries.set("workspace/active",{layout:"main"});
    a.ws.entries.set("layout/main",stacked?{presentation:"stack",id:"s",title:"Helpers",tabs:[{id:"a",title:"Agent",size:{cells:3},node:{view:"p"}}]}:{split:"v",sizes:[{cells:6},1],children:[{view:"p"},{view:"other"}]});
    a.ws.entries.set("view/p",{kind:"panel",title:"Pi",adaptive:{below_rows:18,below_cols:72},items:[{id:"c",type:"composer",prefill:"retained draft",command:"send",pin:"bottom",autofocus:true}]});a.ws.entries.set("view/other",{kind:"panel",items:[]});
    const drawn:any[]=[],buf={drawText:(s:string,x:number,y:number)=>drawn.push({s,x,y}),fillRect(){}};
    try{
      (screen as any).renderSelf(buf);
      a.composerOf(a.state(a.keyOf(a.leaves[0])),m.rows(a.panelValue("p")).find(r=>r.id==="c")!);
      const detail=drawn.find(d=>d.s==="[Details]");expect(detail).toBeDefined();
      if(!stacked)expect(detail.y).toBe(0);else expect(drawn.some(d=>d.s.includes("Agent"))).toBe(true);
      a.onMouse({type:"down",button:0,x:detail.x,y:detail.y,modifiers:{},preventDefault(){}} as any);expect(a.overlay?.kind).toBe("popup");
      const value=a.panelValue((a.overlay as any).view),body=JSON.stringify(value);
      for(const line of ["More room needed","Your draft is kept.","Choose Zoom to continue.","Or make this pane taller."])expect(body).toContain(line);
      a.onKey({name:"escape"} as any);expect(a.overlay).toBeNull();expect(a.state(a.keyOf(a.leaves[0])).composers.get("c")!.editor.string()).toBe("retained draft");
    }finally{a.spinner.finish();}
  }
});

test("tiny Zoom in an unfocused sibling targets that pane without sending or changing either draft",async()=>{
  mockRenderer();const {App,Screen}=await import("./app"),screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;Object.assign(screen,{width:50,height:7});
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",{split:"h",sizes:[44,6],children:[{view:"left"},{view:"right"}]});
  for(const view of ["left","right"]){a.ws.entries.set(`view/${view}`,{kind:"panel",adaptive:{below_rows:18,below_cols:72},items:[{id:"c",type:"composer",prefill:`${view} draft`,command:"test.send",autofocus:true,pin:"bottom"}]});a.composerCommand({panel:view,row:"c",action:"focus"},{});}
  a.focus=0;const calls:any[]=[];a.peer={closed:false,call:async(...args:any[])=>{calls.push(args);return {};}} as any;
  try {
    (screen as any).renderSelf({drawText(){},fillRect(){}});expect(a.leaves[a.focus].view).toBe("left");expect([...a.paintedTinyComposers]).toEqual(["left","right"]);
    const area=a.leaves.find(l=>l.view==="right")!.inner;expect(area.w).toBe(4);
    a.onMouse({type:"down",button:0,x:area.x,y:area.y+1,modifiers:{},preventDefault(){}} as any);
    expect(a.zoomed).toBe("right");expect(a.leaves[a.focus].view).toBe("right");expect(calls).toEqual([]);
    for(const view of ["left","right"])expect(a.state(view).composers.get("c")!.editor.string()).toBe(`${view} draft`);
  } finally {a.spinner.finish();}
});

test("joined P1 ordinary e2e Alt-Enter sequence never drops local typing/paste before repaint; submit stays fenced",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const a=new App({requestRender(){}} as any,{} as any,"unused");
  a.ws.entries.set("view/p",{kind:"panel",title:"Compose",items:[{text:"conversation row"},{type:"composer",id:"c1",text:"Message Pi",pin:"bottom",autofocus:true,command:"e2e.echo",args:{resource:"r2"},placeholder:"Message Pi",controls:[{type:"chips",arg:"mode",chips:[{text:"auto",value:"auto",checked:true},{text:"steer",value:"steer"}]}]}]});
  a.composerCommand({panel:"p",row:"c1",action:"focus"},{});paintComposerViewport(a,Screen);const c=a.state("p").composers.get("c1")!;
  const type=(text:string)=>{for(const char of text)a.onKey({name:char===" "?"space":char,sequence:char,ctrl:false,meta:false,shift:false} as any);};
  type("hello there");a.onKey({name:"return",sequence:"\r",meta:true,ctrl:false,shift:false} as any);type("second line");
  expect(c.editor.string()).toBe("hello there\nsecond line");a.onPaste({bytes:new TextEncoder().encode(" + paste")} as any);expect(c.editor.string()).toBe("hello there\nsecond line + paste");
  const calls:any[]=[];a.peer={closed:false,call:async(method:string,args:any)=>{calls.push([method,args]);return {};}} as any;
  const scoped=a.ws.scopedBinding.bind(a.ws);a.ws.scopedBinding=()=>({command:"e2e.effect"});a.onKey({name:"x",sequence:"x",ctrl:true} as any);expect(calls).toEqual([]);a.ws.scopedBinding=scoped;
  a.onKey({name:"return",sequence:"\r"} as any);expect(calls).toEqual([]);expect(c.editor.string()).toBe("hello there\nsecond line + paste");
  paintComposerViewport(a,Screen);a.composerCommand({panel:"p",row:"c1",action:"set",arg:"mode",value:"steer"},{});a.onKey({name:"return",sequence:"\r"} as any);
  expect(calls.length,a.message).toBe(1);expect(calls[0][1].args).toMatchObject({text:"hello there\nsecond line + paste",resource:"r2",mode:"steer"});
});

test("joined local navigation is free but native row actions still require current protected context",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const a=new App({requestRender(){}} as any,{} as any,"unused");
  const source=(body:string)=>({kind:"panel",items:[{id:"w",type:"message",body,style:"warn"},{id:"action",text:"Apply",command:"e2e.effect"}]});
  a.ws.entries.set("view/p",source("old warning"));const root=paintStackComposerViewport(a,Screen);a.state(root).sel=1;paintStackComposerViewport(a,Screen);let calls=0;a.peer={closed:false,call:async()=>{calls++;return {};}} as any;
  a.ws.entries.set("view/p",source("new warning"));a.onKey({name:"return",sequence:"\r"} as any);expect(calls).toBe(0);
  paintStackComposerViewport(a,Screen);a.onKey({name:"return",sequence:"\r"} as any);expect(calls,a.message).toBe(1);
});

test("joined shared viewport fixtures reserve exactly one pinned Stack heading row",async()=>{
  mockRenderer();const {App,Screen}=await import("./app"),f=await fixture("stack.json");expect(f.heading_rows).toBe(1);
  for(const c of f.allocation.filter((c:any)=>c.viewport_rows!==undefined)) {
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    const root={presentation:"stack",id:"s",title:"Helpers",tabs:c.entries.map((entry:any,i:number)=>({...entry,id:`e${i}`,title:`Entry ${i}`,node:{view:`p${i}`}}))};
    a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);
    const leaves:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,root,{x:0,y:0,w:c.columns,h:c.viewport_rows},[],leaves);
    const frame=a.stacks.get("s")!;expect(frame.list.y,c.name).toBe(f.heading_rows);expect(frame.list.h,c.name).toBe(c.rows);expect(frame.geometry.body_rows,c.name).toEqual(c.expected.body_rows);expect(frame.geometry.width,c.name).toBe(c.expected.width);expect(frame.geometry.max_scroll,c.name).toBe(c.expected.max_scroll);
    expect(a.hits[0].rect.h,c.name).toBe(1);
  }
});

test("joined Stack title status follows its plain name with leading blank and centered hover hint",async()=>{
  mockRenderer();const {App,Screen}=await import("./app"),screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  const root={presentation:"stack",id:"s",title:"Helpers",tabs:[{id:"e",title:"Shell",size:{cells:6},node:{view:"t"}}]};a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);a.ws.entries.set("view/t",{kind:"terminal",resource:"r"});a.ws.resources.set("r",{state:"live",available:true});a.stackHover="s/e";
  const calls:any[]=[];(screen as any).walk({drawText(text:string,x:number,y:number,fg:any){calls.push({text,x,y,fg});},fillRect(){}} as any,root,{x:0,y:0,w:48,h:20},[],[]);
  const titleY=a.stacks.get("s")!.list.y,at=(text:string)=>calls.find(call=>call.text===text&&call.y===titleY);
  expect(calls.find(call=>call.text.startsWith("▾"))?.x).toBe(1);expect(at("●")?.x).toBe(3);expect(at("Shell")?.x).toBe(5);expect(at(" · ")?.x).toBe(10);expect(at("running")?.x).toBe(13);expect(at("running")?.fg).toBe(a.pal.color("dim"));
  const hint=calls.find(call=>call.text==="drag to resize");expect(hint?.x).toBe(Math.floor((48-Bun.stringWidth("drag to resize"))/2));
});

test("split renderer applies fixed-cell geometry on both axes", async () => {
  mockRenderer();
  const { App, Screen } = await import("./app");
  const screen = new Screen({} as any, {});
  screen.app = new App({ requestRender() {} } as any, screen, "unused");
  for (const c of (await fixture("split-sizes.json")).cases) {
    for (const axis of ["h", "v"]) {
      const node = { split: axis, sizes: c.sizes, children: c.sizes.map((_: any, i: number) => ({ view: "v"+i })) };
      const out: any[] = [], r = { x: 5, y: 7, w: axis === "h" ? c.span : 10, h: axis === "v" ? c.span : 10 };
      (screen as any).walk({} as any, node, r, [], out);
      expect(out.map(l => axis === "h" ? l.rect.w : l.rect.h), c.name).toEqual(c.want.filter((n: number) => n > 0));
    }
  }
});

test("composer renderer grows, scrolls, draws graphemes and maps wrapped clicks without sending", async () => {
  mockRenderer();
  const { App, Screen, drawRow } = await import("./app");
  const { Palette } = await import("./theme");
  for (const source of ["abcdefghijklmnopqrstuvwx", "界界 é 👩‍💻 #️ fin", ""]) {
    const screen = new Screen({} as any, {});
    const a = new App({ requestRender() {} } as any, screen, "unused"); screen.app = a;
    a.pal = new Palette({}, false);
    const it = { type: "composer", id: "c", rows: 3, prefill: source, placeholder: "Message Pi…" };
    const row = m.rows({ items: [it] })[0], c = new m.Composer(it);
    const writes: { s: string; x: number; y: number; attr: number }[] = [], hits: any[] = [];
    const buf = { drawText: (s: string, x: number, y: number, _fg: any, _bg: any, attr: number) => writes.push({ s, x, y, attr }), fillRect() {} };
    const draw = () => {
      writes.length = 0; hits.length = 0;
      return drawRow(a, buf as any, { x: 0, y: 0, w: 10, h: 20 }, row, true, 0,
        (x, w, chip, y = 0, column, visual) => hits.push({ x, w, chip, y, column, visual, i: 0 }), [c, true]);
    };
    const layout = c.editor.layout(8), height = draw();
    expect(height).toBe(Math.min(3, layout.rows.length) + 3);
    expect(writes.filter(w => w.s === "─".repeat(10)).length).toBe(2);
    if (source) expect(writes.some(w => w.s.includes("…"))).toBe(false);
    else expect(writes.some(w => w.s.includes("Message"))).toBe(true);
    expect(writes.some(w => w.attr === attributes.INVERSE && w.y === Math.min(3, layout.rows.length))).toBe(true);
    const st = a.state("p"); st.composers.set("c", c); st.editing = "c";
    a.ws.entries.set("view/p", { kind: "panel", items: [it] });
    a.listed.set("p", { rows: [row], hits, area: { x: 0, y: 0, w: 10, h: 20 } });
    const hit = hits.find(h => h.visual !== undefined);
    const expected = layout.offset(hit.visual, 2);
    (screen as any).click("p", "p", { button: 0, x: hit.x + 2, y: hit.y }, {});
    expect(c.editor.cursor).toBe(expected);
    expect(st.editing).toBe("c"); expect(a.message).not.toContain("running");
    c.editor.cursor = 0; draw();
    expect(hits.find(h => h.visual !== undefined).visual).toBe(0);
    c.editor.cursor = c.editor.text.length; c.editor.insert(" more more more more more"); draw();
    const bottom = c.editor.layout(8).cursor[0];
    expect(hits.filter(h => h.visual !== undefined).at(-1).visual).toBe(bottom);
  }
});

test("pointer pager while composing invokes table_page, never send, and retains the editing draft", async () => {
  await pointerWhileComposing({id:"pager",type:"chips",chips:[{text:"‹ Prev",command:"agents.table_page",args:{direction:"prev"}},{text:"Next ›",command:"agents.table_page",args:{direction:"next"}}]}, "agents.table_page", true);
});

test("a click on any non-composer target never sends", async () => {
  for(const surface of ["root","detail","popup"]) {
    await pointerWhileComposing({id:"pager",type:"chips",chips:[{text:"‹ Prev",command:"agents.table_page"}]},"agents.table_page",true,surface);
    await pointerWhileComposing({id:"toolbar",type:"chips",chips:[{text:"Tools",command:"fixture.tools"}]},"fixture.tools",true,surface,true);
    await pointerWhileComposing({id:"button",text:"[Run]",command:"fixture.button"},"fixture.button",false,surface);
    for(const chip of [false,true])
      await pointerWhileComposing(chip?{id:"action",type:"chips",chips:[{text:"Inspect",command:"fixture.inspect"}]}:{id:"action",text:"Inspect",command:"fixture.inspect"},"fixture.inspect",chip,surface);
    await pointerWhileComposing({id:"action",text:"Inspect",columns:["Inspect"],column_actions:[{text:"Inspect",command:"fixture.inspect"}]},"fixture.inspect",false,surface);
  }
});

async function pointerWhileComposing(action:any,command:string,chip:boolean,surface="root",toolbar=false) {
  mockRenderer();const {App,Screen}=await import("./app");
  const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
  const value={...(action.columns?{columns:[{width:"fill"}]}:{}),...(toolbar?{toolbar:[action]}:{}),items:[...(toolbar?[]:[action]),{id:"c",type:"composer",command:"fixture.send",clear_on_submit:true,pin:"bottom",prefill:"Only a private draft."}]};
  a.ws.entries.set("view/p",surface==="detail"?{kind:"panel",list_detail:true,items:[{id:"owner",text:"Owner",detail_panel:value}]}:{kind:"panel",...value});
  const root=surface==="popup"?"@popup":"p",key=surface==="detail"?"p#detail":root;
  if(surface==="popup")a.overlay={kind:"popup",view:"p",ctx:{}} as any;
  if(surface==="detail"){a.state(root).detailFocus=true;a.selectedDetail(root,a.panelValue("p"));}
  const st=a.state(key),rows=m.rows(value,0,"",{},["composer","chips"]),composer=a.composerOf(st,rows.find(r=>r.id==="c")!);
  st.editing="c";st.sel=rows.findIndex(r=>r.id==="c");
  const leaf={view:"p",key:root,rect:{x:0,y:0,w:100,h:30},inner:{x:1,y:1,w:98,h:28},path:[]};a.leaves=[leaf];
  (screen as any).pane({drawText(){},fillRect(){}},leaf,0);
  const listed=a.listed.get(key)!;
  const hit=listed.hits.find(h=>listed.rows[h.i]?.id===action.id&&(action.columns?h.column===0:chip?h.chip===0:h.chip===undefined))!;
  expect(hit).toBeDefined();
  const calls:any[]=[];a.peer={closed:false,call:async(method:string,args:any)=>{calls.push([method,args]);return {};}} as any;
  try {
    (screen as any).click(root,"p",{button:0,x:hit.x,y:hit.y},{});
    expect(calls.map(c=>c[1].name),surface).toEqual([command]);
    expect(composer.editor.string()).toBe("Only a private draft.");expect(st.editing).toBe("c");
    if(chip)expect(st.chip).toBe(0);
    else if(!action.columns)expect(st.manual).toBe(true);
    // Keyboard Enter still submits the retained draft, even though the pointer selected another row.
    a.valueKey(key,value,"Enter",{panel:root,panel_view:"p"});
    expect(calls.map(c=>c[1].name)).toEqual([command,"fixture.send"]);
  } finally {a.spinner.finish();}
}

test("tab navigation defers only the active index transaction", async () => {
  mockRenderer();
  const { App } = await import("./app");
  const a = new App({ requestRender() {} } as any, {} as any, "unused");
  const root = { tabs: [{ title: "A", node: { view: "a" } }, { title: "B", node: { view: "b" } }], active: 0 };
  a.ws.entries.set("workspace/active", { layout: "main" });
  a.ws.entries.set("layout/main", root); a.ws.versions.set("layout/main", 7);
  const calls: any[] = [];
  a.peer = { call: (method: string, params: any) => { calls.push([method, params]); return Promise.resolve({}); } } as any;
  a.tabTo("next", {});
  expect(calls).toEqual([["workspace.apply", { durability: "deferred", note: "select tab", ops: [
    { op: "set", key: "layout/main", value: { ...root, active: 1 }, expect: 7 },
  ] }]]);
  expect(root.active).toBe(0); // Never mutate the cached tree while selecting.
});

test("reveal opens nested rows, switches pages and reports hidden or unknown targets", async () => {
  mockRenderer();
  const { App } = await import("./app");
  const a = new App({ requestRender() {} } as any, {} as any, "unused");
  a.ws.entries.set("view/p", { kind: "panel", pages: [{ title: "First", items: [{ id: "other", text: "Other" }] },
    { title: "Second", items: [{ id: "group", text: "Group", child_table: { columns: [{ width: 12 }] }, children: [
      { id: "nested", text: "Nested", children: [{ id: "target", text: "Target" }] }] }] }] });
  a.leaves = [{ view: "p" } as any];
  const st = a.state("p"); st.manual = true; st.top = 10; st.filter = "no match";
  await a.run("client.panel", { action: "reveal", row: "target" }, { panel: "p" });
  expect(st.page).toBe(1);
  expect(st.open).toEqual({ group: true, nested: true });
  expect(m.rows(a.panelValue("p"), st.page, st.filter, st.open)[st.sel]?.id).toBe("target");
  expect(st.manual).toBe(false); expect(st.filter).toBe("");
  expect(a.message).toContain("filter");
  const before = JSON.stringify(st);
  await a.run("client.panel", { action: "reveal", row: "unknown" }, { panel: "p" });
  expect(JSON.stringify(st)).toBe(before); expect(a.message).toContain("unknown");
  await a.run("client.panel", { action: "reveal", row: "target", panel: "hidden" }, { panel: "p" });
  expect(JSON.stringify(st)).toBe(before); expect(a.message).toContain("not shown");
});

test("queue-first composer clears before admission reply and never erases a newer draft", async () => {
  mockRenderer();
  const { App,Screen } = await import("./app");
  const a = new App({ requestRender() {} } as any, {} as any, "unused");withComposerViewport(a,Screen);
  const item = { type: "composer", id: "c", command: "fixture.queue", clear_on_submit: true };
  a.ws.entries.set("view/p", { kind: "panel", items: [item] });
  a.leaves = [{ view: "p" }] as any;
  a.composerCommand({ panel: "p" }, {});
  const c = a.state("p").composers.get("c")!;
  c.editor.insert("first");
  let release: (value: any) => void = () => {};
  a.peer = { closed: false, call: () => new Promise(resolve => { release = resolve; }) } as any;
  a.sendComposer("p", m.rows({items:[item]})[0], c, {});
  expect(c.editor.string()).toBe("");
  expect(c.blocked()).toBe(false);
  c.editor.insert("newer");
  a.composerCommand({panel:"p", action:"edit", text:"first"}, {});
  expect(c.editor.string()).toBe("newer");
  release({outcome:"recorded", delivery:"delivery-1"});
  await Promise.resolve(); await Promise.resolve();
  expect(c.editor.string()).toBe("newer");
  expect(c.notice).toBeNull();
  expect(a.message).not.toContain("recorded");
});

test("composer sending is immediate, read-only, single-flight and reply-driven", async () => {
  mockRenderer();
  const { App, Screen, drawRow } = await import("./app");
  const ui = new Screen({} as any, {});
  const a = new App({ requestRender() {} } as any, ui, "unused"); ui.app = a;withComposerViewport(a,Screen);
  const item = { type: "composer", id: "c", command: "agents.send", args: { resource: "r" },
    controls: [{ type: "select", arg: "target", text: "To", value: "r", options: [{ value: "r", label: "Pi" }] }] };
  a.ws.entries.set("view/p", { kind: "panel", items: [item] });
  a.leaves = [{ view: "p" }] as any;
  a.composerCommand({ panel: "p" }, {});
  const c = a.state("p").composers.get("c")!;
  c.editor.insert("draft");
  const calls: any[] = [];
  let resolve!: (r: any) => void, reject!: (e: any) => void;
  a.peer = { call: (...args: any[]) => { calls.push(args); return new Promise((ok, no) => { resolve = ok; reject = no; }); } } as any;
  const screen = () => {
    const out: string[] = [];
    const buf = { drawText: (s: string) => out.push(s) } as any;
    drawRow(a, buf, { x: 0, y: 0, w: 100, h: 4 }, { id: "c", item } as any, true, 0, () => {}, [c, true]);
    return out.join(" ");
  };
  a.valueKey("p", a.panelValue("p"), "Enter", {});
  expect(screen()).toContain("Sending…");
  expect(screen()).toContain("draft"); expect(screen()).toContain("Pi");
  const cursor = c.editor.cursor;
  (ui as any).draftClick("p", { id: "c", item }, { visual: 0, x: 1, y: 1, w: 98, i: 0 }, { button: 0, x: 1 });
  expect(c.editor.cursor).toBe(cursor);
  a.valueKey("p", a.panelValue("p"), "Enter", {});
  expect(a.message).toContain("still sending");
  a.composerCommand({ action: "send", panel: "p", set: { target: "wrong" } }, {});
  a.listed.set("p", { rows: m.rows(a.panelValue("p"), 0, "", {}, ["composer"]), hits: [{ x: 1, y: 3, w: 6, i: 0, chip: 2 }] });
  (ui as any).click("p", "p", { x: 2, y: 3, button: 0 }, {});
  expect(a.message).toContain("still sending");
  a.onPaste({ bytes: new TextEncoder().encode("blocked paste") } as any);
  a.valueKey("p", a.panelValue("p"), "!", {});
  expect(c.editor.string()).toBe("draft"); expect(c.values.target).toBe("r"); expect(calls.length).toBe(1);
  a.ws.entries.set("view/other", { kind: "panel", items: [{ ...item, id: "other" }] });
  a.composerCommand({ panel: "other" }, {});
  a.valueKey("other", a.panelValue("other"), "z", {});
  expect(a.state("other").composers.get("other")!.editor.string()).toBe("z");
  reject(new Error("agent busy")); await Bun.sleep(0);
  expect(screen()).not.toContain("Sending…"); expect(a.message).toContain("agent busy"); expect(c.editor.string()).toBe("draft");
  a.valueKey("p", a.panelValue("p"), "!", {});
  expect(c.editor.string()).toBe("draft!");
  a.composerCommand({ action: "send", panel: "p" }, {});
  resolve({ outcome: "dispatched" }); await Bun.sleep(0);
  expect(c.editor.string()).toBe(""); expect(screen()).not.toContain("Sending…");
  expect(screen()).toContain("dispatched");
  a.valueKey("p", a.panelValue("p"), "l", {});
  expect(screen()).not.toContain("dispatched");
  c.editor.insert("ast"); a.composerCommand({ action: "send", panel: "p" }, {});
  reject(Object.assign(new Error("connection closed"), { kind: "disconnected" })); await Bun.sleep(0);
  expect(c.editor.string()).toBe("last"); expect(screen()).toContain("unknown"); expect(screen()).not.toContain("Sending…");
  expect(calls.length).toBe(3);
});

test("detail composer scoped sends share one pending draft", async () => {
  mockRenderer();
  const { App,Screen } = await import("./app");
  const a = new App({ requestRender() {} } as any, {} as any, "unused");withComposerViewport(a,Screen);
  a.ws.entries.set("view/p", { kind: "panel", list_detail: true, items: [{ id: "owner", text: "Owner", detail_panel: {
    items: [{ type: "composer", id: "c", command: "x", prefill: "detail draft" }] } }] });
  a.state("p").detailFocus = true;
  let calls = 0;
  a.peer = { call: () => { calls++; return new Promise(() => {}); } } as any;
  a.composerCommand({ panel: "p", action: "send" }, {});
  expect(a.state("p").composers.size).toBe(0);
  expect(a.state("p#detail").composers.get("c")!.sending).not.toBeNull();
  a.composerCommand({ panel: "p", action: "send", set: { target: "wrong" } }, {});
  expect(calls).toBe(1); expect(a.message).toBe("still sending…");
});

test("pending detail draft survives A to B to A and an offscreen failure", async () => {
  mockRenderer();
  const { App, Screen } = await import("./app");
  const screen = new Screen({} as any, {});
  const a = new App({ requestRender() {} } as any, screen, "unused"); screen.app = a;
  a.ws.entries.set("view/p", { kind: "panel", list_detail: true, items: ["a", "b"].map(id => ({ id, text: id,
    detail_panel: { items: [{ type: "composer", id: "c", command: "x" }] } })) });
  const leaf = { view: "p", rect: { x: 0, y: 0, w: 100, h: 24 }, inner: { x: 1, y: 1, w: 98, h: 22 }, path: [] };
  const draw = () => (screen as any).pane({ drawText() {}, fillRect() {} }, leaf, 0);
  draw(); a.state("p").detailFocus = true; a.composerCommand({ panel: "p" }, {});
  const c = a.state("p#detail").composers.get("c")!; c.editor.insert("typed A"); c.editor.key("Left");
  let reject!: (e: Error) => void, calls = 0;
  a.peer = { call: () => { calls++; return new Promise((_ok, no) => { reject = no; }); } } as any;
  a.composerCommand({ panel: "p", action: "send" }, {});
  for (const sel of [1, 0]) { a.state("p").sel = sel; a.state("p").detailFocus = false; draw(); }
  const restored = a.state("p#detail").composers.get("c")!;
  expect(restored.editor.string()).toBe("typed A"); expect(restored.editor.cursor).toBe(6); expect(restored.sending).not.toBeNull();
  a.state("p").detailFocus = true; a.composerCommand({ panel: "p", action: "send" }, {});
  expect(calls).toBe(1); expect(a.message).toBe("still sending…");
  a.state("p").sel = 1; a.state("p").detailFocus = false; draw();
  reject(new Error("A refused")); await Bun.sleep(0);
  a.state("p").sel = 0; draw();
  const failed = a.state("p#detail").composers.get("c")!;
  expect(failed.editor.string()).toBe("typed A"); expect(failed.editor.cursor).toBe(6);
  expect(failed.sending).toBeNull(); expect(failed.notice).toContain("A refused");
});

test("row and view removal retire old composer tokens before same-id replacement", async () => {
  mockRenderer();
  const { App, Screen } = await import("./app");
  for (const removeView of [false, true]) {
    const screen = new Screen({} as any, {});
    const a = new App({ requestRender() {} } as any, screen, "unused"); screen.app = a;withComposerViewport(a,Screen);
    const panel = (target: string) => ({ kind: "panel", items: [{ type: "composer", id: "c", command: "x", args: { target }, prefill: `${target} draft` }] });
    a.ws.load({ epoch: "e", seq: 1, entries: { "view/p": { value: panel("old") } } });
    const leaf = { view: "p", rect: { x: 0, y: 0, w: 100, h: 24 }, inner: { x: 1, y: 1, w: 98, h: 22 }, path: [] };
    const draw = () => (screen as any).pane({ drawText() {}, fillRect() {} }, leaf, 0);
    const calls: { resolve: (v: any) => void }[] = [];
    a.peer = { call: () => new Promise(resolve => calls.push({ resolve })) } as any;
    a.composerCommand({ panel: "p", action: "send" }, {});
    a.onNotify("event", { epoch: "e", seq: 2, type: removeView ? "entries" : "view.content", data: removeView
      ? { changes: [{ key: "view/p", value: null }] } : { view: "p", content: { items: [] } } });
    expect(a.message).toContain("send outcome unknown (its input box closed)");
    draw();
    a.onNotify("event", { epoch: "e", seq: 3, type: removeView ? "entries" : "view.content", data: removeView
      ? { changes: [{ key: "view/p", value: panel("new"), version: 2 }] } : { view: "p", content: panel("new") } });
    draw();
    const c = a.state("p").composers.get("c")!;
    expect(c.editor.string()).toBe("new draft"); expect(c.sending).toBeNull();
    a.composerCommand({ panel: "p", action: "send" }, {});
    expect(calls.length).toBe(2);
    calls[0].resolve({ client: { popup: { view: "old-popup" }, focus: { view: "old" }, close: true } }); await Bun.sleep(0);
    expect(c.editor.string()).toBe("new draft"); expect(c.sending).not.toBeNull(); expect(a.pendingPopup).toBeNull();
    calls[1].resolve({}); await Bun.sleep(0); expect(c.editor.string()).toBe("");
  }
});

test("pending composer rows updates use the same frozen geometry for height and paint", async () => {
  mockRenderer();
  const { App, Screen } = await import("./app");
  for (const [before, after] of [[3, 1], [1, 3]]) {
    const screen = new Screen({} as any, {});
    const a = new App({ requestRender() {} } as any, screen, "unused"); screen.app = a;withComposerViewport(a,Screen);
    const item = { type: "composer", id: "c", command: "x", rows: before, prefill: "one\ntwo\nthree" };
    a.ws.load({ epoch: "e", seq: 1, entries: { "view/p": { value: { kind: "panel", items: [item, { id: "tail", text: "TAIL" }] } } } });
    a.peer = { call: () => new Promise(() => {}) } as any;
    a.composerCommand({ panel: "p", action: "send" }, {});
    a.onNotify("event", { epoch: "e", seq: 2, type: "view.content", data: { view: "p", content: { items: [{ ...item, rows: after }, { id: "tail", text: "TAIL" }] } } });
    const st = a.state("p"); st.sel = 1; st.editing = null;
    const writes: { s: string; x: number; y: number }[] = [];
    const leaf = { view: "p", rect: { x: 0, y: 0, w: 22, h: 7 }, inner: { x: 1, y: 1, w: 20, h: 5 }, path: [] };
    (screen as any).pane({ drawText: (s: string, x: number, y: number) => writes.push({ s, x, y }), fillRect() {} }, leaf, 0);
    expect(writes.some(w => w.s.includes("TAIL"))).toBe(true);
    expect(st.top).toBe(before === 3 ? 1 : 0);
    expect(writes.some(w => w.x === 20 && ["┃", "│"].includes(w.s))).toBe(before === 3);
  }
});

test("composer declarations ignore visibility and closed draft recovery is reported once", async () => {
  mockRenderer();
  const { App, FEATURES } = await import("./app");
  const row = { type: "composer", id: "c", text: "Target", command: "x", args: { rev: 1 } };
  expect(m.declaredComposers({ pages: [{ items: [] }, { items: [{ id: "collapsed", children: [row] }] }] }, FEATURES).rows.has("c")).toBe(true);
  const a = new App({ requestRender() {} } as any, {} as any, "unused");
  a.ws.entries.set("view/p", { kind: "panel", items: [row] });
  a.composerCommand({ panel: "p" }, {});
  a.state("p").composers.get("c")!.editor.insert("unsent");
  a.ws.entries.set("view/p", { kind: "panel", items: [] });
  expect(a.reconcileComposers()).toBe("Target: draft retained for Copy recovery only (its input box closed)");
  expect(a.reconcileComposers()).toBeNull();
});

test("replacement composer IDs retain occurrence-local old drafts as Copy-only recovery",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const screen=new Screen({} as any,{}),copied:string[]=[],calls:any[]=[];
  const a=new App({requestRender(){},copyToClipboardOSC52(text:string){copied.push(text);return true;}} as any,screen,"unused");screen.app=a;
  const old={id:"session-one",type:"composer",text:"Old target",command:"send",args:{session:"one"},controls:[{type:"select",arg:"mode",value:"boundary",options:[{value:"boundary"}]}]};
  const root={presentation:"stack",id:"s",title:"Stack",tabs:[{id:"a",title:"A",size:{cells:8},node:{view:"p"}},{id:"b",title:"B",size:{cells:8},node:{view:"p"}}]};
  a.ws.entries.set("workspace/active",{layout:"main"});a.ws.entries.set("layout/main",root);a.ws.entries.set("view/p",{kind:"panel",items:[old]});
  const out:any[]=[];(screen as any).walk({drawText(){},fillRect(){}} as any,root,{x:0,y:0,w:80,h:24},[],out);a.leaves=out;
  const keys=out.map(leaf=>a.keyOf(leaf));a.peer={closed:false,call:async(...args:any[])=>{calls.push(args);return {};}} as any;
  for(let i=0;i<keys.length;i++){a.composerCommand({panel:keys[i],row:old.id},{});a.state(keys[i]).composers.get(old.id)!.editor.insert(`old draft ${i}`);}
  const next={...old,id:"session-two",prefill:"must not become a new-target draft",args:{session:"two"},controls:[{type:"select",arg:"mode",value:"auto",options:[{value:"auto"}]}]};
  a.ws.entries.set("view/p",{kind:"panel",items:[{type:"text",text:"a new notice changes ordinary row position"},next]});
  expect(a.reconcileComposers()).toContain("Copy");
  for(const key of keys){a.composerCommand({panel:key,row:next.id},{});const c=a.state(key).composers.get(next.id)!;expect(c.editor.string()).toBe("");expect(c.values.mode).toBe("auto");expect(a.state(key).composers.has(old.id)).toBe(false);}
  expect(a.closedDrafts.map(d=>d.text)).toEqual(["old draft 0","old draft 1"]);
  a.composerCommand({action:"closed"},{});expect(a.overlay?.kind).toBe("menu");
  if(a.overlay?.kind!=="menu")throw Error("missing Copy recovery");
  expect(a.overlay.items.every(item=>item.command==="client.copy"||item.command==="client.composer"&&item.args.action==="forget_closed")).toBe(true);
  const copy=a.overlay.items.find(item=>item.command==="client.copy"&&item.args.text==="old draft 0");a.closeOverlay();a.activate(copy,{});
  expect(copied).toEqual(["old draft 0"]);expect(calls).toEqual([]);
  a.composerCommand({panel:keys[0],row:old.id,action:"send"},{});expect(calls).toEqual([]);
});

test("a removed draft stays Copy-only across a declaration gap; same ID uses latest args",async()=>{
  mockRenderer();const {App,Screen}=await import("./app");const a=new App({requestRender(){}} as any,{} as any,"unused");withComposerViewport(a,Screen);
  const row={id:"old",type:"composer",text:"Target",command:"send",args:{session:"same",revision:1}};
  a.ws.entries.set("view/p",{kind:"panel",items:[row]});a.composerCommand({panel:"p"},{});a.state("p").composers.get("old")!.editor.insert("retained");
  a.ws.entries.set("view/p",{kind:"panel",items:[]});a.reconcileComposers();
  a.ws.entries.set("view/p",{kind:"panel",items:[{...row,id:"new",prefill:"seed"}]});a.composerCommand({panel:"p",row:"new"},{});
  expect(a.state("p").composers.get("new")!.editor.string()).toBe("");expect(a.closedDrafts[0].text).toBe("retained");
  a.state("p").composers.get("new")!.editor.insert("deliberate new text");const calls:any[]=[];
  a.peer={closed:false,call:async(method:string,args:any)=>{calls.push([method,args]);return {};}} as any;
  a.ws.entries.set("view/p",{kind:"panel",items:[{...row,id:"new",args:{session:"same",revision:2}}]});a.reconcileComposers();
  a.composerCommand({panel:"p",row:"new",action:"send"},{});
  expect(calls.length).toBe(1);expect(calls[0][1].args.revision).toBe(2);expect(calls[0][1].args.text).toBe("deliberate new text");
  expect(a.closedDrafts[0].text).toBe("retained");
});

test("composer reply status uses supplied text without inferring delivery", () => {
  for (const [reply, expected] of [
    [{ outcome: "dispatched" }, "dispatched"], [{ outcome: "unknown" }, "unknown"],
    [{ message: "native message", status: "accepted" }, "native message"],
    [{ message: " ", notice: "notice", outcome: "accepted" }, "notice"],
    [{ status: { state: "accepted" } }, null], [{ client: { popup: { view: "choose" } } }, null],
  ] as Array<[m.Json,string|null]>) expect(m.composerReplyText(reply)).toBe(expected);
});

test("composer disconnect preserves drafts and ignores stale reply hints", async () => {
  mockRenderer();
  const { App,Screen } = await import("./app");
  const a = new App({ requestRender() {} } as any, {} as any, "unused");withComposerViewport(a,Screen);
  const item = { type: "composer", id: "c", command: "x", prefill: "keep" };
  a.ws.entries.set("view/p", { kind: "panel", items: [item] });
  a.composerCommand({ panel: "p" }, {});
  let resolve!: (v: any) => void;
  a.peer = { call: () => new Promise(ok => { resolve = ok; }) } as any;
  a.composerCommand({ panel: "p", action: "send" }, {});
  a.disconnected();
  expect(a.message).toContain("unknown");
  a.valueKey("p", a.panelValue("p"), "!", {});
  resolve({ client: { popup: { view: "old" } } }); await Bun.sleep(0);
  expect(a.state("p").composers.get("c")!.editor.string()).toBe("keep!");
  expect(a.pendingPopup).toBeNull();
});

test("reveal combined narrowing uses the target rather than different descendants", async () => {
  mockRenderer();
  const { App } = await import("./app");
  for (const [text, kind, keep, filterAfter, kindAfter] of [
    ["Group", null, false, "", undefined],
    ["alpha", "yes", true, "alpha", "yes"],
    ["alpha", "no", true, "alpha", undefined],
    ["Group", "no", true, "", undefined],
  ] as const) {
    const a = new App({ requestRender() {} } as any, {} as any, "unused");
    const facets: Record<string, string> = { keep: "ok" }; if (kind) facets.kind = kind;
    a.ws.entries.set("view/p", { kind: "panel", facets: [{ key: "kind" }, { key: "keep" }], items: [
      { id: "group", text, facets, children: [
        { id: "a", text: "alpha", facets: { kind: "no", keep: "ok" } },
        { id: "b", text: "beta", facets: { kind: "yes", keep: "no" } }] }] });
    const st = a.state("p"); st.filter = "alpha"; st.facets.kind = "yes";
    if (keep) st.facets.keep = "ok";
    st.open.unrelated = false; st.columnSort = [0, true]; st.manual = true;
    await a.run("client.panel", { action: "reveal", row: "group" }, { panel: "p" });
    expect(m.rows(a.panelValue("p"), st.page, st.filter, st.open, ["facets"], st.facets)[st.sel]?.id).toBe("group");
    expect(st.filter).toBe(filterAfter); expect(st.facets.kind as string | undefined).toBe(kindAfter);
    expect(st.facets.keep as string | undefined).toBe(keep ? "ok" : undefined);
    expect(st.open.unrelated).toBe(false); expect(st.columnSort).toEqual([0, true]); expect(st.manual).toBe(false);
    expect(a.message.includes("filter cleared")).toBe(filterAfter === "");
    expect(a.message.includes("facet kind cleared")).toBe(kindAfter === undefined);
    expect(a.message.includes("facet keep cleared")).toBe(false);
  }
});

test("popup replies reveal colon ids immediately or after a late view event", async () => {
  mockRenderer();
  const { App } = await import("./app");
  for (const late of [false, true]) {
    const a = new App({ requestRender() {} } as any, {} as any, "unused");
    a.ws.load({ epoch: "e", seq: 0, entries: {} });
    const view = "agents-tools-rid", value = { kind: "panel", items: [{ id: "g", text: "Group", children: [{ id: "t:step:1", text: "Target" }] }] };
    a.peer = { call: async () => ({ client: { popup: { view, reveal: "t:step:1" } } }) } as any;
    if (!late) a.ws.entries.set(`view/${view}`, value);
    await a.run("agents.tools", {}, {});
    if (late) {
      expect(a.pendingPopup?.reveal).toBe("t:step:1");
      a.onNotify("event", { epoch: "e", seq: 1, type: "entries", data: { changes: [{ key: `view/${view}`, value, version: 1 }] } });
    }
    expect(a.overlay?.kind).toBe("popup"); expect(a.pendingPopup).toBeNull();
    const st = a.state("@popup");
    expect(st.open.g).toBe(true);
    expect(m.rows(a.panelValue(view), 0, "", st.open)[st.sel]?.id).toBe("t:step:1");
    await a.run("client.panel", { action: "reveal", panel: view, row: "g" }, {});
    expect(st.sel).toBe(0);
    a.openPopup(view, 60, {}, "unknown"); expect(a.message).toContain("unknown");
  }
});

test("popup reveal waits for content until input or replacement", async () => {
  mockRenderer();
  const { App } = await import("./app");
  for (const end of ["found", "key", "activate", "click", "replace", "close", "reveal", "missing"]) {
    const a = new App({ requestRender() {} } as any, {} as any, "unused");
    a.ws.load({ epoch: "e", seq: 0, entries: {} });
    a.ws.entries.set("view/p", { kind: "panel", items: [{ id: "old", text: "Old", command: "client.panel", args: { action: "unknown" } }] });
    a.ws.entries.set("view/other", { kind: "panel", items: [] });
    a.openPopup("p", 60, {}, "th:m18");
    expect(a.message).toBe("finding th:m18…");
    a.onNotify("event", { epoch: "e", seq: 1, type: "view.content", data: { view: "p", content: { items: [{ id: "old", text: "Old", command: "client.panel", args: { action: "unknown" } }] } } });
    expect(a.message).toBe("finding th:m18…");
    if (end === "key") a.onKey({ name: "down" } as any);
    if (end === "activate") a.onKey({ name: "return" } as any);
    if (end === "click") a.onMouse({ type: "down", x: 0, y: 0 } as any);
    if (end === "replace") a.openPopup("other", 60, {});
    if (end === "close") { a.peer = { call: async () => ({ client: { close: true } }) } as any; await a.run("fixture.close", {}, {}); }
    if (end === "reveal" || end === "missing") a.clientCommand("client.panel", { action: "reveal", row: end === "missing" ? "absent" : "old" }, { panel: "@popup", panel_view: "p" });
    if (end === "key" || end === "activate" || end === "click") expect(a.message).toBe("client.panel: no row th:m18");
    if (end === "missing") expect(a.message).toBe("client.panel: no row absent");
    expect(a.pendingPopupReveal !== null).toBe(end === "found");
    a.onNotify("event", { epoch: "e", seq: 2, type: "view.content", data: { view: "p", content: { items: [{ id: "old", text: "Old" }, { id: "g", text: "Group", children: [{ id: "th:m18", text: "Target" }] }] } } });
    const st = a.state("@popup");
    expect(m.rows(a.panelValue("p"), 0, "", st.open)[st.sel]?.id).toBe(end === "found" ? "th:m18" : "old");
    expect(a.message).not.toContain("finding");
  }
});

test("popup reveal retries when fallback or composed source changes", async () => {
  mockRenderer();
  const { App } = await import("./app");
  for (const composed of [false, true]) {
    const a = new App({ requestRender() {} } as any, {} as any, "unused");
    a.ws.load({ epoch: "e", seq: 0, entries: {} });
    a.ws.entries.set("view/p", composed
      ? { kind: "panel", requires: ["embedded_views"], items: [{ type: "view", view: "q", readonly: true }] }
      : { kind: "unsupported", fallback: "q" });
    a.ws.entries.set("view/q", { kind: "panel", items: [{ id: "old", text: "Old" }] });
    a.openPopup("p", 60, {}, "target");
    expect(a.message).toBe("finding target…");
    const pending = a.pendingPopupReveal;
    a.message = "unrelated update must not retry";
    a.onNotify("event", { epoch: "e", seq: 1, type: "view.content", data: { view: "unrelated", content: { items: [{ id: "target", text: "Not this target" }] } } });
    expect(a.pendingPopupReveal).toBe(pending);
    expect(a.message).toBe("unrelated update must not retry");
    a.onNotify("event", { epoch: "e", seq: 2, type: "view.content", data: { view: "q", content: { items: [{ id: "old", text: "Old" }, { id: "target", text: "Target" }] } } });
    expect(a.pendingPopupReveal).toBeNull();
    const st = a.state("@popup");
    expect(m.rows(a.panelValue("p"), st.page, st.filter, st.open)[st.sel]?.id).toBe("target");
  }
});

test("unknown reveal leaves detail ownership and missing state untouched", async () => {
  mockRenderer();
  const { App } = await import("./app");
  const a = new App({ requestRender() {} } as any, {} as any, "unused");
  a.ws.entries.set("view/p", { kind: "panel", list_detail: true, items: [{ id: "owner", text: "Owner", detail_panel: { items: [{ id: "target", text: "Target" }] } }] });
  const st = a.state("p"); st.detailFor = "previous"; st.detailFocus = true;
  const old = a.state("p#detail"); old.top = 10;
  await a.run("client.panel", { action: "reveal", row: "unknown" }, { panel: "p" });
  expect(st.detailFor).toBe("previous"); expect(a.state("p#detail")).toBe(old);
  await a.run("client.panel", { action: "reveal", row: "unknown" }, { panel: "unseen" });
  expect(a.pstate.has("unseen")).toBe(false);
  await a.run("client.panel", { action: "reveal", row: "target" }, { panel: "p" });
  expect(st.detailFor).toBe("owner"); expect(a.state("p#detail").sel).toBe(0);
});

test("column action cells run commands, array menus and preserve plain row clicks", async () => {
  mockRenderer();
  const { App, Screen, FEATURES } = await import("./app");
  expect(FEATURES).toContain("column_actions");
  const screen = new Screen({} as any, {});
  const a = new App({ requestRender() {} } as any, screen, "unused"); screen.app = a;
  a.ws.entries.set("view/p", { kind: "panel", columns: [{ width: 12 }, { width: 10 }, { width: 12 }], items: [
    { id: "source", text: "Fallback", columns: ["Plain", "Jump", "Choices"], command: "client.zoom", column_actions: [null,
      { text: "Jump", command: "client.panel", args: { action: "reveal", row: "target" } },
      [{ text: "First", command: "client.panel", args: { action: "first" } }, { text: "Last", command: "client.panel", args: { action: "last" } }]] },
    { id: "target", text: "Target", columns: ["Target"] }] });
  const leaf = { view: "p", rect: { x: 0, y: 0, w: 70, h: 14 }, inner: { x: 1, y: 1, w: 68, h: 12 }, path: [] };
  a.leaves = [leaf];
  const writes: { s: string; x: number; y: number }[] = [];
  const buf = { drawText: (s: string, x: number, y: number) => writes.push({ s, x, y }), fillRect() {} };
  const click = (label: string) => {
    writes.length = 0; a.hits = [];
    (screen as any).pane(buf, leaf, 0);
    const write = writes.find(w => w.s.includes(label)); expect(write).toBeDefined();
    const x = write!.x + Bun.stringWidth(write!.s.slice(0, write!.s.indexOf(label))), y = write!.y;
    const hit = [...a.hits].reverse().find(h => x >= h.rect.x && x < h.rect.x + h.rect.w && y >= h.rect.y && y < h.rect.y + h.rect.h);
    expect(hit).toBeDefined(); hit!.act({ button: 0, x, y } as any);
  };
  click("Jump"); expect(a.zoomed).toBeNull();
  expect(m.rows(a.panelValue("p"), 0, "", a.state("p").open)[a.state("p").sel]?.id).toBe("target");
  click("Choices"); expect(a.overlay?.kind).toBe("menu");
  expect((a.overlay as any).items.map((i: any) => i.text)).toEqual(["First", "Last"]);
  expect((a.overlay as any).ctx.panel).toBe("p");
  a.overlay = null;
  click("Plain"); expect(a.zoomed).toBe("p");
});

test("text parents reserve a control marker in wrapping and toggle on its hit", async () => {
  mockRenderer();
  const { App, Screen, drawRow } = await import("./app");
  const { Palette } = await import("./theme");
  for (const markdown of [false, true]) for (const expanded of [false, true]) {
    const screen = new Screen({} as any, {});
    const a = new App({ requestRender() {} } as any, screen, "unused"); screen.app = a;
    a.pal = new Palette({}, false);
    a.ws.entries.set("view/p", { kind: "panel", items: [{ id: "parent", type: "text", text: "abcd efgh ijkl", wrap: true,
      format: markdown ? "markdown" : "plain", expanded, command: "client.panel", args: { action: "unknown" }, children: [{ text: "Child" }] }] });
    const rows = m.rows(a.panelValue("p")), row = rows[0];
    const writes: { s: string; x: number; y: number; fg: unknown }[] = [], hits: any[] = [];
    const buf = { drawText: (s: string, x: number, y: number, fg: unknown) => writes.push({ s, x, y, fg }), fillRect() {} };
    const height = drawRow(a, buf as any, { x: 0, y: 0, w: 14, h: 8 }, row, false, 0, (x, w, chip, y = 0, column) => hits.push({ x, w, chip, y, column, i: 0 }));
    expect(height).toBe(2);
    const marker = writes.find(w => w.s === (expanded ? "▾ " : "▸ "));
    expect(marker).toEqual({ s: expanded ? "▾ " : "▸ ", x: 0, y: 0, fg: a.pal.color("control") });
    expect(writes.some(w => w.x === 2 && w.y === 1 && w.s.includes("ijkl"))).toBe(true);
    a.listed.set("p", { rows, hits, area: { x: 0, y: 0, w: 14, h: 8 } } as any);
    (screen as any).click("p", "p", { button: 0, x: 0, y: 0 }, {});
    expect(a.state("p").open.parent).toBe(!expanded);
    expect(a.message).not.toContain("unknown");
  }
});

test("transaction notices name changed keys, not guessed windows or internal ids", async () => {
  mockRenderer();
  const { App } = await import("./app");
  const a = new App({ requestRender() {} } as any, {} as any, "unused");
  (a as any).actualAuthor = "client:self:12";
  a.ws.load({ epoch: "e", seq: 0, entries: {}, extensions: { workspaces: { manifest: { title: "Workspaces" } } } });
  const cases = [
    ["client:e:25", "p:owner", "layout/main", "Layout changed elsewhere"],
    ["client:e:26", "p:owner", "doc/settings/theme", "Workspace changed elsewhere"],
    ["client:e:27", "extension:workspaces", "layout/main", "Workspaces changed the layout"],
    ["client:e:27", "extension:workspaces", "doc/folders", "Workspaces changed the workspace"],
    ["ext:workspaces", "", "layout/main", "Workspaces changed the layout"],
    ["client:self:12", "p:owner", "layout/main", "keep"],
    ["client:self:12", "p:owner", "doc/settings/theme", "keep"],
    ["tui:other", "", "doc/settings/theme", "Workspace changed elsewhere"],
  ];
  cases.forEach(([author, actor, key, expected], index) => {
    a.message = "keep";
    a.onNotify("event", { epoch: "e", seq: index + 1, type: "entries", data: { author, actor, txn: 1827,
      changes: [{ key, value: {}, version: index + 1 }] } });
    expect(a.message).toBe(expected);
  });
});

test("trailing Working follows output above the composer without disturbing manual scroll or reveal", async () => {
  mockRenderer();
  const { App, Screen, FEATURES } = await import("./app");
  const screen = new Screen({} as any, {});
  const a = new App({ requestRender() {} } as any, screen, "unused"); screen.app = a;
  const output = Array.from({ length: 40 }, (_, i) => ({ id: `m:${i}`, type: "text", fold: 1, expanded: true, text: `Reply ${i}` }));
  const working = { id: "working:u", text: "Working", style: "dim", spinner: true };
  const panel = { kind: "panel", follow: true, items: [...output,
    { id: "compose", type: "composer", pin: "bottom", placeholder: "Message Pi", command: "agents.send" }, working] };
  a.ws.entries.set("view/p", panel);
  const leaf = { view: "p", rect: { x: 0, y: 0, w: 80, h: 14 }, inner: { x: 1, y: 1, w: 78, h: 12 }, path: [] };
  a.leaves = [leaf as any];
  const painted: Array<{ text: string; y: number }> = [];
  const draw = () => { painted.length = 0; (screen as any).pane({ drawText(text: string, _x: number, y: number) {
    painted.push({ text, y });
  }, fillRect() {} }, leaf, 0); };
  const st = a.state("p");
  const selected = () => m.rows(panel, st.page, st.filter, st.open, FEATURES)[st.sel]?.id;
  draw();
  expect(selected()).toBe("working:u");
  expect(painted.find(x => x.text.includes("Working"))!.y).toBeLessThan(painted.find(x => x.text.includes("Message Pi"))!.y);
  panel.items.splice(40, 0, { id: "m:40", type: "text", fold: 1, expanded: true, text: "Newest output" });
  draw(); expect(selected()).toBe("working:u");
  st.manual = true; st.top = 2; st.sel = 2;
  draw(); expect(st.top).toBe(2); expect(selected()).toBe("m:2");
  expect(painted.some(x => x.text.includes("Working"))).toBe(false);
  await a.run("client.panel", { action: "reveal", row: "m:20" }, { panel: "p" });
  draw(); expect(selected()).toBe("m:20");
  await a.run("client.panel", { action: "end" }, { panel: "p" });
  draw(); expect(selected()).toBe("working:u");
});

test("review: paused Up must retain its draft and detail history guards its own presentation", async () => {
  mockRenderer(); const {App,Screen}=await import("./app");
  for(const detail of [false,true]) {
    const screen=new Screen({} as any,{}),a=new App({requestRender(){}} as any,screen,"unused");screen.app=a;
    a.ws.entries.set("view/p",detail?{kind:"panel",list_detail:true,items:[{id:"owner",text:"Owner",detail_panel:{items:[{type:"composer",id:"c",prefill:"draft"}]}}]}:{kind:"panel",items:[{type:"composer",id:"c",prefill:"draft"}]});
    const leaf={view:"p",rect:{x:0,y:0,w:120,h:30},inner:{x:1,y:1,w:118,h:28},path:[]};a.leaves=[leaf] as any;
    const paint=()=>(screen as any).pane({drawText(){},fillRect(){}},leaf,0);paint();
    if(detail)a.state("p").detailFocus=true;
    a.composerCommand({panel:"p",row:"c",action:"focus"},{});paint();
    const c=a.state(detail?"p#detail":"p").composers.get("c")!;c.recordSubmission("old");c.editor.cursor=0;
    if(detail) {
      expect(a.guardComposer("p#detail","c","owner")).toBe(true);
      a.composerCommand({panel:"p",row:"c",action:"previous"},{});expect(c.editor.string()).toBe("old");
    } else {
      a.invalidateInput();expect(a.guardComposer("p","c")).toBe(false);
      a.onKey({name:"up",sequence:"\u001b[A"} as any);expect(c.editor.string()).toBe("draft");
    }
  }
});

test("review: oversized submission and refused paste preserve history state", () => {
  const c=new m.Composer({max_bytes:5,prefill:"draft"});c.recordSubmission("old");c.navigateHistory(-1);
  expect(c.insert("TOO LONG")).toBe("refused");c.navigateHistory(1);expect(c.editor.string()).toBe("draft");
  const row={max_bytes:65536,prefill:"x".repeat(70000),clear_on_submit:true};
  const oversized=new m.Composer(row);expect(oversized.beginSend(row)).not.toBeNull();
  expect(oversized.sending).toBeNull();expect(oversized.recoveries).toEqual([]);
  oversized.editor=new m.Editor("");expect(oversized.navigateHistory(-1)).toBe("ignored");
});

test("history arrows and public actions are input-local drafts, never sends", async () => {
  mockRenderer();
  const {App,Screen}=await import("./app");
  const a=new App({requestRender(){}} as any,{} as any,"unused");withComposerViewport(a,Screen);
  a.ws.entries.set("view/p",{kind:"panel",items:[{type:"composer",id:"c",prefill:"draft"}]});
  a.leaves=[{view:"p"}] as any;a.composerCommand({panel:"p"},{});
  const c=a.state("p").composers.get("c")!;c.recordSubmission("old\nmessage");
  a.peer={call:()=>{throw new Error("recall must never send");}} as any;
  paintComposerViewport(a,Screen);
  a.onKey({name:"up",sequence:"\u001b[A"} as any);a.onKey({name:"up",sequence:"\u001b[A"} as any);
  expect(c.editor.string()).toBe("old\nmessage");expect(c.editor.cursor).toBe(0);
  paintComposerViewport(a,Screen);a.composerCommand({panel:"p",action:"next"},{});
  expect(c.editor.string()).toBe("draft");expect(c.editor.cursor).toBe(0);
  paintComposerViewport(a,Screen);a.composerCommand({panel:"p",action:"previous"},{});
  c.insert("edited ");c.navigateHistory(1);expect(c.editor.string()).toBe("edited old\nmessage");
  expect(c.recoveries).toEqual([]);expect(c.sending).toBeNull();
});

test("two queue submissions retain each unconfirmed recovery in either reply order", async () => {
  mockRenderer();
  const { App,Screen } = await import("./app");
  for (const reverse of [false,true]) {
    const a = new App({requestRender() {}} as any, {} as any, "unused");withComposerViewport(a,Screen);
    const item = {type:"composer",id:"c",command:"fixture.queue",clear_on_submit:true};
    a.ws.entries.set("view/p",{kind:"panel",items:[item]}); a.leaves=[{view:"p"}] as any;
    a.composerCommand({panel:"p"},{});
    const c=a.state("p").composers.get("c")!;
    const replies:Array<{resolve:(value:any)=>void;reject:(error:any)=>void}>=[];
    a.peer={closed:false,call:()=>new Promise((resolve,reject)=>replies.push({resolve,reject}))} as any;
    c.editor.insert("A"); a.sendComposer("p",m.rows({items:[item]})[0],c,{});
    c.editor.insert("B"); a.sendComposer("p",m.rows({items:[item]})[0],c,{});
    const fail=()=>replies[0].reject(Object.assign(new Error("not admitted"),{kind:"overloaded"}));
    const admit=()=>replies[1].resolve({outcome:"recorded",delivery:"B"});
    if (reverse) {admit();await Promise.resolve();fail();} else {fail();await Promise.resolve();admit();}
    await Promise.resolve();await Promise.resolve();
    expect(c.recoveries.map(r=>r.text)).toEqual(["A"]);
    a.composerCommand({panel:"p",row:"c",action:"recover",submission:c.recoveries[0].id},{});
    expect(c.editor.string()).toBe("A");expect(replies.length).toBe(2);
  }
});

test("explicit composer Edit uses the target panel content, limit and lifetime", async () => {
  mockRenderer();
  const { App } = await import("./app");
  for (const target of [null,{type:"composer",id:"c",max_bytes:3},{type:"composer",id:"c",max_bytes:32}]) {
    const a = new App({requestRender() {}} as any, {} as any, "unused");
    a.ws.entries.set("view/p",{kind:"panel",items:[{type:"composer",id:"c",max_bytes:65536}]});
    if (target) a.ws.entries.set("view/q",{kind:"panel",items:[target]});
    a.leaves=[{view:"p"},{view:"q"}] as any;
    a.composerCommand({panel:"q",row:"c",action:"edit",text:"four"},{panel_view:"p"});
    if (!target) expect(a.state("q").composers.size).toBe(0);
    else expect(a.state("q").composers.get("c")!.editor.string()).toBe(target.max_bytes===3 ? "" : "four");
  }
});

test("popup Edit resolves both declared view and popup key into the displayed input", async () => {
  mockRenderer();const {App}=await import("./app");
  for(const panel of ["q","@popup"]) {
    const a=new App({requestRender(){}} as any,{} as any,"unused");
    a.ws.entries.set("view/p",{kind:"panel",items:[]});
    a.ws.entries.set("view/q",{kind:"panel",items:[{type:"composer",id:"c",command:"fixture.queue"}]});
    a.leaves=[{view:"p"}] as any;a.overlay={kind:"popup",view:"q",width:70,ctx:{}};
    a.composerCommand({panel:"@popup",row:"c",action:"focus"},{panel_view:"q"});
    a.composerCommand({panel,row:"c",action:"edit",text:"popup draft"},{panel:"@popup",panel_view:"q"});
    expect(a.state("@popup").composers.get("c")!.editor.string()).toBe("popup draft");
    expect(a.pstate.get("q")?.composers.size ?? 0).toBe(0);
    expect(a.overlay?.kind).toBe("popup");
    a.onKey({name:"x",sequence:"x"} as any);
    expect(a.state("@popup").composers.get("c")!.editor.string()).toBe("popup draftx");
  }
});

test("Edit from queue history transfers keyboard focus only after successful input restoration", async () => {
  mockRenderer();const {App,Screen}=await import("./app");
  for(const newer of [false,true]) {
    const a=new App({requestRender(){}} as any,{} as any,"unused");
    a.ws.entries.set("view/p",{kind:"panel",items:[{type:"composer",id:"c",command:"fixture.queue"}]});
    a.ws.entries.set("view/queue",{kind:"panel",items:[{text:"Edit",command:"agents.send_edit"}]});
    a.leaves=[{view:"p",path:[]}] as any;a.composerCommand({panel:"p",row:"c"},{});
    if(newer)a.state("p").composers.get("c")!.editor.insert("newer");
    a.overlay={kind:"popup",view:"queue",width:70,ctx:{}};
    a.peer={call:async()=>({client:{composer:{panel:"p",row:"c",action:"edit",text:"restored"}}})} as any;
    await a.run("agents.send_edit",{}, {panel:"@popup",panel_view:"queue"});
    expect(a.state("p").composers.get("c")!.editor.string()).toBe(newer ? "newer" : "restored");
    expect<string|null>(a.overlay?.kind ?? null).toBe(newer ? "popup" : null);
    if(!newer) {paintComposerViewport(a,Screen);a.onKey({name:"x",sequence:"x"} as any);expect(a.state("p").composers.get("c")!.editor.string()).toBe("restoredx");}
  }
});

test("crowded message statuses never hide the composer controls in a short pane", async () => {
  mockRenderer();
  const { App, Screen } = await import("./app");
  const screen = new Screen({} as any, {});
  const a = new App({requestRender() {}} as any, screen, "unused"); screen.app = a;
  const settled = Array.from({length:12}, (_,i) => ({id:`settled-${i}`,text:`Delivered ${i}`}));
  const panel = {kind:"panel",items:[...settled,
    {id:"more",text:"6 more queued",pin:"bottom"},
    {id:"send-a",text:"Queued A",pin:"bottom"}, {id:"send-b",text:"Queued B",pin:"bottom"},
    {id:"compose",type:"composer",pin:"bottom",placeholder:"Message human",command:"fixture.queue"}]};
  a.ws.entries.set("view/p",panel);
  const leaf = {view:"p",rect:{x:0,y:0,w:80,h:12},inner:{x:1,y:1,w:78,h:10},path:[]};
  a.leaves = [leaf as any];
  const painted:string[]=[];
  (screen as any).pane({drawText(text:string) {painted.push(text);},fillRect() {}},leaf,0);
  expect(painted.some(text=>text.includes("Message human"))).toBe(true);
  expect(painted.some(text=>text.includes("Send"))).toBe(true);
});

test("Stack clipping preserves native buffer API and keeps hidden spinners asleep",async()=>{
  const {Spinner,FRAMES}=await import("./spinner");let scheduled=0;
  const spinner=new Spinner(()=>{},((()=>{scheduled++;return 1;}) as any),(()=>{}) as any);
  const calls:string[]=[],base={drawText(..._args:any[]){},fillRect(..._args:any[]){},pushScissorRect(..._args:any[]){calls.push("push");},popScissorRect(){calls.push("pop");},extra(){return this===base;}};
  spinner.begin(40,20);const buf=spinner.buffer(base);expect(buf.extra()).toBe(true);
  buf.pushScissorRect(0,5,40,5);const marked=spinner.buffer(buf,true,{x:0,y:0,w:40,h:20});
  marked.drawText(FRAMES[0],0,1);spinner.finish();expect(scheduled).toBe(0);
  marked.drawText(FRAMES[0],0,5);spinner.finish();expect(scheduled).toBe(1);
  buf.popScissorRect();expect(calls).toEqual(["push","pop"]);expect(spinner.points).toEqual([[0,5]]);
});

test("spinner tick is client-local and armed only for painted, uncovered glyphs", async () => {
  const { Spinner, labels } = await import("./spinner");
  let callback: (() => void) | null = null, scheduled = 0, canceled = 0, redraws = 0;
  const clock = new Spinner(() => redraws++, ((fn: () => void, ms: number) => {
    expect(ms).toBe(100); callback = fn; scheduled++; return 1;
  }) as any, (() => { callback = null; canceled++; }) as any);
  const raw = { drawText(..._args:unknown[]) {}, fillRect(..._args:unknown[]) {} };
  const item = { text: "Working", spinner: true };
  clock.begin(30, 10); clock.finish(); expect(clock.armed).toBe(false); expect(scheduled).toBe(0);
  const paint = () => {
    clock.begin(30, 10);
    clock.buffer(raw, true).drawText(labels(item, clock.frame).text, 1, 1);
    clock.finish();
  };
  paint(); expect(clock.armed).toBe(true); expect(scheduled).toBe(1);
  paint(); expect(clock.frame).toBe(0); expect(scheduled).toBe(1); // redraws never reset or advance it
  callback!(); expect(clock.frame).toBe(1); expect(redraws).toBe(1);
  paint(); expect(scheduled).toBe(2);
  clock.buffer(raw).fillRect(0, 0, 30, 10); clock.finish();
  expect(clock.armed).toBe(false); expect(canceled).toBe(1);
  clock.begin(30, 10);
  clock.buffer(raw, true).drawText("⠙ Working", 50, 1); clock.finish();
  expect(clock.armed).toBe(false); expect(scheduled).toBe(2); // offscreen
  expect(item.text).toBe("Working");
});

test("spinner rows and badges retain static text and palette style", async () => {
  mockRenderer();
  const { drawRow } = await import("./app");
  const { Palette } = await import("./theme");
  const writes: string[] = [];
  const buf = { drawText: (s: string) => writes.push(s), fillRect() {} };
  const a = { pal: new Palette({}, false) } as any;
  const rows = m.rows({ items: [{ type: "text", text: "Pi · Working", spinner: true },
    { text: "Activity", badges: [{ text: "Working", style: "warn", spinner: true }] }] });
  for (const row of rows) drawRow(a, buf as any, { x: 0, y: 0, w: 70, h: 4 }, row, false, 0, () => {});
  expect(writes.join("\n")).toContain("⠋ Pi · Working");
  expect(writes.join("\n")).toContain("⠋ Working");
});

test("current marker alone is accent; ordinary and wrapped labels retain style under independent selection", async () => {
  mockRenderer();
  const { drawRow } = await import("./app");
  const { Palette } = await import("./theme");
  for (const style of [undefined, "bold", "error"]) for (const wrapped of [true, false]) {
    for (const selected of [false, true]) for (const themedSelection of [false, true]) for (const width of [8, 48]) {
      const pal = new Palette(themedSelection ? { palette: { selection: "blue", selection_text: "white" } } : {}, false);
      const source = { items: [{ type: wrapped ? "text" : "item", text: "workspace label",
        wrap: wrapped, style, current_when: { layout: "main" } }] };
      const value = m.markCurrent(source, "main");
      expect(value.items[0].style).toBe(style);
      const paint = (panel: any) => {
        const writes: { text: string; x: number; y: number; fg: unknown; attr: number }[] = [];
        const buf = { drawText: (text: string, x: number, y: number, fg: unknown, _bg: unknown, attr: number) => writes.push({ text, x, y, fg, attr }), fillRect: () => {} };
        drawRow({ pal } as any, buf as any, { x: 0, y: 0, w: width, h: 4 }, m.rows(panel)[0], selected, 0, () => {});
        return writes;
      };
      const writes = paint(value), marker = writes.find(w => w.text === "* ")!;
      expect(marker.fg).toBe(pal.color("accent"));
      expect(marker.attr & attributes.BOLD).toBe(0);
      expect(marker.x).toBe(0);
      const labels = writes.filter(w => w.text.trim() && w !== marker);
      expect(labels.length).toBeGreaterThan(0);
      const expectedFg = selected && themedSelection ? pal.color("selection_text") : pal.style(style ?? (wrapped ? "muted" : null))[0];
      for (const write of labels) {
        expect(write.fg).toBe(expectedFg);
        expect(write.attr).toBe((style === "bold" ? attributes.BOLD : 0) | (selected && !themedSelection ? attributes.INVERSE : 0));
      }
      expect(paint(m.markCurrent(source, "other")).filter(w => w.text.trim())).toEqual(labels);
    }
  }
});

// The model fixture alone cannot catch a renderer flattening away the styles.
test("markdown spans keep roles and attributes in text, framed messages and cards", async () => {
  mockRenderer();
  const { drawRow } = await import("./app");
  const { Palette } = await import("./theme");
  const source = "#### _Heading_\n*Italic* [Docs](https://example.org) `Code`\n> Quote\n---\n| Header | `Code` |\n| --- | --- |\n| cell | [Docs](https://example.org) |";
  for (const item of [
    { type: "text", format: "markdown", text: source },
    { type: "message", format: "markdown", title: "Pi", body: source },
    { type: "message", look: "card", format: "markdown", title: "Pi", body: source },
    { type: "message", look: "card", frame: true, format: "markdown", title: "Pi", body: source },
  ]) {
    const pal = new Palette({}, false);
    const writes: { text: string; x: number; y: number; fg: unknown; bg: unknown; attr: number }[] = [];
    const buf = { drawText: (text: string, x: number, y: number, fg: unknown, bg: unknown, attr: number) => writes.push({ text, x, y, fg, bg, attr }), fillRect: () => {} };
    const row = m.rows({ items: [item] })[0];
    drawRow({ pal } as any, buf as any, { x: 0, y: 0, w: 60, h: 30 }, row, false, 0, () => {});
    const find = (label: string) => {
      const found = writes.find((w) => w.text.includes(label));
      expect(found, label).toBeDefined();
      return found!;
    };
    expect(find("Heading").fg).toBe(pal.color("heading"));
    expect(find("Heading").attr).toBe(attributes.BOLD | attributes.ITALIC);
    expect(find("Italic").attr).toBe(attributes.ITALIC);
    expect(find("Docs").fg).toBe(pal.color("link"));
    expect(find("Docs").attr).toBe(attributes.UNDERLINE);
    expect(find("Quote").fg).toBe(pal.color("dim"));
    expect(find("Code").fg).toBe(pal.color("muted"));
    const header = find("Header"), separator = find("────────┼──────");
    expect(header.attr).toBe(attributes.BOLD);
    expect(separator.fg).toBe(pal.color("border"));
    expect(separator.y).toBe(header.y + 1);
    expect(find("cell").y).toBe(header.y + 2);
    const headerCode = writes.find((w) => w.y === header.y && w.text === "Code");
    expect(headerCode?.fg).toBe(pal.color("muted"));
    expect(headerCode?.attr).toBe(attributes.BOLD);
  }
  // Drawing positions and final clipping must use the model's emoji-presentation width correction too.
  const pal = new Palette({}, false), writes: { text: string; x: number; y: number }[] = [];
  const buf = { drawText: (text: string, x: number, y: number) => writes.push({ text, x, y }), fillRect: () => {} };
  const row = m.rows({ items: [{ type: "text", format: "markdown", text: "| h |\n| --- |\n| #\ufe0f#\ufe0f#\ufe0f |" }] })[0];
  drawRow({ pal } as any, buf as any, { x: 0, y: 0, w: 5, h: 3 }, row, false, 0, () => {});
  expect(writes.filter((w) => w.y === 2).map((w) => w.text).join("")).toBe(" #\ufe0f… ");
  expect(writes.some((w) => /[│├┤]/u.test(w.text))).toBe(false);
  for (const write of writes) expect(write.x + m.markdownWidth(write.text)).toBeLessThanOrEqual(5);
});

for (const markdown of [true, false]) test(`${markdown ? "markdown paragraph" : "plain message"} draws every presentation-sequence character across wrapped lines`, async () => {
  mockRenderer();
  const { drawRow } = await import("./app");
  const { Palette } = await import("./theme");
  const source = "#\ufe0f".repeat(3), pal = new Palette({}, false);
  const writes: { text: string; x: number; y: number }[] = [];
  const buf = { drawText: (text: string, x: number, y: number) => writes.push({ text, x, y }), fillRect: () => {} };
  const item = markdown ? { type: "text", format: "markdown", text: source } : { type: "message", title: "Pi", body: source };
  const row = m.rows({ items: [item] })[0];
  const height = drawRow({ pal } as any, buf as any, { x: 0, y: 0, w: markdown ? 3 : 5, h: 20 }, row, false, 0, () => {});
  const body = writes.filter((w) => markdown || w.x >= 2 && w.y > 0 && w.y < height - 1);
  expect(body.map((w) => w.text).join("")).toBe(source);
  expect(body.map((w) => w.y)).toEqual(markdown ? [0, 1, 2] : [1, 2, 3]);
  for (const write of body) {
    expect(write.text.endsWith("…")).toBe(false);
    expect(m.markdownWidth(write.text)).toBeLessThanOrEqual(3);
  }
});
