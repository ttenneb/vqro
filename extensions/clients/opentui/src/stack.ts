/** Optional Stack geometry. Logical rows are safe integers, never terminal-sized rectangles. */
type Json = any;
const exact = (n: number) => { if (!Number.isSafeInteger(n) || n < 0) throw new Error("Stack geometry exceeds safe integer range"); return n; };
const add = (a:number,b:number) => exact(a+b);
export function allocate(entries:Json[], rows:number, columns:number) {
  exact(rows); exact(columns);
  const bodies:number[]=[], titles:number[]=[], handles:(number|null)[]=[];
  let required=0, weights=0;
  entries.forEach((e,i)=>{
    required=add(required,1);
    if(e.expanded===false) {bodies.push(0);return;}
    const min=exact(e.min_rows ?? 1);
    if(min<1||min>65535)throw new Error("Invalid Stack minimum");
    const fixed=typeof e.size === "object" ? exact(e.size?.cells) : null;
    if(fixed!==null&&(fixed<1||fixed>65535||Array.isArray(e.size)||Object.keys(e.size).length!==1))throw new Error("Invalid Stack fixed size");
    if(fixed===null&&(!Number.isInteger(e.size??1)||(e.size??1)<1||(e.size??1)>10000))throw new Error("Invalid Stack weight");
    const body=fixed===null?min:Math.max(min,fixed); bodies.push(body);
    required=add(required,add(body,1+(i<entries.length-1?1:0)));
    if(fixed===null) weights=add(weights,exact(e.size ?? 1));
  });
  const remaining=Math.max(0,rows-required); let cumulative=0, prior=0;
  // BigInt avoids unsafe intermediate products while returning cross-language exact integers.
  entries.forEach((e,i)=>{if(e.expanded===false || typeof e.size==="object") return;
    cumulative=add(cumulative,e.size ?? 1);
    const share=weights?Number(BigInt(remaining)*BigInt(cumulative)/BigInt(weights)):0;
    bodies[i]=add(bodies[i],share-prior); prior=share;
  });
  let extent=0;
  entries.forEach((e,i)=>{titles.push(extent);extent=add(extent,1);
    if(e.expanded===false) handles.push(null);
    else {extent=add(extent,bodies[i]);handles.push(extent);extent=add(extent,1+(i<entries.length-1?1:0));}
  });
  const overflow=extent>rows;
  return {body_rows:bodies,title_rows:titles,handle_rows:handles,extent,width:Math.max(0,columns-(overflow?1:0)),overflow,max_scroll:Math.max(0,extent-rows),last_title:titles.at(-1),last_handle:handles.at(-1)};
}
export function visible(geometry:ReturnType<typeof allocate>,scroll:number,rows:number) {
  exact(scroll);exact(rows);if(rows===0)return {start:0,end:0};
  const start=Math.min(scroll,geometry.max_scroll),end=Number(BigInt(start)+BigInt(rows)>BigInt(Number.MAX_SAFE_INTEGER)?BigInt(Number.MAX_SAFE_INTEGER):BigInt(start)+BigInt(rows));
  const partition=(predicate:(index:number)=>boolean)=>{let low=0,high=geometry.title_rows.length;while(low<high){const mid=Math.floor((low+high)/2);if(predicate(mid))low=mid+1;else high=mid;}return low;};
  return {start:partition(i=>(geometry.title_rows[i+1]??geometry.extent)<=start),end:partition(i=>geometry.title_rows[i]<end)};
}
export function inputDecision(c:{label:boolean;warnings:boolean;surface:boolean;cursor?:boolean|null;fits:boolean}) {
  return !c.fits ? "refuse-cannot-fit" : c.label && c.warnings && c.surface && c.cursor!==false ? "forward" : "reveal-consume";
}
export function occurrence(layout:string, chain:string[], leafPath:number[], view:string):string {
  return JSON.stringify([layout,...chain,`leaf:${leafPath.join(",")}`,view]);
}
export interface Selector {entries:{stack_id:string;stack_entry_id:string}[];view:string}
export function selector(chain:string[],view:string):Selector {
  return {entries:Array.from({length:chain.length/2},(_,i)=>({stack_id:chain[i*2],stack_entry_id:chain[i*2+1]})),view};
}
export function selects(value:Json,chain:string[],view:string):boolean {
  return value?.view===view&&Array.isArray(value.entries)&&value.entries.length*2===chain.length&&
    value.entries.every((e:Json,i:number)=>e?.stack_id===chain[i*2]&&e?.stack_entry_id===chain[i*2+1]);
}
export function resolve(tree:Json,view:string,value?:Json):{kind:string;path?:number[]} {
  if(value!==undefined&&(value?.view!==view||!Array.isArray(value?.entries)||value.entries.length>32||value.entries.some((e:Json)=>typeof e?.stack_id!=="string"||!e.stack_id||typeof e?.stack_entry_id!=="string"||!e.stack_entry_id)))return {kind:"invalid"};
  const matches:number[][]=[];
  const walk=(node:Json,path:number[],chain:string[])=>{
    if(!node||typeof node!=="object")return;
    if(node.view===view&&(!value||selects(value,chain,view)))matches.push(path);
    (node.children??[]).forEach((child:Json,i:number)=>walk(child,[...path,i],chain));
    (node.tabs??[]).forEach((entry:Json,i:number)=>walk(entry.node,[...path,i],node.presentation==="stack"?[...chain,node.id,entry.id]:chain));
  };walk(tree,[],[]);
  return matches.length===1?{kind:"ok",path:matches[0]}:{kind:matches.length>1?"ambiguous":"conflict"};
}
const STYLES=["plain","bold","dim","muted","warn","error","ok","accent","heading","control","link","info","you","agent","other_agent","changed"];
export function titleStatus(entry:Json,view:Json,resource:Json) {
  const title=typeof entry?.title==="string"?entry.title:typeof view?.title==="string"?view.title:"";
  if(view?.kind==="terminal") {
    if(resource?.available===false||resource?.stale===true)return {title,status:"unavailable",style:"error"};
    if(resource?.available===true&&resource?.state==="live")return {title,status:"running",style:"accent"};
    if(resource?.state==="finished")return {title,status:"exited",style:"dim"};
    return {title,status:"",style:"dim"};
  }
  const status=view?.kind==="panel"&&typeof view.title_right==="string"?view.title_right:"";
  return {title,status,style:status&&STYLES.includes(view?.title_right_style)?view.title_right_style:"dim"};
}
export function clippedDecision(c:Json) {
  const clips=c.clips as number[][];
  if(!clips.length)return "refuse-cannot-fit";
  const area=clips.reduce((a,b)=>{const x=Math.max(a[0],b[0]),y=Math.max(a[1],b[1]);return [x,y,Math.max(0,Math.min(a[0]+a[2],b[0]+b[2])-x),Math.max(0,Math.min(a[1]+a[3],b[1]+b[3])-y)];});
  const contains=(r:number[])=>r[2]>0&&r[3]>0&&area[2]>0&&area[3]>0&&r[0]>=area[0]&&r[1]>=area[1]&&r[0]+r[2]<=area[0]+area[2]&&r[1]+r[3]<=area[1]+area[3];
  const required=[c.label,c.surface,...c.warnings,...(c.cursor?[c.cursor]:[])],width=Math.max(...required.map(r=>r[0]+r[2]))-Math.min(...required.map(r=>r[0])),height=Math.max(...required.map(r=>r[1]+r[3]))-Math.min(...required.map(r=>r[1]));
  return inputDecision({label:contains(c.label),warnings:c.warnings.every(contains),surface:contains(c.surface),cursor:c.cursor?contains(c.cursor):null,fits:c.fits&&width<=area[2]&&height<=area[3]&&required.every(r=>r[2]>0&&r[3]>0)});
}
export function badge(state:string) {
  const roles:Record<string,string>={running:"accent",working:"accent",idle:"ok",available:"ok",settled:"ok",needs_answer:"warn",requires_action:"warn",blocked:"warn",unavailable:"error",error:"error",failed:"error",ended:"dim",finished:"dim",view:"dim"};
  return {glyph:"●",role:roles[state] ?? "dim",text:state.replaceAll("_"," ")};
}
/** Existing agent title_right declaration; only its dot takes the semantic status colour. */
export function declaredBadge(panel:Json) {
  if(typeof panel?.title_right!=="string"||!panel.title_right)return null;
  const role=STYLES.includes(panel.title_right_style)?panel.title_right_style:"dim";
  return {glyph:"●",role,text:panel.title_right.replace(/^● ?/,"")};
}
/** Disposable geometry only: bounded independently of draft/pending state. */
export class GeometryCache {
  private entries=new Map<string,{node:Json;signature:string;geometry:ReturnType<typeof allocate>;bytes:number}>();
  bytes=0;
  constructor(readonly capacity=128,readonly byteLimit=2*1024*1024) {}
  get(key:string,node:Json,entries:Json[],rows:number,columns:number,signature:string) {
    signature=JSON.stringify([rows,columns,signature]);const cached=this.entries.get(key);
    if(cached&&cached.node===node&&cached.signature===signature)return cached.geometry;
    if(cached){this.entries.delete(key);this.bytes-=cached.bytes;}
    const geometry=allocate(entries,rows,columns),bytes=JSON.stringify(node).length*2+signature.length*2+entries.length*24+key.length*2;
    if(bytes<=this.byteLimit) {
      while(this.entries.size>=this.capacity||this.bytes+bytes>this.byteLimit) {const first=this.entries.entries().next().value;if(!first)break;this.entries.delete(first[0]);this.bytes-=first[1].bytes;}
      this.entries.set(key,{node,signature,geometry,bytes});this.bytes+=bytes;
    }
    return geometry;
  }
  get size(){return this.entries.size;}
}
export interface Local { expanded:Map<string,boolean>; scroll:number; anchor?:{id:string;offset:number}; focused?:string; body:boolean; order:string[] }
export const local = ():Local => ({expanded:new Map(),scroll:0,body:false,order:[]});
/** Reconcile by stable IDs. Live publication never changes geometry or scroll. */
export function reconcile(st:Local, entries:Json[]) {
  const ids=new Set(entries.map(e=>e.id));
  for(const id of st.expanded.keys()) if(!ids.has(id)) st.expanded.delete(id);
  const nearest=(id:string)=>{
    const at=st.order.indexOf(id),right=st.order.slice(Math.max(0,at+1)).find(x=>ids.has(x)),left=st.order.slice(0,Math.max(0,at)).reverse().find(x=>ids.has(x));
    return right??left??entries[Math.max(0,Math.min(at,entries.length-1))]?.id;
  };
  if(st.focused && !ids.has(st.focused)) {st.focused=nearest(st.focused);st.body=false;}
  if(st.anchor && !ids.has(st.anchor.id)) st.anchor={id:nearest(st.anchor.id),offset:0};
  st.order=entries.map(e=>e.id);
}
export function anchored(st:Local, entries:Json[], geometry:ReturnType<typeof allocate>) {
  const i=st.anchor?entries.findIndex(e=>e.id===st.anchor!.id):-1;
  if(i>=0) st.scroll=geometry.title_rows[i]+Math.min(st.anchor!.offset,Math.max(0,(geometry.title_rows[i+1]??geometry.extent)-geometry.title_rows[i]-1));
  st.scroll=Math.max(0,Math.min(geometry.max_scroll,st.scroll));
}
export function scrollTo(st:Local, entries:Json[], geometry:ReturnType<typeof allocate>, to:number) {
  st.scroll=Math.max(0,Math.min(geometry.max_scroll,to));
  let i=geometry.title_rows.findLastIndex(y=>y<=st.scroll); if(i<0)i=0;
  st.anchor=entries[i]?{id:entries[i].id,offset:st.scroll-geometry.title_rows[i]}:undefined;
}
