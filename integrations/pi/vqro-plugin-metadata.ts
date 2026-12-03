// Pure Pi metadata batch planning. No connection, registration, clock/timer, queue, worker or config I/O.
// Reuse the measured legacy identity encoder unchanged; packaging must retain its exact module bytes/path.
import net from "node:net";
import {randomUUID} from "node:crypto";
import {performance} from "node:perf_hooks";
import {nativePayload} from "../../extensions/vqro-session.ts";
import {stateForEvent} from "./vqro-plugin.ts";
import type {PackageBinding} from "./vqro-plugin.ts";

export type Publication = Readonly<{stream: "agent-session" | "agent-state"; payload: any}>;
export type MetadataFeatures = Readonly<{identity_restore: boolean; state: boolean}>;

/** Fixed per-callback cursor, NOT a background queue. Both lanes share the caller's ORIGINAL start. */
export function boundedBatch(publications: readonly Publication[], started: number) {
  if (publications.length > 2 || !Number.isFinite(started) || started < 0 || !Number.isFinite(started+200)) {
    throw new Error("invalid_metadata_batch");
  }
  const deadline = started+200;
  const pending = publications.slice(); // later state plans cannot append/cancel work in this batch
  let index = 0, last = started, closed = false;
  return Object.freeze({
    deadline,
    next(now: number): Publication | undefined {
      if (closed || !Number.isFinite(now) || now < last || now >= deadline) {closed = true; return undefined;}
      last = now;
      return pending[index++];
    },
  });
}
const STATE_EVENTS = new Set(["session_start", "agent_start", "agent_settled", "ui_prompt_start", "ui_prompt_end"]);
const text = (value: unknown, max: number): value is string => typeof value === "string" && value.length > 0 &&
  Buffer.byteLength(value, "utf8") <= max && !/\p{Cc}/u.test(value) && Buffer.from(value, "utf8").toString("utf8") === value;
type Scope = {id: string; seq: number};
const writer = (scope: Scope) => Number.isSafeInteger(scope.seq + 1) ?
  {id: scope.id, seq: ++scope.seq, ordering: "unreported"} : undefined;

/**
 * One native factory owns these two distinct producer scopes. They are NOT OS/runtime identities.
 * A caller services each fixed at-most-two batch under ONE existing 200ms absolute deadline:
 * identity/shutdown first, state only with remaining budget. No per-lane deadline/retry is created here.
 * Flags request producer work only; current feature admission remains the consumer's responsibility.
 */
export class PiMetadataScopes {
  private identity: Scope;
  private state: Scope;
  private nativeVersion: string | null;
  private profile: {profile: string; profile_revision: number; activation_path: string};

  // Native entry supplies the public host SDK VERSION value, NEVER the installed tuple or a file/probe.
  // This inert planner does not import/resolve an SDK or assume the host binding has been qualified.
  constructor(binding: PackageBinding, identityId: string, stateId: string, nativeVersion: unknown = null) {
    if (!text(identityId, 128) || !text(stateId, 128) || identityId === stateId ||
        !text(binding.profile, 64) || !Number.isSafeInteger(binding.profile_revision) || binding.profile_revision <= 0) {
      throw new Error("invalid_metadata_scope");
    }
    this.identity = {id: identityId, seq: 0};
    this.state = {id: stateId, seq: 0};
    this.nativeVersion = text(nativeVersion, 128) && nativeVersion !== "0.0.0" ? nativeVersion : null;
    this.profile = {profile: binding.profile, profile_revision: binding.profile_revision, activation_path: ""};
  }

  plan(eventName: string, event: any, ctx: any, features: MetadataFeatures): Publication[] {
    const identity = features.identity_restore === true && (eventName === "session_start" || eventName === "session_shutdown");
    const state = features.state === true && STATE_EVENTS.has(eventName);
    if (!identity && !state) return []; // NotApplicable touches no native context and consumes no sequence
    let mode = "unknown";
    try {const actual = ctx.mode; if (["tui", "rpc", "print"].includes(actual)) mode = actual;} catch { /* no echo/inference */ }
    // Cache ONE actual mode read for both lanes, preserving the real native getters' receiver otherwise.
    const native = {mode, get cwd() {return ctx.cwd;}, get sessionManager() {return ctx.sessionManager;}};
    const result: Publication[] = [];
    if (identity) {
      const scope = writer(this.identity);
      if (scope) {
        let payload = {...nativePayload(this.profile,
          eventName === "session_start" ? "start" : "shutdown", event, native, scope), native_version: this.nativeVersion};
        // The retained encoder bounded its old shape; the NEW complete shape must fit too.
        if (Buffer.byteLength(JSON.stringify(payload), "utf8") > 16 * 1024) payload = {
          v: 1, profile: this.profile.profile, profile_revision: this.profile.profile_revision, family: "pi",
          writer: scope, native_mode: mode, native_version: this.nativeVersion,
          event: "unknown", session: null, root: "unknown", source: "native_payload_too_large",
        };
        result.push({stream: "agent-session", payload});
      }
    }
    if (state) {
      const scope = writer(this.state);
      if (scope) {
        let session = null;
        try {const id = ctx.sessionManager.getSessionId(); if (text(id, 256)) session = {id};} catch { /* affected state lane only */ }
        const status = session ? stateForEvent(eventName, ctx) ?? "unknown" : "unknown";
        result.push({stream: "agent-state", payload: {
          v: 1, profile: this.profile.profile, profile_revision: this.profile.profile_revision, family: "pi",
          writer: scope, native_mode: mode, native_version: this.nativeVersion,
          event: eventName, state: status, coverage: "partial",
          session, root: session ? "native-root" : "unknown",
          ...(session ? {} : {source: "missing_native_identity"}),
        }});
      }
    }
    return result;
  }
}

export type ObservationContext = Readonly<{endpoint: string; proof: string}>;
type Attempt = {stop: () => void};
type WireDependencies = {connect?: (endpoint: string) => net.Socket; now?: () => number; packetId?: () => string};
const verifiedHello = (result: any) => Array.isArray(result?.provides) &&
  result.provides.includes("ability/vqro.terminal-observation@1") && result?.observation?.verified === true &&
  ["resource", "provider", "terminal_incarnation", "context_id", "epoch"].every(key => text(result.observation[key], 4096));
const idleSocket = (socket: net.Socket) => !socket.destroyed && !socket.connecting && socket.writable &&
  !socket.writableEnded && !socket.readableEnded && socket.writableLength === 0 && !socket.writableNeedDrain;

/** Bounded observation-only transport adapted from the retained legacy observer, not an activation owner.
 * Scheduling is NOT publication/qualification/authority. Callers supply already-selected context/data.
 * No environment discovery, filesystem, worker, retry or background state queue is provided here.
 */
export class PiMetadataWire {
  private identity?: Attempt;
  private state?: Attempt;
  private retained?: {socket: net.Socket; context: ObservationContext};
  private connect: (endpoint: string) => net.Socket;
  private now: () => number;
  private packetId: () => string;
  constructor(dependencies: WireDependencies = {}) {
    this.connect = dependencies.connect ?? (endpoint => net.createConnection(endpoint));
    this.now = dependencies.now ?? (() => performance.now());
    this.packetId = dependencies.packetId ?? randomUUID;
  }

  close() {
    this.state?.stop();
    this.identity?.stop();
    this.discard();
  }
  private discard() {const old = this.retained; this.retained = undefined; old?.socket.destroy();}

  publish(publications: readonly Publication[], context: ObservationContext | null, started: number, shutdown = false) {
    let selected: ObservationContext;
    let batch: ReturnType<typeof boundedBatch>;
    const frames = new Map<Publication, string>();
    try {
      if (!context || !text(context.endpoint, 4096) || !text(context.proof, 4096)) {
        if (shutdown) this.close();
        return;
      }
      selected = {endpoint: context.endpoint, proof: context.proof};
      if (publications.length > 2 || publications.some(p => !["agent-session", "agent-state"].includes(p.stream)) ||
          new Set(publications.map(p => p.stream)).size !== publications.length) {if (shutdown) this.close(); return;}
      const ordered = [...publications].sort((a, b) => a.stream === b.stream ? 0 : a.stream === "agent-session" ? -1 : 1);
      batch = boundedBatch(ordered, started);
      if (this.now() >= batch.deadline) {if (shutdown) this.close(); return;}
      for (const publication of ordered) {
        const payload = JSON.stringify(publication.payload), packet = this.packetId();
        if (!payload || Buffer.byteLength(payload, "utf8") > 16 * 1024 || !text(packet, 128)) {if (shutdown) this.close(); return;}
        frames.set(publication, JSON.stringify({jsonrpc: "2.0", id: shutdown ? 3 : 2, method: "terminal.observe",
          params: {v: 1, stream: publication.stream, packet_id: packet, payload: JSON.parse(payload)}}) + "\n");
      }
    } catch {if (shutdown) this.close(); return;}
    const first = batch.next(this.now());
    if (shutdown) {
      this.state?.stop(); // only state work; never a state-owned cancellation of identity
      this.identity?.stop();
      const old = this.retained;
      this.retained = undefined;
      if (!old) return; // NEVER connect/hello/create a timer on shutdown
      try {
        if (!first || first.stream !== "agent-session" || old.context.endpoint !== selected.endpoint ||
            old.context.proof !== selected.proof || !idleSocket(old.socket) || this.now() >= batch.deadline) {old.socket.destroy(); return;}
        if (old.socket.write(frames.get(first)!) && old.socket.writableLength === 0 && !old.socket.writableNeedDrain) old.socket.end();
        else old.socket.destroy(); // even below-high-water pending writes are gaps, not a queue
      } catch {old.socket.destroy();}
      return;
    }
    if (!first) return;
    if (first.stream === "agent-session") {
      this.state?.stop();
      this.identity?.stop(); // native lifecycle replacement, never state cancellation
      this.discard();
      this.attempt("identity", frames.get(first)!, selected, batch.deadline, true, acknowledged => {
        if (!acknowledged) return;
        const second = batch.next(this.now());
        if (second?.stream === "agent-state" && !this.identity) {
          this.state?.stop();
          this.attempt("state", frames.get(second)!, selected, batch.deadline, false);
        }
      });
    } else if (!this.identity) {
      this.state?.stop();
      this.attempt("state", frames.get(first)!, selected, batch.deadline, false);
    } // state arriving during identity is dropped, never queued or allowed to cancel identity
  }

  private attempt(lane: "identity" | "state", frame: string, selected: ObservationContext, deadline: number,
                  retain: boolean, done: (acknowledged: boolean) => void = () => {}) {
    let socket: net.Socket | undefined, timer: ReturnType<typeof setTimeout> | undefined;
    let finished = false, buffer = "", published = false;
    const handle: Attempt = {stop: () => finish()};
    const finish = (acknowledged = false) => {
      if (finished) return;
      finished = true;
      if (timer) clearTimeout(timer);
      if (this[lane] === handle) this[lane] = undefined;
      const keep = acknowledged && retain && socket && idleSocket(socket);
      if (keep && socket) this.retained = {socket, context: selected};
      else socket?.destroy();
      done(retain ? !!keep : acknowledged);
    };
    const drop = () => {
      if (this.retained?.socket === socket) this.retained = undefined;
      socket?.destroy(); finish();
    };
    this[lane] = handle; // installed BEFORE any synchronous connector/timer failure
    try {
      const remaining = deadline - this.now();
      if (!Number.isFinite(remaining) || remaining <= 0) return finish();
      timer = setTimeout(() => finish(), remaining); timer.unref();
      if (this.now() >= deadline) return finish();
      socket = this.connect(selected.endpoint); socket.unref();
      socket.on("error", drop); socket.on("close", drop);
      socket.on("connect", () => {
        if (finished) return;
        if (this.now() >= deadline) return finish();
        try {socket!.write(JSON.stringify({jsonrpc: "2.0", id: 1, method: "hello",
          params: {client: "vqro-plugin-pi", observation_context: selected.proof}}) + "\n");}
        catch {drop();}
      });
      socket.on("data", chunk => {
        if (finished) return; // late/shutdown replies never create a lifecycle claim/retry
        if (this.now() >= deadline) return finish();
        buffer += chunk.toString("utf8");
        if (Buffer.byteLength(buffer, "utf8") > 32 * 1024) return drop();
        let index;
        while (!finished && !socket!.destroyed && (index = buffer.indexOf("\n")) >= 0) {
          if (this.now() >= deadline) return finish();
          const line = buffer.slice(0, index); buffer = buffer.slice(index + 1);
          let row; try {row = JSON.parse(line);} catch {return drop();}
          if (!row || typeof row !== "object" || Array.isArray(row)) return drop();
          if (this.now() >= deadline) return finish();
          if (row.id === 1 && !published) {
            if (row.error || !verifiedHello(row.result)) return finish();
            published = true;
            if (this.now() >= deadline) return finish();
            try {socket!.write(frame);} catch {return drop();}
          } else if (row.id === 2 && published) {
            const ack = row.result;
            finish(!row.error && ack?.outcome === "observed" && Number.isSafeInteger(ack.seq) && ack.seq > 0);
          }
        }
      });
    } catch {finish();}
  }
}
