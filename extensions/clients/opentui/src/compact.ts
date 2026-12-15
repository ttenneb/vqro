/** Optional panel chrome; ordinary rows remain the fallback for unaware clients. */
import * as m from "./model";
type Json = any;
export function option(value: Json, page: number, field: string): Json {
  const pg = Array.isArray(value.pages) && value.pages.length ? value.pages[Math.min(page,value.pages.length-1)] : value;
  return pg && Object.hasOwn(pg,field) ? pg[field] : value[field];
}
export function defaultSort(value: Json, page: number): number|null {
  const index=(m.declared(value,page,"sorts") ?? []).findIndex(s=>s?.default===true);
  return index>=0?index:null;
}
export function menus(value: Json, page: number, filter: string, facets: Record<string,string>, sort: number|null, features: string[]): Json[] {
  if (option(value,page,"compact_facets") !== true) return [];
  const out: Json[] = m.facetCounts(value,page,filter,facets,features).map(f => ({
    text:`${f.label}: ${f.values.find(v=>v.value===f.chosen)?.label ?? "All"} ▾`,
    menu:[{label:"All",command:"client.panel",args:{action:"facet",key:f.key,value:null}},
      ...f.values.map(v=>({label:v.label,command:"client.panel",args:{action:"facet",key:f.key,value:v.value}}))]
  }));
  const sorts = m.declared(value,page,"sorts");
  if (sorts?.length) out.push({text:`Sort: ${m.sortLabel(value,page,sort)} ▾`,menu:[
    {label:"given order",command:"client.panel",args:{action:"sort"}},
    ...sorts.map(s=>({label:s.label ?? s.key,command:"client.panel",args:{action:"sort",key:s.key}}))]});
  return out;
}
export function layout(controls: Json[], width: number, cells: (s:string)=>number): {x:number,y:number,w:number,menu:Json}[] {
  let x=0,y=0;
  return controls.map((menu,i)=>{
    const w=Math.min(width,cells(menu.text));
    if (i>0 && ((width<96 && i%2===0) || x+w>width)) {x=0;y++;}
    const out={x,y,w,menu}; x+=w+3; return out;
  });
}
