// The OpenTUI trial client: renders the workspace through the shared client model (model.ts). Base profile
// (layout, panels, menus, prompts, recovery, safe-mode chooser) and `keys`; terminal views come from terminal.ts.
import { BorderChars, Renderable, RGBA, TextAttributes, type CliRenderer, type KeyEvent, type MouseEvent, type OptimizedBuffer, type PasteEvent } from "@opentui/core";
import * as m from "./model";
import * as compact from "./compact";
import * as table from "./table";
import * as stack from "./stack";
import * as adaptive from "./adaptive";
import { textLayouts } from "./wrap-cache";
import { Peer, RpcError, type Json } from "./rpc";
import { Palette } from "./theme";
import { Terminals } from "./terminal";
import { Spinner, labels as spinnerLabels, requested as spinnerRequested } from "./spinner";

export const FEATURES = [...m.BASE_FEATURES, "icon_names", "current_when", "follow", "list_detail", "embedded_views", "markdown", "fold", "pin", "composer", "multiline", "search", "facets", "sort", "columns", "child_table", "actions", "column_sort", "column_actions", "message", "card", "spinner", "compact_header", "compact_facets", "list_footer", "layout_stack@1", "adaptive_panel@1", "presentation_profile@1", "status_chip@1", "title_actions"];
export const PROFILES = ["base", "keys", "terminal"];
const KINDS = ["panel", "terminal"];
const TINY_COMPOSER_HINT = "Pane too small — zoom to use";
const SIZE_DETAILS_VIEW = "@size-details";
const sizeDetails = () => ({kind:"panel",title:"Pane details",items:[
  {type:"text",text:"More room needed",style:"heading",wrap:true},
  ...["Your draft is kept.","Choose Zoom to continue.","Or make this pane taller."].map(text=>({type:"text",text,wrap:true}))]});

export interface Rect { x: number; y: number; w: number; h: number }
export interface Leaf { view: string; rect: Rect; inner: Rect; path: number[]; key?:string; clip?:Rect; title?:Rect; label?:Rect; chain?:string[]; profiles?:Json[]; stackId?:string; entryId?:string; plain?:boolean; paintToken?:string; statusLifted?:boolean; tinyTitleRecovery?:boolean }
interface WalkContext {chain:string[];leafPath:number[];clip:Rect;profiles:Json[];title?:Rect;label?:Rect;stackId?:string;entryId?:string;plain?:boolean}
interface StackFrame { node:Json; path:number[]; rect:Rect; clip:Rect; outerClip:Rect; list:Rect; entries:Json[]; geometry:ReturnType<typeof stack.allocate>; state:stack.Local }
interface StackHandle {rect:Rect; stackId:string; entryId:string; rows:number}
interface StackDrag {stackId:string;entryId:string;startY:number;rows:number;preview:number;root:Json;layout:string;version:number;path:number[]}
interface PState { sel: number; top: number; tailOffset:number; page: number; filter: string; open: Record<string, boolean>; chip: number; followEnd: number | null; manual: boolean; detailFocus: boolean; detailFor: string; detailComposers: Map<string, Map<string, m.Composer>>; composers: Map<string, m.Composer>; editing: string | null; search: string; searchHit: number; seenPages: string[]; facets: Record<string, string>; sort: number | null; sortInitialized: Set<string>; columnSort: m.ColumnSort; childColumnSorts: Record<string,m.ColumnSort> }
type Overlay =
  | { kind: "prefix"; sel: number }
  | { kind: "palette"; query: string; sel: number }
  | { kind: "menu"; title: string; description?: string; items: Json[]; ctx: Json; sel: number; at?: { x: number; y: number } }
  | { kind: "input"; prompt: string; text: string; item: Json; ctx: Json; multi?: m.Editor }
  | { kind: "pick"; item: Json; ctx: Json; sel: number }
  | { kind: "popup"; view: string; width: number; ctx: Json }
  | { kind: "filter"; key: string; search?: string };  // search: typing a search in that view (feature search)
type Hit = { rect: Rect; act: (e: MouseEvent) => void; statusKey?:string; tabIndex?:number; tabOverflow?:boolean };
type RowHit = { y: number; x: number; w: number; i: number; chip?: number; column?: number; visual?: number; foldToggle?:boolean; action?:number };

/** How long a popup waits for its view's entries event (see App.openPopup). */
const POPUP_WAIT_MS = 2000;
const width = (s: string) => Bun.stringWidth(s);
/** Cut a string to at most `w` cells. */
export function fit(s: string, w: number): string {
  if (w <= 0) return "";
  if (width(s) <= w) return s;
  let out = "", used = 0;
  for (const ch of s) { const cw = width(ch); if (used + cw > w - 1) break; out += ch; used += cw; }
  return out + "…";
}
const clean = (s: any) => String(s ?? "").replace(/[\x00-\x08\x0b-\x1f\x7f]/g, "").replace(/\n/g, " ");
const isObj = (v: Json) => v !== null && typeof v === "object" && !Array.isArray(v);

/** An OpenTUI key event as a vqro key name (core-protocol.md, Keys), or null. */
export function keyName(k: KeyEvent): string | null {
  const named: Record<string, string> = {
    up: "Up", down: "Down", left: "Left", right: "Right", home: "Home", end: "End", pageup: "PageUp", pagedown: "PageDown",
    insert: "Insert", delete: "Delete", return: "Enter", enter: "Enter", kpenter: "Enter", escape: "Esc",
    backspace: "Backspace", space: "Space",
  };
  let base: string;
  if (k.name === "linefeed") return "C-j";  // Ctrl-J: a new line in composers and multi-line prompts
  if (k.name === "tab") base = k.shift ? "BackTab" : "Tab";
  else if (named[k.name]) base = named[k.name];
  else if (/^f([1-9]|1[0-2])$/.test(k.name)) base = k.name.toUpperCase();
  else if (!k.ctrl && !k.meta && [...k.sequence].length === 1 && k.sequence >= " ") base = k.sequence;
  else if ([...k.name].length === 1) base = k.shift ? k.name.toUpperCase() : k.name;
  else return null;
  const shiftMod = k.shift && base.length > 1 && base !== "BackTab";
  return m.normalize((k.ctrl ? "C-" : "") + (k.meta || k.option ? "M-" : "") + (shiftMod ? "S-" : "") + base);
}

export class App {
  ws = new m.Workspace();
  spinner = new Spinner(() => this.redraw());
  win = new m.Window();
  peer!: Peer;
  pal = new Palette(null, false);
  focus = 0;
  private _zoomed:string|null=null;
  get zoomed():string|null{return this._zoomed;}
  set zoomed(value:string|null){if(value!==this._zoomed){this._zoomed=value;this.invalidateInput();}}
  private _overlay:Overlay|null=null;
  get overlay():Overlay|null{return this._overlay;}
  set overlay(value:Overlay|null){if(value!==this._overlay){this._overlay=value;this.inputQueueEpoch++;}}
  under: Overlay | null = null;      // a popup under a menu or prompt opened from it
  pstate = new Map<string, PState>();
  /** User drafts, not disposable paint state. No command, target arguments or live submit token is retained. */
  closedDrafts:{id:number;occurrence:string;row:string;label:string;text:string;uncertain:boolean}[]=[];
  private closedDraftSerial=0;
  private retiredComposerSlots=new Map<string,string>();
  private composerSlot(key:string,view:string,owner:string|null,index:number) {return JSON.stringify([key,view,owner,index]);}
  safeSelected = new Set<string>();
  message = "";
  /** Immutable connection attribution from hello, never a guessed UI/client name. */
  actualAuthor = "";
  toast: { text: string; style: string | null; until: number } | null = null;
  leaves: Leaf[] = [];
  stackStates = new Map<string,stack.Local>();
  geometryCache=new stack.GeometryCache();
  stacks = new Map<string,StackFrame>();
  stackHandles:StackHandle[]=[];
  stackHover:string|null=null;
  stackDrag:StackDrag|null=null;
  titleFocus:{stackId:string;entryId:string}|null=null;
  pendingStackFocus:{stackId:string;entryId:string}|null=null;
  pendingFocus:{view:string;occurrence?:stack.Selector}|null=null;
  pendingReveal:stack.Selector|null=null;
  private revealCursor=0;
  private revealMayWait=false;
  requestReveal(occurrence:stack.Selector,mayWait=false):boolean {
    if(this.mouseOwner){this.message="Finish captured terminal gesture before changing visibility";return false;}
    const resolved=stack.resolve(this.layoutRoot(),occurrence?.view,occurrence);
    if(resolved.kind!=="ok"&&!(mayWait&&resolved.kind==="conflict")){this.message=`Occurrence ${resolved.kind}`;return false;}
    this.pendingReveal=occurrence;this.revealCursor=0;this.revealMayWait=mayWait;this.redraw();return true;
  }
  pendingZoom:{occurrence:stack.Selector;enabled:boolean}|null=null;
  settleNavigation() {
    if(this.pendingReveal) {
      const occurrence=this.pendingReveal,resolved=stack.resolve(this.layoutRoot(),occurrence.view,occurrence);
      if(resolved.kind!=="ok") {
        if(resolved.kind==="conflict"&&this.revealMayWait)return;
        this.message=`Occurrence ${resolved.kind}; Reveal refused`;this.pendingReveal=null;this.pendingFocus=null;return;
      }
      if(this.revealCursor<occurrence.entries.length) {
        const entry=occurrence.entries[this.revealCursor],frame=this.stacks.get(entry.stack_id),index=frame?.entries.findIndex(item=>item.id===entry.stack_entry_id)??-1;
        if(!frame||index<0){this.message="Reveal target has no active Stack viewport; choose its tab first";this.pendingReveal=null;this.pendingFocus=null;return;}
        this.invalidateStackInput(entry.stack_id);
        frame.state.expanded.set(entry.stack_entry_id,true);frame.state.focused=entry.stack_entry_id;
        frame.state.anchor={id:entry.stack_entry_id,offset:0};frame.state.scroll=frame.geometry.title_rows[index];
        this.revealCursor++;this.redraw();return; // Repaint this ancestor before using descendant geometry.
      }
      const matches=this.matchingLeaves(occurrence.view,occurrence);
      if(matches.length!==1){this.message="Reveal occurrence is not an active leaf";this.pendingReveal=null;this.pendingFocus=null;return;}
      const leaf=matches[0],title=leaf.title??leaf.rect,top=Math.min(title.y,leaf.inner.y),bottom=Math.max(title.y+title.h,leaf.inner.y+leaf.inner.h);
      for(const entry of occurrence.entries) {
        const frame=this.stacks.get(entry.stack_id)!;let to=frame.state.scroll;
        if(top<frame.list.y)to+=top-frame.list.y;
        else if(bottom>frame.list.y+frame.list.h)to+=bottom-top<=frame.list.h?bottom-frame.list.y-frame.list.h:top-frame.list.y;
        to=Math.max(0,Math.min(frame.geometry.max_scroll,to));
        if(to!==frame.state.scroll){this.invalidateStackInput(entry.stack_id);stack.scrollTo(frame.state,frame.entries,frame.geometry,to);this.redraw();return;}
      }
      this.pendingReveal=null;this.revealCursor=0;
      // Every ancestor and the final target rectangle now come from a settled frame. Focus may follow.
    }
    if(this.pendingZoom) {const request=this.pendingZoom;this.pendingZoom=null;this.clientCommand("client.zoom",request,{});this.redraw();return;}
    this.settleFocus();
  }
  matchingLeaves(view:string,occurrence?:Json) {return this.leaves.filter(l=>l.view===view&&(!occurrence||stack.selects(occurrence,l.chain??[],l.view)));}
  settleFocus() {
    if(!this.pendingFocus)return;const request=this.pendingFocus,matches=this.matchingLeaves(request.view,request.occurrence);
    if(matches.length===1){
      const leaf=matches[0],visible=!leaf.inner||intersect(leaf.inner,leaf.clip??leaf.inner).h>0&&leaf.inner.w>0;
      if(visible){this.focus=this.leaves.indexOf(leaf);this.titleFocus=null;}else this.message="Occurrence hidden — Reveal it first";
      this.pendingFocus=null;
    }
    else if(matches.length>1){this.occurrencePicker("client.focus",{},request.view,{occurrence:request.occurrence});this.pendingFocus=null;}
  }
  revealedInputs=new Set<string>();
  inputWarning:string|null=null;
  terminalAssignment:string|null=null;
  rowSurfaces = new Map<string,Map<string,Rect>>();
  paintedPanels=new Map<string,{area:Rect;owner:string|null;value:Json;token:string}>();
  // Only the painted read-only fallback refuses local edits; ordinary draft growth stays paint-independent.
  paintedTinyComposers=new Set<string>();
  private refuseTinyComposerInput(key:string):boolean {
    if(!this.paintedTinyComposers.has(key))return false;
    this.message=TINY_COMPOSER_HINT;return true;
  }
  paintedLeaves=new Map<string,Leaf>();
  private inputEpoch=0;
  private inputQueueEpoch=0;
  private inputLayout:string|null|undefined;
  private observeInputLayout(layout:string|null){if(this.inputLayout!==undefined&&this.inputLayout!==layout)this.invalidateInput();this.inputLayout=layout;}
  admissionToken(leaf:Pick<Leaf,"view"|"chain"|"key">){return JSON.stringify([this.inputToken(leaf),this.inputQueueEpoch]);}
  private inputVersions=new Map<string,number>();
  invalidateInput(key?:string) {if(key)this.inputVersions.set(key,(this.inputVersions.get(key)??0)+1);else this.inputEpoch++;}
  invalidateStackInput(id:string) {this.invalidateInput(JSON.stringify([this.win.shown(this.ws),id]));}
  forgetInput(key:string) {this.inputVersions.delete(`view:${key}`);}
  inputToken(leaf:Pick<Leaf,"view"|"chain"|"key">):string {
    const layout=this.win.shown(this.ws),view=this.shownView(leaf.view)??leaf.view;this.observeInputLayout(layout);
    return JSON.stringify([this.inputEpoch,layout,this.ws.versions.get(`layout/${layout}`)??0,this.zoomed,view,this.ws.entries.get(`view/${view}`)?.resource??null,
      this.inputVersions.get(`view:${leaf.key??leaf.view}`)??0,(leaf.chain??[]).filter((_,i)=>i%2===0).map(id=>this.inputVersions.get(JSON.stringify([layout,id]))??0)]);
  }
  keyOf(leaf:Leaf) {return leaf.key ?? leaf.view;}
  viewForKey(key:string) {return key==="@popup"?(this.overlay?.kind==="popup"?this.overlay.view:this.under?.kind==="popup"?this.under.view:key):this.leaves.find(l=>this.keyOf(l)===key)?.view ?? this.declaredOccurrenceView(key) ?? key;}
  /** Resolve hidden occurrences against declarations, not visible indices or resource IDs. */
  declaredOccurrenceView(key:string):string|null {
    if(!key.startsWith("["))return null;
    let parts:Json;try{parts=JSON.parse(key);}catch{return null;}
    const marker=parts.length-2;if(marker<1||typeof parts[marker]!=="string"||!/^leaf:(?:\d+(?:,\d+)*)?$/.test(parts[marker]))return null;
    let node=this.ws.entries.get(`layout/${parts[0]}`);
    const find=(n:Json,id:string):Json=>{
      if(!isObj(n))return null;if(n.presentation==="stack"&&n.id===id)return n;
      for(const child of [...(n.children??[]),...(n.tabs??[]).map((t:Json)=>t.node)]){const got=find(child,id);if(got)return got;}return null;
    };
    for(let i=1;i<marker;i+=2){const container=find(node,parts[i]);node=container?.tabs?.find((e:Json)=>e.id===parts[i+1])?.node;if(!node)return null;}
    const suffix=parts[marker].slice(5),path=suffix?suffix.split(",").map(Number):[];
    for(const i of path)node=node?.children?node.children[i]:node?.tabs?.[i]?.node;
    return typeof node?.view==="string"&&node.view===parts.at(-1)?node.view:null;
  }
  occurrencePicker(command:string,args:Json,view:string,ctx:Json):boolean {
    const candidates=this.matchingLeaves(view,args.occurrence);
    if(candidates.length<2)return false;
    this.openOver({kind:"menu",title:"Choose occurrence",ctx,sel:0,items:candidates.map(leaf=>({label:`${leaf.stackId??"pane"} / ${leaf.entryId??leaf.view}`,command,args:{...args,panel:this.keyOf(leaf)}}))});return true;
  }
  effectiveValue(key:string,view:string) {
    const leaf=this.leaves.find(l=>this.keyOf(l)===key);
    const value=leaf?.inner ? adaptive.project(this.panelValue(view),leaf.inner.h,leaf.inner.w,leaf.profiles??[],k=>this.ws.entries.get(k),FEATURES).value : this.panelValue(view);
    return this.statusProjection(key,value);
  }
  /** Paint and every row interaction share the same projection; only an actually painted title lifts rows. */
  statusProjection(key:string,value:Json):Json {
    if(this.leaves.find(l=>this.keyOf(l)===key)?.statusLifted)return value;
    const pages=Math.max(1,Array.isArray(value.pages)?value.pages.length:1);
    const hasStatus=Array.from({length:pages},(_,page)=>m.statusItems(value,page,FEATURES)).some(items=>items.length>0);
    return hasStatus?m.inlineStatus(value):value;
  }
  /** The focused view at the last draw and the one before it (`client.focus {dir: "last"}`). */
  focusNow: string | null = null;
  /** Until this time (ms), keys with a `repeat` binding run without the prefix (binding `repeat`). */
  repeatUntil = 0;
  armRepeat(b: Json) { if (b?.repeat === true && !this.overlay) this.repeatUntil = Date.now() + 600; }
  /** What each resource reported when its tab was last shown (m.seenOf), for tab marks. */
  seen = new Map<string, Json>();
  /** A tab's mark (m.tabMark); showing a tab remembers what its resources report now. */
  tabMark(tab: Json, shown: boolean): string | null {
    const views: string[] = [];
    const walk = (n: Json) => { if (!isObj(n)) return; if (typeof n.view === "string") views.push(n.view); (n.children ?? []).forEach(walk); (n.tabs ?? []).forEach((t: Json) => walk(t?.node)); };
    walk(tab?.node);
    const rids = views.map((v) => this.ws.entries.get(`view/${v}`)?.resource).filter((r): r is string => typeof r === "string" && this.ws.resources.has(r));
    for (const r of rids) {
      if (shown || !this.seen.has(r)) this.seen.set(r, m.seenOf(this.ws.resources.get(r)));
      if (shown) this.ws.reached.delete(r);
    }
    return shown ? null : m.tabMark(this.ws.entries.get(m.TABS_ENTRY), rids.map((r) => this.ws.resources.get(r)), rids.map((r) => this.seen.get(r)),
      rids.map((r) => this.ws.reached.get(r) ?? null));
  }
  focusLast: string | null = null;
  hits: Hit[] = [];
  listed = new Map<string, { rows: m.Row[]; hits: RowHit[]; area?: Rect; bodyStart?:number }>();
  terminals: Terminals;
  quit = false;
  private resyncing = false;
  private connection = 0;

  /** Retain drafts, never replay input, and fence all replies from the retired connection. */
  disconnected() {
    this.connection++;this.pendingFocus=null;this.pendingReveal=null;this.pendingZoom=null;
    let pending = false;
    for (const st of this.pstate.values()) for (const composers of [st.composers, ...st.detailComposers.values()]) for (const c of composers.values()) {
      for (const recovery of c.recoveries) recovery.pending = false;
      if (c.sending) { const queued = c.sending.clear_on_submit === true; c.sending = null; c.notice = queued ? null : "Outcome unknown — not resent"; pending ||= !queued; }
    }
    this.message = "core disconnected, reconnecting…" + (pending ? "; Outcome unknown — not resent" : "");
  }

  constructor(public renderer: CliRenderer, public screen: Screen, private socketPath: string) {
    this.terminals = new Terminals(this);
    renderer.on?.("resize",()=>{this.invalidateInput();this.recheckCapture();this.redraw();});
    renderer.on?.("frame",()=>this.terminals.painted());
  }

  // ---- protocol ---------------------------------------------------------------------------------------------------

  /** Bound only by hello; workspace cache refreshes never assign a new owner. */
  ownerUnset = false;

  async start() {
    this.peer = await Peer.connect(this.socketPath, (method, params) => this.onNotify(method, params));
    this.peer.onClose = () => { this.disconnected(); this.terminals.reset(); this.redraw(); void this.reconnect(); };
    const principal = process.env.VQRO_PRINCIPAL;
    const identity = principal !== undefined && principal !== "undeclared" ? {kind:"principal",principal} : {kind:"owner"};
    const hello = await this.peer.call("hello", { client: "opentui", version: "0.1.0", profiles: PROFILES, features: FEATURES, identity });
    this.actualAuthor = typeof hello.actual_author === "string" ? hello.actual_author : "";
    this.ownerUnset = hello.owner_unset === true;
    await this.resync();
    if (this.ownerUnset) this.message = hello.owner_notice || "Workspace owner is unset. Run vqro call workspace.owner.bootstrap with an explicit principal, then reconnect.";
  }

  /** Reconnect after the core restarts: a fresh snapshot, never replayed input (terminals reattach). */
  private async reconnect() {
    for (;;) {
      await Bun.sleep(1000);
      if (this.quit) return;
      try { this.message = "reconnected"; await this.start(); this.redraw(); return; } catch { /* the core is not back yet */ }
    }
  }

  async resync() {
    if (this.resyncing) return;
    this.resyncing = true;
    try {
      const snap = await this.peer.call("workspace.snapshot", {}, 10_000);
      const was = this.ws.load(snap);
      this.reconcileStackDeclarations();
      const closed = this.reconcileComposers();
      this.settlePendingPopup();
      this.settlePopupReveal();
      this.win.settle(this.ws);
      this.safeModeChanged(this.ws.safeMode, was);
      if (closed) this.message = closed;
      try { await this.peer.call("events.subscribe", { from: snap.seq, epoch: snap.epoch, partial_resources: true }); }
      catch (e) { if (!(e instanceof RpcError && e.kind === "conflict")) throw e; }
    } catch (e) { this.message = `snapshot failed: ${(e as Error).message}`; }
    finally { this.resyncing = false; this.redraw(); }
  }

  /** A popup a command reply asked for. The reply and the view's entries event travel separately, so an unknown view
   *  waits for the next events (up to POPUP_WAIT_MS, or until the user does something) instead of being refused. */
  pendingPopup: { view: string; width: number; ctx: Json; until: number; reveal?: string } | null = null;
  pendingPopupReveal: { view: string; args: Json } | null = null;
  dropPopupReveal(report = false) {
    const p = this.pendingPopupReveal;
    this.pendingPopupReveal = null;
    if (!p) return;
    if (report) this.message = `client.panel: no row ${p.args.row}`;
    else if (this.message === `finding ${p.args.row}…`) this.message = "";
  }
  settlePopupReveal() {
    const p = this.pendingPopupReveal;
    if (!p) return;
    if (![this.overlay, this.under].some(o => o?.kind === "popup" && o.view === p.view)) { this.dropPopupReveal(); return; }
    this.dropPopupReveal();
    this.clientCommand("client.panel", p.args, { panel: "@popup", panel_view: p.view }, true);
  }
  openPopup(view: string, width: number, ctx: Json, reveal?: string) {
    if(this.mouseOwner){this.message="Popup refused during captured terminal gesture; nothing replayed";return;}
    this.dropPopupReveal();
    this.pendingPopup = null;
    const kind = this.viewKind(view);
    if (kind === "terminal") this.message = "popup refused: terminals never pop up";
    else if (!kind) { this.message = `opening ${view}…`; this.pendingPopup = { view, width, ctx, until: Date.now() + POPUP_WAIT_MS, reveal }; }
    else {
      this.pendingPopup = null;
      // Asked again for the popup already shown (a late reply): keep the user's filter and place in it.
      if (!(this.overlay?.kind === "popup" && this.overlay.view === view)) { this.pstate.delete("@popup"); this.under = null; }
      this.overlay = { kind: "popup", view, width, ctx };
      if (this.message.startsWith("opening ")) this.message = "";
      if (typeof reveal === "string") this.clientCommand("client.panel", { action: "reveal", row: reveal }, { panel: "@popup", panel_view: view }, true);
    }
  }
  settlePendingPopup() {
    const p = this.pendingPopup;
    if (!p) return;
    this.pendingPopup = null;
    if (this.viewKind(p.view)) this.openPopup(p.view, p.width, p.ctx, p.reveal);
    else if (Date.now() >= p.until) this.message = `popup: no view ${p.view}`;
    else this.pendingPopup = p;
  }

  onNotify(method: string, params: Json) {
    if (method === "missed") { void this.resync(); return; }
    if (method.startsWith("stream.")) { this.terminals.onStream(method, params); return; }
    if (method !== "event") return;
    for (const c of this.ws.apply(params)) {
      switch (c.type) {
        case "resync": void this.resync(); return;
        case "entries": {
          this.reconcileStackDeclarations();
          this.settlePendingPopup();
          const s = this.win.settle(this.ws);
          if (typeof s === "object" && "Closed" in s) this.message = `workspace ${s.Closed.was} was closed`;
          if (c.author !== this.actualAuthor) {
            const data = params.data ?? {};
            const layout = (data.changes ?? []).some((change: Json) => typeof change.key === "string" && change.key.startsWith("layout/"));
            const actor = typeof data.actor === "string" ? data.actor : "";
            const extension = actor.startsWith("extension:") ? actor.slice(10) : c.author.startsWith("ext:") ? c.author.slice(4) : "";
            const title = this.ws.extensions.get(extension)?.manifest?.title;
            const label = typeof title === "string" && title.trim() ? clean(title) : extension;
            this.message = extension ? `${label} changed the ${layout ? "layout" : "workspace"}`
              : `${layout ? "Layout" : "Workspace"} changed elsewhere`;
          }
          break;
        }
        case "view":
          if (this.pendingPopup?.view === c.view) this.settlePendingPopup();
          if (this.pendingPopupReveal) {
            const dependencies = new Set<string>();
            this.panelValue(this.pendingPopupReveal.view, dependencies);
            if (dependencies.has(c.view)) this.settlePopupReveal();
          }
          break;
        case "resource": this.terminals.onResource(c.id, c.available, c.live, c.restored); break;
        case "failed": this.message = `extension ${c.name} failed: ${c.reason}`; break;
        case "safe_mode": this.safeModeChanged(c.on, c.was); break;
        case "notify": this.toast = { text: c.text, style: c.style, until: Date.now() + 4000 }; setTimeout(() => this.redraw(), 4100); break;
        case "backend": this.message = `backend ${c.name} disconnected: ${c.error}`; break;
      }
    }
    const closed = this.reconcileComposers();
    if (closed) this.message = closed;
    this.redraw();
  }

  safeModeChanged(on: boolean, was: boolean) {
    if (on && !was) { this.pendingPopup = null; this.dropPopupReveal(); this.safeSelected = new Set(this.ws.safeModeAllow); this.pstate.delete("@popup"); this.overlay = { kind: "popup", view: m.SAFE_MODE_VIEW, width: 76, ctx: {} }; }
    if (!on && this.overlay?.kind === "popup" && this.overlay.view === m.SAFE_MODE_VIEW) this.overlay = null;
  }

  redraw() { this.renderer.requestRender(); }

  // ---- views and context ------------------------------------------------------------------------------------------

  layoutRoot(): Json | null { const l = this.win.shown(this.ws); this.observeInputLayout(l); return l ? this.ws.entries.get(`layout/${l}`) ?? null : null; }

  shownView(view: string, dependencies?: Set<string>): string | null {
    if (view === m.SAFE_MODE_VIEW) return view;
    const [shown, chain] = m.shownView(view, (id) => m.merged(id, this.ws.entries, this.ws.live), (v) => m.renders(v, KINDS, FEATURES));
    for (const id of chain) dependencies?.add(id);
    return shown;
  }

  viewKind(view: string): string {
    if (view === m.SAFE_MODE_VIEW || view===SIZE_DETAILS_VIEW || view.startsWith("@status:")) return "panel";
    const shown = this.shownView(view) ?? view;
    return this.ws.entries.get(`view/${shown}`)?.kind ?? "";
  }

  panelValue(view: string, dependencies?: Set<string>): Json {
    if (view.startsWith("@status:")) { const source=view.slice(8); return m.statusPanel(m.statusItems(this.panelValue(this.viewForKey(source)),this.state(source).page,FEATURES)); }
    if (view===SIZE_DETAILS_VIEW)return sizeDetails();
    if (view === m.SAFE_MODE_VIEW) return m.safeChooser(this.ws, this.safeSelected);
    const shown = this.shownView(view, dependencies) ?? view;
    if (!this.ws.entries.has(`view/${shown}`)) return {};
    const [value, sources] = m.compose(shown, this.ws.entries, this.ws.live, FEATURES);
    for (const id of sources) dependencies?.add(id);
    return m.markCurrent(value, this.win.shown(this.ws));
  }

  viewTitle(view: string): string {
    const v = this.ws.entries.get(`view/${view}`) ?? {};
    if (typeof v.title === "string") return v.title;
    const r = this.ws.resources.get(v.resource);
    return r?.name ?? (r ? m.commandLabel(r) : view);
  }

  tabTitle(path: number[], index: number): string | null {
    let n = this.layoutRoot();
    for (const i of path) n = n?.children ? n.children[i] : n?.tabs ? n.tabs[i]?.node : null;
    return n?.tabs?.[index]?.title ?? null;
  }

  ctxLeaf(i: number): Json {
    const leaf = this.leaves[i];
    if (!leaf) return this.win.invocationContext(this.ws, {});
    const v = this.ws.entries.get(`view/${leaf.view}`) ?? {};
    const r = typeof v.resource === "string" ? this.ws.resources.get(v.resource) : null;
    const w = this.win.context(this.ws);
    const ctx: Json = { layout: w.layout, layout_version: w.layout_version, path: leaf.path, view: leaf.view, kind: v.kind ?? null,
      resource: v.resource ?? null, resource_kind: r?.kind ?? null, live: r?.state === "live", title: this.viewTitle(leaf.view), tab_title: null,
      zoomed: this.zoomed !== null };
    let n = this.layoutRoot();
    for (let d = 0; d < leaf.path.length && n; d++) {
      if (n.tabs && n.presentation === "stack") {ctx.stack_path=leaf.path.slice(0,d);ctx.stack_id=n.id;ctx.stack_entry_id=n.tabs[leaf.path[d]]?.id;ctx.title=n.tabs[leaf.path[d]]?.title??ctx.title;}
      else if (n.tabs) { ctx.tab_path = leaf.path.slice(0, d); ctx.tab_index = leaf.path[d]; ctx.tab_title = n.tabs[leaf.path[d]]?.title ?? null; }
      n = n.children ? n.children[leaf.path[d]] : n.tabs ? n.tabs[leaf.path[d]]?.node : null;
    }
    if(leaf.key) ctx.occurrence=stack.selector(leaf.chain??[],leaf.view);
    const shown = this.shownView(leaf.view);
    if (shown && shown !== leaf.view) ctx.shown_view = shown;
    // A panel's live `menu_context` joins as `menu.<key>` (core-protocol.md, menus).
    const extra = (shown ?? leaf.view) && this.ws.entries.get(`view/${shown ?? leaf.view}`)?.kind === "panel" ? this.panelValue(leaf.view)?.menu_context : null;
    if (extra && typeof extra === "object" && !Array.isArray(extra))
      for (const [k, x] of Object.entries(extra)) if (x === null || typeof x !== "object") ctx[`menu.${k}`] = x;
    return ctx;
  }

  reconcileStackDeclarations() {
    const declared=new Set<string>();
    const walk=(node:Json,layout:string)=>{
      if(!isObj(node))return;
      if(node.presentation==="stack") {
        const key=JSON.stringify([layout,node.id]);declared.add(key);
        const state=this.stackStates.get(key);if(state)stack.reconcile(state,node.tabs);
      }
      for(const child of [...(node.children??[]),...(node.tabs??[]).map((e:Json)=>e.node)])walk(child,layout);
    };
    for(const [key,value] of this.ws.entries)if(key.startsWith("layout/"))walk(value,key.slice(7));
    for(const key of this.stackStates.keys())if(!declared.has(key))this.stackStates.delete(key);
    for(const key of this.inputVersions.keys())if(key.startsWith("[")&&!declared.has(key))this.inputVersions.delete(key);
    if(this.zoomed?.startsWith("[")&&!this.declaredOccurrenceView(this.zoomed))this.zoomed=null;
    if(this.titleFocus) {
      const state=this.stackStates.get(JSON.stringify([this.win.shown(this.ws),this.titleFocus.stackId]));
      if(!state)this.titleFocus=null;
      else if(!state.order.includes(this.titleFocus.entryId))this.titleFocus=state.focused?{stackId:this.titleFocus.stackId,entryId:state.focused}:null;
    }
  }

  stackContext(stackId:string,entryId?:string):Json {
    const frame=this.stacks.get(stackId),w=this.win.context(this.ws);
    if(!frame)return {...w,stack_id:stackId,stack_entry_id:entryId,occurrence:null};
    const index=entryId==null?-1:frame.entries.findIndex(e=>e.id===entryId),entry=frame.entries[index];
    const matches=entry?this.leaves.filter(leaf=>leaf.chain?.some((id,i)=>i%2===0&&id===stackId&&leaf.chain?.[i+1]===entryId)):[];
    const leaf=typeof entry?.node?.view==="string"&&matches.length===1?matches[0]:null;
    const ctx=leaf?this.ctxLeaf(this.leaves.indexOf(leaf)):{...w,path:index>=0?[...frame.path,index]:frame.path,occurrence:null,view:null,kind:null,resource:null,resource_kind:null};
    return {...ctx,stack_path:frame.path,stack_id:stackId,...(entry?{stack_entry_id:entryId}:{}),title:entry?.title??frame.node.title};
  }
  titleFocusContext() {return this.titleFocus?this.stackContext(this.titleFocus.stackId,this.titleFocus.entryId):{};}
  prefixRows():m.PrefixRow[] {
    const ctx=this.titleFocus?this.titleFocusContext():this.ctxLeaf(this.focus),rows=m.prefixRows(this.ws,ctx);
    if(this.closedDrafts.length)rows.push({key:null,label:"Closed drafts (Copy only)…",binding:{command:"client.composer",args:{action:"closed"}}});
    if(ctx.stack_id) {
      for(const [action,label] of [["next","Next child"],["prev","Previous child"],["reveal","Reveal focused child"],["choose","Choose child"],["zoom","Zoom this occurrence"]]) {
        if(action==="zoom"&&!ctx.occurrence)continue;
        const focused=this.leaves[this.focus],panel=action==="zoom"&&focused&&stack.selects(ctx.occurrence,focused.chain??[],focused.view)?this.keyOf(focused):undefined;
        rows.push({key:null,label,binding:{command:"client.stack",args:{action,stack_id:ctx.stack_id,entry_id:ctx.stack_entry_id,...(action==="zoom"?{occurrence:ctx.occurrence,panel}:{})}}});
      }
      const frame=this.stacks.get(ctx.stack_id),i=frame?.entries.findIndex(e=>e.id===ctx.stack_entry_id)??-1,entry=frame?.entries[i];
      if(entry)rows.push({key:null,label:"Resize child body…",binding:{command:"client.stack",args:{action:"resize",stack_id:ctx.stack_id,entry_id:entry.id},input:`Body rows (${entry.min_rows??1}–${typeof entry.node?.view==="string"&&this.viewKind(entry.node.view)==="terminal"?9999:65535})`,prefill:String(frame!.geometry.body_rows[i])}});
    }
    return rows;
  }

  stackCommand(args:Json,ctx:Json) {
    if(this.mouseOwner&&["scroll","collapse","expand","zoom","next","prev","reveal","enter"].includes(args.action)){this.message="Finish captured terminal gesture before changing visibility";return;}
    if(args.action==="reveal"&&args.occurrence){this.requestReveal(args.occurrence);return;}
    const requested=args.occurrence,nearest=requested?.entries?.at(-1);
    const id=args.stack_id??nearest?.stack_id??ctx.stack_id, frames=[...this.stacks.entries()].filter(([sid])=>id==null||sid===id);
    if(frames.length!==1){this.message="Stack target missing or ambiguous";return;}
    const [stackId,f]=frames[0],st=f.state;
    if(args.action==="choose") {
      this.openOver({kind:"menu",title:f.node.title,ctx:{...ctx,stack_id:stackId},sel:0,items:f.entries.map(e=>({label:e.title,command:"client.stack",args:{action:"reveal",stack_id:stackId,entry_id:e.id}}))});return;
    }
    if(args.action==="scroll") {if(Number.isSafeInteger(args.by)){this.invalidateStackInput(stackId);this.revealedInputs.clear();stack.scrollTo(st,f.entries,f.geometry,st.scroll+args.by);}return;}
    let entryId=args.entry_id??nearest?.stack_entry_id??ctx.stack_entry_id??st.focused;
    let i=f.entries.findIndex(e=>e.id===entryId);
    if(args.action==="next"||args.action==="prev")i=Math.max(0,Math.min(f.entries.length-1,i+(args.action==="next"?1:-1)));
    if(i<0){this.message="Stack child missing";return;}
    const entry=f.entries[i];entryId=entry.id;st.focused=entryId;
    if(["reveal","enter","zoom"].includes(args.action))for(const leaf of this.leaves)if(leaf.stackId===stackId&&leaf.entryId===entryId)this.revealedInputs.delete(this.keyOf(leaf));
    const maxRows=typeof entry.node?.view==="string"&&this.viewKind(entry.node.view)==="terminal"?9999:65535;
    const candidates=this.leaves.filter(l=>l.stackId===stackId&&l.entryId===entryId&&(!requested||stack.selects(requested,l.chain??[],l.view))&&(!args.panel||this.keyOf(l)===args.panel));
    if(requested&&["zoom","reveal","enter"].includes(args.action)&&candidates.length!==1) {
      if(candidates.length>1)this.occurrencePicker("client.stack",{...args,stack_id:stackId,entry_id:entryId},requested.view,ctx);
      else this.message="Occurrence missing";return;
    }
    if(args.action==="zoom") {
      if(!requested&&!args.panel&&typeof entry.node?.view!=="string"){this.message="Structural child has no leaf Zoom target; choose a leaf explicitly";return;}
      const target=candidates[0]?this.leaves.indexOf(candidates[0]):-1;
      if(target<0){this.message="Occurrence missing";return;}
      this.focus=target;this.zoomed=this.keyOf(this.leaves[target]);this.titleFocus=null;return;
    }
    if(args.action==="resize") {
      const rows=Number(args.value??args.text??args.size?.cells),minimum=entry.min_rows??1;
      if(!Number.isInteger(rows)||rows<minimum||rows>maxRows){this.message=`Body rows must be ${minimum}–${maxRows}`;return;}
      const w=this.win.context(this.ws);
      this.stackDrag={stackId,entryId,startY:0,rows:f.geometry.body_rows[i],preview:rows,root:structuredClone(this.layoutRoot()),layout:w.layout,version:w.layout_version,path:f.path};
      void this.finishStackResize();return;
    }
    if(["collapse","expand","reveal","enter","next","prev"].includes(args.action))this.invalidateStackInput(stackId);
    if(args.action==="collapse") {st.expanded.set(entryId,false);st.body=false;this.titleFocus={stackId,entryId};}
    else if(args.action==="expand")st.expanded.set(entryId,true);
    else if(["reveal","enter","next","prev"].includes(args.action)) {
      if(args.action==="reveal"||args.action==="enter")st.expanded.set(entryId,true);
      stack.scrollTo(st,f.entries,f.geometry,f.geometry.title_rows[i]);st.anchor={id:entryId,offset:0};
      const target=candidates[0]?this.leaves.indexOf(candidates[0]):-1;
      if(target>=0)this.focus=target;
      else {this.pendingStackFocus={stackId,entryId};this.zoomed=null;}
      st.body=args.action==="enter"||args.action==="reveal";
      this.titleFocus=st.body?null:{stackId,entryId};
    }
  }

  private inputLeaf(key:string):Leaf|undefined {
    const root=key.replace(/#detail$/,""),paint=this.paintedPanels.get(root);
    let leaf=this.leaves.find(leaf=>this.keyOf(leaf)===root)??this.paintedLeaves.get(root);
    if(root==="@popup"&&paint&&this.overlay?.kind==="popup") {
      const area=paint.area,rect={x:area.x-1,y:area.y-1,w:area.w+2,h:area.h+2};
      leaf={view:this.overlay.view,key:"@popup",paintToken:paint.token,path:[],rect,inner:area,clip:rect,title:{x:area.x,y:area.y-1,w:area.w,h:1}};
    }
    return leaf;
  }
  /** Local editing never needs paint admission; only a native row/binding effect does. */
  private guardEffect(key:string):boolean {
    const leaf=this.inputLeaf(key);
    if(!leaf){this.message="Input target has no painted viewport; nothing sent";this.redraw();return false;}
    return this.guardInput(leaf);
  }
  /** Submit is bound to the exact painted presentation, owner and row, including ordinary panes and popups. */
  guardComposer(key:string,row:string,owner?:string):boolean {
    const leaf=this.inputLeaf(key);
    if(!leaf){this.message="Input target has no painted viewport; nothing sent";this.redraw();return false;}
    return this.guardInput(leaf,false,true,{key,row,owner});
  }

  /** Additional visibility fence, never a replacement for native admission/identity fences. */
  guardInput(leaf:Leaf,paintOnly=false,allowReveal=true,target?:{key:string;row:string;owner?:string}):boolean {
    if(leaf.key?.startsWith("[")&&!this.declaredOccurrenceView(leaf.key)){if(!paintOnly){this.message="Occurrence changed; input refused";this.redraw();}return false;}
    if(leaf.paintToken!==undefined&&leaf.paintToken!==this.inputToken(leaf)){if(!paintOnly){this.message="Input paused — context changed; waiting for its current paint";this.redraw();}return false;}
    if(this.stackDrag&&leaf.chain?.some((id,i)=>i%2===0&&id===this.stackDrag!.stackId)){if(!paintOnly)this.message="Input paused — resize preview active";return false;}
    if(!leaf.rect||!leaf.inner){if(!paintOnly){this.message="Input target has no painted viewport; nothing sent";this.redraw();}return false;}
    const key=target?.key.replace(/#detail$/,"")??this.keyOf(leaf),ownPopup=key==="@popup"&&this.overlay?.kind==="popup"&&this.overlay.view===leaf.view;
    if(this.overlay&&!ownPopup){this.inputWarning="Input paused — close overlay to reveal target";if(!paintOnly){this.message=this.inputWarning;if(this.mouseOwner===this.keyOf(leaf)){this.mouseOwner=null;this.message+="; terminal capture ended locally";}this.redraw();}return false;}
    const clip=leaf.clip??leaf.rect,title=leaf.label??leaf.title??{x:leaf.rect.x+1,y:leaf.rect.y,w:Math.max(0,leaf.rect.w-2),h:1};
    const contains=(r:Rect,area=clip)=>r.w>0&&r.h>0&&r.x>=area.x&&r.y>=area.y&&r.x+r.w<=area.x+area.w&&r.y+r.h<=area.y+area.h;
    const terminal=this.viewKind(leaf.view)==="terminal",rootState=this.state(key),required:Rect[]=[title];
    let warnings=true,surface=true,fits=true;
    if(terminal) {
      const paused=this.terminals.inputStatus(this.keyOf(leaf));
      if(paused){this.inputWarning=`Input paused — ${paused}`;if(!paintOnly){this.message=this.inputWarning;this.redraw();}return false;}
      surface=contains(leaf.inner);fits=leaf.inner.h+1<=clip.h&&this.terminals.inputReady(this.keyOf(leaf),leaf.inner);required.push(leaf.inner);
    }
    else {
      const rootPaint=this.paintedPanels.get(key),rootArea=rootPaint?.area??leaf.inner;
      const rootValue=adaptive.project(this.panelValue(leaf.view),rootArea.h,rootArea.w,leaf.profiles??[],id=>this.ws.entries.get(id),FEATURES).value;
      const detail=target?target.key.endsWith("#detail"):rootState.detailFocus&&!rootState.editing&&listDetailOn(rootValue,rootState.page);
      const selected=detail?this.selectedDetail(key,rootValue):null,presentation=detail?`${key}#detail`:key;
      const paint=this.paintedPanels.get(presentation),area=paint?.area??leaf.inner,st=this.state(presentation);
      const value=detail?adaptive.project(selected?.value??{},area.h,area.w,leaf.profiles??[],id=>this.ws.entries.get(id),FEATURES).value:rootValue;
      if(!paint||detail&&(!selected||paint.owner!==selected.id||target?.owner!==undefined&&target.owner!==selected.id))fits=false;
      if(detail)required.push({x:area.x,y:area.y-1,w:area.w,h:1});
      const checkWarnings=(value:Json,panelKey:string,page:number)=>{
        const declared=m.rows(value,page,"",new Proxy({},{has:()=>true,get:()=>true}),FEATURES),snapshot=this.listed.get(panelKey),panelArea=this.paintedPanels.get(panelKey)?.area;
        for(const [index,row] of declared.entries()) {
          if(m.kind(row.item)==="composer"||!(row.item.essential===true||["warn","error"].includes(row.item.style)||["warning","error"].includes(row.item.type)))continue;
          const rect=this.rowSurfaces.get(panelKey)?.get(row.id),at=snapshot?.rows.findIndex(shown=>shown.id===row.id)??-1,shown=at>=0?snapshot!.rows[at]:undefined;
          const pinned=row.pinned||row.bottom,adjacent=m.kind(declared[index+1]?.item)==="composer",first=snapshot?.bodyStart??-1;
          const boundary=first>=0?declared.findIndex(item=>item.id===snapshot?.rows[first]?.id):-1;
          // Only the body's own scroll history is exempt: never pinned/input-adjacent rows or ancestor clips.
          if(!pinned&&!adjacent&&at>=0&&at<first&&boundary>=0&&index<boundary)continue;
          // Historical non-essential errors are not send warnings merely because the declaration retains them.
          if(row.item.essential!==true&&!pinned&&!adjacent&&at>=0&&!rect)continue;
          const same=shown&&["text","body","title","description","style","type","format","wrap","fold","expanded","look","frame","essential"].every(field=>shown.item[field]===row.item[field]);
          if(!rect||!panelArea||!same){warnings=false;fits=false;continue;}
          required.push(rect);warnings&&=contains(rect)&&contains(rect,leaf.inner)&&contains(rect,panelArea);
        }
      };
      // Source context/ancestor requirements are a Stack enhancement, not ordinary-pane admission policy.
      if(leaf.chain?.length){checkWarnings(rootValue,key,rootState.page);if(detail)checkWarnings(value,presentation,st.page);}
      const rows=rowsOf(value,st),id=target?.row??st.editing,composer=id?rows.find(row=>row.id===id&&m.kind(row.item)==="composer"):null;
      if((target||id)&&!composer){surface=false;fits=false;}
      if(composer) {
        const rect=this.rowSurfaces.get(presentation)?.get(composer.id),snapshot=this.listed.get(presentation);
        const editable=snapshot?.hits.some(hit=>hit.visual!==undefined&&snapshot.rows[hit.i]?.id===composer.id);
        const needed=composerHeight(composer.item,area.w,st.composers.get(composer.id));
        surface=!!rect&&!!editable&&rect.h>=needed&&contains(rect)&&contains(rect,leaf.inner)&&contains(rect,area);
        fits&&=!!rect&&!!editable&&area.h>=needed&&area.w>=(adaptive.isCompact(value)?12:2)&&(!adaptive.isCompact(value)||area.h>=6);
        if(rect)required.push(rect);
      }
    }
    if(required.length){const left=Math.min(...required.map(r=>r.x)),top=Math.min(...required.map(r=>r.y)),right=Math.max(...required.map(r=>r.x+r.w)),bottom=Math.max(...required.map(r=>r.y+r.h));fits&&=right-left<=clip.w&&bottom-top<=clip.h;}
    let decision=stack.inputDecision({label:contains(title),warnings,surface,fits});
    if(decision==="forward"){this.revealedInputs.delete(key);this.inputWarning=null;return true;}
    if(decision==="reveal-consume"&&this.revealedInputs.has(key))decision="refuse-cannot-fit";
    this.inputWarning=decision==="refuse-cannot-fit"?TINY_COMPOSER_HINT:"Input paused — reveal focused child";
    if(paintOnly)return false;
    this.message=this.inputWarning;
    if(this.mouseOwner===this.keyOf(leaf)){this.mouseOwner=null;this.message+="; terminal capture ended locally, nothing replayed";this.redraw();return false;}
    if(decision==="reveal-consume"&&allowReveal&&leaf.stackId){this.stackCommand({action:"reveal",occurrence:stack.selector(leaf.chain??[],leaf.view)},{});this.revealedInputs.add(key);}
    this.redraw();return false; // Consumed; no saved input and no replay after repaint.
  }

  async finishStackResize() {
    const d=this.stackDrag;this.stackDrag=null;if(!d||d.preview===d.rows){this.redraw();return;}
    const copy=structuredClone(d.root);let node=copy;
    for(const i of d.path)node=node.children?node.children[i]:node.tabs[i].node;
    const entry=node.tabs.find((e:Json)=>e.id===d.entryId);
    if(!entry){this.message="Resize target missing";this.redraw();return;}
    entry.size={cells:d.preview};
    try {
      if(node.resize?.command)await this.peer.call("command.invoke",{name:node.resize.command,args:{size:{cells:d.preview},entry_id:d.entryId,context:{layout:d.layout,layout_version:d.version,path:d.path}}});
      else await this.peer.call("workspace.apply",{note:"resize Stack child body",ops:[{op:"set",key:`layout/${d.layout}`,value:copy,expect:d.version}]});
      this.message="Resize requested";
    }catch(e){this.message=`Resize refused or unconfirmed: ${(e as Error).message}; not retried`;}
    this.redraw();
  }

  // ---- commands ---------------------------------------------------------------------------------------------------

  /** Run an item (menu entry, binding, row): prompt, pick or options first when it asks. */
  activate(item: Json, ctx: Json) {
    if(typeof ctx.panel_view==="string"&&ctx.panel_view.startsWith("@status:")){const source=ctx.panel_view.slice(8);ctx={...ctx,panel:source,panel_view:this.viewForKey(source)};}
    if (Array.isArray(item.options)) {
      this.openOver({ kind: "menu", title: typeof item.options_title==="string"?item.options_title:item.text??"", description: typeof item.options_description==="string"?item.options_description:undefined, ctx, sel: 0, items: item.options.map((o: Json) => ({
        label: (o.value === item.value ? "● " : "  ") + (o.label ?? String(o.value)), command: item.command,
        args: { ...(item.args ?? {}), value: o.value }, input: o.input, prefill: o.prefill ?? item.prefill })) });
      return;
    }
    if (typeof item.input === "string") {
      let text = "";
      if (typeof item.prefill === "string") text = item.prefill;
      else if (isObj(item.prefill) && typeof ctx[item.prefill.context] === "string") text = ctx[item.prefill.context];
      this.openOver({ kind: "input", prompt: item.input, text, item, ctx, multi: item.multiline === true ? new m.Editor(text, item.max_bytes) : undefined });
      return;
    }
    if (item.pick === "resource") { this.openOver({ kind: "pick", item, ctx, sel: 0 }); return; }
    void this.run(item.command, item.args ?? {}, ctx);
  }

  statusAction(key: string, view: string, ctx: Json) {
    const items=m.statusItems(this.panelValue(view),this.state(key).page,FEATURES);
    const action=items.length===1?m.statusAction(items[0]):null;
    if(action)this.activate(action,{...ctx,panel:key,panel_view:view});
    else if(items.length){this.pstate.delete("@popup");this.openOver({kind:"popup",view:`@status:${key}`,width:72,ctx});}
  }

  titleAction(item: Json, ctx: Json) {
    if(Array.isArray(item.menu))this.openOver({kind:"menu",title:"",items:item.menu,ctx,sel:0});
    else this.activate(item,ctx);
  }

  openOver(o: Overlay) {
    if(this.mouseOwner){this.message="Finish captured terminal gesture before opening a menu";return;}
    if (this.overlay?.kind === "popup") this.under = this.overlay;
    this.overlay = o;
  }

  closeOverlay() { this.overlay = this.under; this.under = null; }

  async run(name: string, args: Json, ctx: Json, send?: { composer: m.Composer; key: string; row: string; owner?: string; id: number; text: string; queued?:boolean }): Promise<boolean> {
    if (!name) return false;
    if (name.startsWith("client.") && !send) { this.clientCommand(name, args ?? {}, ctx); this.redraw(); return true; }
    const connection = this.connection;
    const queueFirst = send?.queued === true || send?.composer.sending?.clear_on_submit === true;
    const current = () => connection === this.connection && (!send || (this.currentComposer(send.key, send.row, send.owner) === send.composer &&
      (queueFirst ? send.composer.recoveries.some(r=>r.id===send.id) : send.composer.sending && send.composer.sendId === send.id)));
    this.message = `running ${name}…`;
    this.redraw();
    try {
      const reply = await this.peer.call("command.invoke", { name, args: { ...(isObj(args) ? args : {}), context: this.win.invocationContext(this.ws, ctx) } });
      if (!current()) return false;
      if (send) {
        const c = send.composer;
        if (queueFirst) {
          c.settleSend(send.id,true); c.notice=null;
          if (c.sendId !== send.id) {this.redraw();return true;}
          c.sending=null;
          if (this.message === `running ${name}…`) this.message="";
        } else {
          c.sending=null;
          if (c.editor.string() === send.text) c.editor = new m.Editor("", c.editor.maxBytes, c.editor.submitCtrl ? "C-Enter" : "Enter");
          c.notice=m.composerReplyText(reply);
        }
        if (this.message === "still sending…" || this.message === `running ${name}…`) this.message = `${name}: ${c.notice ?? "done"}`;
      }
      const hints = reply?.client;
      const layout = m.replyLayout(name, reply);
      if (layout) this.win.show(this.ws, layout);
      if (isObj(hints)) {
        const revealAccepted=!isObj(hints.reveal?.occurrence)||this.requestReveal(hints.reveal.occurrence,true);
        if(isObj(hints.zoom?.occurrence)&&typeof hints.zoom.enabled==="boolean")this.pendingZoom=hints.zoom;
        if (isObj(hints.composer)) this.composerCommand(hints.composer, ctx);
        if (hints.close === true) { this.pendingPopup = null; this.dropPopupReveal(); if (this.overlay?.kind === "popup") this.overlay = null; }
        if (isObj(hints.popup) && typeof hints.popup.view === "string") this.openPopup(hints.popup.view, hints.popup.width ?? 60, ctx, typeof hints.popup.reveal === "string" ? hints.popup.reveal : undefined);
        if (revealAccepted&&isObj(hints.focus) && typeof (hints.focus.occurrence?.view??hints.focus.view) === "string") {
          this.zoomed = null;
          this.pendingFocus={view:hints.focus.occurrence?.view??hints.focus.view,occurrence:hints.focus.occurrence??(ctx.occurrence?.view===hints.focus.view?ctx.occurrence:undefined)};
        }
      }
      if (this.message === `running ${name}…`) this.message = `${name}: done`;
    } catch (e) {
      if (!current()) return false;
      const error = e as Error & { kind?: string; data?:Json };
      let message = error.message;
      if (send) {
        const c = send.composer;
        if (queueFirst) {
          c.settleSend(send.id,typeof error.data?.queue_entry === "string"); c.notice=null;
          if (c.sendId !== send.id) {this.redraw();return false;}
          c.sending=null;
          message="Check the message queue; nothing resent. Composer recover lists unconfirmed submissions.";
        } else {
          c.sending=null;
          if (["disconnected", "timeout", "io"].includes(error.kind ?? "")) message = `Outcome unknown — not resent: ${message}`;
          c.notice=message;
        }
      }
      this.message = `${name}: ${message}`;
      this.redraw();
      return false;
    }
    this.redraw();
    return true;
  }

  clientCommand(name: string, args: Json, ctx: Json, popupReply = false) {
    if(name==="client.panel"&&ctx.panel==null){
      const leaf=this.leaves[this.focus];
      if(leaf&&this.viewKind(leaf.view)==="panel")ctx={...ctx,panel:this.keyOf(leaf),panel_view:leaf.view};
    }
    if((args.occurrence||ctx.occurrence)&&typeof ctx.layout==="string"&&ctx.layout!==this.win.shown(this.ws)){this.message="Occurrence belongs to another layout";return;}
    if(args.occurrence&&typeof args.view==="string"&&args.view!==args.occurrence.view){this.message="Invalid occurrence/view mismatch";return;}
    const requestedView=args.occurrence?.view??args.view??(typeof args.panel==="string"&&!args.panel.startsWith("[")&&args.panel!=="@popup"?args.panel:null),root=this.layoutRoot();
    if(root&&typeof requestedView==="string"&&!(typeof args.panel==="string"&&args.panel.startsWith("["))) {
      const occurrence=args.occurrence??(ctx.occurrence?.view===requestedView?ctx.occurrence:undefined),resolved=stack.resolve(root,requestedView,occurrence);
      if(resolved.kind!=="ok"&&(resolved.kind!=="ambiguous"||this.matchingLeaves(requestedView,occurrence).length<2)){this.message=`Occurrence ${resolved.kind}`;return;}
    }
    if(this.mouseOwner&&["client.tab","client.layout"].includes(name)){this.message="Finish captured terminal gesture before changing visibility";return;}
    switch (name) {
      case "client.prefix": this.overlay = { kind: "prefix", sel: 0 }; break;
      case "client.palette":
        if(this.mouseOwner){this.message="Finish captured terminal gesture before opening a palette";break;}
        this.overlay = { kind: "palette", query: "", sel: 0 }; break;
      case "client.menu": {
        const place = args.where ?? "pane";
        const items = this.ws.menuEntries(place, ctx);
        if (!items.length) this.message = `no ${place} menu items (are their extensions on?)`;
        else this.openOver({ kind: "menu", title: place, items, ctx, sel: 0 });
        break;
      }
      case "client.focus": {
        const n = this.leaves.length || 1;
        if(typeof args.panel==="string") {const i=this.leaves.findIndex(l=>this.keyOf(l)===args.panel);if(i>=0){this.focus=i;this.titleFocus=null;}else this.message="Occurrence missing";break;}
        if(args.occurrence||typeof args.view==="string") {
          const view=args.occurrence?.view??args.view,matches=this.matchingLeaves(view,args.occurrence);
          if(matches.length>1)this.occurrencePicker(name,args,view,ctx);
          else if(matches.length===1){const leaf=matches[0];if(leaf.inner&&intersect(leaf.inner,leaf.clip??leaf.inner).h<=0)this.message="Occurrence hidden — Reveal it first";else {this.focus=this.leaves.indexOf(leaf);this.titleFocus=null;}}
          else this.message="Occurrence missing";break;
        }
        if (args.dir === "last") {
          const i = this.leaves.findIndex((l) => this.keyOf(l) === this.focusLast);
          if (i < 0) { this.message = "no other pane was focused here"; break; }
          this.focus = i;
        } else this.focus = (this.focus + (args.dir === "prev" ? n - 1 : 1)) % n;
        this.zoomed = null;
        break;
      }
      case "client.stack": this.stackCommand(args,ctx); break;
      case "client.tab": this.tabTo(args.to, ctx); break;
      case "client.zoom": {
        if(!args.occurrence&&!args.view&&!args.panel&&ctx.stack_entry_id&&ctx.occurrence===null){this.message="Structural child has no leaf Zoom target; choose a leaf explicitly";break;}
        if(this.mouseOwner){this.message="Finish captured terminal gesture before changing visibility";break;}
        const view=args.occurrence?.view??args.view,matches=typeof args.panel==="string"?this.leaves.filter(l=>this.keyOf(l)===args.panel):view?this.matchingLeaves(view,args.occurrence):[this.leaves[this.focus]].filter(Boolean);
        if(matches.length>1){this.occurrencePicker(name,args,view,ctx);break;}
        if(matches.length!==1){this.message="Occurrence missing";break;}
        const key=this.keyOf(matches[0]),enabled=typeof args.enabled==="boolean"?args.enabled:!this.zoomed;
        if(!enabled&&this.zoomed&&this.zoomed!==key){this.message="Zoom occurrence mismatch";break;}
        this.focus=this.leaves.indexOf(matches[0]);this.titleFocus=null;this.zoomed=enabled?key:null;break;
      }
      case "client.layout": { const [ok, r] = this.win.clientLayout(this.ws, args); if (!ok) this.message = String(r); break; }
      case "client.quit": this.quit = true; this.renderer.destroy(); process.exit(0);
      case "client.safe_mode":
        if (this.ws.safeMode) { this.pendingPopup = null; this.dropPopupReveal(); this.pstate.delete("@popup"); this.overlay = { kind: "popup", view: m.SAFE_MODE_VIEW, width: 76, ctx: {} }; }
        else void this.run("vqro.safe_mode", { on: true }, ctx);
        break;
      case "client.safe_mode.toggle": if (!this.safeSelected.delete(args.name)) this.safeSelected.add(args.name); break;
      case "client.safe_mode.apply": void (async () => {
        for (const key of this.ws.entries.keys()) {
          if (!key.startsWith("extension/")) continue;
          const n = key.slice(10);
          try { await this.peer.call("command.invoke", { name: "vqro.safe_mode.allow", args: { name: n, on: this.safeSelected.has(n) } }); }
          catch (e) { this.message = (e as Error).message; this.redraw(); return; }
        }
        this.message = "Safe-mode choices applied; enabled declarations were not changed";
        this.redraw();
      })(); break;
      case "client.safe_mode.leave": void this.run("vqro.safe_mode", { on: false }, ctx); break;
      case "client.panel": {
        let outerKey = ctx.panel, view = ctx.panel_view ?? outerKey;
        const requestedPanel=args.panel??args.occurrence?.view;
        if (args.action === "reveal" && typeof requestedPanel === "string") {
          view = requestedPanel;
          if (this.overlay?.kind === "popup" && this.overlay.view === view) outerKey = "@popup";
          else if (this.leaves.some(l => this.keyOf(l) === view)) {outerKey=view;view=this.viewForKey(view);}
          else if (this.leaves.some(l => l.view === view) && this.viewKind(view) === "panel") {
            const occurrence=args.occurrence??(ctx.occurrence?.view===view?ctx.occurrence:undefined),matches=this.matchingLeaves(view,occurrence);
            if(matches.length>1){this.occurrencePicker("client.panel",args,view,ctx);break;}
            if(!matches.length){this.message="Occurrence missing";break;}
            outerKey=this.keyOf(matches[0]);
          }
          else { this.message = `client.panel: panel ${view} is not shown`; break; }
        }
        if (!outerKey) break;
        if (args.action === "reveal" && outerKey === "@popup") this.dropPopupReveal();
        const previous = this.pstate.get(outerKey), previousDetail = this.pstate.get(`${outerKey}#detail`);
        const previousOwner = previous?.detailFor, previousComposers = previous && new Map(previous.detailComposers);
        const outer = this.state(outerKey);
        // `pane`: "list" or "detail"; by default the focused one.
        let value = this.effectiveValue(outerKey,view), key = outerKey, st = outer;
        const pane = args.pane ?? ctx.panel_pane;
        const wantDetail = pane === "detail" || (pane !== "list" && outer.detailFocus);
        const det = wantDetail && listDetailOn(value, outer.page) ? this.selectedDetail(outerKey, value) : null;
        if (det) { key = `${outerKey}#detail`; st = this.state(key); value = det.value; }
        if (args.action === "reveal") {
          if (!this.revealRow(value, st, typeof args.row === "string" ? args.row : "")) {
            // selectedDetail may have reset its owner; an unknown id changes only the message.
            if (previous) { previous.detailFor = previousOwner!; previous.detailComposers = previousComposers!; } else this.pstate.delete(outerKey);
            if (previousDetail) this.pstate.set(`${outerKey}#detail`, previousDetail); else this.pstate.delete(`${outerKey}#detail`);
            if (popupReply && outerKey === "@popup") {
              this.pendingPopupReveal = { view, args };
              this.message = `finding ${args.row}…`;
            }
          }
        }
        else if (args.action === "status") this.statusAction(outerKey,view,ctx);
        else if (args.action === "size_details") {this.pstate.delete("@popup");this.openOver({kind:"popup",view:SIZE_DETAILS_VIEW,width:48,ctx});}
        else if (args.action === "title") {const item=this.panelValue(view).title_actions?.[args.index??0];if(item)this.titleAction(item,ctx);else this.message=`client.panel: this panel has no title action ${args.index??0}`;}
        else if (args.action === "filter") this.overlay = { kind: "filter", key };
        else if (args.action === "search") { st.search = ""; st.searchHit = 0; this.overlay = { kind: "filter", key, search: ctx.panel_view ?? key }; }
        else if (args.action === "search_next" || args.action === "search_prev") this.searchStep(key, ctx.panel_view ?? key, args.action === "search_next" ? 1 : -1);
        else if (args.action === "clear_filter") st.filter = "";
        else if (args.action === "facet") { if (typeof args.key === "string") chooseFacet(value, st, args.key, typeof args.value === "string" ? args.value : null); }
        else if (args.action === "sort") { st.sortInitialized.add(sortPage(value,st)); const selected = rowsOf(value,st)[st.sel]?.id; const i = (m.declared(value, st.page, "sorts") ?? []).findIndex((s: Json) => s?.key === args.key); st.sort = i >= 0 ? i : null; st.columnSort = null; st.childColumnSorts=Object.create(null); retainSelection(value,st,selected); }
        else if (args.action === "compact_menu") { const menu = compact.menus(value,st.page,st.filter,st.facets,st.sort,FEATURES)[args.index ?? 0]; if (menu) this.openOver({kind:"menu",title:menu.text,items:menu.menu,ctx:{...ctx,panel_pane:det?"detail":"list"},sel:0}); }
        else if (args.action === "expand_all" || args.action === "collapse_all") {
          for (const r of m.rows(value, st.page, "", {}, FEATURES)) if (r.has_children) st.open[r.id] = args.action === "expand_all";
        } else if (args.action === "activate") this.panelKey(outerKey, ctx.panel_view ?? outerKey, "Enter", ctx);
        else {  // navigation for pane-scoped keys: down/up/first/last/end, next/prev matching row, toggle
          const rows = rowsOf(value, st);
          const sel = rows.map((r, i) => (m.selectable(r.item) ? i : -1)).filter((i) => i >= 0);
          st.manual = false;
          switch (args.action) {
            case "down": st.sel = sel.find((i) => i > st.sel) ?? st.sel; break;
            case "up": st.sel = [...sel].reverse().find((i) => i < st.sel) ?? st.sel; break;
            case "first": st.sel = sel[0] ?? 0; break;
            case "last": st.sel = sel[sel.length - 1] ?? 0; break;
            case "end": { const listed = sel.filter((i) => !rows[i].pinned && !rows[i].bottom); st.sel = listed[listed.length - 1] ?? st.sel; st.followEnd = null; break; }
            case "next": case "prev": { const i = m.findRow(rows, st.sel, args.action === "next", args.match); if (i !== null) st.sel = i; break; }
            case "toggle": { const r = rows[st.sel]; if (r?.has_children) st.open[r.id] = !r.expanded; break; }
            default: this.message = `client.panel: unknown action ${args.action}`;
          }
        }
        break;
      }
      case "client.composer": this.composerCommand(args, ctx); break;
      case "client.copy": {
        // `text`, or the selected row's `copy` (else its text), through the terminal (OSC 52); the terminal reports
        // nothing back, so the notice says what was sent.
        const str = (x: any): x is string => typeof x === "string";
        let t: string | null = str(args.text) ? args.text : null;
        if (t === null) {
          const key = ctx.panel ?? this.leaves[this.focus]?.view;
          const st = key ? this.pstate.get(key) : undefined;
          const item = key && st ? rowsOf(this.effectiveValue(key,ctx.panel_view ?? key), st)[st.sel]?.item : undefined;
          t = str(item?.copy) ? item.copy : str(item?.text) ? item.text : null;
        }
        if (t === null) { this.message = "copy: nothing selected"; break; }
        // OpenTUI writes OSC 52 only when the terminal reported support; say which happened.
        this.message = this.renderer.copyToClipboardOSC52(t)
          ? `copy: sent ${[...t].length} characters to the terminal clipboard (OSC 52; some terminals ignore it)`
          : "copy: this terminal did not report clipboard support (OSC 52); nothing sent";
        break;
      }
      case "client.none": break;
      default: this.message = `${name}: not supported by this client`;
    }
  }

  tabTo(to: Json, ctx: Json) {
    const path: number[] = ctx.tab_path ?? [];
    const name = this.win.shown(this.ws);
    const root = this.layoutRoot();
    if (!name || !root) return;
    const copy = structuredClone(root);
    let n = copy;
    for (const i of path) n = n.children ? n.children[i] : n.tabs[i].node;
    if (!n?.tabs || n.presentation === "stack") return;
    const count = n.tabs.length, cur = n.active ?? 0;
    const next = to === "next" ? (cur + 1) % count : to === "prev" ? (cur + count - 1) % count : Number(to) - 1;
    if (!(next >= 0 && next < count) || next === cur) return;
    n.active = next;
    void this.peer.call("workspace.apply", { durability: "deferred", note: "select tab", ops: [{ op: "set", key: `layout/${name}`, value: copy, expect: this.ws.versions.get(`layout/${name}`) }] })
      .catch((e) => { this.message = (e as Error).message; this.redraw(); });
  }

  // ---- keys -------------------------------------------------------------------------------------------------------

  prefixKey(): string { return m.normalize(String(this.ws.entries.get("doc/settings/tui")?.prefix ?? "")) ?? "C-g"; }
  prefix(): string { const p = this.prefixKey(); return /^(C-|M-)/.test(p) || /^F\d+$/.test(p) ? p : "C-g"; }

  onKey(k: KeyEvent) {
    this.pendingFocus=null;this.pendingReveal=null;this.revealCursor=0;
    this.settlePendingPopup();
    const pending = this.pendingPopupReveal !== null;
    this.dropPopupReveal(true);
    const report = pending ? this.message : null;
    this.onKeyInner(k);
    if (report !== null) { this.message = report; this.redraw(); }
  }

  private onKeyInner(k: KeyEvent) {
    const name = keyName(k);
    if (!name) return;
    if(this.stackDrag && name==="Esc") {this.stackDrag=null;this.message="Resize cancelled";this.redraw();return;}
    const o = this.overlay;
    const isPrefix = name === this.prefix();
    // The prefix always wins (recovery): it cancels a prompt and reaches the prefix menu even while typing.
    if (isPrefix && o?.kind !== "prefix") {this.stackDrag=null;if(this.mouseOwner){this.mouseOwner=null;this.message="Terminal capture ended locally for recovery; nothing replayed";} if (o?.kind === "input") this.closeOverlay(); this.overlay = { kind: "prefix", sel: 0 }; this.redraw(); return; }
    if(this.stackDrag){this.message="Resizing — release or Escape to cancel";this.redraw();return;}
    if (o) { this.overlayKey(o, name, k); this.redraw(); return; }
    if(name==="Esc"&&this.zoomed&&!this.mouseOwner){
      const key=this.leaves[this.focus]?this.keyOf(this.leaves[this.focus]):"",root=this.pstate.get(key),detail=root?.detailFocus?this.pstate.get(`${key}#detail`):null;
      if(!root?.editing&&!root?.search&&!detail?.editing&&!detail?.search){this.zoomed=null;this.redraw();return;}
    }
    // After a `repeat` binding: its key (or another `repeat` key) runs again without the prefix for a moment.
    const until = this.repeatUntil;
    this.repeatUntil = 0;
    if (!isPrefix && Date.now() < until) {
      const b = this.ws.bindingFor(name, this.ctxLeaf(this.focus));
      if (b?.repeat === true) { this.activate(b, this.ctxLeaf(this.focus)); this.armRepeat(b); this.redraw(); return; }
    }
    if(this.titleFocus) {
      if(name==="Up"||name==="Down") this.stackCommand({action:name==="Up"?"prev":"next"},this.titleFocusContext());
      else if(name==="Enter")this.stackCommand({action:"enter"},this.titleFocusContext());
      else if(name==="m"||name==="S-F10")this.clientCommand("client.menu",{where:"stack_child"},this.titleFocusContext());
      else if(name==="Space"||name==="Left"||name==="Right")this.stackCommand({action:name==="Left"?"collapse":"expand"},this.titleFocusContext());
      this.redraw();return;
    }
    const leaf = this.leaves[this.focus];
    if (leaf && this.viewKind(leaf.view) === "terminal") { if(this.guardInput(leaf))this.terminals.key(this.keyOf(leaf), k); return; }
    if (leaf && this.viewKind(leaf.view) === "panel") {
      // Pane- and composer-scoped bindings (D29): keys without the prefix, before the panel's own keys.
      const ctx = this.ctxLeaf(this.focus);
      const key=this.keyOf(leaf),root=this.pstate.get(key),typing=(root?.detailFocus&&!root.editing?this.pstate.get(`${key}#detail`):root)?.editing!=null;
      const b = this.ws.scopedBinding(name, typing ? "composer" : "pane", ctx);
      if (b) {if(String(b.command).startsWith("client.")||!this.refuseTinyComposerInput(root?.detailFocus&&!root.editing?`${key}#detail`:key)&&this.guardEffect(key))this.activate(b, { ...ctx, panel: key, panel_view: leaf.view });}
      else this.panelKey(key, leaf.view, name, ctx);
    }
    this.redraw();
  }

  onPaste(e: PasteEvent) {
    this.pendingFocus=null;this.pendingReveal=null;this.revealCursor=0;
    const leaf = this.leaves[this.focus];
    if(!this.overlay&&leaf&&this.titleFocus)return;
    if (!this.overlay && leaf && this.viewKind(leaf.view) === "terminal") {if(this.guardInput(leaf,false,false))this.terminals.paste(this.keyOf(leaf), e.bytes);}
    else if (this.overlay?.kind === "input") {
      const text = new TextDecoder().decode(e.bytes);
      if (this.overlay.multi) { if (this.overlay.multi.insert(text) === "refused") this.message = "paste refused: over the prompt's size limit"; }
      else this.overlay.text += text.replace(/\n/g, " ");
      this.redraw();
    } else if (!this.overlay && leaf) {
      const root=this.keyOf(leaf),outer=this.pstate.get(root),key=outer?.detailFocus&&!outer.editing?`${root}#detail`:root,st=this.pstate.get(key);
      if(this.refuseTinyComposerInput(key)){this.redraw();return;}
      const c = st?.editing ? st.composers.get(st.editing) : undefined;
      if (c?.blocked()) this.message = "still sending…";
      else if (c) { c.notice = null; if (c.insert(new TextDecoder().decode(e.bytes)) === "refused") this.message = "paste refused: over the composer's size limit"; }
      this.redraw();
    }
  }

  overlayKey(o: Overlay, name: string, k: KeyEvent) {
    const list = (n: number, sel: number) => name === "Up" ? Math.max(0, sel - 1) : name === "Down" ? Math.min(n - 1, sel + 1) : sel;
    switch (o.kind) {
      case "prefix": {
        const rows = this.prefixRows();
        if (name === this.prefix()) {  // twice: to the program
          this.overlay = null;
          const leaf = this.leaves[this.focus];
          if (leaf && this.viewKind(leaf.view) === "terminal"&&this.guardInput(leaf)) this.terminals.key(this.keyOf(leaf), k);
          return;
        }
        const b = this.ws.bindingFor(name, this.ctxLeaf(this.focus));
        if (b) { this.overlay = null; this.activate(b, this.ctxLeaf(this.focus)); this.armRepeat(b); return; }
        if (name === "Up" || name === "Down") { o.sel = list(rows.length, o.sel); return; }
        if (name === "Enter") { const r = rows[o.sel]; this.overlay = null; if (r) this.activate(r.binding, this.titleFocus?this.titleFocusContext():this.ctxLeaf(this.focus)); return; }
        this.overlay = null;
        if (name !== "Esc") this.message = `no binding for ${this.prefix()} ${name}`;
        return;
      }
      case "palette": {
        const names = this.paletteItems(o.query);
        if (name === "Esc") this.overlay = null;
        else if (name === "Enter") { this.overlay = null; if (names[o.sel]) void this.run(names[o.sel], {}, this.ctxLeaf(this.focus)); }
        else if (name === "Up" || name === "Down") o.sel = list(names.length, o.sel);
        else if (name === "Backspace") { o.query = o.query.slice(0, -1); o.sel = 0; }
        else if ([...k.sequence].length === 1 && k.sequence >= " ") { o.query += k.sequence; o.sel = 0; }
        return;
      }
      case "menu": {
        if (name === "Esc") this.closeOverlay();
        else if (name === "Up" || name === "Down") o.sel = list(o.items.length, o.sel);
        else if (name === "Enter") { const it = o.items[o.sel]; this.closeOverlay(); if (it) this.activate({ ...it, options: undefined }, o.ctx); }
        return;
      }
      case "pick": {
        const res = [...this.ws.resources.values()];
        if (name === "Esc") this.closeOverlay();
        else if (name === "Up" || name === "Down") o.sel = list(res.length, o.sel);
        else if (name === "Enter") { this.closeOverlay(); const r = res[o.sel]; if (r) void this.run(o.item.command, { ...(o.item.args ?? {}), picked: r.id }, o.ctx); }
        return;
      }
      case "input": {
        if (o.multi) {  // a multi-line prompt (feature multiline): the shared editor
          const outcome = o.multi.key(name === "Space" ? " " : name);
          if (outcome === "submit") { this.closeOverlay(); void this.run(o.item.command, { ...(o.item.args ?? {}), text: o.multi.string() }, o.ctx); }
          else if (outcome === "leave") this.closeOverlay();
          else if (outcome === "refused") this.message = "too long: the prompt's size limit";
          return;
        }
        if (name === "Esc") this.closeOverlay();
        else if (name === "Enter") { this.closeOverlay(); void this.run(o.item.command, { ...(o.item.args ?? {}), text: o.text }, o.ctx); }
        else if (name === "Backspace") o.text = o.text.slice(0, -1);
        else if ([...k.sequence].length === 1 && k.sequence >= " ") o.text += k.sequence;
        return;
      }
      case "filter": {
        const st = this.pstate.get(o.key);
        if (!st) { this.overlay = this.under; return; }
        if (o.search !== undefined) {  // a search: each change jumps to the first match; Enter keeps it for n/N
          if (name === "Esc") { st.search = ""; this.message = ""; this.overlay = this.under; this.under = null; return; }
          if (name === "Enter") { this.overlay = this.under; this.under = null; return; }
          if (name === "Backspace") st.search = st.search.slice(0, -1);
          else if ([...k.sequence].length === 1 && k.sequence >= " ") st.search += k.sequence;
          else return;
          st.searchHit = 0;
          this.searchStep(o.key, o.search, 0);
          return;
        }
        const root = o.key.replace(/#detail$/,"");
        const popup = this.under?.kind === "popup" ? this.under : null;
        const base = this.effectiveValue(root,root === "@popup" ? popup?.view ?? root : this.viewForKey(root));
        const value = o.key.endsWith("#detail") ? this.selectedDetail(root,base)?.value ?? base : base;
        const selected = rowsOf(value,st)[st.sel]?.id;
        if (name === "Esc") { st.filter = ""; this.overlay = this.under; this.under = null; }
        else if (name === "Enter") { this.overlay = this.under; this.under = null; }
        else if (name === "Backspace") st.filter = st.filter.slice(0, -1);
        else if ([...k.sequence].length === 1 && k.sequence >= " ") { st.filter += k.sequence; st.sel = 0; st.top = 0; }
        retainSelection(value,st,selected);
        return;
      }
      case "popup": {
        if (name === "Esc") { this.overlay = null; return; }
        this.panelKey("@popup", o.view, name, { ...o.ctx, panel: "@popup", panel_view: o.view });
        return;
      }
    }
  }

  paletteItems(query: string): string[] {
    const q = query.toLowerCase();
    return [...this.ws.commands.values()].filter((c) => c.available === true && (c.name.toLowerCase().includes(q) || String(c.title ?? "").toLowerCase().includes(q)))
      .map((c) => c.name).sort();
  }

  /** Reveal uses ordinary nested rows; table alignment never changes row identity. */
  revealRow(value: Json, st: PState, target: string) {
    const found = m.reveal(value, target, st.page, FEATURES, st.filter, st.facets);
    if (!found) { this.message = `client.panel: no row ${target}`; return false; }
    const next = { ...st, page: found.page, open: { ...st.open }, facets: { ...st.facets } };
    for (const id of found.open) next.open[id] = true;
    const changes: string[] = [];
    if (next.page !== st.page) changes.push("page changed");
    const visible = () => rowsOf(value, next).some(r => r.id === target);
    if (!visible()) {
      // Independent probes can keep a group through different descendants even though their conjunction hides it.
      // The target itself passing each predicate also keeps every required ancestor through this same row.
      if (found.clearFilter) { next.filter = ""; changes.push("filter cleared"); }
      for (const key of found.clearFacets) { delete next.facets[key]; changes.push(`facet ${key} cleared`); }
      // Re-check the remaining predicates together; remove further obstructions deterministically if needed.
      if (!visible() && next.filter) { next.filter = ""; changes.push("filter cleared"); }
      for (const [key] of m.chosenFacets(value, next.page, next.facets, FEATURES)) {
        if (visible()) break;
        delete next.facets[key]; changes.push(`facet ${key} cleared`);
      }
    }
    const rows = rowsOf(value, next), at = rows.findIndex(r => r.id === target);
    if (at < 0) { this.message = `client.panel: no row ${target}`; return false; }
    Object.assign(st, next, { sel: at, manual: false, editing: null, followEnd: rows.findLastIndex(r => m.selectable(r.item) && !r.pinned && !r.bottom) });
    if (changes.length) this.message = changes.map(c => `${c} to show ${rows[at].item.text ?? target}`).join("; ");
    return true;
  }

  columnAction(action: Json, ctx: Json, e: MouseEvent) {
    if (Array.isArray(action)) {
      const items = action.filter(it => isObj(it) && typeof it.command === "string").map(it => ({ ...it, label: it.text }));
      if (items.length) this.openOver({ kind: "menu", title: "", items, ctx, sel: 0, at: { x: e.x, y: e.y } });
    } else this.activate(action, ctx);
  }

  state(key: string): PState {
    let st = this.pstate.get(key);
    if (!st) { st = { sel: 0, top: 0, tailOffset:0, page: 0, filter: "", open: {}, chip: 0, followEnd: null, manual: false, detailFocus: false, detailFor: "", detailComposers: new Map(), composers: new Map(), editing: null, search: "", searchHit: 0, seenPages: [], facets: {}, sort: null, sortInitialized: new Set(), columnSort: null, childColumnSorts:Object.create(null) }; this.pstate.set(key, st); }
    return st;
  }

  panelKey(key: string, view: string, name: string, ctx: Json) {
    const value = this.effectiveValue(key,view);
    const st = this.state(key);
    // list_detail (core-protocol.md, Optional list with detail): Tab switches list/detail; keys go to the focused one.
    const detail = listDetailOn(value, st.page) ? this.selectedDetail(key, value) : null;
    if (!st.editing && listDetailOn(value, st.page) && (name === "Tab" || name === "BackTab")) { st.detailFocus = !st.detailFocus && detail !== null; return; }
    // The focused pane is a full panel: its own pages (the list's when the detail has none), filter, facets, sort.
    const detailPages = Array.isArray(detail?.value?.pages) && detail.value.pages.length > 0;
    if (detail && st.detailFocus && !st.editing && !((name === "[" || name === "]") && !detailPages)) { this.valueKey(`${key}#detail`, detail.value, name, ctx); return; }
    if (!detail) st.detailFocus = false;
    this.valueKey(key, value, name, ctx);
  }

  /** The selected row's `detail_panel` (and its id) when the list_detail enhancement is on; a new row resets the
   *  detail's selection and scroll. */
  /** Show search match `searchHit + delta` (wrapping): open the rows around it and select it. */
  searchStep(key: string, view: string, delta: number, value: Json = this.effectiveValue(key,view)) {
    const st = this.state(key);
    const hits = m.search(value, st.search, st.page, st.filter, FEATURES, st.facets, st.sort, st.columnSort);
    if (!hits.length) { this.message = st.search ? `/${st.search}: no match` : ""; return; }
    st.searchHit = (((st.searchHit + delta) % hits.length) + hits.length) % hits.length;
    const [id, open] = hits[st.searchHit];
    for (const a of open) st.open[a] = true;
    const at = rowsOf(value, st).findIndex((r) => r.id === id);
    if (at >= 0) { st.sel = at; st.manual = false; }
    this.message = `/${st.search}  ${st.searchHit + 1} of ${hits.length}  n/N  Esc`;
  }

  selectedDetail(key: string, value: Json): { id: string; value: Json } | null {
    const st = this.state(key);
    const rows = rowsOf(value, st);
    const at = rows[st.sel] && m.selectable(rows[st.sel].item) ? st.sel : rows.findIndex((r) => m.selectable(r.item));
    const row = rows[at];
    if (!row || !isObj(row.item.detail_panel)) return null;
    if (st.detailFor !== row.id) {
      const old = this.pstate.get(`${key}#detail`);
      if (old?.composers.size) st.detailComposers.set(st.detailFor, old.composers);
      this.pstate.delete(`${key}#detail`);
      st.detailFor = row.id;
      const composers = st.detailComposers.get(row.id);
      if (composers) { this.state(`${key}#detail`).composers = composers; st.detailComposers.delete(row.id); }
    }
    return { id: row.id, value: this.statusProjection(`${key}#detail`,row.item.detail_panel) };
  }

  /** An offscreen detail's pending token belongs to its owner, not the reusable #detail presentation. */
  currentComposer(key: string, row: string, owner?: string): m.Composer | undefined {
    const st = this.pstate.get(key);
    if (owner === undefined) return st?.composers.get(row);
    return st?.detailFor === owner ? this.pstate.get(`${key}#detail`)?.composers.get(row) : st?.detailComposers.get(owner)?.get(row);
  }

  /** Hiding is not removal. A retired draft is Copy-only, never rebound to a new composer or replayed. */
  reconcileComposers(): string | null {
    let notice: string | null = null;
    const retire = (composers: Map<string, m.Composer>, ids: Set<string>,key:string,view:string|null,slots:Map<string,number>,owner:string|null) => {
      for (const [id, c] of composers) {
        if(ids.has(id)) {const index=slots.get(id);if(index!==undefined&&view)c.closedSlot=this.composerSlot(key,view,owner,index);continue;}
        if(c.closedSlot)this.retiredComposerSlots.set(c.closedSlot,id);
        const text=c.editor.string();
        if(text) {
          const leaf=this.leaves.find(leaf=>this.keyOf(leaf)===key);
          this.closedDrafts.push({id:++this.closedDraftSerial,occurrence:key,row:id,label:`${leaf?.entryId??key}: ${c.label}`,text,uncertain:!!c.sending||c.recoveries.length>0});
          notice=c.sending||c.recoveries.length?`${c.label}: send outcome unknown (its input box closed); draft retained for Copy recovery only`:`${c.label}: draft retained for Copy recovery only (its input box closed)`;
        }else notice=c.closedNotice()??notice;
        c.sending=null;composers.delete(id);
      }
    };
    for (const [key, st] of this.pstate) {
      if (key.endsWith("#detail")) continue;
      const active = this.pstate.get(`${key}#detail`);
      if (!st.composers.size && !st.detailComposers.size && !active?.composers.size) continue;
      const popup = [this.overlay, this.under].find(o => o?.kind === "popup");
      const view = key === "@popup" ? popup?.kind === "popup" ? popup.view : null : key.startsWith("[") ? this.declaredOccurrenceView(key) : key;
      const declared = m.declaredComposers(view?this.panelValue(view):{}, FEATURES), empty = new Set<string>();
      retire(st.composers, declared.rows,key,view,declared.slots,null);
      if (st.editing && !st.composers.has(st.editing)) st.editing = null;
      if (active) {
        retire(active.composers, declared.owners.get(st.detailFor) ?? empty,key,view,declared.ownerSlots.get(st.detailFor)??new Map(),st.detailFor);
        if (active.editing && !active.composers.has(active.editing)) active.editing = null;
      }
      for (const [owner, composers] of st.detailComposers) {
        retire(composers, declared.owners.get(owner) ?? empty,key,view,declared.ownerSlots.get(owner)??new Map(),owner);
        if (!composers.size) st.detailComposers.delete(owner);
      }
      if(!view&&key.startsWith("[")){this.pstate.delete(key);this.pstate.delete(`${key}#detail`);}
    }
    return notice;
  }

  composerOf(st: PState, row: m.Row): m.Composer {
    let c = st.composers.get(row.id);
    if (!c) {
      c = new m.Composer(row.item);
      const state=[...this.pstate].find(([,value])=>value===st);
      if(state) {
        const detail=state[0].endsWith("#detail"),key=detail?state[0].slice(0,-7):state[0],owner=detail?this.state(key).detailFor:null;
        const popup=[this.overlay,this.under].find(o=>o?.kind==="popup"),view=key==="@popup"?(popup?.kind==="popup"?popup.view:null):this.viewForKey(key);
        if(view) {
          const declared=m.declaredComposers(this.panelValue(view),FEATURES),index=(owner===null?declared.slots:declared.ownerSlots.get(owner))?.get(row.id);
          if(index!==undefined) {
            c.closedSlot=this.composerSlot(key,view,owner,index);
            const previous=this.retiredComposerSlots.get(c.closedSlot);
            if(previous!==undefined&&previous!==row.id)c.editor=new m.Editor("",c.editor.maxBytes,c.editor.submitCtrl?"C-Enter":"Enter");
            this.retiredComposerSlots.delete(c.closedSlot);
          }
        }
      }
      st.composers.set(row.id,c);
    }
    return c;
  }

  /** Mark pending before invoking, retaining the draft and target until the actual command reply. */
  sendComposer(key: string, row: m.Row, c: m.Composer, ctx: Json) {
    const root=key.replace(/#detail$/,""),owner=key.endsWith("#detail")?this.state(root).detailFor:undefined;
    if(!this.guardComposer(key,row.id,owner))return;
    if (c.blocked()) { this.message = "still sending…"; return; }
    if (typeof row.item.command !== "string") { this.message = "composer has no command"; return; }
    if (this.peer.closed) { this.message = "core disconnected; nothing sent"; return; }
    const args = c.submitArgs(row.item), text = c.editor.string();
    c.sendId++;
    const refused=c.beginSend(row.item);
    if (refused) {this.message=refused;return;}
    void this.run(row.item.command, args, ctx, { composer: c, key: root, row: row.id,
      owner, id: c.sendId, text, queued:row.item.clear_on_submit===true });
  }

  /** `client.composer {action: set {panel, row, arg, value} | focus | send {set?}}` (client-local). */
  composerCommand(args: Json, ctx: Json) {
    if(args.action==="closed") {
      if(!this.closedDrafts.length){this.message="No closed drafts retained";return;}
      this.openOver({kind:"menu",title:"Closed drafts — Copy only, no resend",ctx:{},sel:0,items:this.closedDrafts.flatMap(draft=>[
        {label:`Copy old draft · ${draft.label}${draft.uncertain?" (old input had pending/unknown sends)":""}`,command:"client.copy",args:{text:draft.text}},
        {label:`Remove local copy · ${draft.label}`,command:"client.composer",args:{action:"forget_closed",id:draft.id}}
      ])});return;
    }
    if(args.action==="forget_closed") {
      this.closedDrafts=this.closedDrafts.filter(draft=>draft.id!==args.id);this.message="Local closed-draft copy removed; no input was sent";return;
    }
    const requested = args.panel ?? args.occurrence?.view ?? ctx.panel ?? (this.leaves[this.focus]?this.keyOf(this.leaves[this.focus]):null);
    if (!requested) return;
    const popup = this.overlay?.kind === "popup" ? this.overlay : this.under?.kind === "popup" ? this.under : null;
    let key = requested === "@popup" || popup?.view === requested ? "@popup" : requested;
    if(key!=="@popup"&&!this.leaves.some(l=>this.keyOf(l)===key)) {
      const candidates=this.leaves.filter(l=>l.view===key);
      const occurrence=args.occurrence??(ctx.occurrence?.view===key?ctx.occurrence:undefined),matches=occurrence?candidates.filter(l=>stack.selects(occurrence,l.chain??[],l.view)):candidates;
      if(matches.length>1){this.occurrencePicker("client.composer",args,key,ctx);return;}
      if(occurrence&&!matches.length){this.message="Occurrence missing";return;}
      key=matches[0]?this.keyOf(matches[0]):key;
    }
    if (key === "@popup" && (!popup || args.panel == null && ctx.panel_view != null && ctx.panel_view !== popup.view)) {
      this.message="input target is not available";return;
    }
    const view = key === "@popup" ? popup!.view : args.panel!=null ? this.viewForKey(key) : ctx.panel_view ?? this.viewForKey(key);
    if (["edit","recover","forget","previous","next"].includes(args.action) && key !== "@popup" && !this.leaves.some(leaf=>this.keyOf(leaf)===key)) {
      this.message="input target is not available";return;
    }
    const rootKey=key;
    const value = this.effectiveValue(key,view);
    const detail = this.state(key).detailFocus ? this.selectedDetail(key, value) : null;
    if (detail) key = `${key}#detail`;
    const st = this.state(key);
    const rows = rowsOf(detail?.value ?? value, st);
    const at = rows.findIndex((r) => m.kind(r.item) === "composer" && (args.row == null || args.row === r.id));
    if (at < 0) { this.message = "no composer here"; return; }
    if (["previous","next"].includes(args.action) &&
        (this.refuseTinyComposerInput(key) || !this.guardComposer(key, rows[at].id, detail?.id))) return;
    const c = this.composerOf(st, rows[at]);
    if (c.blocked()) { this.message = "still sending…"; return; }
    c.notice = null;
    if (args.action === "forget") {
      c.recoveries=c.recoveries.filter(r=>r.id!==args.submission);
      this.message="Local recovery copy removed; queued input was not cancelled";return;
    }
    if (args.action === "edit" || args.action === "recover") {
      if (args.action === "recover" && args.submission == null && c.recoveries.length > 1) {
        const items=c.recoveries.flatMap(r=>[
          {label:`Edit ${r.pending ? "pending" : "unconfirmed"} submission · ${r.text.replaceAll("\n"," ").slice(0,70)}`,
            command:"client.composer",args:{panel:key,row:rows[at].id,action:"recover",submission:r.id}},
          {label:"Remove this local recovery copy (does not cancel a send)",command:"client.composer",
            args:{panel:key,row:rows[at].id,action:"forget",submission:r.id}}]);
        this.openOver({kind:"menu",title:"Submitted text may already be queued; Edit never sends",items,ctx,sel:0});return;
      }
      const recovery=args.submission == null ? c.recoveries[0] : c.recoveries.find(r=>r.id===args.submission);
      const text = args.action === "recover" ? recovery?.text : args.text;
      const error = typeof text === "string" ? c.editText(text) : "no submitted text retained";
      if (error) this.message = error;
      else {
        st.sel = at; st.editing = rows[at].id; st.chip = 0;
        this.pendingPopup=null;this.dropPopupReveal();this.under=null;
        if(rootKey==="@popup") this.overlay=popup;
        else {
          this.overlay=null;this.zoomed=null;
          const target=this.leaves.findIndex(leaf=>this.keyOf(leaf)===rootKey);if(target>=0)this.focus=target;
        }
      }
      return;
    }
    if (isObj(args.set)) Object.assign(c.values, args.set);
    if (args.action === "previous" || args.action === "next") {
      if(c.navigateHistory(args.action === "previous" ? -1 : 1)==="refused")this.message="history entry exceeds the input size limit; draft unchanged";
      st.sel=at;st.editing=rows[at].id;st.chip=0;
    }
    else if (args.action === "set") c.values[args.arg] = args.value;
    else if (args.action === "send") { if (c.editor.string().trim()) this.sendComposer(key, rows[at], c, ctx); else this.message = "nothing to send"; }
    else { st.sel = at; st.editing = rows[at].id; st.chip = 0; }
  }

  /** Composer `autofocus`: when a pane gains focus, typing goes straight into its composer. */
  private autofocused: string | null = null;
  autofocus() {
    const leaf=this.leaves[this.focus],view=leaf?.view,key=leaf?this.keyOf(leaf):null;
    if (!view || !key || key === this.autofocused || this.titleFocus) return;
    this.autofocused = key;
    if (this.viewKind(view) !== "panel") return;
    const st = this.state(key);
    const rows = rowsOf(this.effectiveValue(key,view), st);
    const at = rows.findIndex((r) => m.kind(r.item) === "composer" && r.item.autofocus === true);
    if (at >= 0) { st.sel = at; st.editing = rows[at].id; }
  }

  valueKey(key: string, value: Json, name: string, ctx: Json) {
    value=this.statusProjection(key,value);
    const st = this.state(key);
    if((st.editing!==null&&!["Esc","Tab","BackTab"].includes(name)||["Enter","Space"].includes(name)||[...name].length===1)&&this.refuseTinyComposerInput(key))return;
    initializeSort(value,st);
    const rows = rowsOf(value, st);
    const sel = (i: number) => rows.findIndex((r, j) => j >= i && m.selectable(r.item));
    const step = (delta: number) => {
      let i = st.sel;
      for (let n = Math.abs(delta); n > 0;) { const j = i + Math.sign(delta); if (j < 0 || j >= rows.length) break; i = j; if (m.selectable(rows[i].item)) n--; }
      if (rows[i] && m.selectable(rows[i].item)) st.sel = i;
    };
    st.manual = false;
    // Composer (feature composer): while typing, keys edit its draft (the prefix was handled before).
    if (st.editing) {
      const r = rows.find((x) => x.id === st.editing && m.kind(x.item) === "composer");
      if (r) {
        const c = this.composerOf(st, r);
        if (!c.blocked()) c.notice = null;
        if (name === "Tab") { st.editing = null; st.chip = r.item._compact_composer?0:1;if(r.item._compact_composer)this.message="Zoom this occurrence to change input choice";return; }
        if (c.blocked()) { if (name === "Esc") st.editing = null; else this.message = "still sending…"; return; }
        if ((name === "Up" || name === "Down") && !this.guardComposer(key, r.id,
            key.endsWith("#detail") ? this.state(key.replace(/#detail$/, "")).detailFor : undefined)) return;
        const draft = this.listed.get(key)?.hits.find(h => h.visual !== undefined && rows[h.i]?.id === r.id);
        const outcome = draft ? c.keyWrapped(name, draft.w) : c.key(name);
        if (outcome === "submit") this.sendComposer(key, r, c, ctx);
        else if (outcome === "leave") st.editing = null;
        else if (outcome === "refused") this.message = "too long: the composer's size limit";
        return;
      }
      st.editing = null;
    }
    // An active search: n/N step through matches, Esc ends it (feature search).
    if (st.search && (name === "n" || name === "N" || name === "Esc")) {
      if (name === "Esc") { st.search = ""; this.message = ""; }
      else this.searchStep(key, ctx.panel_view ?? key, name === "n" ? 1 : -1, value);
      return;
    }
    const row = rows[st.sel];
    if(row&&m.fold(row.item)!==null&&["Enter","Space","Right","Left"].includes(name)&&(!row.item.command||["Right","Left"].includes(name))) {
      const current=st.open[row.id]??row.item.expanded===true;st.open[row.id]=name==="Right"?true:name==="Left"?false:!current;return;
    }
    if (row && m.kind(row.item) === "composer") {
      const c = this.composerOf(st, row);
      if (!c.blocked()) c.notice = null;
      const buttons = row.item._compact_composer?[]:composerButtons(row.item);
      if(row.item._compact_composer)st.chip=0;
      if (name === "Left") { st.chip = Math.max(0, st.chip - 1); return; }
      if (name === "Right") { st.chip = Math.min(buttons.length, st.chip + 1); return; }
      if ((name === "Enter" || name === "Space" || name === "i") && st.chip === 0) { st.editing = row.id; return; }
      if (name === "Enter" || name === "Space") {
        const b = buttons[st.chip - 1];
        if (!b) return;
        if (c.blocked()) { this.message = "still sending…"; return; }
        if (b.send) { if (c.editor.string().trim()) this.sendComposer(key, row, c, ctx); else this.message = "nothing to send"; }
        else if (b.value !== undefined) c.values[b.arg] = b.value;
        else {  // a select control: pick a value for this composer only (client-local until Send)
          const ctl = m.composerControls(row.item).find((x) => x.arg === b.arg);
          this.openOver({ kind: "menu", title: typeof ctl?.options_title==="string"?ctl.options_title:ctl?.text??b.arg, description:typeof ctl?.options_description==="string"?ctl.options_description:undefined, ctx, sel: 0, items: (ctl?.options ?? []).map((o: Json) => ({
            label: (o.value === c.values[b.arg] ? "● " : "  ") + (o.label ?? String(o.value)), command: "client.composer",
            args: { action: "set", panel: key, row: row.id, arg: b.arg, value: o.value } })) });
        }
        return;
      }
    }
    switch (name) {
      case "Up": case "k": step(-1); break;
      case "Down": case "j": step(1); break;
      case "PageUp": step(-10); break;
      case "PageDown": step(10); break;
      case "Home": st.sel = Math.max(0, sel(0)); break;
      case "End": { for (let i = rows.length - 1; i >= 0; i--) if (m.selectable(rows[i].item)) { st.sel = i; break; } break; }
      case "Left":
        if (row && m.kind(row.item) === "chips") st.chip = Math.max(0, st.chip - 1);
        else if (row?.has_children && row.expanded) st.open[row.id] = false;
        else if (row && row.parent !== null) st.sel = row.parent;
        break;
      case "Right":
        if (row && m.kind(row.item) === "chips") st.chip = Math.min((row.item.chips?.length ?? 1) - 1, st.chip + 1);
        else if (row?.has_children && !row.expanded) st.open[row.id] = true;
        break;
      case "[": st.page = Math.max(0, st.page - 1); st.sel = 0; st.top = 0; break;
      case "]": st.page = Math.min(Math.max(0, (value.pages?.length ?? 1) - 1), st.page + 1); st.sel = 0; st.top = 0; break;
      case "/":  // `/` searches panels that ask for it (`search: true`), else filters
        if (value.search === true) { st.search = ""; st.searchHit = 0; this.openOver({ kind: "filter", key, search: ctx.panel_view ?? key }); }
        else this.openOver({ kind: "filter", key });
        break;
      case "f": {
        if(compact.option(value,st.page,"compact_facets")===true) {
          const count=m.facetCounts(value,st.page,st.filter,st.facets,FEATURES).length;
          const choices=compact.menus(value,st.page,st.filter,st.facets,st.sort,FEATURES).slice(0,count);
          if(choices.length) this.openOver({kind:"menu",title:"",items:choices.map((menu,index)=>({label:menu.text,command:"client.panel",args:{action:"compact_menu",index}})),ctx:{...ctx,panel_pane:key.endsWith("#detail")?"detail":"list"},sel:0});
        } else if (m.declared(value, st.page, "facets")?.length) cycleFacet(value, st);
        break;
      }
      case "s": if (m.declared(value, st.page, "sorts")?.length) { const selected=rowsOf(value,st)[st.sel]?.id; st.sort = cycleSort(value, st); retainSelection(value,st,selected); } break;
      case "m": if (row && Array.isArray(row.item.menu)) this.openOver({ kind: "menu", title: row.item.text ?? "", items: row.item.menu, ctx, sel: 0 }); break;
      case "Enter": case "Space": {
        if (!row || !m.selectable(row.item)) break;
        const item = m.kind(row.item) === "chips" ? row.item.chips?.[st.chip] : row.item;
        if (item && typeof item.command === "string" && item.disabled !== true&&(item.command.startsWith("client.")||this.guardEffect(key))) this.activate(item, ctx);
        else if (row.has_children) st.open[row.id] = !row.expanded;
        break;
      }
    }
  }

  // ---- mouse ------------------------------------------------------------------------------------------------------

  /** The terminal view a press started in keeps its drag and release, even outside its pane. */
  private mouseOwner: string | null = null;
  recheckCapture() {
    if(!this.mouseOwner)return;const leaf=this.leaves.find(l=>this.keyOf(l)===this.mouseOwner);
    if(!leaf||!this.guardInput(leaf,true)) {this.mouseOwner=null;this.message="Terminal capture ended locally after visibility changed; nothing replayed";}
  }

  onMouse(e: MouseEvent) {
    if(e.type==="down"||e.type==="scroll"){this.pendingFocus=null;this.pendingReveal=null;this.revealCursor=0;}
    const pending = this.pendingPopupReveal !== null && this.overlay?.kind === "popup" && (e.type === "down" || e.type === "scroll");
    if (pending) this.dropPopupReveal(true);
    const report = pending ? this.message : null;
    this.onMouseInner(e);
    if (report !== null) { this.message = report; this.redraw(); }
  }

  private onMouseInner(e: MouseEvent) {
    if(this.stackDrag) {
      if(e.type==="drag"||e.type==="move") {
        const f=this.stacks.get(this.stackDrag.stackId),entry=f?.entries.find(x=>x.id===this.stackDrag!.entryId);
        const max=typeof entry?.node?.view==="string"&&this.viewKind(entry.node.view)==="terminal"?9999:65535;
        this.stackDrag.preview=Math.max(entry?.min_rows??1,Math.min(max,this.stackDrag.rows+e.y-this.stackDrag.startY));this.redraw();
      }else if(e.type==="up"||e.type==="drag-end")void this.finishStackResize();
      return;
    }
    const handle=this.overlay?undefined:this.stackHandles.find(h=>inside(h.rect,e.x,e.y));
    if(e.type==="move") {const hover=handle?`${handle.stackId}/${handle.entryId}`:null;if(hover!==this.stackHover){this.stackHover=hover;this.redraw();}}
    if(handle&&e.type==="down"&&e.button===0) {
      if(this.mouseOwner){this.message="Finish captured terminal gesture before changing visibility";this.redraw();return;}
      const frame=this.stacks.get(handle.stackId)!,w=this.win.context(this.ws);
      this.invalidateStackInput(handle.stackId);
      this.stackDrag={...handle,startY:e.y,preview:handle.rows,root:structuredClone(this.layoutRoot()),layout:w.layout,version:w.layout_version,path:frame.path};
      this.redraw();return;
    }
    if(e.type==="scroll"&&!this.overlay) {
      const body=this.leaves.some(l=>inside(l.clip?intersect(l.inner,l.clip):l.inner,e.x,e.y));
      const frame=[...this.stacks.values()].reverse().find(f=>inside(f.outerClip,e.x,e.y));
      if(frame&&(!body||e.modifiers?.alt)) {
        if(this.mouseOwner){this.message="Finish captured terminal gesture before changing visibility";this.redraw();return;}
        this.invalidateStackInput(frame.node.id);this.revealedInputs.clear();stack.scrollTo(frame.state,frame.entries,frame.geometry,frame.state.scroll+(e.scroll?.direction==="up"?-3:3));this.redraw();return;
      }
    }
    // Terminals: the program gets the mouse when it asked for it (its own encoding); otherwise wheel is scrollback.
    const owner = this.mouseOwner && (e.type === "drag" || e.type === "move" || e.type === "up" || e.type === "drag-end") ? this.mouseOwner : null;
    const at = this.overlay ? -1 : this.leaves.findIndex((l) => inside(l.clip?intersect(l.inner,l.clip):l.inner, e.x, e.y));
    const leaf=owner?this.leaves.find(l=>this.keyOf(l)===owner):at>=0?this.leaves[at]:null;
    const view=leaf?.view;
    if (view && leaf && this.viewKind(view) === "terminal") {
      if (e.type === "down") { this.focus = at;this.titleFocus=null; }
      if (e.type === "down") this.mouseOwner=this.keyOf(leaf);
      if (e.type === "up" || e.type === "drag-end") this.mouseOwner = null;
      if (this.terminals.mouse(this.keyOf(leaf), e) || e.type !== "down") { this.redraw(); return; }
    } else if (e.type === "scroll") {
      // Panels: the list or, under the pointer, its detail scrolls by hand (independently).
      const key = this.overlay?.kind === "popup" ? "@popup" : at >= 0 ? this.keyOf(this.leaves[at]) : null;
      if (key) {
        const detail = this.listed.get(`${key}#detail`);
        const st = this.state(detail?.area && inside(detail.area, e.x, e.y) ? `${key}#detail` : key);
        st.manual = true;
        const leaf=at>=0?this.leaves[at]:null;
        const value=leaf?this.effectiveValue(key,leaf.view):this.panelValue(this.overlay?.kind==="popup"?this.overlay.view:key);
        if(adaptive.isCompact(value)&&value.adaptive?.tail_group&&value.adaptive?.tail_rows) {
          st.tailOffset=Math.max(0,st.tailOffset+(e.scroll?.direction==="up"?3:-3));if(st.tailOffset===0)st.manual=false;
        }else st.top = Math.max(0, st.top + (e.scroll?.direction === "up" ? -3 : 3));
      }
      this.redraw();
      return;
    }
    if (e.type !== "down") return;
    for (let i = this.hits.length - 1; i >= 0; i--) if (inside(this.hits[i].rect, e.x, e.y)) { this.hits[i].act(e); this.redraw(); return; }
    if (this.overlay && this.overlay.kind !== "input") { this.overlay = null; this.redraw(); }
  }
}

/** Menus, prompts, the prefix menu and popups, drawn above terminal panes; it also receives the mouse. */
export class Top extends Renderable {
  app!: App;
  protected renderSelf(buf: OptimizedBuffer) {
    if (this.app) {
      this.app.screen.overlays(this.app.spinner.buffer(buf), this.width, this.height);
      this.app.spinner.finish();
    }
  }
}

export const intersect=(a:Rect,b:Rect):Rect=>({x:Math.max(a.x,b.x),y:Math.max(a.y,b.y),w:Math.max(0,Math.min(a.x+a.w,b.x+b.w)-Math.max(a.x,b.x)),h:Math.max(0,Math.min(a.y+a.h,b.y+b.h)-Math.max(a.y,b.y))});
const inside = (r: Rect, x: number, y: number) => x >= r.x && x < r.x + r.w && y >= r.y && y < r.y + r.h;

/** The whole window: tab bars, panes, panels, status bar and overlays; terminals are separate renderables on top. */
export class Screen extends Renderable {
  app!: App;
  protected renderSelf(buf: OptimizedBuffer) {
    const a = this.app;
    if (!a) return;
    a.spinner.begin(this.width, this.height);
    buf = a.spinner.buffer(buf);
    a.pal = new Palette(a.ws.entries.get("doc/settings/theme"), a.ws.safeMode);
    a.hits = [];a.stacks.clear();a.stackHandles=[];a.rowSurfaces.clear();a.paintedPanels.clear();a.paintedTinyComposers.clear();a.paintedLeaves.clear();a.listed.clear();
    const previous=a.leaves[a.focus],previousKey=previous?a.keyOf(previous):null;
    const W = this.width, H = this.height;
    buf.fillRect(0, 0, W, H, a.pal.bg);
    const body: Rect = { x: 0, y: 0, w: W, h: Math.max(0, H - 1) };
    const leaves: Leaf[] = [];
    const root = a.layoutRoot();
    if (!root) text(buf, 1, 1, "no workspace yet: Ctrl-g R resets the layout", a.pal.color("muted"));
    else if (a.zoomed) {
      const occurrence=a.leaves.find(l=>a.keyOf(l)===a.zoomed);
      if(occurrence) {
        this.walk(buf,root,body,[],[],{chain:[],leafPath:[],clip:{x:0,y:0,w:0,h:0},profiles:[]});
        leaves.push({...occurrence,paintToken:a.inputToken(occurrence),rect:body,inner:inset(body),clip:body,title:{...body,h:1},label:undefined,plain:false});
      }
      else a.zoomed=null;
    }
    else this.walk(buf, root, body, [], leaves);
    a.leaves = leaves;
    const retained=previousKey?leaves.findIndex(l=>a.keyOf(l)===previousKey):-1;
    if(retained>=0)a.focus=retained;
    if(a.pendingStackFocus){const target=leaves.findIndex(l=>l.stackId===a.pendingStackFocus!.stackId&&l.entryId===a.pendingStackFocus!.entryId);if(target>=0)a.focus=target;a.pendingStackFocus=null;}
    if (a.focus >= leaves.length) a.focus = Math.max(0, leaves.length - 1);
    a.settleNavigation();
    const now = leaves[a.focus]?a.keyOf(leaves[a.focus]):null;
    if (now !== null && now !== a.focusNow) { a.focusLast = a.focusNow; a.focusNow = now; }
    const focused=leaves[a.focus],stackFrame=focused?.stackId?a.stacks.get(focused.stackId):null;
    if(!a.titleFocus&&focused?.chain)for(let i=0;i+1<focused.chain.length;i+=2) {
      const stackId=focused.chain[i],entryId=focused.chain[i+1],frame=a.stacks.get(stackId);
      if(frame?.entries.find(e=>e.id===entryId)?.expanded===false) {
        frame.state.focused=entryId;frame.state.body=false;a.titleFocus={stackId,entryId};break;
      }
    }
    if(stackFrame&&!a.titleFocus){stackFrame.state.focused=focused.entryId;stackFrame.state.body=true;}
    a.autofocus();
    const seen = new Set<string>();
    leaves.forEach((leaf, i) => { seen.add(leaf.view); this.pane(buf, leaf, i); });
    const assignment=JSON.stringify([a.win.shown(a.ws),a.ws.versions.get(`layout/${a.win.shown(a.ws)}`),W,H,a.zoomed]);
    a.terminals.layout(leaves.filter((l) => a.viewKind(l.view) === "terminal"), a.overlay !== null && a.overlay.kind !== "input" && a.overlay.kind !== "filter",a.stackDrag!==null,a.terminalAssignment!==assignment);
    if(!a.stackDrag)a.terminalAssignment=assignment;
    a.recheckCapture();a.inputWarning=null;if(!a.titleFocus&&leaves[a.focus]?.stackId)a.guardInput(leaves[a.focus],true);
    this.status(buf, { x: 0, y: H - 1, w: W, h: 1 });
  }

  private walk(buf: OptimizedBuffer, node: Json, r: Rect, path: number[], out: Leaf[], inherited?:WalkContext) {
    const clip=inherited?intersect(r,inherited.clip):r,first=this.app.hits.length;
    buf.pushScissorRect?.(clip.x,clip.y,clip.w,clip.h);
    try{this.walkNode(buf,node,r,path,out,inherited);}finally{
      buf.popScissorRect?.();
      // Layout chrome (including nested tab bars) shares the same ancestor intersection as paint.
      for(let i=first;i<this.app.hits.length;i++)this.app.hits[i].rect=intersect(this.app.hits[i].rect,clip);
    }
  }

  private walkNode(buf: OptimizedBuffer, node: Json, r: Rect, path: number[], out: Leaf[], inherited?:WalkContext) {
    const a = this.app;
    if (!isObj(node)) return;
    if (typeof node.view === "string") {
      if(!inherited&&(r.w<=0||r.h<=0))return;
      const leaf:Leaf={view:node.view,rect:r,inner:inherited?.plain?r:inset(r),path,...inherited,
        key:inherited?stack.occurrence(a.win.shown(a.ws)??"",inherited.chain,inherited.leafPath,node.view):undefined};
      leaf.paintToken=a.inputToken(leaf);out.push(leaf);return;
    }
    if(!inherited&&(r.w<=0||r.h<=0))return;
    if(node.presentation==="stack"&&Array.isArray(node.tabs)&&node.tabs.length) {this.walkStack(buf,node,r,path,out,inherited);return;}
    if (Array.isArray(node.children) && node.children.length) {
      const n = node.children.length;
      const sizes = Array.isArray(node.sizes) && node.sizes.length === n ? node.sizes : Array(n).fill(1);
      const weights: number[] = sizes.map((s: Json) => Math.max(1, Number(s) || 1));
      const total = weights.reduce((x, y) => x + y, 0);
      const side = node.split !== "v";
      const span = side ? r.w : r.h;
      const fixed = sizes.some((s: Json) => m.fixedCells(s) !== null) ? m.splitSizes(sizes, span) : null;
      let at = 0;
      node.children.forEach((c: Json, i: number) => {
        const len = fixed ? fixed[i] : i === n - 1 ? span - at : Math.round((span * weights[i]) / total);
        const sub = side ? { x: r.x + at, y: r.y, w: len, h: r.h } : { x: r.x, y: r.y + at, w: r.w, h: len };
        at += len;
        this.walk(buf, c, sub, [...path, i], out,inherited?{...inherited,leafPath:[...inherited.leafPath,i]}:undefined);
      });
      return;
    }
    if (Array.isArray(node.tabs) && node.tabs.length) {
      const active = Math.min(node.active ?? 0, node.tabs.length - 1);
      buf.fillRect(r.x, r.y, r.w, 1, a.pal.color("tab_bar"));
      let x = r.x;
      // Labels and chip spacing from the shared model (doc/settings/tabs); colours from the palette.
      const style = m.tabStyle(a.ws.entries.get(m.TABS_ENTRY));
      const labels = node.tabs.map((t: Json, i: number) => {
        const only = typeof t?.node?.view === "string" ? a.ws.entries.get(`view/${t.node.view}`) : null;
        const shown = m.tabTitle(a.ws.entries.get(m.TABS_ENTRY), t?.title ?? "tab", only ? a.ws.resources.get(only.resource) ?? null : null);
        let label = m.tabLabel(style, i, clean(shown));
        const on = i === active;
        const bg = on ? a.pal.color("tab_active") : style.chips ? a.pal.color("surface") : a.pal.color("tab_bar");
        const mark = a.tabMark(t, on&&(!inherited||intersect({...r,h:1},inherited.clip).h>0));
        const glyph = mark ? iconText(a, { name: mark, text: ({ blocked: "⚠", error: "✗", done: "✓" } as Json)[mark] ?? "•" }) : "";
        if (glyph) label = label.replace(/ $/, "");
        return {t,label,on,bg,mark,glyph,width:width(label)+(glyph?width(` ${glyph} `):0)};
      });
      for (const chip of m.tabLayout(labels.map((cell:any)=>cell.width),active,r.h>0?r.w:0,style.chips?1:0)) {
        x=r.x+chip.x;
        const rect={x,y:r.y,w:chip.width,h:1};
        const hitRect=inherited?intersect(rect,inherited.clip):rect;
        if(chip.index===null) {
          text(buf,x,r.y,`+${chip.hidden}`,a.pal.color("control"),a.pal.color("tab_bar"));
          if(hitRect.w>0&&hitRect.h>0)a.hits.push({rect:hitRect,tabOverflow:true,act:(e)=>{
            if(e.button!==0)return;
            a.openOver({kind:"menu",title:"Tabs",sel:active,at:{x:rect.x,y:rect.y+1},
              ctx:a.win.invocationContext(a.ws,{tab_path:path}),
              items:labels.map((cell:any,i:number)=>({label:m.tabLabel(style,i,clean(cell.t?.title??"tab")).trim(),command:"client.tab",args:{to:i+1}}))});
          }});
          x+=chip.width;continue;
        }
        const i=chip.index,{t,label,on,bg,mark,glyph}=labels[i];
        const ended = m.tabState(t) !== null || t.title === "unknown command";
        const fg=on?a.pal.color("tab_active_text"):a.pal.color(ended?"dim":"muted");
        const attrs=on?(ended?TextAttributes.DIM:TextAttributes.BOLD):TextAttributes.NONE;
        buf.fillRect(x,r.y,chip.width,1,bg);
        if(chip.width<labels[i].width)text(buf,x,r.y,fit(label+(glyph?` ${glyph} `:""),chip.width),fg,bg,attrs);
        else {
          text(buf,x,r.y,label,fg,bg,attrs);
          if(glyph) {
            const color=a.pal.color(({blocked:"warn",error:"error",done:"ok"} as Json)[mark!]??"info");
            text(buf,x+width(label),r.y,` ${glyph} `,color,bg);
          }
        }
        if(hitRect.w>0&&hitRect.h>0)a.hits.push({ rect:hitRect, tabIndex:i, act: (e:MouseEvent) => {
          const gesture = e.button === 2 ? a.ws.gesture("mouse.right", "tab") : e.button === 1 ? a.ws.gesture("mouse.middle", "tab") : null;
          const w = a.win.context(a.ws);
          if (gesture) a.activate(gesture, { layout: w.layout, layout_version: w.layout_version, tab_path: path, tab_index: i, tab_title: t?.title ?? null });
          else a.tabTo(i + 1, { tab_path: path });
        } });
        x += chip.width;
      }
      if (style.chips) x += 1;
      if (path.length === 0 || !a.hits.some((h) => (h as any).tabbar)) {
        for (const item of a.ws.menuEntries("tabbar", a.win.invocationContext(a.ws, {}))) {
          const glyph = iconText(a, item.icon);
          const label = item.icon_after && glyph ? ` ${item.label ?? ""}${glyph} `  // compact "+◆" button
            : ` ${glyph}${item.label ? (glyph ? " " : "") + item.label : ""} `;
          if (x + width(label) > r.x + r.w) break;
          text(buf, x, r.y, label, a.pal.color("control"), a.pal.color("tab_bar"));
          const hit: any = { rect: { x, y: r.y, w: width(label), h: 1 }, act: () => a.activate(item, a.win.invocationContext(a.ws, { tab_path: path })), tabbar: true };
          a.hits.push(hit);
          x += width(label);
        }
      }
      this.walk(buf, node.tabs[active]?.node, { x: r.x, y: r.y + 1, w: r.w, h: Math.max(0,r.h - 1) }, [...path, active], out,inherited?{...inherited,leafPath:[...inherited.leafPath,active]}:undefined);
    }
  }

  private walkStack(buf:OptimizedBuffer,node:Json,r:Rect,path:number[],out:Leaf[],inherited?:WalkContext) {
    const a=this.app,key=JSON.stringify([a.win.shown(a.ws),node.id]);
    let state=a.stackStates.get(key);if(!state){state=stack.local();a.stackStates.set(key,state);}
    stack.reconcile(state,node.tabs);
    const drag=a.stackDrag;
    const entries=node.tabs.map((e:Json)=>({...e,expanded:state!.expanded.get(e.id)??e.expanded,
      ...(drag&&drag.stackId===node.id&&drag.entryId===e.id?{size:{cells:drag.preview}}:{})}));
    const list={x:r.x,y:r.y+Math.min(1,r.h),w:r.w,h:Math.max(0,r.h-1)},clip=inherited?intersect(list,inherited.clip):list;
    const signature=JSON.stringify([[...state.expanded],drag&&drag.stackId===node.id?[drag.entryId,drag.preview]:null]);
    const geometry=a.geometryCache.get(key,node,entries,list.h,list.w,signature);stack.anchored(state,entries,geometry);
    const headingClip=inherited?intersect(r,inherited.clip):r;
    const frame={node,path,rect:r,list,clip,outerClip:headingClip,entries,geometry,state};a.stacks.set(node.id,frame);
    const draw=(x:number,y:number,s:string,role="text")=>{if(inside(headingClip,x,y))text(buf,x,y,fit(s,Math.max(0,Math.min(r.x+r.w,headingClip.x+headingClip.w)-x)),a.pal.color(role));};
    draw(r.x+1,r.y,clean(node.title));
    a.hits.push({rect:intersect({...r,h:Math.min(1,r.h)},headingClip),act:e=>{
      a.openOver({kind:"menu",title:node.title,ctx:a.stackContext(node.id),sel:0,items:[
        ...["next","prev","reveal","choose"].map(action=>({label:({next:"Next child",prev:"Previous child",reveal:"Reveal focused child",choose:"Choose child"} as Json)[action],command:"client.stack",args:{action,stack_id:node.id,entry_id:state!.focused}})),
        ...a.ws.menuEntries("stack",a.stackContext(node.id))]});
    }});
    for(let i=0;i<entries.length;i++) {
      const entry=entries[i],title={x:list.x,y:list.y+geometry.title_rows[i]-state.scroll,w:geometry.width,h:1};
      const titleVisible=intersect(title,clip),viewId=typeof entry.node?.view==="string"?a.shownView(entry.node.view)??entry.node.view:null;
      const v=viewId?m.merged(viewId,a.ws.entries,a.ws.live):null,resource=v?a.ws.resources.get(v.resource):null;
      const status=stack.titleStatus(entry,v,resource),badge=stack.declaredBadge({title_right:status.status,title_right_style:status.style})??{glyph:"●",role:"dim",text:""},word=clean(badge.text);
      const sourceKey=typeof entry.node?.view==="string"?stack.occurrence(a.win.shown(a.ws)??"",[...(inherited?.chain??[]),node.id,entry.id],[],entry.node.view):null;
      const control=sourceKey?statusControl(a,a.panelValue(entry.node.view),a.state(sourceKey).page,Math.max(0,title.w-10),title.w<60):null;
      const chip=control?`[${clean(control.text)}]`:"",chipW=width(chip),rowW=title.w-(chipW?chipW+1:0);
      const statusW=Math.min(Math.max(0,rowW-5),width(word)),nameW=Math.max(0,rowW-5-statusW-(statusW?3:0)),name=clean(status.title),shownName=fit(name,nameW);
      const label={x:title.x+5,y:title.y,w:nameW<2&&width(name)>nameW?0:Math.min(nameW,width(name)),h:1};
      if(titleVisible.h&&titleVisible.w) {
        const prefix=`${entry.expanded===false?"▸":"▾"} `;
        text(buf,title.x+1,title.y,fit(prefix,Math.max(0,title.w-1)),a.pal.color("text"));
        if(title.w>3)text(buf,title.x+3,title.y,badge.glyph,a.pal.style(badge.role)[0]);
        text(buf,title.x+5,title.y,shownName,a.pal.color("text"));
        if(statusW){const x=title.x+5+width(shownName);if(shownName)text(buf,x,title.y," · ",a.pal.color("dim"));text(buf,x+(shownName?3:0),title.y,fit(word,statusW),a.pal.color("dim"));}
        a.hits.push({rect:titleVisible,act:e=>{
          state!.focused=entry.id;state!.body=false;a.titleFocus={stackId:node.id,entryId:entry.id};
          const target=a.leaves.findIndex(l=>l.stackId===node.id&&l.entryId===entry.id);if(target>=0)a.focus=target;
          if(e.button===0)a.stackCommand({action:entry.expanded===false?"expand":"collapse",stack_id:node.id,entry_id:entry.id},{});
          else a.openOver({kind:"menu",title:entry.title,ctx:a.stackContext(node.id,entry.id),sel:0,items:[
            ...(typeof entry.node?.view==="string"?[{label:"Zoom this occurrence",command:"client.stack",args:{action:"zoom",stack_id:node.id,entry_id:entry.id}}]:[]),
            {label:"Resize body…",input:`Body rows (${entry.min_rows??1}–${v?.kind==="terminal"?9999:65535})`,prefill:String(geometry.body_rows[i]),command:"client.stack",args:{action:"resize",stack_id:node.id,entry_id:entry.id}},
            ...a.ws.menuEntries("stack_child",a.stackContext(node.id,entry.id))]});
        }});
        if(chip&&control&&sourceKey){
          const rect={x:title.x+title.w-chipW,y:title.y,w:chipW,h:1};
          if(intersect(rect,titleVisible).w===chipW){
            text(buf,rect.x,rect.y,chip,a.pal.color("control"),a.pal.color("surface"));text(buf,rect.x+1,rect.y,control._status_glyph,a.pal.color(control._status_style),a.pal.color("surface"));
            a.hits.push({rect,statusKey:sourceKey,act:()=>{const index=a.leaves.findIndex(l=>a.keyOf(l)===sourceKey);if(index>=0)a.focus=index;a.titleFocus=null;a.statusAction(sourceKey,entry.node.view,{...(index>=0?a.ctxLeaf(index):a.stackContext(node.id,entry.id)),panel:sourceKey,panel_view:entry.node.view});}});
          }
        }
      }
      const inner={x:list.x,y:title.y+1,w:geometry.width,h:geometry.body_rows[i]};
      this.walk(buf,entry.node,inner,[...path,i],out,{chain:[...(inherited?.chain??[]),node.id,entry.id],leafPath:[],clip,profiles:[node.profiles??{},...(inherited?.profiles??[])],title,label,stackId:node.id,entryId:entry.id,plain:true});
      const handleY=geometry.handle_rows[i];
      if(handleY!==null) {
        const row={x:list.x,y:list.y+handleY-state.scroll,w:geometry.width,h:1},visible=intersect(row,clip);
        if(visible.w&&visible.h) {
          const on=a.stackHover===`${node.id}/${entry.id}`||!!drag&&drag.stackId===node.id&&drag.entryId===entry.id;
          const color=a.pal.color(on?"accent":"dim");
          text(buf,row.x,row.y,BorderChars.single.bottomLeft,color);
          if(row.w>1)text(buf,row.x+row.w-1,row.y,BorderChars.single.bottomRight,color);
          if(on){const hint=fit(a.stackDrag?`${geometry.body_rows[i]} rows · resizing`:"drag to resize",Math.max(0,row.w-4));text(buf,row.x+Math.floor((row.w-width(hint))/2),row.y,hint,a.pal.color(a.stackDrag?"accent":"dim"));}
          a.stackHandles.push({rect:visible,stackId:node.id,entryId:entry.id,rows:geometry.body_rows[i]});
        }
      }
    }
    if(geometry.overflow&&list.w>0)for(let yy=clip.y;yy<clip.y+clip.h;yy++) {
      const thumb=Math.floor(state.scroll/Math.max(1,geometry.max_scroll)*Math.max(0,list.h-1));
      text(buf,list.x+list.w-1,yy,yy-list.y===thumb?"┃":"│",a.pal.color(yy-list.y===thumb?"accent":"dim"));
    }
  }

  private pane(buf: OptimizedBuffer, leaf: Leaf, i: number) {
    const a = this.app;
    const focused = i === a.focus && !a.overlay;
    const border = focused ? a.pal.color("border_focus") : a.pal.color("border");
    const visible=leaf.clip?intersect(leaf.inner,leaf.clip):leaf.inner;
    if(visible.w<=0||visible.h<=0)return;
    leaf.paintToken??=a.inputToken(leaf);a.paintedLeaves.set(a.keyOf(leaf),leaf);
    if(!leaf.plain)box(buf, leaf.rect, border, a.pal.bg);
    const kind = a.viewKind(leaf.view);
    let title = (leaf.stackId?a.stacks.get(leaf.stackId)?.entries.find(e=>e.id===leaf.entryId)?.title:null)??a.viewTitle(leaf.view);
    if (kind === "panel"&&!leaf.stackId) title = a.panelValue(leaf.view).title ?? title;
    if (kind === "terminal") title = a.terminals.title(a.keyOf(leaf), title,leaf.view,!!leaf.stackId);
    leaf.statusLifted=a.hits.some(h=>h.statusKey===a.keyOf(leaf));leaf.tinyTitleRecovery=false;
    if(!leaf.plain) {
      const badge=kind==="panel"?stack.declaredBadge(a.panelValue(leaf.view)):null;
      const badgeW=badge?Math.min(Math.max(0,leaf.rect.w-4),width(badge.text)+2):0;
      const value=kind==="panel"?a.panelValue(leaf.view):{},ctx={...a.ctxLeaf(i),panel:a.keyOf(leaf),panel_view:leaf.view};
      const zoomed=a.zoomed===a.keyOf(leaf);
      const actions=(value.title_actions??[]).filter((item:Json)=>item.text&&(item.command||Array.isArray(item.menu))&&!(zoomed&&item.command==="client.zoom"));
      if(zoomed)actions.unshift({text:"Unzoom",style:"control",command:"client.zoom",args:{enabled:false}});
      const projected=kind==="panel"?a.effectiveValue(a.keyOf(leaf),leaf.view):{},tiny=(adaptive.isCompact(projected)||leaf.stackId)&&(leaf.inner.h<6||leaf.inner.w<12)&&m.declaredComposers(projected,FEATURES).rows.size>0;
      if(tiny&&leaf.rect.w>=32+badgeW){
        if(!zoomed)actions.unshift({text:"Zoom",style:"control",command:"client.zoom",args:{panel:a.keyOf(leaf),enabled:true}});
        actions.push({text:"Details",style:"control",command:"client.panel",args:{action:"size_details"}});
      }
      const statuses=m.statusItems(value,a.state(a.keyOf(leaf)).page,FEATURES),status=statuses[0];
      if(status){
        const available=Math.max(0,leaf.rect.w-badgeW-10-actions.reduce((w:number,a:Json)=>w+width(a.text)+3,0));
        const control=statusControl(a,value,a.state(a.keyOf(leaf)).page,available,leaf.rect.w<60);if(control)actions.push(control);
      }
      const hintWidth=actions.reduce((w:number,a:Json)=>w+width(a.text)+3,0)+badgeW+14;
      if(zoomed&&leaf.rect.w>hintWidth)actions[0]={...actions[0],_hint:" Esc back"};
      let end=leaf.rect.x+leaf.rect.w-1-(badgeW?badgeW+1:0);
      for(const item of actions.slice().reverse()){const button=`[${clean(item.text)}]`,label=button+(item._hint??""),w=width(label);if(end-w<leaf.rect.x+4)continue;
        const x=end-w;text(buf,x,leaf.rect.y,label,a.pal.color(item.style??"control"),a.pal.color("surface"));
        if(item.args?.action==="status"){leaf.statusLifted=true;text(buf,x+1,leaf.rect.y,item._status_glyph,a.pal.color(item._status_style),a.pal.color("surface"));}
        if(item.args?.action==="size_details")leaf.tinyTitleRecovery=true;
        if(item._hint)text(buf,x+width(button),leaf.rect.y,item._hint,a.pal.color("dim"));
        a.hits.push({rect:{x,y:leaf.rect.y,w:width(button),h:1},act:()=>a.titleAction(item,ctx)});end=x-1;
      }
      text(buf, leaf.rect.x + 1, leaf.rect.y, fit(` ${clean(title)} `, Math.max(0,end-leaf.rect.x-1)), title.startsWith("unknown command") ? a.pal.color("dim") : border);
      if(badge&&badgeW)paintStatus(a,buf,leaf.rect.x+leaf.rect.w-1-badgeW,leaf.rect.y,badgeW,badge);
      leaf.label={x:leaf.rect.x+2,y:leaf.rect.y,w:Math.min(width(clean(title)),Math.max(0,end-leaf.rect.x-3)),h:1};
    }
    const first=a.hits.length;
    a.hits.push({ rect: visible, act: (e) => {
      a.focus = i;a.titleFocus=null;
      if (kind === "panel"&&a.guardInput(leaf)) this.click(a.keyOf(leaf), leaf.view, e, a.ctxLeaf(i));
      const gesture = e.button === 2 ? a.ws.gesture("mouse.right", "pane") : e.button === 1 ? a.ws.gesture("mouse.middle", "pane") : null;
      if (gesture) a.activate(gesture, a.ctxLeaf(i));  // what a gesture means comes from bindings (D17)
    } });
    if(leaf.clip)buf.pushScissorRect?.(visible.x,visible.y,visible.w,visible.h);
    if (kind === "panel") drawPanel(a, buf, leaf.inner, a.keyOf(leaf), leaf.view, focused&&!a.titleFocus);
    else if (kind !== "terminal") {
      const v = a.ws.entries.get(`view/${leaf.view}`);
      text(buf, leaf.inner.x, leaf.inner.y, fit(v ? `view ${leaf.view}: kind \`${v.kind}\` is not supported by this client` : `view ${leaf.view} is missing`, leaf.inner.w), a.pal.color("muted"));
    }
    if(leaf.clip){buf.popScissorRect?.();for(let h=first;h<a.hits.length;h++)a.hits[h].rect=intersect(a.hits[h].rect,visible);}
  }

  private click(key: string, _view: string, e: MouseEvent, ctx: Json) {
    const a = this.app;
    ctx = { ...ctx, panel: key, panel_view: _view };
    const detail = a.listed.get(`${key}#detail`);
    const outer = a.state(key);
    if (detail && detail.area && inside(detail.area, e.x, e.y)) {
      outer.detailFocus = true;
      const hit = detail.hits.find((h) => h.y === e.y && e.x >= h.x && e.x < h.x + h.w);
      const dv = a.selectedDetail(key, a.effectiveValue(key,_view));
      if (!hit || !dv) return;
      const st = a.state(`${key}#detail`);
      st.sel = hit.i;
      const row = detail.rows[hit.i];
      if(this.tableAction(row,hit,e,ctx))return;
      if (this.draftClick(`${key}#detail`, row, hit, e)) return;
      if(e.button===0&&m.fold(row.item)!==null) {
        if(hit.foldToggle){st.open[row.id]=!(st.open[row.id]??row.item.expanded===true);return;}
        if(!row.item.command&&!row.has_children)return;
      }
      if (e.button === 0 && hit.column === undefined && hit.chip === undefined && m.kind(row.item) === "text" && row.has_children && e.x >= hit.x + row.depth * 2 && e.x < hit.x + row.depth * 2 + 2) { st.open[row.id] = !row.expanded; return; }
      if (hit.column !== undefined && e.button === 0) { st.manual = false; a.columnAction(detail.rows[hit.i].item.column_actions[hit.column], ctx, e); return; }
      if (hit.chip !== undefined) st.chip = hit.chip;
      if (e.button === 0) this.pointerEnter(`${key}#detail`, dv.value, row, hit, ctx);
      return;
    }
    const listed = a.listed.get(key);
    if (listed?.area && inside(listed.area, e.x, e.y)) outer.detailFocus = false;
    const hit = listed?.hits.find((h) => h.y === e.y && e.x >= h.x && e.x < h.x + h.w);
    if (!hit) return;
    const st = a.state(key);
    st.sel = hit.i;
    const row = listed!.rows[hit.i];
    if(this.tableAction(row,hit,e,ctx))return;
    if (this.draftClick(key, row, hit, e)) return;
    if(e.button===0&&m.fold(row.item)!==null) {
      if(hit.foldToggle){st.open[row.id]=!(st.open[row.id]??row.item.expanded===true);return;}
      if(!row.item.command&&!row.has_children)return;
    }
    if (e.button === 0 && hit.column === undefined && hit.chip === undefined && m.kind(row.item) === "text" && row.has_children && e.x >= hit.x + row.depth * 2 && e.x < hit.x + row.depth * 2 + 2) { st.open[row.id] = !row.expanded; return; }
    if (hit.column !== undefined && e.button === 0) { st.manual = false; a.columnAction(row.item.column_actions[hit.column], ctx, e); return; }
    if (hit.chip !== undefined) st.chip = hit.chip;
    else if (m.kind(row.item) === "composer") st.chip = 0;  // the text area: click to type
    const toggle = m.kind(row.item) === "toggle" && e.x <= hit.x + 4;
    if (hit.chip !== undefined || toggle || !row.item.detail_panel) {
      if (e.button === 2 && Array.isArray(row.item.menu)) a.openOver({ kind: "menu", title: row.item.text ?? "", items: row.item.menu, ctx, sel: 0 });
      else if (e.button === 0) this.pointerEnter(key, a.effectiveValue(key, _view), row, hit, ctx);
    }
  }

  private tableAction(row:m.Row,hit:RowHit,e:MouseEvent,ctx:Json):boolean {
    if(hit.action===undefined||e.button!==0)return false;
    if(hit.action<0)this.app.openOver({kind:"menu",title:"",items:table.actionMenu(row.item),ctx,sel:0,at:{x:e.x,y:e.y}});
    else this.app.activate(row.item.actions[hit.action],ctx);
    return true;
  }

  /** Pointer activation belongs to the painted target, not the keyboard's currently editing composer.
   * Like Rust's panel_click, keep typing after a choice/action and preserve scroll after a row click.
   * Dispatch directly to this value so a root/detail composer's focus cannot redirect the click. */
  private pointerEnter(key: string, value: Json, row: m.Row, hit: RowHit, ctx: Json) {
    const a = this.app, st = a.state(key), typing = st.editing;
    if (typing && m.kind(row.item) === "composer" && hit.chip === undefined) return;
    st.editing = null;
    try { a.valueKey(key, value, "Enter", ctx); }
    finally {
      if (typing && !st.editing) {
        st.editing = typing;
        if (hit.chip !== undefined) st.chip = 0;
      }
      if (typing && hit.chip === undefined && m.kind(row.item) !== "composer") st.manual = true;
    }
  }

  private draftClick(key: string, row: m.Row, hit: RowHit, e: MouseEvent): boolean {
    if (e.button !== 0 || hit.visual === undefined) return false;
    const a = this.app, st = a.state(key), c = a.composerOf(st, row);
    if (!c.blocked()) c.editor.cursor = c.editor.layout(hit.w).offset(hit.visual, Math.max(0, e.x - hit.x));
    st.editing = row.id; st.chip = 0;
    return true;
  }

  private status(buf: OptimizedBuffer, r: Rect) {
    const a = this.app;
    const p = a.pal;
    buf.fillRect(r.x, r.y, r.w, 1, p.bg);
    const open = a.overlay?.kind === "prefix";
    const badge = " vqro ▾ ";
    text(buf, r.x, r.y, badge, open ? p.color("badge_text") : p.color("accent"), open ? p.color("prompt") : p.bg, TextAttributes.BOLD);
    a.hits.push({ rect: { x: r.x, y: r.y, w: width(badge), h: 1 }, act: () => { a.overlay = a.overlay?.kind === "prefix" ? null : { kind: "prefix", sel: 0 }; } });
    let x = r.x + width(badge) + 1;
    if (a.overlay?.kind === "input" || a.overlay?.kind === "filter") {
      const o = a.overlay;
      const line = o.kind === "input" ? (o.multi ? `${o.prompt}: (multi-line, above)` : `${o.prompt}: ${o.text}▏`) : (o.search !== undefined ? `/${a.pstate.get(o.key)?.search ?? ""}▏  ${a.message}` : `/${a.pstate.get(o.key)?.filter ?? ""}▏`);
      text(buf, x, r.y, fit(line, r.w - x), p.color("prompt"));
      return;
    }
    const tooSmall=a.message===TINY_COMPOSER_HINT;
    const failed = [...a.ws.extensions.values()].filter((s) => s?.status === "failed").length;
    const notes: [string, string, () => void][] = [];
    if (a.ws.safeMode) notes.push(["safe mode", "warn", () => a.clientCommand("client.safe_mode", {}, {})]);
    if (a.ownerUnset) notes.push(["OWNER UNSET: bootstrap + reconnect", "warn", () => { a.overlay = { kind: "prefix", sel: 0 }; }]);
    if (!tooSmall&&failed) notes.push([`${failed} failed · recover`, "error", () => { a.overlay = { kind: "prefix", sel: 0 }; }]);
    if (!tooSmall&&a.ws.backendNotice) notes.push([a.ws.backendNotice, "warn", () => a.clientCommand("client.safe_mode", {}, {})]);
    for (const [label, style, act] of notes) {
      text(buf, x, r.y, fit(label, r.w - x), p.color(style));
      a.hits.push({ rect: { x, y: r.y, w: width(label), h: 1 }, act });
      x += width(label) + 2;
    }
    if(tooSmall) {
      text(buf,x,r.y,fit(TINY_COMPOSER_HINT,Math.max(0,r.w-x)),p.color("warn"));return;
    }
    if(a.inputWarning) {
      text(buf,x,r.y,fit(a.inputWarning,Math.max(0,r.w-x)),p.color("warn"));
      a.hits.push({rect:{x,y:r.y,w:Math.max(0,r.w-x),h:1},act:()=>{a.overlay={kind:"prefix",sel:0};}});return;
    }
    const wctx = a.win.context(a.ws);
    for (const item of a.ws.menuEntries("status", a.win.invocationContext(a.ws, {}))) {
      let label = item.label ?? "";
      let style = "muted";
      if (typeof item.view === "string") { const live = a.ws.live.get(item.view); label = live?.label ?? ""; style = live?.style ?? style; if (!label) continue; }
      if (typeof item.label_context === "string") label = String(wctx[item.label_context] ?? label);
      const glyph = iconText(a, item.icon);
      const shown = item.icon_after && glyph ? `${label}${glyph}` : `${glyph}${glyph && label ? " " : ""}${label}`;
      if (x + width(shown) >= r.w) break;
      text(buf, x, r.y, shown, p.color(style));
      a.hits.push({ rect: { x, y: r.y, w: width(shown), h: 1 }, act: () => a.activate(item, a.win.invocationContext(a.ws, {})) });
      x += width(shown) + 2;
    }
    const toast = a.toast && a.toast.until > Date.now() ? a.toast : null;
    const msg = toast ? toast.text : a.message;
    if (msg && x < r.w) text(buf, x, r.y, fit(clean(msg), r.w - x), p.color(toast?.style ?? "muted"));
  }

  overlays(buf: OptimizedBuffer, W: number, H: number) {
    const a = this.app;
    const stack = [a.under, a.overlay].filter(Boolean) as Overlay[];
    for (const o of stack) {
      if (o.kind === "input" && o.multi) {  // a multi-line prompt: a box above the status bar
        const [lines, [cl, cc]] = o.multi.lines();
        const w = Math.max(10, Math.min(100, W - 4)), rowsN = Math.max(3, Math.min(10, lines.length));
        const r = { x: Math.floor((W - w) / 2), y: Math.max(0, H - rowsN - 3), w, h: rowsN + 2 };
        box(buf, r, a.pal.color("prompt"), a.pal.bg);
        text(buf, r.x + 1, r.y, fit(` ${clean(o.prompt)} `, w - 2), a.pal.color("prompt"));
        text(buf, r.x + 1, r.y + r.h - 1, fit(" Enter send · Alt-Enter new line · Escape cancel ", w - 2), a.pal.color("dim"));
        const first = Math.max(0, cl - (rowsN - 1));
        lines.slice(first, first + rowsN).forEach((l, j) => text(buf, r.x + 1, r.y + 1 + j, fit(l, w - 2), a.pal.color("text")));
        const before = [...(lines[cl] ?? "")].slice(0, cc).join("");
        text(buf, r.x + 1 + Math.min(width(before), w - 3), r.y + 1 + cl - first, [...(lines[cl] ?? "")][cc] ?? " ", a.pal.color("text"), undefined, TextAttributes.INVERSE);
        continue;
      }
      if (o.kind === "popup") {
        const value = a.panelValue(o.view);
        const w = Math.min(Math.max(30, o.width), W - 4);
        const title=clean(value.title ?? a.viewTitle(o.view));
        // Short captions retain their border placement; longer context uses the
        // same interior wrapping/height bound as an option menu, never width clipping.
        const heading=width(title)>Math.max(1,w-4)?dialogHeading(title,undefined,w-4,H-6).lines:[];
        // Measure wrapped descriptions too: row count alone can clip context even
        // when the terminal has enough height to display the whole confirmation.
        const st = a.state("@popup");
        const rowsHeight=rowsOf(value, st).reduce((h,row)=>h+rowHeight(row,Math.max(1,w-2),st.composers.get(row.id),v=>iconText(a,v)),0);
        const n = listDetailOn(value, st.page) ? 28 + (value.pages ? 2 : 0) + 2 : rowsHeight + (value.pages ? 2 : 0) + 3 + 3;
        const h = Math.min(Math.max(6, n+heading.length), H - 3);
        const r = { x: Math.floor((W - w) / 2), y: Math.max(1, Math.floor((H - 1 - h) / 2)), w, h };
        box(buf, r, a.pal.color("border_focus"), a.pal.bg);
        if(!heading.length)text(buf, r.x + 1, r.y, fit(` ${title} `, w - 2), a.pal.color("border_focus"));
        heading.forEach((s,j)=>text(buf,r.x+2,r.y+1+j,s,a.pal.color("heading"),a.pal.bg));
        a.hits.push({ rect: r, act: (e) => this.click("@popup", o.view, e, { ...o.ctx, panel: "@popup", panel_view: o.view }) });
        const body=inset(r);body.y+=heading.length;body.h=Math.max(0,body.h-heading.length);
        drawPanel(a, buf, body, "@popup", o.view, a.overlay === o);
        if(rowsHeight>body.h&&!heading.includes("…"))text(buf,r.x+1,r.y+r.h-1," … ",a.pal.color("dim"),a.pal.bg);
        text(buf,r.x+r.w-12,r.y+r.h-1," Esc close ",a.pal.color("dim"),a.pal.bg);
        continue;
      }
      let title = "", items: string[] = [], sel = 0, acts: (() => void)[] = [];
      if (o.kind === "prefix") {
        const rows = a.prefixRows();
        const kw = Math.max(2, ...rows.map((r) => width(r.key ?? "")));
        title = ` vqro (${a.prefix()} then a key, or click) `;
        items = rows.map((r) => ` ${(r.key ?? "·").padStart(kw)}  ${r.label}`);
        acts = rows.map((r) => () => { a.overlay = null; a.activate(r.binding, a.titleFocus?a.titleFocusContext():a.ctxLeaf(a.focus)); });
        sel = o.sel;
      } else if (o.kind === "palette") {
        const names = a.paletteItems(o.query);
        title = ` commands: ${o.query}▏ `;
        items = names.map((n) => ` ${n}  ${a.ws.commands.get(n)?.title ?? ""}`);
        acts = names.map((n) => () => { a.overlay = null; void a.run(n, {}, a.ctxLeaf(a.focus)); });
        sel = o.sel;
      } else if (o.kind === "menu") {
        title = ` ${clean(o.title)} `;
        items = o.items.map((it) => ` ${iconText(a, it.icon)}${iconText(a, it.icon) ? " " : ""}${clean(it.label ?? it.text ?? "")}`);
        acts = o.items.map((it) => () => { a.closeOverlay(); a.activate({ ...it, options: undefined }, o.ctx); });
        sel = o.sel;
      } else if (o.kind === "pick") {
        const res = [...a.ws.resources.values()];
        title = " pick a resource ";
        items = res.map((r) => ` ${r.id}  ${r.name ?? m.commandLabel(r)}  ${r.state ?? ""}`);
        acts = res.map((r) => () => { a.closeOverlay(); void a.run(o.item.command, { ...(o.item.args ?? {}), picked: r.id }, o.ctx); });
        sel = o.sel;
      } else continue;
      const w = Math.min(W - (o.kind==="menu"?2:4), Math.max(width(title) + 2, ...items.map((s) => width(s) + 2), o.kind==="menu"?28:24));
      const {lines:heading,titleHeight}=o.kind==="menu"?dialogHeading(o.title,o.description,w-4,H-6):{lines:[],titleHeight:0};
      const h = Math.min(H - 3, items.length + 2 + heading.length);
      const at = o.kind === "menu" ? o.at : undefined;
      const r = { x: at ? Math.max(0, Math.min(at.x, W - w)) : Math.floor((W - w) / 2),
        y: at ? Math.max(0, Math.min(at.y, H - h)) : Math.max(1, Math.floor((H - 1 - h) / 2)), w, h };
      box(buf, r, a.pal.color("border_focus"), a.pal.bg);
      if(o.kind!=="menu")text(buf, r.x + 1, r.y, fit(title, w - 2), a.pal.color("prompt"));
      heading.forEach((s,j)=>text(buf,r.x+2,r.y+1+j,fit(s,w-4),a.pal.color(j<titleHeight?"heading":"dim"),a.pal.bg));
      const hint=o.kind==="menu"?" Enter select · Esc close ":" Esc close ";
      text(buf,r.x+1,r.y+h-1,fit(hint,w-2),a.pal.color("dim"),a.pal.bg);
      const visible=Math.max(0,h-2-heading.length),top=Math.max(0,sel-visible+1);
      items.slice(top, top + visible).forEach((s, j) => {
        const i = top + j, y = r.y + 1 + heading.length + j;
        const on = i === sel;
        const [fg, bg] = on ? [a.pal.maybe("selection_text") ?? a.pal.bg, a.pal.maybe("selection") ?? a.pal.color("accent")] : [a.pal.color(o.kind === "pick" && s.includes("  unknown command  ") ? "dim" : "text"), a.pal.bg];
        buf.fillRect(r.x + 1, y, w - 2, 1, bg);
        text(buf, r.x + 1, y, fit(s, w - 2), fg, bg);
        a.hits.push({ rect: { x: r.x + 1, y, w: w - 2, h: 1 }, act: acts[i] });
      });
    }
  }
}

function statusControl(a:App,value:Json,page:number,cells:number,narrow:boolean):Json|null {
  const items=m.statusItems(value,page,FEATURES),status=items[0];if(!status)return null;
  const error=status.style==="error",glyph=iconText(a,{name:error?"error":"blocked",text:error?"✗":"⚠"});
  const item=narrow&&typeof status.short==="string"&&status.short.length>0&&[...status.short].length<=16?{...status,text:status.short}:status;
  const text=m.statusLabel(item,items.length-1,cells,glyph,width)??m.statusLabel(status,items.length-1,cells,glyph,width);
  if(text===null)return null;
  return {text,style:"control",_status_glyph:glyph,_status_style:error?"error":"warn",command:"client.panel",args:{action:"status"}};
}
function iconText(a: App, icon: Json): string {
  if (typeof icon === "string") return icon;
  if (!isObj(icon)) return "";
  if (!a.ws.safeMode) {
    const glyphs = a.ws.entries.get("doc/settings/icons")?.glyphs ?? {};
    for (const n of Array.isArray(icon.name) ? icon.name : [icon.name]) {
      const g = typeof n === "string" ? glyphs[n] : null;
      if (typeof g === "string" && g && width(g) <= 2 && !/[\x00-\x1f]/.test(g)) return g;
    }
  }
  return typeof icon.text === "string" ? icon.text : "";
}

export function text(buf: OptimizedBuffer, x: number, y: number, s: string, fg: RGBA, bg?: RGBA, attr = TextAttributes.NONE) {
  if (s) buf.drawText(s, x, y, fg, bg, attr);
}

function inset(r: Rect): Rect { return { x: r.x + 1, y: r.y + 1, w: Math.max(0, r.w - 2), h: Math.max(0, r.h - 2) }; }

function box(buf: OptimizedBuffer, r: Rect, fg: RGBA, bg: RGBA) {
  if (r.w < 2 || r.h < 2) return;
  buf.fillRect(r.x, r.y, r.w, r.h, bg);
  // Explicitly erase glyphs as well as painting the background: dialog padding is opaque.
  for(let y=r.y;y<r.y+r.h;y++)text(buf,r.x,y," ".repeat(r.w),fg,bg);
  const hz = "─".repeat(r.w - 2);
  text(buf, r.x, r.y, "┌" + hz + "┐", fg, bg);
  text(buf, r.x, r.y + r.h - 1, "└" + hz + "┘", fg, bg);
  for (let y = r.y + 1; y < r.y + r.h - 1; y++) { text(buf, r.x, y, "│", fg, bg); text(buf, r.x + r.w - 1, y, "│", fg, bg); }
}

function paintStatus(a:App,buf:OptimizedBuffer,x:number,y:number,w:number,badge:ReturnType<typeof stack.badge>) {
  if(w<1)return;text(buf,x,y,badge.glyph,a.pal.style(badge.role)[0]);
  if(w>2)text(buf,x+2,y,fit(clean(badge.text),w-2),a.pal.color("dim"));
}

/** A panel: page bar, pinned toolbar, rows with selection and scrolling, descriptions, badges, chips, toggles. */
function drawPanel(a: App, buf: OptimizedBuffer, area: Rect, key: string, view: string, focused: boolean) {
  a.paintedTinyComposers.delete(key);
  const leaf=a.leaves.find(l=>a.keyOf(l)===key);
  const value=a.effectiveValue(key,view);
  if((leaf?.stackId||adaptive.isCompact(value))&&(area.h<6||area.w<12)&&m.declaredComposers(value,FEATURES).rows.size) {
    drawTooSmall(a,buf,area,key);return;
  }
  drawValue(a, buf, area, key, value, focused);
}
function drawTooSmall(a:App,buf:OptimizedBuffer,area:Rect,key:string) {
  a.paintedTinyComposers.add(key);
  if(area.h>0)text(buf,area.x,area.y,fit(TINY_COMPOSER_HINT,area.w),a.pal.color("warn"));
  if(area.h>1&&area.w>0&&!a.leaves.find(l=>a.keyOf(l)===key)?.tinyTitleRecovery) {
    const label=fit(area.w>=6?"[Zoom]":"Zoom",area.w);
    text(buf,area.x,area.y+1,label,a.pal.color("control"));
    a.hits.push({rect:{x:area.x,y:area.y+1,w:width(label),h:1},act:()=>a.clientCommand("client.zoom",{panel:key.replace(/#detail$/,""),enabled:true},{})});
    if(area.w>=16){text(buf,area.x+7,area.y+1,"[Details]",a.pal.color("control"));a.hits.push({rect:{x:area.x+7,y:area.y+1,w:9,h:1},act:()=>{a.pstate.delete("@popup");a.openOver({kind:"popup",view:SIZE_DETAILS_VIEW,width:48,ctx:{panel:key,panel_view:a.viewForKey(key)}});}});}
  }
  if(area.h>2)text(buf,area.x,area.y+2,fit("Draft retained · read-only",area.w),a.pal.color("dim"));
}

/** A pane's rows with its own page, filter, expansion, facets and sort. */
const rowsOf = (value: Json, st: PState) => m.rows(value, st.page, st.filter, st.open, FEATURES, st.facets, st.sort, st.columnSort,st.childColumnSorts).map(row=>{
  const fold=m.fold(row.item)!==null,composer=m.kind(row.item)==="composer"&&adaptive.isCompact(value);
  return fold||composer?{...row,item:{...row.item,...(fold?{_fold_open:st.open[row.id]??row.item.expanded===true}:{}),...(composer?{_compact_composer:true}:{})}}:row;
});

const listDetailOn = (value: Json, page: number): boolean => {
  const pg = Array.isArray(value.pages) && value.pages.length ? value.pages[Math.min(page, value.pages.length - 1)] : value;
  const cfg = pg?.list_detail ?? value.list_detail;
  return cfg === true || (isObj(cfg) && m.missingFor(cfg, FEATURES).length === 0);
};

/** A panel value: missing notice, page bar, filter line, then the list, or list and detail (list_detail). */
export function drawValue(a: App, buf: OptimizedBuffer, area: Rect, key: string, value: Json, focused: boolean) {
  const first=a.hits.length,clip={...area,w:Math.max(0,area.w),h:Math.max(0,area.h)};
  buf.pushScissorRect?.(clip.x,clip.y,clip.w,clip.h);
  try{drawValueInner(a,buf,area,key,value,focused);}finally{
    buf.popScissorRect?.();for(let i=first;i<a.hits.length;i++)a.hits[i].rect=intersect(a.hits[i].rect,clip);
  }
}
function drawValueInner(a: App, buf: OptimizedBuffer, area: Rect, key: string, value: Json, focused: boolean) {
  a.paintedTinyComposers.delete(key);
  value=a.statusProjection(key,value);
  const occurrence=a.leaves.find(l=>a.keyOf(l)===key.replace(/#detail$/,""));
  if(value.adaptive||value.presentation)value=adaptive.project(value,area.h,area.w,occurrence?.profiles??[],k=>a.ws.entries.get(k),FEATURES).value;
  a.paintedPanels.set(key,{area:{...area},owner:key.endsWith("#detail")?a.state(key.slice(0,-7)).detailFor:null,value,token:a.leaves.find(leaf=>a.keyOf(leaf)===key)?.paintToken??a.inputToken({view:a.viewForKey(key),key})});
  const p = a.pal;
  const missing = m.missingFor(value, FEATURES);
  if (missing.length) {
    text(buf, area.x, area.y, fit("This view needs a newer vqro UI", area.w), p.color("warn"));
    text(buf, area.x, area.y + 1, fit(`(missing: ${missing.join(", ")})`, area.w), p.color("dim"));
    return;
  }
  const st = a.state(key);
  if(adaptive.isCompact(value)&&(area.h<6||area.w<12)&&m.declaredComposers(value,FEATURES).rows.size) {
    a.rowSurfaces.delete(key);a.listed.delete(key);drawTooSmall(a,buf,area,key);return;
  }
  let y = area.y;
  if (Array.isArray(value.pages) && value.pages.length) {
    // Keep showing the same page when pages are added or removed before it (another extension's page appears).
    const titles: string[] = value.pages.map((pg: Json) => String(pg?.title ?? "page"));
    if (titles.join("\u0000") !== st.seenPages.join("\u0000")) {
      const at = titles.indexOf(st.seenPages[st.page] ?? "\u0000");
      if (at >= 0) st.page = at;
      st.seenPages = titles;
    }
    st.page = Math.min(st.page, value.pages.length - 1);
    let x = area.x;
    value.pages.forEach((pg: Json, i: number) => {
      const label = ` ${clean(pg?.title ?? "page")} `;
      text(buf, x, y, fit(label, area.x + area.w - x), i === st.page ? p.color("accent") : p.color("muted"), undefined, i === st.page ? TextAttributes.BOLD | TextAttributes.UNDERLINE : 0);
      const page = i;
      a.hits.push({ rect: { x, y, w: width(label), h: 1 }, act: () => { st.page = page; st.sel = 0; st.top = 0; } });
      x += width(label) + 1;
    });
    y += 2;
  }
  initializeSort(value,st);
  const root = key.replace(/#detail$/,"");
  const popup = a.overlay?.kind === "popup" ? a.overlay : a.under?.kind === "popup" ? a.under : null;
  const leafIndex=a.leaves.findIndex(l=>a.keyOf(l)===root);
  const ctx = {...a.ctxLeaf(leafIndex>=0?leafIndex:a.focus),panel:root,panel_view:root==="@popup" ? popup?.view ?? root : a.viewForKey(root),panel_pane:key.endsWith("#detail")?"detail":"list"};
  const heading = compact.option(value,st.page,"compact_header");
  const headerY = typeof heading?.title === "string" && y < area.y+area.h ? y : null;
  if (headerY !== null) {
    const tw=Math.min(width(clean(heading.title)),Math.max(0,area.w-12)), sx=area.x+tw+3, sw=Math.max(0,area.x+area.w-sx-12);
    text(buf,area.x,y,fit(clean(heading.title),tw),p.color("heading"),undefined,TextAttributes.BOLD);
    if(sw) {text(buf,sx,y,fit(st.filter?`/${st.filter}`:"Search /",sw).padEnd(sw),p.color(st.filter?"accent":"dim"),p.color("surface")); a.hits.push({rect:{x:sx,y,w:sw,h:1},act:()=>a.openOver({kind:"filter",key})});}
    y++;
  }
  const controls=compact.layout(compact.menus(value,st.page,st.filter,st.facets,st.sort,FEATURES),area.w,width);
  for(const c of controls) if(y+c.y<area.y+area.h) {
    text(buf,area.x+c.x,y+c.y,fit(clean(c.menu.text),c.w),p.color("control"),p.color("surface"));
    a.hits.push({rect:{x:area.x+c.x,y:y+c.y,w:c.w,h:1},act:()=>a.openOver({kind:"menu",title:c.menu.text,items:c.menu.menu,ctx,sel:0})});
  }
  y+=Math.min(area.y+area.h-y,controls.length?controls[controls.length-1].y+1:0);
  if (st.filter && headerY === null) { text(buf, area.x, y, fit(`/${st.filter}`, area.w), p.color("prompt")); y += 1; }
  const countHeader=()=>{
    if(headerY===null) return;
    const result=(r:m.Row)=>m.selectable(r.item)&&!r.pinned&&!r.bottom;
    const rs=rowsOf(value,st), n=rs.filter(result).length,total=m.rows(value,st.page,"",st.open,FEATURES).filter(result).length;
    const visible=[...new Set((a.listed.get(key)?.hits??[]).map(h=>h.i))].filter(i=>rs[i]&&result(rs[i]));
    const count=visible.length && visible.length<n ? `${n} · ${rs.slice(0,visible[0]).filter(result).length+1}–${rs.slice(0,visible[visible.length-1]+1).filter(result).length}` : n<total?`${n}/${total}`:String(n);
    text(buf,area.x+area.w-Math.min(area.w,width(count)),headerY,fit(count,area.w),p.color("muted"));
  };
  const body: Rect = { x: area.x, y, w: area.w, h: area.y + area.h - y };
  if (body.h <= 0) return;
  if (!listDetailOn(value, st.page)) { drawList(a, buf, body, key, value, focused, false); countHeader(); a.listed.delete(`${key}#detail`); return; }
  const wide = body.w >= 96;
  const rows = rowsOf(value, st);
  // The list's chrome above its rows: the facet/sort line(s), a column header and the rule below them.
  const facetH = facetLine(a, null, { ...body, h: 3 }, body.y, value, st);
  const headerH = (m.declared(value, st.page, "columns") ?? []).some((c: Json) => typeof c?.label === "string") ? 1 : 0;
  const chrome = facetH + headerH + (facetH + headerH > 0 ? 1 : 0);
  const listH = Math.max(1, Math.min(Math.floor(body.h / 2), rows.reduce((h, r) => h + rowHeight(r, body.w, st.composers.get(r.id),v=>iconText(a,v)), 1) + chrome));
  const lw = Math.max(36, Math.floor((body.w * 2) / 5));
  const list: Rect = wide ? { ...body, w: lw } : { ...body, h: listH };
  const detail: Rect = wide ? { x: body.x + lw + 1, y: body.y, w: body.w - lw - 1, h: body.h } : { x: body.x, y: body.y + listH + 1, w: body.w, h: body.h - listH - 1 };
  drawList(a, buf, list, key, value, focused && !st.detailFocus, true);
  countHeader();
  if (wide) for (let yy = body.y; yy < body.y + body.h; yy++) text(buf, detail.x - 1, yy, "│", p.color("border"));
  else if (detail.h > 0) text(buf, body.x, detail.y - 1, "─".repeat(body.w), p.color("border"));
  if (detail.h < 2) return;
  const selected = a.selectedDetail(key, value);
  if (!selected) { st.detailFocus = false; a.listed.delete(`${key}#detail`); text(buf, detail.x, detail.y, "Select an item for details", p.color("dim")); return; }
  const right=clean(selected.value.title_right ?? ""),badge=stack.declaredBadge(selected.value),rw=Math.min(detail.w,badge?width(badge.text)+2:width(right));
  text(buf, detail.x, detail.y, fit(clean(selected.value.title ?? "Details"), Math.max(0,detail.w-(rw?rw+2:0))), p.color("heading"), undefined, TextAttributes.BOLD);
  if(badge&&rw)paintStatus(a,buf,detail.x+detail.w-rw,detail.y,rw,badge);
  else if(rw) text(buf,detail.x+detail.w-rw,detail.y,fit(right,rw),p.color("badge_text"),p.color(selected.value.title_right_style ?? "surface"));
  const dbody = { x: detail.x, y: detail.y + 1, w: detail.w, h: detail.h - 1 };
  drawValue(a, buf, dbody, `${key}#detail`, selected.value, focused && st.detailFocus);
  const dl = a.listed.get(`${key}#detail`);
  if (dl) dl.area = dbody;
}

/** The scrolling list of a panel: pinned toolbar, rows, selection, scrollbar and (list_detail) a count footer. */
function drawList(a: App, buf: OptimizedBuffer, area: Rect, key: string, value: Json, focused: boolean, indicator: boolean) {
  const p = a.pal;
  const st = a.state(key);
  let y = area.y;
  let bottom = area.y + area.h;
  if (indicator && compact.option(value,st.page,"list_footer") !== false && area.h > 1) {
    const rowsAll = rowsOf(value, st);
    const n = rowsAll.filter((r) => m.selectable(r.item) && !r.pinned).length;
    const total = st.filter || Object.keys(st.facets).length ? m.rows(value, st.page, "", st.open, FEATURES).filter((r) => m.selectable(r.item) && !r.pinned).length : n;
    bottom -= 1;
    const extra = (m.declared(value, st.page, "facets")?.length ? " · f show" : "") + (m.declared(value, st.page, "sorts")?.length ? " · s sort" : "");
    text(buf, area.x, bottom, fit(`${n} of ${total} · PgUp/PgDn${extra} · Tab: details`, area.w), p.color("dim"));
  }
  const rows = rowsOf(value, st);
  const listed = { rows, hits: [] as RowHit[], area, bodyStart:-1 };
  a.listed.set(key, listed);a.rowSurfaces.set(key,new Map());
  if (!rows.length) {
    // The facet line stays, so a choice that leaves nothing (a facet with 0 items) can be undone with the mouse.
    y += y < bottom ? facetLine(a, buf, area, y, value, st) : 0;
    const msg = st.filter ? "(no matches)" : Object.keys(st.facets).length ? "Nothing matches this choice: pick All above" : "(empty)";
    text(buf, area.x, y, fit(msg, area.w), p.color("dim"));
    return;
  }
  // follow: stay at the end while the reader is there (core-protocol.md, Optional list with detail).
  // The end is the last selectable list row, not a toolbar or bottom-pinned row (a composer stays selected).
  let following = false;
  if (value.follow === true && !st.manual) {
    let end = -1;
    for (let i = rows.length - 1; i >= 0; i--) if (m.selectable(rows[i].item) && !rows[i].pinned && !rows[i].bottom) { end = i; break; }
    if (st.editing) { const at = rows.findIndex((r) => r.id === st.editing); if (at >= 0) st.sel = at; }  // typing: stay on the composer
    const inList = !!rows[st.sel] && !rows[st.sel].pinned && !rows[st.sel].bottom;
    if (end >= 0) {
      // First shown (and not typing): start at the end. Later: keep the end while the reader is there.
      const first = st.followEnd === null && !st.editing;
      if (first || (inList && st.followEnd !== null && st.sel >= st.followEnd)) st.sel = end;
      st.followEnd = end;
      following = !first && !inList;
    }
  }
  st.sel = Math.min(st.sel, rows.length - 1);
  if (!m.selectable(rows[st.sel].item)) { const j = rows.findIndex((r, i) => i >= st.sel && m.selectable(r.item)); st.sel = j >= 0 ? j : rows.findIndex((r) => m.selectable(r.item)); if (st.sel < 0) st.sel = 0; }
  const pinned = rows.filter((r) => r.pinned).length;
  const heights=rows.map(r=>rowHeight(r,area.w,st.composers.get(r.id),v=>iconText(a,v)));
  const slices=new Map<number,{skip:number;take:number}>();
  const fitTail=(width:number)=>{
    if(!adaptive.isCompact(value)||!Number.isInteger(value.adaptive?.tail_rows)||!value.adaptive?.tail_group)return;
    const group=value.adaptive.tail_group,budget=value.adaptive.tail_rows;
    const eligible=rows.map((r,i)=>r.item.group===group&&adaptive.tailSafe(r.item)&&!r.pinned&&!r.bottom?i:-1).filter(i=>i>=0);
    const natural=new Map(eligible.map(i=>[i,rowHeight(rows[i],width,st.composers.get(rows[i].id),v=>iconText(a,v))]));
    const total=[...natural.values()].reduce((a,b)=>a+b,0);
    st.tailOffset=Math.min(st.tailOffset,Math.max(0,total-1));
    const end=total-st.tailOffset,start=Math.max(0,end-budget);let at=0;
    for(const i of eligible){const h=natural.get(i)!,from=Math.max(at,start),to=Math.min(at+h,end),take=Math.max(0,to-from);slices.set(i,{skip:Math.max(0,from-at),take});heights[i]=take;at+=h;}
  };
  fitTail(area.w);
  // Match Rust's reserved trailing cell; project copies, never the producer's fallback text.
  const tableRows = table.childTables(rows, Math.max(0,area.w-1),v=>iconText(a,v),fit,st.childColumnSorts);
  const line = (i: number, yy: number, limit: number, width = area.w) => {
    const r = tableRows[i].item._child_table_width!==undefined?tableRows[i]:rows[i],slice=slices.get(i);if(slice?.take===0)return 0;
    for(const [offset,w,col] of r.item._column_sort_hits??[])a.hits.push({rect:{x:area.x+offset,y:yy,w,h:1},act:e=>{
      if(e.button!==0)return;
      const id=rows[st.sel]?.id,group=r.item._column_sort_group;
      st.childColumnSorts[group]=m.nextColumnSort(st.childColumnSorts[group]??null,col);st.sort=null;
      const after=rowsOf(value,st),at=after.findIndex(r=>r.id===id);if(at>=0)st.sel=at;st.manual=false;
    }});
    if(slice)limit=Math.min(limit,yy+slice.take);
    let surfaces=a.rowSurfaces.get(key);if(!surfaces){surfaces=new Map();a.rowSurfaces.set(key,surfaces);}
    surfaces.set(r.id,{x:area.x,y:yy,w:width,h:rowHeight(r,width,st.composers.get(r.id),v=>iconText(a,v))});
    const comp: [m.Composer, boolean] | null = m.kind(r.item) === "composer" ? [a.composerOf(st, r), focused && st.editing === r.id] : null;
    return drawRow(a, buf, { x: area.x, y: yy, w: width, h: limit - yy }, r, focused && i === st.sel, st.chip, (x, w, chip, hy, column, visual, foldToggle, action) => listed.hits.push({ y: hy ?? yy, x, w, i, chip, column, visual,foldToggle,action }), comp,slice?.skip??0);
  };
  for (let i = 0; i < pinned && y < bottom; i++) y += line(i, y, bottom);
  const lineH = y < bottom ? facetLine(a, buf, area, y, value, st) : 0;
  y += lineH;
  const spec = m.declared(value, st.page, "columns");
  let header = false;
  if (spec?.length) {
    // One layout for every row: cells start after the widest prefix and leave room for badges and detail.
    const data = rows.filter((r) => Array.isArray(r.item.columns));
    const prefix = (r: m.Row) => table.prefix(r,v=>iconText(a,v));
    // Room for the detail and the first badge (further, rarer badges take room from that row's own cells).
    const suffix = (r: m.Row) => (typeof r.item.detail === "string" ? width(r.item.detail) + 1 : 0) + (Array.isArray(r.item.badges) && r.item.badges.length ? width(String(r.item.badges[0]?.text ?? "")) + 3 + (r.item.badges[0]?.spinner === true ? 2 : 0) : 0) + 1;
    const start = Math.max(1, ...data.map(prefix)), reserve = Math.max(1, ...data.map(suffix));
    const widths = m.columnWidths(spec, data, Math.max(1, area.w - 1 - start - reserve));
    const aligns = spec.map((c: Json) => c?.align === "right");
    for (const r of data) {
      const lead = Math.max(0, start - prefix(r));
      let offset = lead;
      const actions: [number, number, number][] = [],styles:Json[]=[];
      widths.forEach((w, i) => {
        if (!w) return;
        const action = r.item.column_actions?.[i];
        if (isObj(action) || Array.isArray(action) && action.length) actions.push([offset, w, i]);
        const cut=fit(m.cellText(r.item.columns[i]),w),pad=aligns[i]?w-width(cut):0;
        if(typeof r.item.column_styles?.[i]==="string")styles.push([offset+pad,cut,r.item.column_styles[i]]);
        offset += w + 1;
      });
      r.item = { ...r.item, text: " ".repeat(lead) + columnText(r.item.columns, widths, aligns), _cell_actions: actions, _cell_styles:styles,
        ...(typeof r.item.description === "string" ? { _description_x: table.noteX(spec, widths, start) } : {}),
        _column_extent: lead + widths.reduce((n, w) => n + w, 0) + Math.max(0, widths.filter(w => w > 0).length - 1) };
    }
    if (spec.some((c: Json) => typeof c?.label === "string") && y < bottom) {
      const by = m.activeColumnSort(spec, st.columnSort);
      const labels = spec.map((c: Json, i: number) => by?.[0] === i
        ? (widths[i] > 1 ? `${fit(c?.label ?? "", Math.max(0, widths[i] - 2))} ${by[1] ? "▼" : "▲"}` : by[1] ? "▼" : "▲")
        : c?.label ?? "");
      text(buf, area.x + start, y, fit(columnText(labels, widths, aligns), Math.max(0, area.w - start)), p.color("muted"), undefined, TextAttributes.BOLD);
      let offset = 0;
      for (let i = 0; i < spec.length; i++) {
        if (!widths[i]) continue;
        const labelWidth = width(fit(labels[i], widths[i]));
        const x = area.x + start + offset + (aligns[i] ? widths[i] - labelWidth : 0);
        const w = Math.min(labelWidth, Math.max(0, area.x + area.w - x));
        if (spec[i]?.sortable === true && w > 0) a.hits.push({ rect: { x, y, w, h: 1 }, act: (e) => {
          if (e.button !== 0) return;
          const selected = rowsOf(value, st)[st.sel]?.id;
          st.columnSort = m.nextColumnSort(st.columnSort, i); st.sort = null;
          const after = rowsOf(value, st), at = after.findIndex(r => r.id === selected);
          if (at >= 0) st.sel = at;
          st.followEnd = after.findLastIndex(r => m.selectable(r.item) && !r.pinned && !r.bottom);
          st.manual = false;
        } });
        offset += widths[i] + 1;
      }
      y += 1; header = true;
    }
  }
  if ((pinned || lineH || header) && y < bottom) { text(buf, area.x, y, "─".repeat(area.w), p.color("border")); y += 1; }
  // pin: "bottom" rows (feature pin): below the list, never scrolled, at most half of what is left.
  let end = rows.findIndex((r) => r.bottom);
  if (end < 0) end = rows.length;
  if (end < rows.length && bottom - y > 2) {
    const boxed = m.kind(rows[end].item) === "composer";
    const composer = rows.findIndex((row, i) => i >= end && m.kind(row.item) === "composer");
    const wanted = heights.slice(end).reduce((n, h) => n + h, boxed ? 0 : 1);
    const compactComposer=composer>=0&&rows[composer].item._compact_composer===true;
    const minimum = composer >= 0 ? (compactComposer?3:boxed ? 4 : 5) : 2;
    const by = bottom - Math.min(bottom - y, wanted, Math.max(minimum, Math.floor((bottom - y) / 2)));
    // A composer following a pinned group owns the rules; retain the blank cell above the group.
    const inputGroup = rows[end].has_children && composer > end;
    if (!boxed && !inputGroup) text(buf, area.x, by, "─".repeat(area.w), p.color("border"));
    for (let i = end, yy = by + (boxed ? 0 : 1); i < rows.length && yy < bottom; i++) {
      const limit = composer >= 0 && i < composer ? bottom - (compactComposer?2:4) : bottom;
      if (yy < limit) yy += line(i, yy, limit);
    }
    bottom = by;
  }
  const visible = bottom - y;
  const scrollbar = heights.slice(pinned, end).reduce((n, h) => n + h, 0) > visible && area.w > 1;
  const listWidth = area.w - (scrollbar ? 1 : 0);
  if (scrollbar) {for (let i = pinned; i < end; i++) heights[i] = rowHeight(rows[i], listWidth, st.composers.get(rows[i].id),v=>iconText(a,v));fitTail(listWidth);}
  if (following) {  // selection on a pinned row: keep the list at its end
    let top = end - pinned, used = 0;
    while (top > 0 && used + heights[pinned + top - 1] <= visible) { top--; used += heights[pinned + top]; }
    st.top = top;
  } else if (!st.manual && st.sel < end) {
    if (st.sel >= pinned && st.sel < st.top + pinned) st.top = st.sel - pinned;
    let used = 0;
    for (let i = st.top + pinned; i <= st.sel && i < end; i++) used += heights[i];
    while (st.sel >= pinned && used > visible && st.top + pinned < st.sel) { used -= heights[st.top + pinned]; st.top++; }
  }
  st.top = Math.max(0, Math.min(st.top, end - pinned - 1));
  for (let i = pinned + st.top; i < end && y < bottom; i++) {if(listed.bodyStart<0&&heights[i]>0)listed.bodyStart=i;y += line(i, y, bottom, listWidth);}
  if (scrollbar) {
    const n = end - pinned;
    const thumb = Math.floor((st.top / Math.max(1, n)) * visible);
    for (let yy = 0; yy < visible; yy++) text(buf, area.x + area.w - 1, bottom - visible + yy, yy === thumb ? "┃" : "│", yy === thumb ? p.color("accent") : p.color("border"));
  }
}

/** `client.panel {action: "facet"}`: choose a declared facet's value (null: All). */
function sortPage(value:Json,st:PState):string {
  return Array.isArray(value.pages)&&value.pages.length ? `page:${value.pages[Math.min(st.page,value.pages.length-1)]?.title ?? "page"}` : "panel";
}
function initializeSort(value:Json,st:PState) {
  const page=sortPage(value,st);
  if(!st.sortInitialized.has(page)) {st.sortInitialized.add(page);const initial=compact.defaultSort(value,st.page);if(initial!==null) st.sort=initial;}
}
function retainSelection(value:Json,st:PState,id:string|undefined) {
  if(compact.option(value,st.page,"compact_facets")!==true) return;
  const rs=rowsOf(value,st), i=rs.findIndex(r=>r.id===id);
  st.sel=i>=0?i:Math.max(0,rs.findIndex(r=>m.selectable(r.item)));
}
function chooseFacet(value: Json, st: PState, key: string, v: string | null) {
  const selected=rowsOf(value,st)[st.sel]?.id;
  if (!(m.declared(value, st.page, "facets") ?? []).some((f: Json) => f?.key === key)) return;
  if (v === null) delete st.facets[key]; else st.facets[key] = v;
  st.sel = 0; st.top = 0;
  retainSelection(value,st,selected);
}

/** `f`: the first facet cycles All -> each value -> All. */
function cycleFacet(value: Json, st: PState) {
  const first = m.facetCounts(value, st.page, st.filter, st.facets, FEATURES)[0];
  if (!first) return;
  const at = first.chosen === null ? -1 : first.values.findIndex((v) => v.value === first.chosen);
  chooseFacet(value, st, first.key, first.values[at + 1]?.value ?? null);
}

/** `s`: given order -> each sort -> given order. */
function cycleSort(value: Json, st: PState): number | null {
  st.sortInitialized.add(sortPage(value,st));
  const n = m.declared(value, st.page, "sorts")?.length ?? 0;
  st.columnSort = null; st.childColumnSorts=Object.create(null);
  return st.sort === null ? (n > 0 ? 0 : null) : st.sort + 1 < n ? st.sort + 1 : null;
}

/** The facet/sort line (features facets, sort): `Show: All n · value n …  Sort: label ▾`, clickable, wrapping onto
 *  at most three lines. Returns its height. */
function facetLine(a: App, buf: OptimizedBuffer | null, area: Rect, y0: number, value: Json, st: PState): number {
  if(compact.option(value,st.page,"compact_facets")===true) return 0;
  const p = a.pal;
  const counts = m.facetCounts(value, st.page, st.filter, st.facets, FEATURES);
  const label = m.sortLabel(value, st.page, st.sort);
  if (!counts.length && label === null) return 0;
  let x = area.x, y = y0;
  const limit = Math.min(y0 + 3, area.y + area.h);
  const put = (s: string, fg: RGBA, bg?: RGBA, act?: () => void) => {
    const w = width(s);
    if (x > area.x && x + w > area.x + area.w) { x = area.x; y += 1; }
    if (y >= limit) return false;
    if (buf) {  // null: measure only
      text(buf, x, y, fit(s, area.x + area.w - x), fg, bg);
      if (act) a.hits.push({ rect: { x, y, w, h: 1 }, act });
    }
    x += w;
    return true;
  };
  for (const c of counts) {
    put(`${clean(c.label)}: `, p.color("muted"));
    const chips: [string | null, string, number][] = [[null, "All", c.all], ...c.values.map((v): [string | null, string, number] => [v.value, v.label, v.count])];
    chips.forEach(([v, l, n], i) => {
      if (i > 0) put("·", p.color("dim"));
      const on = v === c.chosen;
      put(` ${clean(l)} ${n} `, on ? p.color("badge_text") : n === 0 ? p.color("dim") : p.color("text"), on ? p.color("accent") : undefined, () => chooseFacet(value, st, c.key, v));
    });
    put("  ", p.color("text"));
  }
  if (label !== null) { put("Sort: ", p.color("muted")); put(` ${clean(label)} ▾ `, p.color("control"), p.color("surface"), () => { st.sort = cycleSort(value, st); }); }
  return Math.min(y, limit - 1) - y0 + 1;
}

/** Columns (feature columns): the cells padded to one layout for the pane, starting after the widest row prefix. */
function columnText(cells: Json[], widths: number[], aligns: boolean[]): string {
  // Zero-width columns were dropped for width (min_width/priority).
  return widths.flatMap((w, i) => {
    if (w === 0) return [];
    const c = fit(m.cellText(cells[i]), w);
    const pad = " ".repeat(Math.max(0, w - width(c)));
    return [aligns[i] ? pad + c : c + pad];
  }).join(" ").trimEnd();
}

/** Keep styled body spans through layout and drawing; this client shows messages whole (no `fold`). */
const messageBody = (it: Json, w: number): m.Span[][] => {
  const body = clean2(it.body ?? it.text);
  return it.format === "markdown" ? textLayouts.markdown(body, Math.max(1, w)) : wrapText(body, Math.max(1, w)).map((s) => [[s, ""]]);
};

type MessageLine = { spans: m.Span[]; part: "pad" | "top" | "title" | "body" | "bottom" | "fold" };
const folded=(it:Json,total:number)=>{
  const count=m.fold(it),open=it._fold_open??it.expanded===true;
  return {count:count!==null&&!open?Math.min(total,count):total,label:m.foldLabel(it,total,open)};
};
const foldHeight=(it:Json,total:number)=>{const f=folded(it,total);return f.count+(f.label?1:0);};
/** One layout for height and drawing: card padding, title/frame, styled body, closing frame. */
const messageLines = (it: Json, w: number): MessageLine[] => {
  const [card, framed] = m.messageLook(it, FEATURES);
  const inner = w - (card ? 2 : 0);
  const title = clean(it.title ?? it.text ?? "");
  const body = messageBody(it, inner - (framed ? 2 : 0)),f=folded(it,body.length);
  const lines: MessageLine[] = [{ spans: [[title, ""]], part: framed ? "top" : "title" }, ...body.slice(0,f.count).map((spans): MessageLine => ({ spans, part: "body" }))];
  if(f.label)lines.push({spans:[[f.label,""]],part:"fold"});
  if (framed) lines.push({ spans: [], part: "bottom" });
  return card ? [{ spans: [], part: "pad" }, ...lines, { spans: [], part: "pad" }] : lines;
};

/** The same semantic roles and attributes as the TUI; no colours or link-opening effects in markdown. */
function markdownStyle(p: Palette, tag: string, base: [RGBA, number]): [RGBA, number] {
  const role = ["h", "hi"].includes(tag) ? "heading"
    : ["dim", "di", "db", "dbi"].includes(tag) ? "dim"
    : ["c", "ci", "cb", "cbi", "pre"].includes(tag) ? "muted"
    : ["link", "linki", "linkb", "linkbi"].includes(tag) ? "link"
    : tag === "border" ? "border" : null;
  let attr = base[1];
  if (["h", "hi", "b", "bi", "db", "dbi", "cb", "cbi", "linkb", "linkbi"].includes(tag)) attr |= TextAttributes.BOLD;
  if (["i", "hi", "bi", "di", "dbi", "ci", "cbi", "linki", "linkbi"].includes(tag)) attr |= TextAttributes.ITALIC;
  if (role === "link") attr |= TextAttributes.UNDERLINE;
  return [role ? p.color(role) : base[0], attr];
}

function drawMarkdownLine(buf: OptimizedBuffer, x: number, y: number, w: number, spans: m.Span[], p: Palette, base: [RGBA, number], bg?: RGBA, inverse = false, selectedFg?: RGBA) {
  const end = x + w;
  for (const [t, tag] of m.markdownRuns(spans)) {
    if (x >= end) break;
    const [fg, attr] = markdownStyle(p, tag, base);
    text(buf, x, y, m.markdownFit(t, end - x), selectedFg ?? fg, bg, attr | (inverse ? TextAttributes.INVERSE : 0));
    x += m.markdownWidth(t);
  }
}

const textLayout = (r: m.Row, w: number) => {
  const indent = Math.min(r.depth * 2, w), marker = r.has_children ? Math.min(2, w - indent) : 0;
  return { indent, marker, width: Math.max(0, w - indent - marker) };
};

const currentGutter = (item: Json) => typeof item?.current_when?.layout === "string" ? 2 : 0;

const rowHeight = (row: m.Row, w: number, c?: m.Composer, icon:(v:Json)=>string=()=>"") => {
  w = Math.max(0, w - currentGutter(row.item));
  const r = spinnerRequested(row.item) ? { ...row, item: spinnerLabels(row.item, 0) } : row;
  return m.kind(r.item) === "composer" ? composerHeight(r.item, w, c)
    : m.kind(r.item) === "chips" ? (table.chipLayout(r.item,w,icon).at(-1)?.y??0)+1
    : m.kind(r.item) === "message" ? messageLines(r.item, w - r.depth * 2).length
    : m.kind(r.item) === "text" && r.item.format === "markdown" ? Math.max(1, foldHeight(r.item,textLayouts.markdown(clean2(r.item.text), Math.max(1, textLayout(r, w).width)).length))
    : m.kind(r.item) === "text" && r.item.wrap === true ? foldHeight(r.item,wrapText(clean2(r.item.text), Math.max(1, textLayout(r, w).width)).length)
    : m.kind(r.item) === "separator" ? 1 : 1 + (typeof r.item.description === "string" && r.item.description ? 1 : 0);
};

const clean2 = (s: any) => String(s ?? "").replace(/[\x00-\x08\x0b-\x1f\x7f]/g, "");

/** Shared dialog context: clip only at the height budget, with an explicit final marker. */
/** A row's `description` line, dim. In a table it starts under the first fill column with "↳ ", so it reads as that
 *  row's note rather than stray text between rows (relay-146; same rule as the Rust client); elsewhere at `x`. */
function drawDescription(buf: OptimizedBuffer, r: { x: number; w: number }, it: Json, y: number, x: number, p: Palette) {
  const at = Number.isInteger(it._description_x) ? r.x + it._description_x : null;
  const under = at !== null && r.x + r.w - at >= 12;
  const left = under ? at! : x, shown = (under ? "↳ " : "") + clean(it.description);
  if (r.x + r.w - left > 0) text(buf, left, y, fit(shown, r.x + r.w - left), p.color("dim"));
}

function dialogHeading(title:string,description:string|undefined,w:number,budget:number) {
  const titles=wrapText(clean(title),Math.max(1,w)).filter(Boolean);
  let lines=[...titles,...(description?wrapText(clean(description),Math.max(1,w)).filter(Boolean):[])];
  const limit=Math.max(0,budget);
  if(lines.length>limit){lines=lines.slice(0,limit);if(lines.length)lines[lines.length-1]="…";}
  return {lines,titleHeight:titles.length};
}

/** Word-wrap a paragraph (feature `wrap`); newlines start new lines, long words break. */
export function wrapText(text: string, w: number): string[] {
  return textLayouts.plain(text, Math.max(1, w));
}

function compactComposerLayout(it:Json,width:number,c:m.Composer) {
  const hint=Math.min(16,Math.max(0,Math.floor(width/2))),textWidth=Math.max(1,width-hint-3);
  const layout=c.editor.layout(textWidth),editorRows=Math.min(Math.min(12,Math.max(1,it.rows??3)),layout.rows.length),rows=Math.max(2,editorRows);
  return {hint,textWidth,layout,rows,editorRows};
}

/** A composer's control-line buttons: each control's choices (a select is one button), then Send. */
function composerButtons(row: Json): { arg: string; value?: Json; send?: boolean; label: string; on: (v: Record<string, Json>) => boolean }[] {
  const out: { arg: string; value?: Json; send?: boolean; label: string; on: (v: Record<string, Json>) => boolean }[] = [];
  for (const c of m.composerControls(row)) {
    if (c.type === "chips") for (const ch of c.chips ?? []) out.push({ arg: c.arg, value: ch.value, label: String(ch.text ?? ch.value), on: (v) => v[c.arg] === ch.value });
    else out.push({ arg: c.arg, label: String(c.text ?? c.arg), on: () => false });
  }
  if (row.send_button !== false) out.push({ arg: "", send: true, label: "[Send]", on: () => false });  // send_button:false hides it
  return out;
}

const composerHeight = (it: Json, width: number, c = new m.Composer(it)) => {
  // Measurement and painting must use the same pending declaration, including its rows cap.
  it = c.sending ?? it;
  if(it._compact_composer) {
    const rows=compactComposerLayout(it,width,c).rows;
    return rows+(c.status()?1:0);
  }
  return Math.min(Math.min(12, Math.max(1, Number.isInteger(it.rows) ? it.rows : 3)), c.editor.layout(Math.max(1, width - 2)).rows.length) + 3;
};

/** A composer: rules around a growing, cursor-following soft-wrapped draft, then the existing controls. */
function drawComposer(a: App, buf: OptimizedBuffer, r: Rect, it: Json, selected: boolean, chipSel: number, comp: [m.Composer, boolean] | null, hit: (x: number, w: number, chip?: number, y?: number, column?: number, visual?: number) => void): number {
  const p = a.pal;
  const [c, focused] = comp ?? [new m.Composer(it), false];
  it = c.sending ?? it;
  const editing = focused && !c.blocked();
  if(it._compact_composer) {
    const {layout,rows,textWidth,hint,editorRows}=compactComposerLayout(it,r.w,c),height=Math.min(r.h,rows+(c.status()?1:0)),first=layout.firstVisible(editorRows);
    if(r.w<12||r.h<rows){if(r.h>0)text(buf,r.x,r.y,fit(TINY_COMPOSER_HINT,r.w),p.color("warn"));return Math.max(0,height);}
    buf.fillRect(r.x,r.y,r.w,rows,p.color("surface"));
    const empty=c.editor.text.length===0;
    for(let dy=0;dy<rows;dy++) {
      const y=r.y+dy,shown=dy>=editorRows?"":empty&&dy===0?clean(it.placeholder??"Message"):layout.rows[first+dy]?.text??"";
      text(buf,r.x+(dy===0?0:2),y,dy===0?"> ":"",p.color("dim"));
      text(buf,r.x+2,y,draftFit(shown,textWidth),p.color(empty?"dim":"text"));
      if(editing&&dy<editorRows&&layout.cursor[0]===first+dy) {
        const cc=layout.cursor[1];let used=0;
        const under=[...draftSegmenter.segment(shown)].find(({segment})=>{const at=used;used+=m.markdownWidth(segment);return at===(empty?0:cc);})?.segment??" ";
        text(buf,r.x+2+Math.min(cc,textWidth-1),y,draftFit(under,Math.max(1,textWidth-cc))||" ",p.color("text"),undefined,TextAttributes.INVERSE);
      }
      if(dy<editorRows)hit(r.x+2,textWidth,undefined,y,undefined,first+dy);
    }
    const hints=editing?[it.submit==="C-Enter"?"Ctrl-Enter send":"Enter send",it.submit==="C-Enter"?"Enter line":"Alt-Enter line"]:["Enter to edit","Zoom for choices"];
    hints.forEach((s,i)=>{if(i<rows)text(buf,r.x+r.w-hint,r.y+i,fit(s,hint),p.color("dim"));});
    if(c.status()&&rows<height)text(buf,r.x,r.y+rows,fit(c.status()!,r.w),p.color("dim"));
    return height;
  }
  if (r.w < 2 || r.h <= 0) return 0;
  const height = Math.min(r.h, composerHeight(it, r.w, c));
  const rowsN = Math.min(Math.max(1, height - 3), Math.max(0, height - 1));
  const layout = c.editor.layout(Math.max(1, r.w - 2)), [cl, cc] = layout.cursor;
  const first = layout.firstVisible(rowsN);
  text(buf, r.x, r.y, "─".repeat(r.w), p.color(editing ? "accent" : "border"));
  const empty = c.editor.text.length === 0;
  for (let dy = 0; dy < rowsN; dy++) {
    const y = r.y + 1 + dy;
    if (empty && dy === 0) text(buf, r.x + 1, y, fit(clean(it.placeholder ?? "Message"), r.w - 2), p.color("dim"));
    else if (layout.rows[first + dy]) text(buf, r.x + 1, y, draftFit(layout.rows[first + dy].text, r.w - 1), p.color("text"));
    if (editing && first + dy === cl) {
      // On an empty draft the cursor sits on the placeholder's first letter, which stays readable.
      const shown = empty ? String(it.placeholder ?? "Message") : layout.rows[cl].text;
      let used = 0;
      const under = [...draftSegmenter.segment(shown)].find(({ segment }) => {
        const at = used; used += m.markdownWidth(segment); return at === (empty ? 0 : cc);
      })?.segment ?? " ";
      const x = r.x + 1 + Math.min(cc, r.w - 2);
      text(buf, x, y, draftFit(under, r.x + r.w - x), empty ? p.color("dim") : p.color("text"), undefined, TextAttributes.INVERSE);
    }
    hit(r.x + 1, Math.max(1, r.w - 2), undefined, y, undefined, first + dy);
  }
  const bottom = r.y + 1 + rowsN;
  if (bottom < r.y + height) text(buf, r.x, bottom, "─".repeat(r.w), p.color(editing ? "accent" : "border"));
  const y = bottom + 1;
  if (y >= r.y + height) return height;
  let x = r.x + 1;
  const status = c.status();
  if (status) { const label = fit(status, Math.max(0, r.w - 1)); text(buf, x, y, label, p.color("dim")); x += width(label) + 1; }
  composerButtons(it).forEach((b, j) => {
    const sel = c.values[b.arg];
    const ctl = m.composerControls(it).find((x) => x.arg === b.arg);
    const label = b.send ? b.label : b.value !== undefined ? `[${b.on(c.values) ? "● " : ""}${b.label}]`
      : `${b.label}: ${ctl?.options?.find((o: Json) => o.value === sel)?.label ?? sel ?? ""} ▾`;
    if (x + width(label) > r.x + r.w) return;
    const on = selected && !editing && chipSel === j + 1;
    text(buf, x, y, label, b.on(c.values) || b.send ? p.color("control") : p.color("muted"), undefined, (on ? TextAttributes.INVERSE : 0) | (b.send ? TextAttributes.BOLD : 0));
    hit(x, width(label), j + 1, y);
    x += width(label) + 1;
  });
  const n = layout.rows.length;
  const hint = `${n} line${n === 1 ? "" : "s"} · ${it.submit === "C-Enter" ? "Ctrl-Enter send · Enter new line" : "Enter send · Alt-Enter new line"}`;
  if (!status && x + width(hint) < r.x + r.w) text(buf, r.x + r.w - width(hint), y, hint, p.color("dim"));
  return height;
}

const draftSegmenter = new Intl.Segmenter(undefined, { granularity: "grapheme" });
/** Draft clipping is only for impossibly narrow panes: never add an ellipsis or split a grapheme. */
function draftFit(s: string, width: number): string {
  let out = "", used = 0;
  for (const { segment } of draftSegmenter.segment(s)) {
    const w = m.markdownWidth(segment);
    if (used + w > width) break;
    out += segment; used += w;
  }
  return out;
}

// Current markers never replace a label's semantic style; selection is applied afterwards.
function labelStyle(p: Palette, item: Json, fallback: string | null): [RGBA, number] {
  let [fg, attr] = p.style(item.style ?? fallback);
  if (m.kind(item) === "header") { fg = p.color("heading"); attr = TextAttributes.BOLD; }
  return [fg, attr];
}

/** `hit(x, w, chip?, y?)` records a click target; `y` defaults to the row's first line (multi-line rows pass it). */
export function drawRow(a: App, buf: OptimizedBuffer, r: Rect, row: m.Row, selected: boolean, chipSel: number, hit: (x: number, w: number, chip?: number, y?: number, column?: number, visual?: number,foldToggle?:boolean,action?:number) => void, comp: [m.Composer, boolean] | null = null, skipLines = 0): number {
  const gutter = Math.min(r.w, currentGutter(row.item)), content = { ...r, x: r.x + gutter, w: r.w - gutter };
  const height = drawRowContent(a, buf, content, row, selected, chipSel,
    (x, w, ...rest) => hit(x === content.x ? r.x : x, x === content.x ? w + gutter : w, ...rest), comp, skipLines);
  if (gutter && r.h > 0) {
    const p = a.pal, bg = selected ? p.maybe("selection") ?? undefined : undefined;
    if (selected) buf.fillRect(r.x, r.y, gutter, Math.min(r.h, height), bg ?? p.bg);
    if (!skipLines) text(buf, r.x + Math.min(row.depth * 2, r.w - gutter), r.y,
      (row.item.current === true ? "* " : "  ").slice(0, gutter), p.color("accent"), bg,
      selected && !bg ? TextAttributes.INVERSE : TextAttributes.NONE);
  }
  return height;
}

function drawRowContent(a: App, buf: OptimizedBuffer, r: Rect, row: m.Row, selected: boolean, chipSel: number, hit: (x: number, w: number, chip?: number, y?: number, column?: number, visual?: number,foldToggle?:boolean,action?:number) => void, comp: [m.Composer, boolean] | null, skipLines: number): number {
  if (spinnerRequested(row.item)) {
    row = { ...row, item: spinnerLabels(row.item, a.spinner?.frame ?? 0) };
    if (a.spinner) buf = a.spinner.buffer(buf, true, r);
  }
  const p = a.pal;
  const it = row.item;
  if(typeof it._child_table_width==="number")r={...r,w:Math.min(r.w,it._child_table_width)};
  const k = m.kind(it);
  const indent = row.depth * 2;
  let x = r.x + indent;
  const end = r.x + r.w;
  if (k === "composer") return drawComposer(a, buf, r, it, selected, chipSel, comp, hit);
  if (k === "separator") { text(buf, r.x, r.y, "─".repeat(r.w), p.color("border")); return 1; }
  if (k === "message") {
    // A message from someone else (feature message): a heavy frame with its title, then the body. On a card
    // (feature card) the whole width takes the palette's `card`, one column stays clear each side, and the frame
    // is drawn only with `frame: true`.
    const [card, framed] = m.messageLook(it, FEATURES);
    const frame = p.color(it.style ?? "heading");
    const lines = messageLines(it, r.w - indent);
    const bg = card ? p.background("card") : undefined;
    const w = Math.max(0, r.w - indent - (card ? 2 : 0));
    const x0 = x + (card ? 1 : 0);
    lines.slice(skipLines, skipLines+r.h).forEach(({ spans, part }, j) => {
      if (bg) buf.fillRect(r.x, r.y + j, r.w, 1, bg);
      const y = r.y + j;
      if (part === "pad") return;
      if(part==="fold") {text(buf,x0,y,fit(spans[0][0],w),p.color("control"),bg);hit(r.x,r.w,undefined,y,undefined,undefined,true);return;}
      if (part === "top" || part === "bottom") {
        const label = part === "top" ? `┏━ ${spans[0][0]} ` : "┗";
        text(buf, x0, y, fit(label + "━".repeat(Math.max(0, w - width(label))), w), frame, bg,
          part === "top" ? TextAttributes.BOLD | (selected ? TextAttributes.INVERSE : 0) : 0);
      } else if (part === "title") {
        text(buf, x0, y, fit(spans[0][0], w), it.style ? p.color(it.style) : p.color("text"), bg, TextAttributes.BOLD | (selected ? TextAttributes.INVERSE : 0));
      } else {
        if (framed) text(buf, x0, y, fit("┃ ", w), frame, bg);
        drawMarkdownLine(buf, x0 + (framed ? 2 : 0), y, Math.max(0, w - (framed ? 2 : 0)), spans, p, [p.color("text"), TextAttributes.NONE], bg);
      }
    });
    hit(r.x, r.w);
    return Math.min(lines.length, Math.max(1, r.h));
  }
  if (k === "text" && it.format === "markdown") {
    // Formatted text (feature markdown): the shared layout, styled through the palette.
    const layout = textLayout(row, r.w);
    x = r.x + layout.indent + layout.marker;
    const lines = textLayouts.markdown(clean2(it.text), Math.max(1, layout.width));
    const f=folded(it,lines.length),base = p.style(it.style ?? null);
    const inverse = selected && !p.maybe("selection");
    lines.slice(skipLines, Math.min(f.count,skipLines+r.h)).forEach((l, j) => {
      if (selected) buf.fillRect(r.x, r.y + j, r.w, 1, p.maybe("selection") ?? p.bg);
      drawMarkdownLine(buf, x, r.y + j, Math.max(0, end - x), l, p, base, undefined, inverse,
        selected && !inverse ? p.maybe("selection_text") ?? undefined : undefined);
    });
    if (layout.marker) text(buf, r.x + layout.indent, r.y, row.expanded ? "▾ " : "▸ ", p.color("control"));
    if(f.label&&f.count<r.h){text(buf,x,r.y+f.count,fit(f.label,Math.max(0,end-x)),p.color("control"));hit(r.x,r.w,undefined,r.y+f.count,undefined,undefined,true);}
    hit(r.x, r.w);
    return Math.min(f.count+(f.label?1:0), Math.max(1, r.h));
  }
  if (k === "text" && it.wrap === true) {
    const layout = textLayout(row, r.w);
    x = r.x + layout.indent + layout.marker;
    const lines = wrapText(clean2(it.text), Math.max(1, layout.width));
    const f=folded(it,lines.length);
    const [fg, attr] = labelStyle(p, it, "muted");
    lines.slice(skipLines, Math.min(f.count,skipLines+r.h)).forEach((l, j) => {
      if (selected) buf.fillRect(r.x, r.y + j, r.w, 1, p.maybe("selection") ?? p.bg);
      const inverse = selected && !p.maybe("selection");
      text(buf, x, r.y + j, l, selected && !inverse ? p.maybe("selection_text") ?? fg : fg, undefined, inverse ? attr | TextAttributes.INVERSE : attr);
    });
    if (layout.marker) text(buf, r.x + layout.indent, r.y, row.expanded ? "▾ " : "▸ ", p.color("control"));
    if(f.label&&f.count<r.h){text(buf,x,r.y+f.count,fit(f.label,Math.max(0,end-x)),p.color("control"));hit(r.x,r.w,undefined,r.y+f.count,undefined,undefined,true);}
    hit(r.x, r.w);
    return Math.min(f.count+(f.label?1:0), Math.max(1, r.h));
  }
  if (k === "chips") {
    const layout=table.chipLayout(it,r.w,v=>iconText(a,v));
    layout.forEach((cell,j)=>{
      if(cell.y<skipLines||cell.y-skipLines>=r.h)return;
      const c=it.chips[j],on=selected&&j===chipSel&&c.disabled!==true;
      const bg=c.checked===true?p.color("accent"):c.checked===false?p.color("badge"):p.color("surface");
      const fg=c.disabled===true?p.color("dim"):c.style?p.style(c.style)[0]:c.checked===true?p.color("badge_text"):c.checked===false?p.color("muted"):p.color("control");
      const y=r.y+cell.y-skipLines;
      text(buf,r.x+cell.x,y,fit(clean(cell.label),cell.w),fg,bg,on?TextAttributes.INVERSE|TextAttributes.BOLD:TextAttributes.NONE);
      hit(r.x+cell.x,cell.w,j,y);
    });
    hit(r.x,r.w);
    return Math.min(r.h,Math.max(1,(layout.at(-1)?.y??0)+1-skipLines));
  }
  if(skipLines>0&&k==="text"&&typeof it.description==="string") {drawDescription(buf,r,it,r.y,r.x+indent+2,p);hit(r.x,r.w);return 1;}
  let [fg, attr] = labelStyle(p, it, it.disabled ? "dim" : k === "text" ? "muted" : null);
  let bg: RGBA | undefined;
  if (selected) {
    bg = p.maybe("selection") ?? undefined;
    if (bg) fg = p.maybe("selection_text") ?? fg; else attr |= TextAttributes.INVERSE;
  }
  if (selected) buf.fillRect(r.x, r.y, r.w, 1, bg ?? p.bg);
  let label = "";
  if (row.has_children && k !== "header") {
    if (k === "text") { text(buf, x, r.y, row.expanded ? "▾ " : "▸ ", p.color("control")); x += 2; }
    else label += row.expanded ? "▾ " : "▸ ";
  }
  if(k!=="text"&&k!=="header"&&!row.has_children) {
    if(row.depth>0)label+="  ";else if(k!=="toggle")label+=" ";
  }
  if (k === "toggle") label += it.checked ? "[x] " : "[ ] ";
  const icon = iconText(a, it.icon);
  if (icon) label += icon + " ";
  const textOffset = width(label) + (it.spinner === true ? 2 : 0);
  label += clean(it.text);
  if (k === "select") label += `: ${clean(it.options?.find((o: Json) => o.value === it.value)?.label ?? it.value)} ▾`;
  else if (Array.isArray(it.options)) label += " ▾";
  const badges: Json[] = Array.isArray(it.badges) ? it.badges : [];
  const detail = typeof it.detail === "string" ? clean(it.detail) : "";
  // The final badge is reserved first, matching the Rust renderer's declared-order priority.
  // Prefix badges may shrink; label/detail must never consume a reserved badge cell.
  const childTable=typeof it._child_table_width==="number";
  let right = end-(childTable?1:0);
  if(it.suffix_position==="after_text"&&!Array.isArray(it._table_actions)) {
    const actions=table.inlineActions(it).reduce((n,[,s])=>n+width(s)+3,0);
    const badgesWidth=badges.reduce((n,b)=>n+width(clean(b.text))+3,0);
    const textWidth=typeof it._column_extent==="number"?it._column_extent:width(clean(it.text));
    right=Math.min(right,x+textOffset+Math.max(textWidth,12)+1+actions+badgesWidth+(detail?width(detail)+1:0));
  }
  if(Array.isArray(it._table_actions)) {
    const left=Math.min(end-1,r.x+it._table_actions[0]),limit=Math.min(end-1,left+it._table_actions[1]);
    if(typeof it._table_action_header==="string")text(buf,left,r.y,fit(it._table_action_header,Math.max(0,limit-left)),fg,bg,attr);
    const actions=table.inlineActions(it);let cursor=left,shown=0;
    for(const [index,label] of actions) {
      const t=`[${label}]`,remaining=actions.length-shown-1,reserve=remaining?width(`+${remaining}`)+1:0;
      if(cursor+width(t)+reserve>limit)break;
      text(buf,cursor,r.y,t,p.color("control"),bg);
      hit(cursor,width(t),undefined,r.y,undefined,undefined,false,index);
      cursor+=width(t)+1;shown++;
    }
    if(shown<actions.length) {
      const t=`+${actions.length-shown}`;
      if(cursor+width(t)<=limit) {
        text(buf,cursor,r.y,t,p.color("control"),bg);
        hit(cursor,width(t),undefined,r.y,undefined,undefined,false,-1);
      }
    }
    right=Math.max(x,left-1);
  } else {
    for(const [index,label] of table.inlineActions(it).reverse()) {
      const t=`[${label}]`,w=width(t);if(right<x+w+12)break;
      right-=w;text(buf,right,r.y,t,p.color("control"),bg);
      hit(right,w,undefined,r.y,undefined,undefined,false,index);right--;
    }
  }
  let detailX:number|null=null;
  // Match Rust: reserve a fitting detail at the right edge before badges,
  // retaining one trailing cell and the row's content-prefix room.
  if(detail){right=Math.min(right,end-1);if(right>x+textOffset+width(detail)+2){right-=width(detail);detailX=right;right--;}}
  const placed: { badge: Json; text: string; x: number }[] = [];
  const keep = Math.min(width(label), 12) + 1;
  if(badges.some(b=>b.priority==="status")) {
    // Reserve explicit status before names and informational badges, retaining declared order.
    let remaining=Math.max(0,right-x);
    const icon=iconText(a,{name:"blocked",text:"!"}),fallback=width(icon)===1?icon:"!";
    const shown=new Map<number,string>();
    for(let i=badges.length-1;i>=0;i--) {
      const badge=badges[i];if(badge.priority!=="status"||remaining===0)continue;
      const full=` ${clean(badge.text)} `;
      const t=remaining>=width(full)+textOffset+Math.min(width(clean(it.text)),2)+1?full:fallback;
      shown.set(i,t);remaining=Math.max(0,remaining-width(t)-1);
    }
    for(let i=badges.length-1;i>=0;i--) {
      const badge=badges[i];if(badge.priority==="status")continue;
      const available=remaining-keep;if(available<3)break;
      const t=fit(` ${clean(badge.text)} `,available);
      shown.set(i,t);remaining=Math.max(0,remaining-width(t)-1);
    }
    for(let i=badges.length-1;i>=0;i--) {
      const t=shown.get(i);if(t===undefined)continue;
      right-=width(t);placed.push({badge:badges[i],text:t,x:right});right=Math.max(x,right-1);
    }
  } else for (const badge of [...badges].reverse()) {
    const available = right - x - (placed.length ? keep : 1);
    if (available < 3) break;
    const t = fit(` ${clean(badge.text)} `, available);
    right -= width(t); placed.push({badge,text:t,x:right}); right = Math.max(x,right-1);
  }
  const room = Math.max(0, right - x);
  text(buf, x, r.y, fit(label, room), fg, bg, attr);
  for(const [off,s,role] of it._cell_styles??[]) {
    const roomLeft=Math.max(0,room-textOffset-off);
    text(buf,x+textOffset+off,r.y,fit(s,roomLeft),selected&&bg?fg:p.style(role)[0],bg,attr);
  }
  for (const [off, cells, column] of it._cell_actions ?? []) {
    const w = Math.min(cells, Math.max(0, Math.min(room, end - x) - textOffset - off));
    if (w > 0) hit(x + textOffset + off, w, undefined, r.y, column);
  }
  hit(r.x, r.w);
  if(detailX!==null)text(buf,detailX,r.y,detail,p.style(it.detail_style??"dim")[0],bg);
  for (const {badge:b,text:t,x:at} of placed) {
    text(buf, at, r.y, t, p.color("badge_text"), b.style && b.style !== "dim" ? p.color(b.style) : p.color("badge"));
  }
  if (typeof it.description === "string" && it.description && r.h > 1) {
    drawDescription(buf, r, it, r.y + 1, r.x + indent + 2, p);
    return 2;
  }
  return 1;
}
