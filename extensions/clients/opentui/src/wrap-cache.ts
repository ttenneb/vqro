// Pure text layout only: never cache row IDs, arguments, paint admission or theme colours.
import * as m from "./model";
type Layout=string[]|m.Span[][];
type Entry={bucket:string;text:string;value:Layout;bytes:number};
/** Content itself identifies its immutable revision. Format and effective width encode layout-affecting style
 * (card/frame padding and tree indentation are applied by callers); colours/fold slicing are applied afterward.
 * Retained bytes budget UTF-16 text/layout plus estimated entry/array/span overhead. Oversize values bypass. */
export class WrapCache {
  private buckets=new Map<string,Map<string,Entry>>();
  private lru=new Map<Entry,true>();
  bytes=0;
  constructor(readonly capacity=512,readonly byteLimit=2*1024*1024){}
  get size(){return this.lru.size;}
  private get<T extends Layout>(kind:string,text:string,width:number,build:()=>T):T {
    const bucket=`${kind}:${width}`,old=this.buckets.get(bucket)?.get(text);
    if(old){this.lru.delete(old);this.lru.set(old,true);return old.value as T;}
    const value=build();let bytes=192+text.length*2;
    for(const line of value)bytes+=typeof line==="string"?32+line.length*2:64+line.reduce((sum,span)=>sum+64+(span[0].length+span[1].length)*2,0);
    if(this.capacity<=0||bytes>this.byteLimit)return value;
    while(this.lru.size>=this.capacity||this.bytes+bytes>this.byteLimit){
      const first=this.lru.keys().next().value;if(!first)break;
      this.lru.delete(first);this.bytes-=first.bytes;const rows=this.buckets.get(first.bucket)!;rows.delete(first.text);if(!rows.size)this.buckets.delete(first.bucket);
    }
    const entry={bucket,text,value,bytes};let rows=this.buckets.get(bucket);if(!rows){rows=new Map();this.buckets.set(bucket,rows);}rows.set(text,entry);this.lru.set(entry,true);this.bytes+=bytes;return value;
  }
  plain(text:string,width:number):string[]{width=Math.max(1,width);return this.get("plain",text,width,()=>m.wrapPlainText(text,width));}
  markdown(text:string,width:number):m.Span[][]{width=Math.max(1,width);return this.get("markdown",text,width,()=>m.markdownLines(text,width));}
}
export const textLayouts=new WrapCache();
