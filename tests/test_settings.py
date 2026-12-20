"""Manifest-driven extension catalogue, without launching processes or a core."""
import copy
import json
import os
from pathlib import Path
import runpy
import sys
import threading
import types
import unittest
from unittest import mock

EXT = Path(os.environ.get("VQRO_TEST_EXTENSIONS_DIR", Path(__file__).resolve().parents[1] / "extensions"))


class Extension:
    def __init__(self, name, **_):
        self.name = name
        self.cache_lock = threading.RLock()
        self.event_types = _.get("event_types")
        self.public_names = _.get("public_names")
        self.entries = {"extension/"+n: {"value": {"argv": ["never-run"], "enabled": n != "off"}} for n in (name,"off","broken","third-party")}
        self.live = {}
        self.info = {"state_dir":"private-state"}
        self.states = {n:{"display_status":"off" if n=="off" else "failed" if n=="broken" else "running",
                          "crashes":2 if n=="broken" else 0,"last_exit":"fixture failure" if n=="broken" else None,
                          "manifest":{"name":n,"title":n.title(),"kind":"interface","summary":"A searchable summary",
                                      "description":"Readable even while not running","settings_command":"demo.configure"}}
                       for n in (name,"off","broken","third-party")}
        self.vqro = self
        self.published = {}
        self.handlers, self.titles, self.inputs = {}, {}, {}
    def call(self, method, *_):
        if method == "extension.list": return {"extensions":self.states}
        if method == "command.list": return {"commands":[{"name":"demo.configure","available":True}]}
        if method == "ui.notify": self.notices=getattr(self,"notices",[])+list(_); return {}
        raise AssertionError(method)
    def value(self,key): return self.entries.get(key,{}).get("value")
    def command(self, name, title, input=None):
        def register(fn):
            self.handlers[name], self.titles[name], self.inputs[name] = fn, title, input
            return fn
        return register
    def invoke(self,name,args): self.invoked=getattr(self,"invoked",[])+[(name,args)]; return {}
    def on_event(self,f): return f
    def contribute(self,*_,**kwargs): pass
    def fresh(self): pass
    def publish(self,name,value): self.published[name] = copy.deepcopy(value)
    def run(self, *, on_ready=None): pass  # setup migration has its own public-RPC tests


def load():
    fake=types.SimpleNamespace(Extension=Extension,VqroError=RuntimeError)
    with mock.patch.dict(sys.modules,{"vqro_ext":fake}):
        return runpy.run_path(str(EXT / "settings.py"))


def text_client(panel):
    """Use installed client modules directly; no dependency on another repository-only test suite."""
    sys.path.insert(0,str(EXT/"clients"))
    import text
    import vqro_client_model as model
    c=text.TextClient.__new__(text.TextClient)
    c.out,c.lock,c.state,c.popup,c.focus=None,threading.RLock(),{},None,0
    c.ws,c.window,c.shown,c.listed,c.menu=model.Workspace(),model.Window(),None,[],[]
    c.ws.entries["view/p"]=dict(panel,kind="panel")
    c.composers={}
    return c


def sections(detail):
    more=next(r for r in detail["items"] if r.get("id")=="more")
    return [{"title":r["text"],"items":r["children"]} for r in more["children"]]


def actions(detail):
    return next(r["chips"] for r in detail["items"] if r.get("type")=="chips")


class SettingsTests(unittest.TestCase):
    def test_registered_entry_inspector_example_returns_evidence_and_a_read_only_popup(self):
        module = load()
        ext = module['ext']
        args = json.loads(ext.titles['settings.inspect'].split(' Example: ', 1)[1])
        self.assertEqual(args, {'key': 'workspace/active'})
        with mock.patch.object(ext, 'call', side_effect=[{'txns': []}, {'version': 7, 'value': {'layout': 'main'}}]) as rpc:
            result = ext.handlers['settings.inspect'](args)
        self.assertEqual([call.args[0] for call in rpc.call_args_list], ['workspace.history', 'workspace.get'])
        self.assertEqual(result['current_writer'], 'unknown')
        popup = result['client']['popup']['view']
        self.assertIn(popup, ext.published)
        self.assertIn('Entry key', ext.inputs['settings.inspect'])
        self.assertEqual(ext.published[popup]['title'], 'Entry inspector')
        # Text prompt and JSON callers use the same key, with separate live publications per entry.
        with mock.patch.object(ext, 'call', side_effect=[{'txns': []}, None]):
            other = ext.handlers['settings.inspect']({'text': 'doc/other'})
        self.assertNotEqual(other['client']['popup']['view'], popup)

    def test_toggle_names_missing_and_unknown_options(self):
        module = load()
        for args, message in (({}, 'missing extension or tui'), ({'tui': 'not-an-option'}, 'invalid tui')):
            with self.assertRaises(Exception) as error:
                module['toggle'](args)
            self.assertIn(message, str(error.exception))

    def test_compact_canonical_page_keeps_tabs_and_closed_technical_detail(self):
        module=load(); ext=module["ext"]
        pages=ext.published["settings"]["pages"]
        self.assertEqual([p["title"] for p in pages if p["title"] in ("Extensions","Interface","Theme","Keys","About")],
                         ["Extensions","Interface","Theme","Keys","About"])
        page=pages[0]
        self.assertTrue(ext.public_names)
        self.assertEqual(page["compact_header"],{"title":"Extensions"})
        self.assertTrue(page["compact_facets"]); self.assertFalse(page["list_footer"])
        self.assertEqual([f["key"] for f in page["facets"]],["show","kind","category"])
        for row in page["items"]:
            name=row["id"].split("/",1)[1]
            self.assertEqual(row["text"],name)
            self.assertEqual(row["columns"],[name])
            detail=row["detail_panel"]
            self.assertEqual(detail["title"],name)
            self.assertTrue(detail["items"][1]["text"].startswith("When off: "))
            more=next(r for r in detail["items"] if r.get("id")=="more")
            self.assertFalse(more.get("expanded",False))
            self.assertNotIn("pages",detail)
            self.assertEqual(detail["title_right"],row["badges"][0]["text"])

    def test_more_is_demand_loaded_and_selected_text_detail_stays_complete(self):
        import json
        module=load();ext=module["ext"]
        page=ext.published["settings"]["pages"][0]
        own=next(r for r in page["items"] if r["id"]=="extension/settings")
        more=next(r for r in own["detail_panel"]["items"] if r.get("id")=="more")
        self.assertEqual(more["on_toggle"]["command"],"settings.more")
        self.assertNotIn("Manifest declarations",json.dumps(ext.published["settings"]))
        self.assertNotIn("Crashes (",json.dumps(ext.published["settings"]))
        ext.fresh=lambda:None
        module["more"]({"name":"broken","open":True})
        self.assertNotIn("Crashes (",json.dumps(ext.published["settings"]),"opening More loads headers only")
        module["more"]({"name":"broken","section":"runtime","open":True})
        self.assertIn("Crashes (",json.dumps(ext.published["settings"]))
        module["more"]({"name":"broken","open":False})
        self.assertNotIn("Crashes (",json.dumps(ext.published["settings"]))
        popup=module["more"]({"name":"broken","popup":True})["client"]["popup"]["view"]
        self.assertIn("Failed: fixture failure",json.dumps(ext.published[popup]))
        self.assertIn("When off:",json.dumps(ext.published[popup]))
        self.assertIn("Manifest declarations",json.dumps(ext.published[popup]))
        self.assertLess(len(json.dumps(ext.published["settings"]).encode()),512*1024)

    def test_lazy_byte_budget_refuses_a_section_without_losing_headers_or_technical_popup(self):
        module=load();ext=module["ext"]
        module["more"]({"name":"broken","open":True})
        header_bytes=module["encoded_bytes"](ext.published["settings"])
        with mock.patch.dict(module["more"].__globals__,{"CATALOGUE_BYTES":header_bytes+1}):
            result=module["more"]({"name":"broken","section":"runtime","open":True})
            self.assertTrue(result["refused"])
            row=next(r for r in ext.published["settings"]["pages"][0]["items"] if r["text"]=="broken")
            more=next(r for r in row["detail_panel"]["items"] if r.get("id")=="more")
            runtime=next(r for r in more["children"] if r["id"]=="technical/runtime")
            self.assertFalse(runtime["expanded"])
            self.assertEqual(runtime["children"],[])
            popup=module["more"]({"name":"broken","popup":True})["client"]["popup"]["view"]
            self.assertIn("Crashes (",str(ext.published[popup]))

    def test_requested_manifest_is_chunked_without_truncating_fields(self):
        import json
        vectors=[("ASCII","x"*12000),("CJK","漢"*6000),("ZWJ","👩‍💻"*1200),
                 ("combining","e\u0301"*6000),("mixed","漢👩‍💻e\u0301"*650)]
        for case,value in vectors:
            with self.subTest(case=case):
                module=load();ext=module["ext"]
                ext.states["broken"]["manifest"]["long-field"]=value
                source=json.dumps(ext.states["broken"]["manifest"],ensure_ascii=False,sort_keys=True).encode()
                self.assertLess(len(source),32768,"the Unicode vector is a valid-size manifest")
                popup=module["more"]({"name":"broken","popup":True})["client"]["popup"]["view"]
                metadata=next(r for r in ext.published[popup]["items"] if r.get("text")=="Compatibility & metadata")
                module["more"]({"name":"broken","section":"compatibility","open":True})
                row=next(r for r in ext.published["settings"]["pages"][0]["items"] if r["text"]=="broken")
                more=next(r for r in row["detail_panel"]["items"] if r.get("id")=="more")
                inline=next(r for r in more["children"] if r["id"]=="technical/compatibility")
                for path in (metadata,inline):
                    declaration=next(r for r in path["children"] if r["text"]=="Manifest declarations")
                    chunks=[r["text"].encode() for r in declaration["children"]]
                    self.assertEqual(b"".join(chunks),source,"both popup and inline paths retain exact UTF-8")
                    self.assertTrue(all(len(chunk)<=4096 for chunk in chunks))

    def test_lazy_section_capacity_refusal_is_published_and_has_complete_popup_alternative(self):
        module=load();ext=module["ext"]
        names=list(ext.states)
        for i in range(5):
            name="extra-"+str(i);names.append(name)
            ext.entries["extension/"+name]={"value":{"enabled":True}}
            ext.states[name]={"display_status":"running"}
        for name in names[:8]:
            self.assertFalse(module["more"]({"name":name,"open":True})["refused"])
        refused=module["more"]({"name":names[8],"open":True})
        self.assertTrue(refused["refused"])
        row=next(r for r in ext.published["settings"]["pages"][0]["items"] if r["text"]==names[8])
        more=next(r for r in row["detail_panel"]["items"] if r.get("id")=="more")
        self.assertFalse(more["expanded"],"clear the optimistic opening on refusal")
        self.assertEqual(more["menu"][0]["command"],"settings.more")
        self.assertTrue(ext.notices)
        module["more"]({"name":names[0],"open":False})
        self.assertFalse(module["more"]({"name":names[8],"open":True})["refused"])

    def test_plain_fallback_does_not_multiply_catalogue_search_and_layout_metadata(self):
        import json
        module=load(); ext=module["ext"]
        manifest=json.loads((EXT/"manifests/tasking.json").read_text())
        ext.entries={"extension/tasking":{"value":{"enabled":False}}}
        ext.states={"tasking":{"display_status":"off","manifest":manifest}}
        row=module["ext_rows"](ext.states,set())[0]
        detail_bytes=len(json.dumps(row["detail_panel"],ensure_ascii=False).encode())
        fallback_bytes=len(json.dumps(row["fallback"],ensure_ascii=False).encode())
        # Ordinary rows need their own scoped ids and facet membership, but not repeated purpose/summary tags.
        self.assertLess(fallback_bytes,detail_bytes*1.5+4096,"fallback should copy facts, not multiply search/layout metadata per technical row")
        def walk(items):
            for item in items:
                self.assertNotIn("columns",item,"a page's one-column schema must not hide technical values")
                yield item
                yield from walk(item.get("children",[]))
        self.assertTrue(list(walk(row["fallback"]["children"])))

    def test_actual_settings_text_fallback_keeps_warnings_impact_actions_and_more(self):
        module=load(); ext=module["ext"]
        for name in ("tasking","tmux-server","retention","tmux"):
            ext.entries["extension/"+name]={"value":{"enabled":True}}
            ext.states[name]={"display_status":"running","manifest":{"kind":"management"}}
        ext.states["off"].update(safe_mode=True,allowed_in_safe_mode=False)
        with mock.patch.object(sys,"platform","win32"):
            module["refresh"]()
        c=text_client(ext.published["settings"])
        visible="\n".join(c.handle("view p"))
        for warning in ("Failed: fixture failure","When off:","Experimental","irreversible",
                        "ends all its terminals and programs","Not supported on native Windows",
                        "Safe-mode session choice only","Restart"):
            self.assertIn(warning,visible)
        more=[(i,r) for i,r in enumerate(c.listed,1) if r["item"].get("text")=="More"]
        self.assertTrue(more)
        self.assertEqual(len({r["id"] for _,r in more}),len(more),"fallback detail ids are owner scoped")
        target=more[0][1]["item"]
        self.assertEqual(target["command"],"settings.more")
        view=module["more"](target["args"])["client"]["popup"]["view"]
        c=text_client(ext.published[view])
        c.handle("view p")
        compatibility=next(i for i,r in enumerate(c.listed,1) if r["item"].get("text")=="Compatibility & metadata")
        visible="\n".join(c.handle("expand "+str(compatibility)))
        self.assertIn("Manifest declarations",visible)
        # Enhanced clients still get exactly the original dense top-level rows, not fallback children.
        import vqro_client_model as model
        dense=model.rows(ext.published["settings"],features=model.BASE_FEATURES+["list_detail"])
        self.assertEqual(len(dense),len(ext.entries))
        self.assertTrue(all(not r["has_children"] for r in dense))

    def test_upgrade_notice_is_in_the_actual_visible_settings_rows_even_when_filtered(self):
        module=load(); ext=module["ext"]
        ext.entries["extension/coord"]={"value":{"enabled":False}}
        ext.states["coord"]={"display_status":"off"}
        ext.info["socket"]="approved-endpoint"
        module["refresh"]()
        sys.path.insert(0,str(EXT/"clients"))
        import vqro_client_model as model
        panel=ext.published["settings"]
        for query in ("","no-matching-extension"):
            visible=model.rows(panel,filter=query,features=model.BASE_FEATURES+["list_detail","filter"])
            notices=[r for r in visible if "1 extensions have new names" in r["item"].get("text","")]
            self.assertEqual(len(notices),1,"the actual outer panel must render upgrade guidance, not an ignored page toolbar")
            self.assertTrue(notices[0]["pinned"])
            self.assertIn("--bundled",notices[0]["item"]["text"])
        del ext.entries["extension/coord"]
        module["refresh"]()
        self.assertFalse(ext.published["settings"].get("toolbar"))

    def test_legacy_switch_uses_canonical_facts_and_never_persists_safe_mode_choices(self):
        module=load(); ext=module["ext"]
        ext.entries["doc/vqro/extension-names"]={"value":{"version":1,"entries":[{"id":"coordination","backing":"coord","aliases":["coord"]}]}}
        ext.entries["extension/coordination"]={"value":{"enabled":False,"custom":"retain"}}
        need={"cap":"ability/example","status":"off","suggest":"tabs","providers":[{"name":"tabs","display_status":"off"}]}
        ext.states={"coordination":{"backing":"coord","aliases":["coord"],"safe_mode":True,"enabled":False,
                                     "dependencies":{"needs":[need]}},"tabs":{"display_status":"off"}}
        before=copy.deepcopy(ext.entries)
        for spelling in ("coord","coordination"):
            for choice in ("only","with"):
                ext.invoked=[]
                result=module["switch"]({"name":spelling,"on":True,"value":choice})
                targets=(["tabs"] if choice=="with" else [])+["coordination"]
                self.assertEqual(ext.invoked,[("vqro.safe_mode.allow",{"name":name,"on":True}) for name in targets])
                self.assertEqual(result["switched"],targets)
                self.assertEqual(ext.entries,before,"saved enablement and custom fields remain byte-identical")

    def test_core_projected_alias_is_searchable_but_only_visible_under_more(self):
        module=load(); ext=module["ext"]
        ext.entries["extension/coordination"]={"value":{"enabled":True}}
        ext.states["coordination"]={"backing":"coord","aliases":["coord"],"display_status":"running","manifest":{"title":"not a second name","kind":"management"}}
        row=next(r for r in module["ext_rows"](ext.states,set(),include_technical=True) if r["id"]=="extension/coordination")
        self.assertEqual(row["text"],"coordination")
        self.assertEqual(row["facets"]["category"],"Coordination & tasks")
        self.assertIn("coord",row["tags"])
        quiet=[r for r in row["detail_panel"]["items"] if r.get("id")!="more"]
        self.assertNotIn("Legacy alias",str(quiet))
        self.assertIn("Legacy alias: coord",str(sections(row["detail_panel"])[-1]))
        self.assertEqual(module["migration_notice"](),[])
        ext.entries["extension/coord"]=ext.entries.pop("extension/coordination")
        self.assertIn("1 extensions have new names",str(module["migration_notice"]()))

    def test_uniform_rows_include_self_and_manifest_settings_for_any_name(self):
        module=load();ext=module["ext"]
        page=ext.published["settings"]["pages"][0]
        self.assertEqual(page["list_detail"]["requires"],["list_detail"])
        rows=module["ext_rows"](ext.states,{"demo.configure"},include_technical=True)
        self.assertEqual(len(page["items"]),4)
        self.assertEqual(len(rows),4)
        for row in rows:
            self.assertEqual(row["type"],"toggle")
            self.assertNotIn("disabled",row)
            self.assertNotIn("description",row,"one dense line per extension");self.assertEqual(row["summary"],"A searchable summary")
            about=[r.get("text") for r in row["detail_panel"]["items"]]
            self.assertIn("Readable even while not running",str(row["detail_panel"]),"complete description retained under More")
            if row["id"]=="extension/broken":self.assertIn("Failed: fixture failure (More → Runtime has the exit history)",about)
        own=next(r for r in rows if r["id"]=="extension/settings")
        self.assertEqual(own["command"],"vqro.extension.disable")
        third=next(r for r in rows if r["id"]=="extension/third-party")
        self.assertEqual(actions(third["detail_panel"])[-1]["command"],"demo.configure")
        self.assertEqual(rows[0]["columns"],[rows[0]["id"].split("/")[1]])
        self.assertEqual(set(rows[0]["facets"]),{"show","kind","category"})
        self.assertEqual([s["key"] for s in page["sorts"]],["name","name-desc","status","status-desc","kind","kind-desc","category","category-desc"])
        detail=rows[0]["detail_panel"]
        self.assertEqual([p["title"].split(" ")[0] for p in sections(detail)],["Needs","Used","Provides","Runtime","Compatibility"])
        off=next(r for r in rows if r["id"]=="extension/off")
        self.assertEqual(off["badges"][0]["text"],"off")
        self.assertEqual(off["command"],"vqro.extension.enable")
        self.assertTrue(actions(off["detail_panel"])[-1]["disabled"])
        broken=next(r for r in rows if r["id"]=="extension/broken")
        self.assertIn("fixture failure",str(broken["detail_panel"]))

    def test_extension_pages_from_live_settings_page_content_follow_interface(self):
        module=load();ext=module["ext"]
        ext.live["settings.page.sidebar"]={"title":"Sidebar","items":[{"type":"toggle","text":"Tabs","checked":False,
            "command":"sidebar.preset","args":{"show":{"tabs":True}}}]}
        ext.live["settings.page.broken"]="not a page"
        ext.live["unrelated"]={"title":"No","items":[]}
        module["on_event"]("view.content",{"view":"settings.page.sidebar"})
        pages=ext.published["settings"]["pages"]
        titles=[p["title"] for p in pages]
        self.assertEqual(titles[titles.index("Interface")+1],"Sidebar")
        self.assertNotIn("No",titles)
        self.assertEqual(pages[titles.index("Sidebar")]["items"],ext.live["settings.page.sidebar"]["items"],"the extension's own rows and state")
        del ext.live["settings.page.sidebar"]
        module["on_event"]("view.content",{"view":"settings.page.sidebar"})
        self.assertNotIn("Sidebar",[p["title"] for p in ext.published["settings"]["pages"]],"gone when the extension stops")

    def test_recent_crashes_and_total_have_distinct_explicit_labels(self):
        module=load();ext=module["ext"]
        ext.states["broken"].update(crashes=0,crashes_total=7,crash_window_seconds=300)
        groups=module["ext_rows"](ext.states,{"demo.configure"},include_technical=True)
        broken=next(row for row in groups if row["id"]=="extension/broken")
        text=str(broken["detail_panel"])
        self.assertIn("Crashes (300 s): 0",text)
        self.assertIn("Total crashes: 7",text)
        self.assertIn("fixture failure",text,"last-exit history remains available even when no recent crashes remain")

    def test_safe_mode_actions_use_session_allowance_not_saved_enabled(self):
        module=load();ext=module["ext"]
        ext.states["off"].update(safe_mode=True,allowed_in_safe_mode=False,display_status="off")
        groups=module["ext_rows"](ext.states,{"demo.configure"})
        row=next(r for r in groups if r["id"]=="extension/off")
        self.assertEqual(row["command"],"vqro.safe_mode.allow")
        self.assertEqual(row["args"],{"name":"off","on":True})
        self.assertIn("normal enabled declaration is unchanged",str(row["detail_panel"]))

    def test_provider_connection_status_is_warned_and_refreshed_without_hiding_process_state(self):
        module=load();ext=module["ext"]
        self.assertIn("provider",ext.event_types,"handler must actually receive provider-only changes")
        ext.states["third-party"].update(status="running",display_status="provider-not-connected")
        module["on_event"]("provider",{"name":"different-provider-name","state":{"connected":False}})
        rows=ext.published["settings"]["pages"][0]["items"]
        row=next(row for row in rows if row["id"]=="extension/third-party")
        self.assertEqual(row["badges"],[{"text":"provider-not-connected","style":"warn"}])
        popup=module["more"]({"name":"third-party","popup":True})["client"]["popup"]["view"]
        self.assertIn("Process: running",str(ext.published[popup]))
        self.assertFalse(actions(row["detail_panel"])[-1]["disabled"],"configuration can repair an unreachable backend")

    def test_key_label_option_and_keys_page_keep_configured_ids_unchanged(self):
        module=load();ext=module["ext"]
        ext.entries["binding/modified"]={"value":{"key":"C-S-Left","command":"demo.configure","label":"modified"}}
        for mode,shown in (("full","Ctrl-g"),("short","C-g"),("unknown","Ctrl-g")):
            ext.entries["doc/settings/tui"]={"value":{"prefix":"C-g","key_labels":mode}}
            before=copy.deepcopy(ext.entries)
            module["refresh"]()
            pages=ext.published["settings"]["pages"]
            option=next(r for p in pages if p["title"]=="Interface" for r in p["items"] if r["text"]=="Key labels")
            self.assertEqual(option["command"],"settings.set")
            self.assertEqual(option["args"],{"tui":"key_labels"})
            self.assertEqual(option["value"],"short" if mode=="short" else "full")
            rows=next(p["items"] for p in pages if p["title"]=="Keys")
            prefix=next(r for r in rows if r.get("text")=="Prefix")
            self.assertEqual(prefix["options"][0]["label"],shown)
            self.assertEqual(prefix["options"][0]["value"],"C-g")
            self.assertIn("Keys after "+shown,str(rows))
            self.assertIn("C-S-Left" if mode=="short" else "Ctrl-Shift-Left",str(rows))
            self.assertEqual(ext.entries,before,"formatting never rewrites settings/bindings")
        self.assertEqual(module["norm_key"]("Ctrl-Shift-Left"),"C-S-Left")

    def test_keys_page_shows_conditional_keys_with_the_full_key_name(self):
        module=load();ext=module["ext"]
        ext.entries["binding/agents.prompt"]={"value":{"key":"p","command":"demo.configure","label":"prompt agent","when":{"resource_kind":"agent"}}}
        ext.entries["binding/agents.config"]={"value":{"key":"P","command":"demo.configure","label":"agent settings","when":{"resource_kind":"agent"}}}
        ext.entries["doc/settings/tui"]={"value":{"prefix":"C-g"}}
        module["refresh"]()
        rows=next(p["items"] for p in ext.published["settings"]["pages"] if p["title"]=="Keys")
        row=next(r for r in rows if r.get("text")=="Ctrl-g p")
        self.assertEqual(row["description"],"prompt agent (only where resource kind is agent)")
        shift=next(r for r in rows if r.get("text")=="Ctrl-g P")
        self.assertEqual(shift["description"],"agent settings (only where resource kind is agent)")

    def test_failed_budget_keeps_cause_time_total_and_explicit_restart(self):
        module=load();ext=module["ext"]
        at=1760000000000
        ext.states["broken"].update(status="failed",crashes=0,crashes_total=3,crash_window_seconds=300,
            failure={"kind":"crash_budget","at_ms":at,"reason":"3 exits in 300 seconds","crashes":3,"window_seconds":300},
            last_exits=[{"at_ms":at-i*1000,"reason":f"exit-{i}"} for i in range(3)])
        groups=module["ext_rows"](ext.states,set(),include_technical=True)
        row=next(r for r in groups if r["id"]=="extension/broken")
        details=str(row["detail_panel"])
        for text in ("Crashes (300 s): 0","Total crashes: 3","At failure: 3 exits",
                     module["time_text"](at),"exit-2","Stopped until explicitly restarted","built-in failed/recover"):
            self.assertIn(text,details)
        action=next(c for c in actions(row["detail_panel"]) if c["command"]=="vqro.extension.restart")
        self.assertEqual(action["args"],{"name":"broken"})
        self.assertFalse(action["disabled"])

    def dependency_fixture(self):
        module=load();ext=module["ext"]
        ext.entries["extension/tabs"]={"value":{"argv":["never-run"],"enabled":False}}
        ext.states["tabs"]={"display_status":"off","manifest":{"name":"tabs","title":"Tabs","provides":["command/tabs.show"]},
            "dependencies":{"status":"ok","needs":[],"works_with":[],"used_by":[
                {"name":"off","cap":"command/tabs.show","hard":True,"display_status":"off"},
                {"name":"third-party","cap":"command/tabs.show","hard":True,"display_status":"running"},
                {"name":"settings","cap":"command/tabs.show","hard":False,"display_status":"running"}]}}
        need={"cap":"command/tabs.show","status":"off","suggest":"tabs","why":"opens panels","providers":[{"name":"tabs","display_status":"off"}]}
        ext.states["off"]["dependencies"]={"status":"missing","needs":[need,{"cap":"ability/x.gpu","status":"missing","suggest":"gpu","providers":[]},
            {"cap":"ui/vqro.items","status":"lacking","lacking_in":["text"]}],"works_with":[],"used_by":[]}
        for user in ("third-party","settings"):
            ext.states[user]["dependencies"]={"status":"ok","needs":[],"works_with":[],"used_by":[]}
            ext.states[user]["dependencies"]["needs" if user=="third-party" else "works_with"]=[dict(need,status="satisfied")]
        rows={r["id"]:r for r in module["ext_rows"](ext.states,set(),include_technical=True)}
        return module,ext,rows

    def test_turning_on_offers_needed_providers_in_one_confirmation(self):
        module,ext,rows=self.dependency_fixture()
        row=rows["extension/off"]
        self.assertEqual(row["command"],"settings.switch");self.assertEqual(row["args"],{"name":"off","on":True})
        self.assertEqual([o["value"] for o in row["options"]],["with","only","cancel"])
        self.assertEqual(row["options"][0]["label"],"Turn on off and tabs")
        self.assertIn("still needs gpu (not installed)",row["options"][1]["label"])
        self.assertEqual(row["badges"][0],{"text":"needs tabs (off)","style":"warn"})
        self.assertEqual(row["badges"][-1],{"text":"off","style":"dim"},"status is always rightmost, independent of warning width")
        detail=str(row["detail_panel"])
        for text in ("'Needs 2'","tabs: command/tabs.show (off) · opens panels","gpu: ability/x.gpu (not installed)","Client features missing in: text"):
            self.assertIn(text,detail)
        chip=actions(row["detail_panel"])[0]
        self.assertEqual((chip["command"],chip["options"]),("settings.switch",row["options"]))
        # Choosing `with` turns on the provider, then the extension; nothing else is switched.
        ext.states["off"]["safe_mode"]=False
        self.assertEqual(module["switch"]({"name":"off","on":True,"value":"with"}),{"switched":["tabs","off"],"on":True})
        self.assertEqual(ext.invoked,[("vqro.extension.enable",{"name":"tabs"}),("vqro.extension.enable",{"name":"off"})])
        ext.invoked=[]
        module["switch"]({"name":"off","on":True,"value":"only"});self.assertEqual(ext.invoked,[("vqro.extension.enable",{"name":"off"})])
        ext.invoked=[]
        self.assertEqual(module["switch"]({"name":"off","on":True,"value":"cancel"}),{"cancelled":True});self.assertEqual(ext.invoked,[])
        ext.states["off"]["safe_mode"]=True
        module["switch"]({"name":"off","on":True,"value":"with"})
        self.assertEqual(ext.invoked,[("vqro.safe_mode.allow",{"name":"tabs","on":True}),("vqro.safe_mode.allow",{"name":"off","on":True})])

    def test_turning_off_warns_what_breaks_and_extensions_without_dependencies_switch_directly(self):
        module,ext,rows=self.dependency_fixture()
        ext.states["tabs"]["display_status"]="running";ext.entries["extension/tabs"]["value"]["enabled"]=True
        rows={r["id"]:r for r in module["ext_rows"](ext.states,set(),include_technical=True)}
        row=rows["extension/tabs"]
        self.assertEqual(row["options"],[{"label":"Turn off tabs: breaks third-party; limits settings","value":"off"},{"label":"Cancel","value":"cancel"}])
        self.assertIn("third-party needs command/tabs.show (running)",str(row["detail_panel"]))
        self.assertIn("command/tabs.show",str(row["detail_panel"]).split("'Provides 1'")[1])
        module["switch"]({"name":"tabs","on":False,"value":"off"})
        self.assertEqual(ext.invoked,[("vqro.extension.disable",{"name":"tabs"})])
        self.assertEqual(rows["extension/broken"]["command"],"vqro.extension.disable")
        self.assertNotIn("options",rows["extension/broken"])
        # Only optional users left: they lose extras (shown under Used by), so no confirmation.
        ext.states["third-party"]["display_status"]="off"
        rows={r["id"]:r for r in module["ext_rows"](ext.states,set())}
        self.assertEqual(rows["extension/tabs"]["command"],"vqro.extension.disable")
        self.assertNotIn("options",rows["extension/tabs"])

    def test_readable_need_rows_distinguish_hard_and_optional_without_columns(self):
        module=load();ext=module["ext"]
        page=module["needs_page"](ext.states,{"needs":[{"cap":"ability/hard","status":"missing"}],
            "works_with":[{"cap":"ability/extra","status":"missing","without":"extra controls unavailable"}]})
        text=[row["text"] for row in page["items"]]
        self.assertTrue(text[0].startswith("Hard: "))
        self.assertTrue(text[1].startswith("Optional: "))
        self.assertIn("extra controls unavailable",text[1])

    def test_sections_are_lists_with_facets_sorts_and_columns(self):
        module,ext,rows=self.dependency_fixture()
        ext.states["tabs"]["manifest"]["provides"]=["command/tabs.show","data/tabs","view/tab-*"]
        rows={r["id"]:r for r in module["ext_rows"](ext.states,set(),include_technical=True)}
        pages={p["title"].rsplit(" ",1)[0] if p["title"][-1].isdigit() else p["title"]:p for p in sections(rows["extension/tabs"]["detail_panel"])}
        provides=pages["Provides"]
        self.assertEqual(provides["title"],"Provides 3")
        self.assertEqual([(r["columns"],r["facets"]["kind"]) for r in provides["items"]],
                         [(["command","tabs.show"],"command"),(["data","tabs"],"data"),(["view","tab-*"],"view")])
        used=pages["Used by"]
        self.assertEqual(used["title"],"Used by 3")
        self.assertEqual(sorted(r["facets"]["relation"] for r in used["items"]),["needs","needs","works with"])
        needs={p["title"].rsplit(" ",1)[0]:p for p in sections(rows["extension/off"]["detail_panel"])}["Needs"]
        self.assertEqual([(r["columns"][:3],r["facets"]) for r in needs["items"] if "facets" in r],
                         [(["tabs","command/tabs.show","needs"],{"relation":"needs","status":"off"}),
                          (["gpu","ability/x.gpu","needs"],{"relation":"needs","status":"not installed"})])
        runtime=pages["Runtime"]
        self.assertEqual(runtime["items"][0]["columns"],["Status","off"])
        # A flat list (the human's choice); narrow panes drop id, then kind, before titles get under 16 cells.
        page=module["extensions_page"](ext.states,set())
        self.assertTrue(all(r.get("type")!="header" for r in page["items"]))
        self.assertEqual(page["columns"],[{"width":"fill"}],"kind remains filterable without crowding names")

    def test_builtins_have_complete_readable_manifests(self):
        import json
        root=EXT
        seed=json.loads((root/"defaults.json").read_text(encoding="utf-8"))
        defaults=seed["extensions"]
        public={r["backing"]:r["id"] for r in seed.get("extension_names",{}).get("entries",[])}
        names={public.get(s["name"],s["name"]) for s in defaults}
        self.assertEqual(len(names),len(defaults),"default extension names must be unique")
        self.assertEqual(len(names),32)
        self.assertEqual(seed["version"],21)
        self.assertIn('collections', names)
        self.assertEqual(next(row['since'] for row in defaults if row['name']=='collections'),21)
        notices=next(row for row in defaults if row["name"]=="agent-notices")
        self.assertEqual(notices["since"],19)
        self.assertTrue(notices["enabled"],"automatic parent notices are now the approved default")
        for name in ("session-observer","agent-integrations"):
            self.assertIn(name,names)
            self.assertEqual(next(row["since"] for row in defaults if row["name"]==name),18)
        tasking=next(row for row in json.loads((root/"defaults.json").read_text(encoding="utf-8"))["extensions"] if row["name"]=="tasking")
        self.assertFalse(tasking["enabled"])
        self.assertIn('shell-restore', names)
        self.assertIn('claude-code', names)
        self.assertIn('accounts', names)
        self.assertIn("test-perf",names)
        self.assertIn("codex",names)
        self.assertIn("test-unit",names)
        for name in names:
            manifest=json.loads((root/"manifests"/(name+".json")).read_text(encoding="utf-8"))
            self.assertEqual(manifest["name"],name)
            self.assertEqual(manifest["title"],name)
            self.assertTrue(manifest["summary"])
            self.assertNotIn("\n",manifest["summary"])
            self.assertGreater(len(manifest["description"]),80)
            self.assertTrue(manifest["contributes"])

if __name__=="__main__":unittest.main()
