// Terminal views (profile `terminal`) through OpenTUI's EmbeddedTerminalRenderable (Ghostty VT): attach with
// backend history, feed `stream.data`, send typed bytes as ordered `stream.input`, follow pane size with
// `stream.resize`, and on a gap or close discard the emulator and reattach for a fresh repaint (core-protocol.md,
// Resources). A viewer never answers terminal queries: the emulator's `response` bytes are dropped.
import { EmbeddedTerminalRenderable, Renderable, type KeyEvent, type MouseEvent } from "@opentui/core";
import { intersect, type App, type Leaf, type Rect } from "./app";
import { commandLabel } from "./model";

const CHUNK = 64 * 1024;
const MAX_PASTE = 4 * 1024 * 1024;
const b64 = (bytes: Uint8Array) => Buffer.from(bytes).toString("base64");

interface Term {
  view: string;
  resource: string;
  r: EmbeddedTerminalRenderable;
  host: Renderable;
  stream: number | null;
  generation:number;
  resizing:boolean;
  resizeVersion:number;
  paintedVersion:number;
  paintedToken:string|null;
  inputBlocked:string|null;
  attaching: boolean;
  closed: string | null;
  retryAt: number;
  size: [number, number];
  /** Ordered input: each `stream.input` is answered before the next is sent. */
  queue: Promise<void>;
}

class TerminalViewport extends Renderable {}

export class Terminals {
  private terms = new Map<string, Term>();
  private byStream = new Map<number, Term>();
  private early = new Map<number, Uint8Array[]>();

  constructor(private app: App) {}

  /** One emulator per occurrence. Hiding preserves ordered streams; clipping never resizes the PTY. */
  layout(leaves: Leaf[], _overlay: boolean, preview = false,allowResize=true) {
    const a = this.app;
    const seen = new Set<string>();
    for (const leaf of leaves) {
      const shown = a.shownView(leaf.view) ?? leaf.view;
      const v = a.ws.entries.get(`view/${shown}`) ?? {};
      const rid = typeof v.resource === "string" ? v.resource : "";
      const key=a.keyOf(leaf),visible=leaf.clip?intersect(leaf.inner,leaf.clip):leaf.inner;
      seen.add(key);
      let t = this.terms.get(key);
      if (t && t.resource !== rid) { this.drop(t); t = undefined; }
      const assigned=leaf.inner.w>0&&leaf.inner.h>0;
      const cols=assigned?leaf.inner.w:t?.size[0]??1,rows=assigned?leaf.inner.h:t?.size[1]??1;
      if(cols>9999||rows>9999){if(t)t.host.visible=false;a.message="Cannot size terminal context — Resize body / Enlarge window";continue;}
      if (!t) {if(!assigned||visible.w<=0||visible.h<=0||preview)continue;t = this.create(key, rid, cols, rows);}
      t.host.position="absolute";t.host.left=visible.w>0?visible.x:0;t.host.top=visible.h>0?visible.y:0;t.host.width=Math.max(1,visible.w);t.host.height=Math.max(1,visible.h);
      t.host.visible=visible.w>0&&visible.h>0;
      t.r.position = "absolute";
      t.r.left=leaf.inner.x-visible.x;t.r.top=leaf.inner.y-visible.y;
      if(!preview&&allowResize&&assigned&&(t.size[0]!==cols||t.size[1]!==rows)) {
        t.size=[cols,rows];if(t.stream!==null)this.resize(t,cols,rows);
      }
      t.r.width=t.size[0];t.r.height=t.size[1];t.r.visible=true;
      const res = a.ws.resources.get(rid);
      const live = res?.state === "live" && res?.available !== false;
      if (t.host.visible && live && t.stream === null && !t.attaching && Date.now() >= t.retryAt) void this.attach(t);
    }
    for (const [key, t] of this.terms) if (!seen.has(key)) {
      const declared=a.declaredOccurrenceView(key),shown=declared?a.shownView(declared)??declared:null;
      if(shown&&a.ws.entries.get(`view/${shown}`)?.resource===t.resource)t.host.visible=false;
      else this.drop(t);
    }
  }

  private resize(t:Term,cols:number,rows:number) {
    const peer=this.app.peer,generation=t.generation,stream=t.stream,version=t.resizeVersion=(t.resizeVersion??0)+1;
    this.app.invalidateInput(`view:${t.view}`);t.resizing=true;t.inputBlocked=null;
    const current=()=>this.terms.get(t.view)===t&&t.generation===generation&&t.stream===stream&&this.app.peer===peer&&t.resizeVersion===version;
    return peer.call("stream.resize",{stream,cols,rows}).then((reply)=>{
      if(!current())return;t.resizing=false;
      if(reply?.outcome!=="dispatched")t.inputBlocked=`terminal resize refused or unconfirmed: ${String(reply?.outcome??"missing dispatch outcome")}`;
      if(t.inputBlocked)this.app.message=t.inputBlocked;this.app.redraw();
    }).catch((e:Error)=>{
      if(current()){t.resizing=false;t.inputBlocked=`terminal resize refused or unconfirmed: ${e.message}`;this.app.message=t.inputBlocked;this.app.redraw();}
    });
  }

  private create(view: string, resource: string, cols: number, rows: number): Term {
    const host=new TerminalViewport(this.app.renderer,{position:"absolute",width:cols,height:rows,overflow:"hidden",zIndex:1});
    this.app.renderer.root.add(host);
    const t = { view, resource,host, stream: null,generation:0,resizing:false,resizeVersion:0,paintedVersion:-1,paintedToken:null,inputBlocked:null, attaching: false, closed: null, retryAt: 0, size: [cols, rows], queue: Promise.resolve() } as unknown as Term;
    this.emulator(t);
    this.terms.set(view, t);
    return t;
  }

  /** A new emulator for this view: on creation and before every attach (a fresh repaint never continues an old
   *  parser state across streams). */
  private emulator(t: Term) {
    const a = this.app;t.paintedVersion=-1;t.paintedToken=null;
    if (t.r) { t.host.remove(t.r); t.r.destroyRecursively?.(); }
    const [cols, rows] = t.size;
    t.r = new EmbeddedTerminalRenderable(a.renderer, { cols, rows, width: cols, height: rows, position: "absolute", maxScrollback: 5000, transparentBackground: true, zIndex: 1 });
    t.r.onData = (data, source) => { if (source === "input") this.send(t, data,false); };  // never answer queries as a viewer
    t.r.onScreenChange = () => {if(t.host.visible)a.redraw();};
    // Keys reach programs through the client (the prefix comes first), never through OpenTUI focus.
    t.r.focus = () => {};
    t.host.add(t.r);
  }

  private drop(t: Term) {
    t.generation++;
    if (t.stream !== null) { this.app.peer.tell("stream.close", { stream: t.stream }); this.byStream.delete(t.stream); }
    this.app.renderer.root.remove(t.host);
    t.host.destroyRecursively?.();
    this.terms.delete(t.view);this.app.forgetInput(t.view);
  }

  private async attach(t: Term) {
    const a = this.app,peer=a.peer,generation=t.generation,[cols,rows]=t.size;
    t.attaching = true;
    this.emulator(t);
    try {
      const reply = await peer.call("resource.attach", { resource: t.resource, cols, rows, history: 2000 });
      if (this.terms.get(t.view)!==t||t.generation!==generation||a.peer!==peer) {peer.tell("stream.close", { stream: reply.stream }); return; }
      t.stream = reply.stream;
      t.closed = null;t.inputBlocked=null;t.resizing=false;
      this.byStream.set(reply.stream, t);
      for (const chunk of this.early.get(reply.stream) ?? []) t.r.write(chunk);
      this.early.delete(reply.stream);
      // Layout may have changed while attach had no stream to resize. Its old dimensions cannot qualify
      // the current assignment: use the normal dispatched + painted resize fence, without replaying input.
      if(t.size[0]!==cols||t.size[1]!==rows)void this.resize(t,t.size[0],t.size[1]);
    } catch (e) {
      if(t.generation!==generation||a.peer!==peer)return;
      t.closed = (e as Error).message;
      t.retryAt = Date.now() + 1000;
      setTimeout(() => {if(t.host.visible)a.redraw();}, 1050);
    } finally {
      if(t.generation===generation&&a.peer===peer){t.attaching = false;a.redraw();}
    }
  }

  /** The connection ended: its streams are gone; emulators reattach (fresh repaint) once the core is back. */
  reset() {
    this.byStream.clear();
    this.early.clear();
    for (const t of this.terms.values()) {t.generation++; t.stream = null;t.resizing=false; t.attaching = false; t.closed = "core disconnected"; t.retryAt = Date.now() + 1000; }
  }

  onStream(method: string, params: any) {
    const sid = params.stream;
    const t = this.byStream.get(sid);
    if (method === "stream.data") {
      const bytes = new Uint8Array(Buffer.from(String(params.data ?? ""), "base64"));
      if (t) t.r.write(bytes);
      else if ([...this.terms.values()].some((x) => x.attaching)) {  // output can race the attach reply
        const list = this.early.get(sid) ?? [];
        if (list.reduce((n, c) => n + c.length, 0) + bytes.length <= 256 * 1024) { list.push(bytes); this.early.set(sid, list); }
        else { this.early.delete(sid); this.app.peer.tell("stream.close", { stream: sid }); }
      } else this.app.peer.tell("stream.close", { stream: sid });
    } else if (method === "stream.closed" || method === "stream.gap") {
      this.early.delete(sid);
      if (method === "stream.gap") this.app.peer.tell("stream.close", { stream: sid });
      if (t) {
        this.byStream.delete(sid);
        t.generation++;t.stream = null;
        t.closed = params.reason?.reason ?? params.reason ?? "closed";
        t.retryAt = Date.now() + 1000;
        setTimeout(() => {if(t.host.visible)this.app.redraw();}, 1050);
      }
    } else if (method === "stream.error") {
      if(t)t.inputBlocked=params.error?.message??"stream rejected";
      this.app.message = `stream input rejected (not replayed): ${params.error?.message ?? "error"}`;
    }
    if(method!=="stream.data"||!t||t.host.visible)this.app.redraw();
  }

  onResource(id: string, available: boolean, live: boolean, restored: boolean) {
    for (const t of this.terms.values()) {
      if (t.resource !== id) continue;
      if (!available && t.stream !== null) {
        this.app.peer.tell("stream.close", { stream: t.stream });
        this.byStream.delete(t.stream);
        t.generation++;t.stream = null; t.closed = "resource unavailable"; t.retryAt = Date.now() + 1000;
      } else if (available && live && restored) t.retryAt = Date.now();
    }
  }

  private send(t: Term, data: Uint8Array,allowReveal=true) {
    if (t.stream === null || !data.length) return;
    const leaf=this.app.leaves.find(l=>this.app.keyOf(l)===t.view);
    if(!leaf||!this.app.guardInput(leaf,false,allowReveal))return;
    const stream = t.stream,generation=t.generation,peer=this.app.peer,token=this.app.admissionToken(leaf);
    t.queue = t.queue.then(async () => {
      for (let at = 0; at < data.length; at += CHUNK) {
        const chunk = data.subarray(at, at + CHUNK);
        for (let tries = 0; ; tries++) {
          const current=this.app.leaves.find(l=>this.app.keyOf(l)===t.view);
          if(t.generation!==generation||t.stream!==stream||this.app.peer!==peer||this.terms.get(t.view)!==t||!current||this.app.admissionToken(current)!==token||!this.app.guardInput(current,false,false)) {
            this.app.message=`input stopped after ${at} of ${data.length} bytes: context or connection changed; nothing replayed`;this.app.redraw();return;
          }
          try { await peer.call("stream.input", { stream, data: b64(chunk) }, 30_000); break; }
          catch (e: any) {
            if (e?.kind === "overloaded" && tries < 300) { await Bun.sleep(100); continue; }  // refused, no effect: offer again
            this.app.message = `input stopped after ${at} of ${data.length} bytes: ${e?.message ?? e}; nothing resent`;
            this.app.redraw();
            return;
          }
        }
      }
    });
  }

  /** CliRenderer emits frame only after a successful native scene presentation. This is client paint evidence,
   * not an acknowledgement that the remote program has processed a dispatched resize. */
  painted() {
    let changed=false;
    for(const t of this.terms.values()) {
      const leaf=this.app.leaves.find(leaf=>this.app.keyOf(leaf)===t.view);
      if(!leaf||!t.host.visible||t.attaching||t.resizing||t.inputBlocked||t.stream===null||t.r.width!==t.size[0]||t.r.height!==t.size[1])continue;
      const token=this.app.inputToken(leaf);if(leaf.paintToken!==token)continue;
      if(t.paintedVersion!==t.resizeVersion||t.paintedToken!==token){t.paintedVersion=t.resizeVersion;t.paintedToken=token;changed=true;}
    }
    if(changed)this.app.redraw();
  }

  inputStatus(view:string):string|null {
    const t=this.terms.get(view);if(!t)return null;
    if(t.inputBlocked)return t.inputBlocked;
    if(t.resizing)return "terminal resize pending";
    const leaf=this.app.leaves.find(leaf=>this.app.keyOf(leaf)===view);
    if(t.resizeVersion!==undefined&&(!leaf||t.paintedVersion!==t.resizeVersion||t.paintedToken!==this.app.inputToken(leaf)))return "waiting for current terminal client paint";
    return null;
  }

  inputReady(view:string,logical:Rect):boolean {
    const t=this.terms.get(view),leaf=this.app.leaves.find(leaf=>this.app.keyOf(leaf)===view);
    const painted=t?.resizeVersion===undefined||!!leaf&&t.paintedVersion===t.resizeVersion&&t.paintedToken===this.app.inputToken(leaf);
    return !!t&&painted&&t.stream!==null&&!t.attaching&&!t.resizing&&!t.inputBlocked&&t.size[0]===logical.w&&t.size[1]===logical.h&&t.r.getScroll().offset===0;
  }

  key(view: string, k: KeyEvent) {
    const t = this.terms.get(view);
    if (t) this.send(t, t.r.encodeKey(k));  // the child's current keyboard mode (kitty, modifyOtherKeys)
  }

  paste(view: string, bytes: Uint8Array) {
    const t = this.terms.get(view);
    if (!t) return;
    const wrapped = t.r.encodePaste(bytes);
    if (wrapped.length > MAX_PASTE) { this.app.message = `paste of ${wrapped.length} bytes refused (limit 4 MiB); nothing sent`; this.app.redraw(); return; }
    this.send(t, wrapped,false);
  }

  /** Offer a mouse event to the program: encoded in its mouse mode when it asked for the mouse (returns true);
   *  without that, the wheel scrolls the emulator's scrollback and clicks are the client's. */
  mouse(view: string, e: MouseEvent): boolean {
    const t = this.terms.get(view);
    const action = ({ down: "press", up: "release", move: "motion", drag: "motion", scroll: "press" } as Record<string, string>)[e.type];
    if (!t || !action) return false;
    const offset=t.r.getScroll().offset;
    (t.r as any).forwardMouse(e, action);  // OpenTUI's own encoder; it needs the event in screen coordinates
    if(t.r.getScroll().offset!==offset){this.app.invalidateInput(`view:${view}`);this.app.redraw();}
    return e.defaultPrevented;
  }

  title(view: string, fallback: string, originalView = view, preferTitle = false): string {
    const a = this.app;
    const t = this.terms.get(view);
    const v = a.ws.entries.get(`view/${a.shownView(originalView) ?? originalView}`) ?? {};
    const r = a.ws.resources.get(v.resource);
    const name = preferTitle?fallback:v.title ?? r?.name ?? (r ? commandLabel(r) : fallback);
    const state = !r ? " (gone)" : r.available === false ? " (unavailable)" : r.state === "finished" ? " (finished)" : t?.closed ? ` (${t.closed}; reattaching)` : "";
    return `${name}${state}`;
  }
}
