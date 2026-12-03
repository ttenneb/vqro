// Pure Pi metadata batch planning. No connection, registration, clock/timer, queue, worker or config I/O.
// Reuse the measured legacy identity encoder unchanged; packaging must retain its exact module bytes/path.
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
