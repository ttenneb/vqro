/** Group-local table projection. Published fallback rows and pager siblings remain untouched. */
import * as m from "./model";
type Json = any;
const cells = (s:string) => Bun.stringWidth(s);
export function prefix(r:m.Row, icon:(v:Json)=>string):number {
  const k=m.kind(r.item);
  if(k==="text")return r.depth*2+2*Number(r.has_children||(m.fold(r.item)!==null&&r.item.fold_style==="inline"));
  if(k==="header")return r.depth*2;
  return r.depth*2+2*Number(r.has_children||r.depth>0)+(k==="toggle"?4:r.depth===0&&!r.has_children?1:0)+(icon(r.item.icon)?cells(icon(r.item.icon))+1:0);
}
export function chipLayout(item:Json,width:number,icon:(v:Json)=>string):{x:number,y:number,w:number,label:string}[] {
  const chips:Json[]=Array.isArray(item.chips)?item.chips:[];
  const labels=(short:boolean)=>chips.map(c=>{
    const glyph=icon(c.icon),text=short&&typeof c.short==="string"?c.short:c.text??"";
    return ` ${glyph}${glyph&&text?" ":""}${text}${Array.isArray(c.options)?" ▾":""} `;
  });
  let shown=labels(false);
  const widths=(ss:string[])=>ss.map(s=>Math.min(Math.max(1,width),cells(s)));
  const line=(ws:number[])=>Math.max(0,ws.reduce((n,w)=>n+w+1,0)-1);
  if(line(widths(shown))>width&&chips.some(c=>typeof c.short==="string"))shown=labels(true);
  const ws=widths(shown),right=chips.map(c=>c.align==="right");let x=0,y=0;
  let rx=width-line(ws.filter((_,i)=>right[i]));
  const align=right.some(Boolean)&&line(ws)<=width;
  return shown.map((label,i)=>{
    const w=ws[i];if(!align&&x>0&&x+w>width){x=0;y++;}
    const out={x:align&&right[i]?rx:x,y,w,label};
    if(align&&right[i])rx+=w+1;else x+=w+1;
    return out;
  });
}
export function inlineActions(item:Json):[number,string][] {
  return (Array.isArray(item.actions)?item.actions:[]).flatMap((a:Json,i:number)=>typeof a?.text==="string"&&typeof a.command==="string"?[[i,a.text]]:[]);
}
export function actionMenu(item:Json):Json[] {
  const menu=[...(Array.isArray(item.menu)?item.menu:[])];
  for(const [i,label] of inlineActions(item)) {
    const a=item.actions[i];
    if(!menu.some(e=>e.command===a.command&&JSON.stringify(e.args)===JSON.stringify(a.args)&&e.input===a.input))menu.push({...a,label});
  }
  return menu;
}
/** Where a table row's `description` starts (cells from the row's left): under the first shown "fill" column, else
 *  the widest, so the note reads as that row's rather than a stray line between rows (relay-146; Rust ColumnLayout.note). */
export function noteX(spec:Json[],widths:number[],start:number):number {
  let k=spec.findIndex((c,i)=>c?.width==="fill"&&widths[i]>0);
  if(k<0)k=widths.reduce((best,w,i)=>w>widths[best]?i:best,0);
  return start+widths.slice(0,k).reduce((n,w)=>n+(w>0?w+1:0),0);
}
function actionColumns(spec:Json[],data:m.Row[],available:number,wanted:number) {
  const baseline=m.columnWidths(spec,data,available);
  if(!wanted)return {widths:baseline,actionWidth:0};
  const minimum=spec.reduce((n,c,i)=>n+(c.width==="fill"?Math.min(baseline[i],Number.isInteger(c.min_width)&&c.min_width>=0?c.min_width:12):baseline[i]),Math.max(0,baseline.filter(n=>n>0).length-1));
  const minima=spec.map((c,i)=>Math.min(baseline[i],Number.isInteger(c.min_width)&&c.min_width>=0?c.min_width:c.width==="fill"?12:0));
  // A first action may buy room by dropping declared optional columns, never
  // by squeezing a retained column below its minimum. Include the action gap.
  const fits=(target:number)=>{
    const budget=available-target-1;if(budget<0)return false;
    const ws=m.columnWidths(spec,data,budget),extent=ws.reduce((n,w)=>n+w,0)+Math.max(0,ws.filter(w=>w>0).length-1);
    return extent<=budget&&ws.every((w,i)=>w>=minima[i]||(w===0&&typeof spec[i].priority==="number"));
  };
  const first:number[]=[],overflow:number[]=[];
  for(const row of data){const actions=inlineActions(row.item);if(!actions.length)continue;
    first.push(cells(actions[0][1])+2+(actions.length>1?cells(`+${actions.length-1}`)+1:0));overflow.push(cells(`+${actions.length}`));}
  const preferred=(values:number[])=>[...new Set(values)].sort((a,b)=>b-a).find(fits)??0;
  const actionWidth=Math.max(Math.min(wanted,Math.max(0,available-minimum-1)),preferred(first),preferred(overflow));
  return {widths:m.columnWidths(spec,data,Math.max(0,available-actionWidth-Number(actionWidth>0))),actionWidth};
}
export function childTables(rows:m.Row[], width:number, icon:(v:Json)=>string, fit:(s:string,w:number)=>string, sorts:Record<string,m.ColumnSort>=Object.create(null)):m.Row[] {
  const out=rows.map(r=>({...r,item:{...r.item}})),byParent=new Map<number,number[]>();
  rows.forEach((r,i)=>{if(r.parent!==null&&Array.isArray(r.item.columns)){const indices=byParent.get(r.parent)??[];indices.push(i);byParent.set(r.parent,indices);}});
  for(let parent=0;parent<rows.length;parent++) {
    const table=rows[parent].item.child_table,spec=table?.columns;
    if(!Array.isArray(spec)||!spec.length||!spec.every(c=>c&&typeof c==="object"&&!Array.isArray(c)))continue;
    const w=Math.min(width,Number.isInteger(table.max_width)&&table.max_width>0?table.max_width:width);
    const indices=byParent.get(parent)??[];
    if(!indices.length)continue;
    const data=indices.map(i=>rows[i]), start=Math.max(1,...data.map(r=>prefix(r,icon)));
    const wanted=Math.max(0,...data.map(r=>Math.max(0,inlineActions(r.item).reduce((n,[,s])=>n+cells(s)+3,0)-1)));
    const reserve=Math.max(1,...data.map(r=>(typeof r.item.detail==="string"&&!(wanted>0&&r.item.table_header===true)?cells(r.item.detail)+1:0)+(typeof r.item.badges?.[0]?.text==="string"?cells(r.item.badges[0].text)+3+(r.item.badges[0].spinner===true?2:0):0)+1));
    const available=Math.max(0,w-start-reserve),{widths,actionWidth}=actionColumns(spec,data,available,wanted);
    const extent=widths.reduce((n,v)=>n+v,0)+Math.max(0,widths.filter(n=>n>0).length-1);
    for(const i of indices) {
      const r=out[i],lead=Math.max(0,start-prefix(r,icon));let line="",offset=0;
      const styles:Json[]=[],actions:Json[]=[],sortHits:Json[]=[];
      const by=m.activeColumnSort(spec,sorts[rows[parent].id]??null);
      widths.forEach((cw,col)=>{
        if(!cw)return;
        if(line){line+=" ";offset++;}
        let label=m.cellText(r.item.columns[col]);
        if(r.item.table_header===true&&by?.[0]===col)label=cw>1?`${fit(label,Math.max(0,cw-2))} ${by[1]?"▼":"▲"}`:by[1]?"▼":"▲";
        const cut=fit(label,cw),pad=Math.max(0,cw-cells(cut)),right=spec[col].align==="right";
        if(r.item.table_header===true&&spec[col].sortable===true&&cut)sortHits.push([start+offset+(right?pad:0),cells(cut),col]);
        if(typeof r.item.column_styles?.[col]==="string")styles.push([lead+offset+(right?pad:0),cut,r.item.column_styles[col]]);
        const action=r.item.column_actions?.[col];if(action&&typeof action==="object")actions.push([lead+offset,cw,col]);
        line+=(right?" ".repeat(pad)+cut:cut+" ".repeat(pad));offset+=cw;
      });
      const actionHeader=wanted>0&&r.item.table_header===true&&typeof r.item.detail==="string"?r.item.detail.trimEnd():null;
      r.item={...r.item,text:" ".repeat(lead)+line.trimEnd(),_child_table_width:w,...(typeof r.item.description==="string"?{_description_x:noteX(spec,widths,start)}:{}),_column_extent:lead+extent,_cell_styles:styles,_cell_actions:actions,
        ...(actionHeader!==null?{_table_action_header:actionHeader,detail:undefined}:{}),
        _column_sort_group:rows[parent].id,_column_sort_hits:sortHits,
        ...(wanted?{_table_actions:[start+extent+1,actionWidth]}:{})};
    }
  }
  return out;
}
