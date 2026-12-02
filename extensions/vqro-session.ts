// Identity-only Pi observer. Installer replaces this single sentinel with the approved profile.
// Never reads/writes prompts, session stores, runtime settings, credentials or the editor.
import fs from "node:fs";
import net from "node:net";
import { randomUUID } from "node:crypto";
import { performance } from "node:perf_hooks";

export const INSTALLED_PROFILE: Profile | null = /* VQRO_SESSION_PROFILE */ null;
export type Profile = { profile: string; profile_revision: number; activation_path: string };
const ATTEMPT_MS = 200;
const MAX_MARKER = 4096;
const MAX_PAYLOAD = 16 * 1024;
const MAX_REPLY = 32 * 1024;
const START = new Set(["startup", "reload", "new", "resume", "fork"]);
const SHUTDOWN = new Set(["quit", "reload", "new", "resume", "fork"]);
const text = (value: unknown, bytes: number): value is string => typeof value === "string" && value.length > 0 &&
  Buffer.byteLength(value, "utf8") <= bytes && !/[\u0000-\u001f\u007f]/u.test(value) &&
  Buffer.from(value, "utf8").toString("utf8") === value;

function configured(profile: Profile | null): profile is Profile {
  return !!profile && text(profile.profile, 128) && Number.isSafeInteger(profile.profile_revision) &&
    profile.profile_revision > 0 && text(profile.activation_path, 4096) && profile.activation_path.startsWith("/");
}

function context() {
  // No core discovery, fallback authentication or context/activation IO before these guards.
  if (process.platform === "win32" || process.env.VQRO_AGENT || process.env.VQRO_TIER1_LAUNCH) return;
  const endpoint = process.env.VQRO_SOCKET;
  const proof = process.env.VQRO_OBSERVATION_CONTEXT;
  if (text(endpoint, 4096) && text(proof, 4096)) return { endpoint, proof };
}

function artifactFact() {
  const raw = process.env.VQRO_TIER1_ARTIFACTS;
  if (!raw || Buffer.byteLength(raw) > 1024) return;
  try {
    const fact = JSON.parse(raw);
    if (fact?.v === 1 && text(fact.launch, 128) && typeof fact.bundle_sha256 === "string" &&
        /^[0-9a-f]{64}$/.test(fact.bundle_sha256)) {
      return { v: 1, launch: fact.launch, bundle_sha256: fact.bundle_sha256 };
    }
  } catch { /* Unverified/absent wrapper facts stay absent. */ }
}

export function nativePayload(profile: Profile, surface: "start" | "shutdown", event: any, ctx: any,
                              writer: { id: string; seq: number }) {
  const common = { v: 1, profile: profile.profile, profile_revision: profile.profile_revision, family: "pi", writer };
  const unknown = () => ({ ...common, event: "unknown", session: null, source: "invalid_native_payload", root: "unknown" });
  try {
    const reason = event?.reason;
    if (typeof reason !== "string" || !(surface === "start" ? START : SHUTDOWN).has(reason)) return unknown();
    const id = ctx?.sessionManager?.getSessionId();
    if (!text(id, 256)) return unknown();
    const session: any = { id };
    const file = ctx.sessionManager.getSessionFile();
    const cwd = ctx.cwd;
    if (file !== undefined && !text(file, 4096) || cwd !== undefined && !text(cwd, 4096)) return unknown();
    if (file !== undefined) session.file = file;
    if (cwd !== undefined) session.cwd = cwd;
    const kind = surface === "start" ? "start" : reason === "quit" ? "end" : "transition";
    // This is the owning native AgentSession root, never an OS foreground/root-process claim.
    const payload: any = { ...common, event: kind, session, source: reason, root: "native-root" };
    if (surface === "start" && ["new", "resume", "fork"].includes(reason) && event.previousSessionFile !== undefined) {
      if (!text(event.previousSessionFile, 4096)) return unknown();
      payload.previous = { file: event.previousSessionFile };
    }
    const artifacts = artifactFact();
    if (artifacts) payload.artifacts = artifacts;
    return Buffer.byteLength(JSON.stringify(payload), "utf8") <= MAX_PAYLOAD ? payload : unknown();
  } catch { return unknown(); }
}

// Bounded asynchronous read of the one owned marker; final symlinks/nonregular/public files reject.
function activation(profile: Profile, cancelled: () => boolean, ready: (enabled: boolean) => void) {
  const flags = fs.constants.O_RDONLY | fs.constants.O_NONBLOCK | fs.constants.O_NOFOLLOW;
  if (!fs.constants.O_NOFOLLOW || !fs.constants.O_NONBLOCK) return ready(false);
  fs.open(profile.activation_path, flags, (error, fd) => {
    if (error) return ready(false);
    const close = (enabled: boolean) => fs.close(fd, () => ready(enabled && !cancelled()));
    if (cancelled()) return close(false);
    fs.fstat(fd, (statError, info) => {
      if (statError || cancelled() || !info.isFile() || info.nlink !== 1 || info.size > MAX_MARKER ||
          (info.mode & 0o077) !== 0 || (process.getuid && info.uid !== process.getuid())) return close(false);
      const bytes = Buffer.alloc(MAX_MARKER + 1);
      fs.read(fd, bytes, 0, bytes.length, 0, (readError, count) => {
        let enabled = false;
        if (!readError && count === info.size && count <= MAX_MARKER && !cancelled()) {
          try {
            const marker = JSON.parse(bytes.subarray(0, count).toString("utf8"));
            enabled = marker?.v === 1 && marker.id === profile.profile && marker.revision === profile.profile_revision &&
              marker.family === "pi" && marker.integration === "identity-only" && marker.enabled === true &&
              text(marker.installed_asset_revision, 128);
          } catch { /* Removed, malformed or stale profiles are inert. */ }
        }
        close(enabled);
      });
    });
  });
}

// The observation hello ABI is deliberately positive; an ordinary/old-core hello is never sufficient.
function boundHello(result: any) {
  const binding = result?.observation;
  return Array.isArray(result?.provides) && result.provides.includes("ability/vqro.terminal-observation@1") &&
    binding?.verified === true && ["resource", "provider", "terminal_incarnation", "context_id", "epoch"]
    .every((field) => text(binding[field], 4096));
}

export function createObserver(profile: Profile | null = INSTALLED_PROFILE) {
  return (pi: any) => {
    let writer = "";
    let seq = 0;
    let cancel: (() => void) | undefined;
    const report = (surface: "start" | "shutdown", event: any, ctx: any) => {
      cancel?.(); // no queue/reconnect; cancelled/lost sequence positions remain visible as gaps
      cancel = undefined;
      const selected = context();
      if (!selected || !configured(profile)) return;
      let payload: any;
      try {
        if (!writer) writer = randomUUID();
        payload = nativePayload(profile, surface, event, ctx, { id: writer, seq: ++seq });
      } catch { return; }
      if (!payload) return;
      const began = performance.now();
      let finished = false;
      let socket: net.Socket | undefined;
      let buffer = "";
      let published = false;
      const finish = () => {
        if (finished) return;
        finished = true;
        clearTimeout(timer);
        socket?.destroy();
      };
      const timer = setTimeout(finish, ATTEMPT_MS);
      timer.unref();
      cancel = finish;
      activation(profile, () => finished || performance.now() - began >= ATTEMPT_MS, (enabled) => {
        if (!enabled || finished || performance.now() - began >= ATTEMPT_MS) return finish();
        try {
          socket = net.createConnection(selected.endpoint);
          socket.unref();
          socket.on("error", finish);
          socket.on("close", finish);
          socket.on("connect", () => {
            if (finished) return;
            socket!.write(JSON.stringify({ jsonrpc: "2.0", id: 1, method: "hello",
              params: { client: "vqro-session-pi", observation_context: selected.proof } }) + "\n");
          });
          socket.on("data", (chunk) => {
            buffer += chunk.toString("utf8");
            if (Buffer.byteLength(buffer) > MAX_REPLY) return finish();
            let index;
            while (!finished && (index = buffer.indexOf("\n")) >= 0) {
              const line = buffer.slice(0, index);
              buffer = buffer.slice(index + 1);
              let row;
              try { row = JSON.parse(line); } catch { return finish(); }
              if (row.id === 1 && !published) {
                if (row.error || !boundHello(row.result)) return finish();
                published = true;
                socket!.write(JSON.stringify({ jsonrpc: "2.0", id: 2, method: "terminal.observe", params: {
                  v: 1, stream: "vqro.session", packet_id: randomUUID(), payload } }) + "\n");
              } else if (row.id === 2) finish(); // ACK/refusal are both terminal; never resend
            }
          });
        } catch { finish(); }
      });
    };
    pi.on("session_start", (event: any, ctx: any) => { report("start", event, ctx); });
    pi.on("session_shutdown", (event: any, ctx: any) => { report("shutdown", event, ctx); });
  };
}

export default function observer(pi: any) { createObserver(INSTALLED_PROFILE)(pi); }
