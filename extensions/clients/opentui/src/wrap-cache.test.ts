import {expect,spyOn,test} from "bun:test";
import * as m from "./model";
import {WrapCache} from "./wrap-cache";

test("wrap cache shares immutable content revisions and misses on effective width changes",()=>{
  const original=m.wrapPlainText;let calls=0;const spy=spyOn(m,"wrapPlainText").mockImplementation((text,width)=>{calls++;return original(text,width);});
  try{const cache=new WrapCache(),first=cache.plain("same immutable body",10);expect(cache.plain("same immutable body",10)).toBe(first);expect(calls).toBe(1);cache.plain("new body revision",10);cache.plain("same immutable body",8);expect(calls).toBe(3);}finally{spy.mockRestore();}
});
test("plain and markdown layouts have separate format identities",()=>{
  const cache=new WrapCache(),plain=cache.plain("**warning**",20),markdown=cache.markdown("**warning**",20);
  expect(plain).toEqual(["**warning**"]);expect(markdown).not.toEqual(plain);expect(cache.markdown("**warning**",20)).toBe(markdown);expect(cache.size).toBe(2);
});
test("wrap cache evicts least-recent content by entry and retained byte bounds",()=>{
  const cache=new WrapCache(2,1000),first=cache.plain("first",20),second=cache.plain("second",20);cache.plain("first",20);cache.plain("third",20);
  expect(cache.plain("first",20)).toBe(first);expect(cache.plain("second",20)).not.toBe(second);expect(cache.size).toBe(2);expect(cache.bytes<=1000).toBe(true);
  const bytes=new WrapCache(10,450);const old=bytes.plain("first",20);bytes.plain("second",20);expect(bytes.size).toBe(1);expect(bytes.bytes<=450).toBe(true);expect(bytes.plain("first",20)).not.toBe(old);
});
test("oversize wrapped text is computed but never retained",()=>{
  const cache=new WrapCache(10,100),text="large ".repeat(100);expect(cache.plain(text,10).length>1).toBe(true);expect(cache.size).toBe(0);expect(cache.bytes).toBe(0);
});
