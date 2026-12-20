import { expect, test } from "bun:test";
import { join } from "path";
import * as s from "./stack";
import * as a from "./adaptive";
import * as m from "./model";
const fixturePath = process.env.STACK_FIXTURE ?? join(import.meta.dir, "../../../../tests/fixtures/client/stack.json");
const fixture = () => Bun.file(fixturePath).json();
test("Stack allocation independently conforms to frozen shared fixtures", async () => {
  for (const c of (await fixture()).allocation) {
    const entries = c.entries ?? Array.from({length:c.repeat.count}, () => c.repeat.entry);
    const got = s.allocate(entries, c.rows, c.columns);
    for (const [key,want] of Object.entries(c.expected)) expect((got as any)[key],`${c.name}.${key}`).toEqual(want);
  }
});
test("disposable Stack geometry is cached independently of live child content and bounded",()=>{
  const cache=new s.GeometryCache(2,2048),node={id:"s"},entries=[{size:{cells:8}}];
  const first=cache.get("s",node,entries,20,80,"");expect(cache.get("s",node,entries,20,80,"")).toBe(first);
  cache.get("b",{},entries,20,80,"");cache.get("c",{},entries,20,80,"");expect(cache.size).toBe(2);expect(cache.bytes).toBeLessThanOrEqual(2048);
  expect(cache.get("huge",{text:"x".repeat(2000)},entries,20,80,"").extent).toBe(10);expect(cache.size).toBe(2);
});
test("outer anchors survive appends and choose the nearest surviving sibling on deletion",()=>{
  const st=s.local(),entries=["a","b","c","d"].map(id=>({id,size:{cells:6}}));s.reconcile(st,entries);
  const g=s.allocate(entries,10,80);s.scrollTo(st,entries,g,g.title_rows[2]+2);
  const appended=[...entries,{id:"e",size:{cells:6}}];s.reconcile(st,appended);s.anchored(st,appended,s.allocate(appended,10,80));expect(st.anchor?.id).toBe("c");
  const removed=appended.filter(e=>e.id!=="c");s.reconcile(st,removed);s.anchored(st,removed,s.allocate(removed,10,80));expect(st.anchor).toEqual({id:"d",offset:0});
});
test("adaptive omission retains declaration-derived IDs of rows without explicit IDs",()=>{
  const panel={adaptive:{below_rows:10},items:[{text:"omit",compact:"omit"},{text:"second",children:[{text:"child"}]}]};
  const value=a.project(panel,4,40,[],()=>null).value;
  expect(value.items[0].id).toBe("1");expect(value.items[0].children[0].id).toBe("1/0");
});
test("visible index ranges use wide half-open offsets, independently of paint",()=>{
  const mixed=s.allocate([{size:{cells:8}},{size:{cells:14}},{expanded:false}],20,80);
  expect(s.visible(mixed,0,20)).toEqual({start:0,end:2});expect(s.visible(mixed,9,20)).toEqual({start:0,end:3});expect(s.visible(mixed,0,0)).toEqual({start:0,end:0});
  const wide=s.allocate(Array.from({length:128},()=>({size:{cells:65535}})),40,80);
  expect(s.visible(wide,wide.max_scroll,40)).toEqual({start:127,end:128});
});
test("shared local expansion fixtures isolate windows and retire deleted overrides",async()=>{
  const f=(await fixture()).local_expansion;
  for(const c of f.windows) {
    const state=s.local();state.expanded=new Map(Object.entries(c.overrides));s.reconcile(state,f.entries);
    const effective=f.entries.map((e:any)=>({...e,expanded:state.expanded.get(e.id)??e.expanded}));
    expect(s.allocate(effective,40,80).body_rows,c.name).toEqual(c.body_rows);
    s.reconcile(state,[]);s.reconcile(state,f.entries);
    expect(Object.fromEntries(state.expanded)).toEqual(f.restored_after_deletion.overrides);
    expect(s.allocate(f.entries,40,80).body_rows).toEqual(f.restored_after_deletion.body_rows);
  }
});
test("shared title facts use publisher status and generic terminal observations only",async()=>{
  for(const c of (await fixture()).title_status)expect(s.titleStatus(c.entry,c.view,c.resource),c.name).toEqual(c.expected);
});
test("shared nested clipping cases require all ancestor intersections and complete context",async()=>{
  for(const c of (await fixture()).clipping)expect(s.clippedDecision(c),c.name).toBe(c.expected);
});
test("shared omission safety keeps all declared interactive surfaces and their ancestors",async()=>{
  for(const row of (await fixture()).omission_rejections) {
    const panel={adaptive:{below_rows:20},items:[{...row,id:"row",compact:"omit"}]};
    expect(a.project(panel,6,40,[],()=>null).value.items.length,row.text).toBe(1);
  }
  for(const c of (await fixture()).future_conditions)expect(a.project(c.panel,20,80,[],()=>null).value.items[0].text,c.name).toBe(c.expected_text);
});
test("shared occurrence selectors survive reorder/zoom and refuse ambiguity or mismatch",async()=>{
  const f=await Bun.file(join(import.meta.dir,"../../../../tests/fixtures/client/stack-occurrence.json")).json();
  for(const c of f.cases){const tree=structuredClone(f.tree);if(c.reorder)tree.children.reverse();const got=s.resolve(tree,c.view,c.occurrence);expect(got.kind,c.name).toBe(c.expected??"ok");if(c.path)expect(got.path,c.name).toEqual(c.path);}
  expect(s.resolve(f.nested.tree,f.nested.view,f.nested.occurrence).path).toEqual(f.nested.path);
  expect(s.resolve(f.duplicate_inside_entry.tree,f.duplicate_inside_entry.view,f.duplicate_inside_entry.occurrence).kind).toBe("ambiguous");
});
test("O5 shared toolbar profiles/compact variants preserve declaration IDs, owners and input args",async()=>{
  const f=await fixture(),toolbar=f.toolbar_presentation,features=[...m.BASE_FEATURES,"composer"];
  for(const c of toolbar.cases) {
    const projected=a.project(toolbar.panel,c.rows,c.columns,c.bindings,(key:string)=>f.presentation.records[key],features).value;
    const rows=m.rows(projected,0,"",{},features);
    expect(rows.map(r=>r.id),c.name).toEqual(c.ids);expect(rows.map(r=>r.item.text),c.name).toEqual(c.texts);
    const input=rows.find(r=>r.id==="toolbar-input")!;expect(input.item.command).toBe("example.send");expect(input.item.args).toEqual({target:"exact"});
    expect(m.declaredComposers(toolbar.panel,features).rows.has("toolbar-input")).toBe(true);
    expect(m.declaredComposers(projected,features).owners.get("toolbar-tool")?.has("toolbar-detail")).toBe(true);
  }
  const page=a.project({adaptive:{below_rows:20},pages:[{toolbar:[{type:"text",text:"omit",compact:"omit"},{text:"stay"}],items:[]}]},6,40,[],()=>null).value.pages[0];
  expect(page.toolbar.map((row:any)=>row.id)).toEqual(["toolbar/1"]);
  const filtered={adaptive:{below_rows:20},toolbar:[{type:"text",text:"legacy fallback",requires_absent:["composer"]},{type:"text",text:"optional",compact:"omit"},{type:"composer",command:"send"}],items:[]};
  const projected=a.project(filtered,6,40,[],()=>null,features).value;
  expect(m.rows(projected,0,"",{},features).map(row=>row.id)).toEqual(["toolbar/1"]);
  expect(m.declaredComposers(filtered,features).rows.has("toolbar/1")).toBe(true);
});
test("safe arithmetic refuses impossible extents, without allocating a virtual buffer", () => {
  expect(() => s.allocate([{size:{cells:Number.MAX_SAFE_INTEGER}}], 10,80)).toThrow();
});
test("shared occurrence-local profile and compact cases preserve source IDs and input", async () => {
  const f = (await fixture()).presentation;
  for (const c of f.cases) {
    const got = a.project(f.panel,c.rows,c.columns,c.bindings,(key:string)=>f.records[key]);
    expect(got.compact,c.name).toBe(c.compact); expect(got.axes,c.name).toEqual(c.axes);
    expect(got.value.items.map((r:any)=>r.id),c.name).toEqual(c.ids);
    expect(got.value.items.map((r:any)=>r.text),c.name).toEqual(c.texts);
    const draft = got.value.items.find((r:any)=>r.id==="draft");
    expect(draft.args).toEqual({target:"exact"}); expect(draft.command).toBe("example.send");
  }
});
test("shared visible-input guard consumes reveal and never mistakes clipping for resize", async () => {
  for (const c of (await fixture()).visibility) expect(s.inputDecision(c),c.name).toBe(c.expected);
});
test("adaptive hints cannot hide warning/control descendants or mutate command identity", () => {
  const panel={adaptive:{below_rows:10},items:[{id:"parent",compact:"omit",children:[{id:"send",type:"composer",command:"exact"}]},
    {id:"warning",style:"warn",compact:"omit"},{id:"row",command:"original",compact:{text:"short",command:"other",args:{bad:true}}}]};
  const p=a.project(panel,6,80,[],()=>null).value;
  expect(p.items.map((r:any)=>r.id)).toEqual(["parent","warning","row"]);
  expect(p.items[2].command).toBe("original"); expect(p.items[2].args).toBeUndefined();
  expect(m.declaredComposers(panel,[...m.BASE_FEATURES,"composer"]).rows.has("send")).toBe(true);
});
test("stable entry chain distinguishes duplicate view occurrences across reorder and zoom", () => {
  const one=s.occurrence("main",["stack","a"],[0],"same");
  expect(one).not.toEqual(s.occurrence("main",["stack","b"],[0],"same"));
  expect(one).toEqual(s.occurrence("main",["stack","a"],[0],"same"));
});
test("profile summaries use only the existing numeric fold-line hint", () => {
  const source={adaptive:{below_rows:20},items:[{id:"tool",text:"one\ntwo\nthree",compact:{fold:1}}]};
  expect(a.project(source,10,40,[],()=>null).value.items[0].fold).toBe(1);
  expect(m.fold({type:"text",fold:65535})).toBe(65535);
  expect(m.fold({type:"text",fold:true})).toBe(null);
});
test("paint-time legacy status normalization strips only one leading dot",()=>{
  expect(s.declaredBadge({title_right:"● running",title_right_style:"accent"})?.text).toBe("running");
  expect(s.declaredBadge({title_right:"● ● running",title_right_style:"accent"})?.text).toBe("● running");
  expect(s.declaredBadge({title_right:"●● running",title_right_style:"accent"})?.text).toBe("● running");
  expect(s.declaredBadge({title_right:"prefix ● running",title_right_style:"accent"})?.text).toBe("prefix ● running");
});
test("badge glyph never changes, and roles/text come only from explicit state", () => {
  for(const state of ["running","idle","available","settled","needs_answer","unavailable","ended","view"]) expect(s.badge(state).glyph).toBe("●");
  expect(s.badge("running").role).toBe("accent"); expect(s.badge("needs_answer").role).toBe("warn");
});
