import { expect, test } from "bun:test";
import { option, menus, layout, defaultSort } from "./compact";

test("sort defaults ignore unknown values and first true wins", () => {
  expect(defaultSort({sorts:[{key:"a",default:"future"},{key:"b",default:true},{key:"c",default:true}]},0)).toBe(1);
  expect(defaultSort({sorts:[{key:"a"}]},0)).toBe(null);
});

test("compact chrome is page scoped, selected values use ordinary menu actions", () => {
  const v = { compact_facets: true, pages: [{ compact_header: {title:"Extensions"}, facets:[{key:"kind",label:"Kind"}], sorts:[{key:"name",label:"Name ↑"}], items:[{text:"a",facets:{kind:"interface"}}] }, {compact_facets:false}] };
  expect(option(v,0,"compact_header")).toEqual({title:"Extensions"});
  expect(option(v,1,"compact_facets")).toBe(false);
  const choices = menus(v,0,"",{},null,["facets","sort"]);
  expect(choices.map(c=>c.text)).toEqual(["Kind: All ▾","Sort: given order ▾"]);
  expect(choices[0].menu[1].args).toEqual({action:"facet",key:"kind",value:"interface"});
  expect(menus(v,1,"",{},null,["facets","sort"])).toEqual([]);
  const controls=[...choices,...choices];
  expect(layout(controls,80,s=>s.length).map(c=>c.y)).toEqual([0,0,1,1]);
  expect(layout(controls,184,s=>s.length).map(c=>c.y)).toEqual([0,0,0,0]);
});
