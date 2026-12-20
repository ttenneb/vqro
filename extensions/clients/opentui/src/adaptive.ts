/** Local, display-only panel adaptation. The full declaration remains the composer reconciliation source. */
import {BASE_FEATURES,toolbarRows} from "./model";
type Json=any;
const compactValues=new WeakSet<object>();
export const isCompact=(value:Json)=>obj(value)&&compactValues.has(value);
export const tailSafe=(row:Json)=>!protectedRow(row)&&!Number.isInteger(row.fold)&&[undefined,"text","message"].includes(row.type);
const obj=(x:Json)=>x!==null&&typeof x==="object"&&!Array.isArray(x);
function protectedRow(r:Json):boolean {
  if(!obj(r))return false;
  return r.essential===true || ["warn","error"].includes(r.style) || ["warning","error","composer","input","select","toggle","action"].includes(r.type) ||
    typeof r.command==="string" || typeof r.input==="string" || r.on_toggle!=null ||
    ["actions","menu","chips","options","controls","column_actions","title_actions"].some(key=>Array.isArray(r[key])&&r[key].length>0) ||
    ["children","items","toolbar","pages"].some(key=>Array.isArray(r[key])&&r[key].some(protectedRow)) || obj(r.detail_panel)&&protectedRow(r.detail_panel);
}
function display(r:Json,hint:Json):Json|null {
  if(hint==="omit") return protectedRow(r)?r:null;
  if(!obj(hint))return r;
  if(r.essential===true||["warn","error"].includes(r.style)||["warning","error","composer","input","select","toggle"].includes(r.type))return r;
  const out={...r}; for(const k of ["text","description"])if(typeof hint[k]==="string")out[k]=hint[k];
  if(Number.isInteger(hint.fold)&&hint.fold>=1&&hint.fold<=65535)out.fold=hint.fold;
  return out;
}
export function project(panel:Json,rows:number,columns:number,bindings:Json[],record:(key:string)=>Json,features:string[]=BASE_FEATURES) {
  const p=panel.presentation, axes:Record<string,string>={};
  if(obj(p?.axes)&&obj(p.defaults)) {
    for(const [axis,values] of Object.entries(p.axes)) if(Array.isArray(values)&&values.includes(p.defaults[axis])) axes[axis]=p.defaults[axis];
    const selected=bindings.find(b=>obj(b)&&Object.hasOwn(b,p.profile));
    const key=selected?selected[p.profile]:p.settings;
    const settings=typeof key==="string"?record(key):null;
    if(obj(settings?.values)) for(const [axis,value] of Object.entries(settings.values)) if(typeof value==="string"&&p.axes[axis]?.includes(value)) axes[axis]=value;
  }
  const adaptive=panel.adaptive;
  const compact=(Number.isInteger(adaptive?.below_rows)&&rows<adaptive.below_rows)||(Number.isInteger(adaptive?.below_cols)&&columns<adaptive.below_cols);
  const walk=(items:Json[],prefix=""):Json[]=>items.flatMap((original,index)=>{
    if(!obj(original))return [original];
    const id=typeof original.id==="string"?original.id:`${prefix}${index}`;
    let r={...original,id}; const when=r.presentation?.when;
    if(obj(when)) {
      const known=Object.entries(when).every(([axis,values])=>Object.hasOwn(axes,axis)&&Array.isArray(values)&&values.length>0&&values.every(v=>p?.axes?.[axis]?.includes(v)));
      if(known&&!Object.entries(when).every(([axis,values])=>(values as Json[]).includes(axes[axis]))) r=display(r,r.presentation.otherwise);
    }
    if(r&&compact) r=display(r,r.compact);
    if(!r)return [];
    const out={...r}; if(Array.isArray(r.children))out.children=walk(r.children,`${id}/`);
    if(obj(r.detail_panel))out.detail_panel=project(r.detail_panel,rows,columns,bindings,record,features).value;
    return [out];
  });
  const value={...panel};if(compact)compactValues.add(value);
  if(Array.isArray(panel.items))value.items=walk(panel.items);
  const toolbar=(items:Json[])=>walk(toolbarRows(items,features).map(([row,id])=>({...row,id})),"toolbar/");
  if(Array.isArray(panel.toolbar))value.toolbar=toolbar(panel.toolbar);
  if(Array.isArray(panel.pages))value.pages=panel.pages.map((page:Json)=>({...page,items:walk(page.items??[]),...(Array.isArray(page.toolbar)?{toolbar:toolbar(page.toolbar)}:{})}));
  return {value,axes,compact};
}
