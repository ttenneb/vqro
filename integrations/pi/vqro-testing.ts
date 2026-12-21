// Cooperative setup evidence, not a veto on prose or a native lifecycle policy.
// No provider requests, inbox calls, automatic continuation or command replay.
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const KEY = "vqro-testing";
const RPC_RULE_NOTICE = "NOT VERIFIED: rule not active for vqro-launched Pi agents yet";
const GUIDANCE = "When providing evidence, include receipts with their actual verdicts and coverage gaps; never label missing, failed or stale evidence a pass. Performance is recommended only for hot paths and never blocks. This cooperative guard cannot prevent prose claims of done.";
const UNIT_STATES = new Set(["pass", "fail", "error", "unverified", "missing", "stale", "pending"]);
const INTEGRATION_STATES = new Set(["pass", "fail", "skipped", "unverified", "missing", "pending", "stale"]);

type RunEvidence = { run_id?: string; started_at?: string | null; elapsed_ms?: number | null;
  tested_at?: string; tested_setup_id?: string; tested_generation?: number; carried_across_restart?: boolean };
type Status = {
  setup_id: string; generation: number; require_unit: boolean; finish_ok: boolean;
  policy_state?: "on" | "off" | "unknown";
  instance: { socket: string | null; state_dir: string | null; extensions_dir: string; epoch: string | null };
  coverage_gaps: string[];
  coverage_gaps_total?: string[] | null; // Absent in older checker responses: unknown, not zero.
  invalidation?: { reason: string; changed_keys: string[]; changed_fields?: string[] };
  epoch_transition?: { from: string; to: string; reason: string } | null;
  unit: RunEvidence & { state: string; receipt: string | null; verdict: unknown; current?: boolean; exception: null | {
    reason: string; setup_id: string; generation: number; accepted_by: string;
  } };
  integration: RunEvidence & { state: string; receipt: string | null; skip_reason: string | null; current?: boolean };
  performance: { recommended: boolean; why: string; state: string };
  not_verified_reasons: string[];
};
type ExpectedSetup = Pick<Status, "setup_id" | "generation" | "instance">;
type UnitAdmission = { outcome: "adopted" | "superseded" } | void;
type Result = { code: number | null; stdout: string; stderr: string };
type Dependencies = {
  status: (timeoutMs?: number, signal?: AbortSignal) => Promise<unknown>;
  unit: (signal?: AbortSignal, expected?: ExpectedSetup) => Promise<UnitAdmission>;
  stderr?: (message: string) => void;
};

type Policy = Pick<Status, "require_unit" | "policy_state" | "not_verified_reasons">;

function policyEnvelope(value: any): Policy | undefined {
  if (!value || typeof value.require_unit !== "boolean" || !Array.isArray(value.not_verified_reasons) ||
      !value.not_verified_reasons.every((reason: unknown) => typeof reason === "string") ||
      value.policy_state !== undefined && (!["on", "off", "unknown"].includes(value.policy_state) ||
        value.policy_state === "on" && !value.require_unit || value.policy_state === "off" && value.require_unit)) return;
  return { require_unit: value.require_unit, policy_state: value.policy_state, not_verified_reasons: value.not_verified_reasons };
}

function isErrorStatus(value: any): boolean {
  const exact = (object: any, keys: string[]) => object !== null && typeof object === "object" && !Array.isArray(object) &&
    Object.keys(object).length === keys.length && keys.every(key => Object.hasOwn(object, key));
  const totalKeys = value && Object.hasOwn(value, 'coverage_gaps_total') ? ['coverage_gaps_total'] : [];
  if (!exact(value, ["kind", "version", "setup_id", "generation", "require_unit", "policy_state", "unit", "integration",
      "performance", "finish_ok", "not_verified_reasons", "coverage_gaps", "instance", "error", ...totalKeys]) ||
      totalKeys.length > 0 && value.coverage_gaps_total !== null ||
      value.kind !== "vqro.setup-status-error" || value.version !== 1 || value.setup_id !== null || value.generation !== 0 ||
      value.instance !== null || value.finish_ok !== false || typeof value.error !== "string" || !value.error.trim() ||
      [...value.error].length > 300 || !Array.isArray(value.coverage_gaps) || value.coverage_gaps.length !== 0 ||
      !["on", "off", "unknown"].includes(value.policy_state) || !policyEnvelope(value) ||
      value.require_unit !== (value.policy_state === "on")) return false;
  const reasons = JSON.stringify(value.not_verified_reasons);
  return (reasons === JSON.stringify([value.error]) || reasons === JSON.stringify([RPC_RULE_NOTICE, value.error])) &&
    exact(value.unit, ["state", "receipt", "verdict", "exception"]) && value.unit.state === "error" &&
    value.unit.receipt === null && value.unit.verdict === null && value.unit.exception === null &&
    exact(value.integration, ["state", "receipt", "skip_reason"]) && value.integration.state === "unverified" &&
    value.integration.receipt === null && value.integration.skip_reason === null &&
    exact(value.performance, ["state", "recommended", "why"]) && value.performance.state === "unverified" &&
    value.performance.recommended === true && value.performance.why === "checker unavailable";
}

function policyState(status?: Policy): "ON" | "OFF" | "UNKNOWN" {
  if (!status || status.policy_state === "unknown" || status.not_verified_reasons.some(reason => reason.startsWith("require_unit setting is not boolean"))) return "UNKNOWN";
  return status.require_unit ? "ON" : "OFF";
}

function policyRule(status?: Policy): string {
  const conditional = "Follow the CURRENT authoritative testing policy at every step of a vqro setup change. This applies only to changes to the selected vqro installation, settings or extensions. Research and project commits that do not change the vqro setup are excluded. This sampled policy label does not survive a policy change: later vqro-testing-policy context supersedes it. Only while current policy is ON is the finish step mandatory; OFF makes evidence recommended, and unknown policy must never be inferred OFF. ";
  if (policyState(status) === "ON") {
    return conditional + "Current setup policy ON: vqro_setup_finish is required before reporting a setup change finished. Stale/NOT VERIFIED receipts do not soften this duty. Attach current Unit evidence or request a human-accepted exception, plus Integration evidence or an explicit skip reason. " + GUIDANCE;
  }
  const state = policyState(status) === "OFF" ? "OFF" : "UNKNOWN/UNAVAILABLE";
  return conditional + `Current setup policy ${state}: Unit and Integration evidence are recommended, not unconditionally required by this sample. You may use vqro_setup_finish to inspect evidence. Recommended reporting: attach available receipts or explain why checks were skipped/unavailable; refresh unknown policy before claiming verified completion. ` + GUIDANCE;
}

function parseStatus(value: any): Status {
  if (value?.setup_id === null) throw new Error("setup identity is unknown: NOT VERIFIED");
  if (!value || typeof value.setup_id !== "string" || !/^[a-f0-9]{64}$/.test(value.setup_id) || !Number.isSafeInteger(value.generation) || value.generation < 0 ||
      typeof value.require_unit !== "boolean" || typeof value.finish_ok !== "boolean" ||
      !UNIT_STATES.has(value.unit?.state) || !INTEGRATION_STATES.has(value.integration?.state) ||
      !Array.isArray(value.not_verified_reasons) || !value.not_verified_reasons.every((v: unknown) => typeof v === "string") ||
      typeof value.performance?.recommended !== "boolean" || typeof value.performance?.why !== "string") {
    throw new Error("invalid test.setup.status response");
  }
  if (value.policy_state !== undefined && (!["on", "off", "unknown"].includes(value.policy_state) ||
      value.policy_state === "on" && !value.require_unit || value.policy_state === "off" && value.require_unit)) throw new Error("invalid policy state");
  const instance = value.instance;
  if (!instance || typeof instance !== "object" || !instance.extensions_dir || typeof instance.extensions_dir !== "string" ||
      ![instance.socket, instance.state_dir, instance.epoch].every(item => item === null || typeof item === "string") ||
      !Array.isArray(value.coverage_gaps) || !value.coverage_gaps.every((item: unknown) => typeof item === "string")) {
    throw new Error("invalid setup instance or coverage gaps");
  }
  if (value.coverage_gaps_total !== undefined && value.coverage_gaps_total !== null &&
      (!Array.isArray(value.coverage_gaps_total) || !value.coverage_gaps_total.every((item: unknown) => typeof item === 'string'))) {
    throw new Error('invalid installed coverage gaps total');
  }
  for (const receipt of [value.unit.receipt, value.integration.receipt]) {
    if (receipt !== null && (typeof receipt !== "string" || !receipt)) throw new Error("invalid receipt reference");
  }
  if (value.integration.skip_reason !== null && typeof value.integration.skip_reason !== "string") throw new Error("invalid skip reason");
  const exception = value.unit.exception;
  if (exception !== null && (!exception || !exception.reason?.trim() || exception.setup_id !== value.setup_id ||
      exception.generation !== value.generation || typeof exception.accepted_by !== "string" || !exception.accepted_by)) {
    throw new Error("invalid or stale user exception");
  }
  const unitOK = (value.unit.state === "pass" && value.unit.current === true && !!value.unit.receipt) || exception !== null;
  const integrationOK = (["pass", "fail", "unverified"].includes(value.integration.state) &&
    value.integration.current === true && !!value.integration.receipt) ||
    (value.integration.state === "skipped" && !!value.integration.skip_reason?.trim());
  if (value.finish_ok && policyState(value) === "UNKNOWN") throw new Error("unknown policy cannot approve finish");
  if (value.finish_ok && value.require_unit && !(unitOK && integrationOK)) throw new Error("inconsistent finish approval");
  return value;
}

function token(status: Status): string {
  const { socket, state_dir, extensions_dir, epoch } = status.instance;
  return JSON.stringify([socket, state_dir, extensions_dir, epoch, status.setup_id, status.generation]);
}

function evidenceDetails(status: Status): string {
  const details: string[] = [`Current setup ${status.setup_id} generation ${status.generation}`];
  const change = status.invalidation;
  if (change) details.push(`Last invalidation: ${change.reason}; keys: ${change.changed_keys.join(", ") || "none observed"}; fingerprint fields: ${change.changed_fields?.join(", ") || "none observed"}`);
  const epoch = status.epoch_transition;
  if (epoch) details.push(`Core epoch ${epoch.from} → ${epoch.to}: ${epoch.reason}`);
  for (const suite of ["unit", "integration"] as const) {
    const result = status[suite];
    if (result.state === "pending") details.push(`${suite} pending: run ${result.run_id || "unknown"}; started ${result.started_at || "unknown"}; elapsed ${result.elapsed_ms == null ? "unknown" : `${result.elapsed_ms} ms`}; completion time unknown`);
    if (result.tested_at) details.push(`${suite} tested at ${result.tested_at} for setup ${result.tested_setup_id} generation ${result.tested_generation}; ${result.current === true ? "currently applicable" : "not currently applicable"}${result.carried_across_restart ? " across unchanged core restart" : ""}`);
  }
  return details.length ? "; " + details.join("; ") : "";
}

class PendingTimeout extends Error {}
// Invocation-local deadlines only: no background polling, model continuation or replay.
async function bounded<T>(operation: Promise<T>, ms: number, signal?: AbortSignal): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let abort: (() => void) | undefined;
  try {
    return await Promise.race([operation, new Promise<never>((_resolve, reject) => {
      abort = () => reject(new Error("pending wait cancelled"));
      if (signal?.aborted) { abort(); return; }
      signal?.addEventListener("abort", abort, { once: true });
      timer = setTimeout(() => reject(new PendingTimeout("pending wait deadline")), ms);
    })]);
  } finally {
    clearTimeout(timer);
    if (abort) signal?.removeEventListener("abort", abort);
  }
}

function summary(status?: Status, error?: string): string {
  if (!status) return `Setup change: Unit NOT VERIFIED (${error || "checker unavailable"}); changed-extension no-tests gaps: unknown; installed extensions with no tests in total: unknown`;
  const verdict = status.unit.state === "pass" && status.unit.current === true ? "PASS" : status.unit.state === "fail" ? "FAIL" : "NOT VERIFIED";
  const older = "NOT VERIFIED: result is from an older setup";
  const receipt = (status.unit.receipt ? `receipt ${status.unit.receipt}` : "no current receipt") +
    (status.unit.state === "stale" ? `; ${older}` : "");
  const integration = status.integration.state.toUpperCase() +
    (status.integration.state === "stale" ? ` (${older})` : "") +
    (status.integration.receipt ? ` (receipt ${status.integration.receipt})` : "") +
    (status.integration.skip_reason ? `: ${status.integration.skip_reason}` : "");
  const scope = status.not_verified_reasons.find(reason => reason === "NOT VERIFIED: rule not active for vqro-launched Pi agents yet");
  const changed = status.coverage_gaps.length;
  const total = status.coverage_gaps_total;
  const counts = `${changed} of the extensions changed since the last check ${changed === 1 ? 'has' : 'have'} no tests; ` +
    (total == null ? 'installed extensions with no tests in total: unknown (no complete current Unit receipt)' :
      `${total.length} installed ${total.length === 1 ? 'extension has' : 'extensions have'} no tests in total`);
  const gaps = ` [${counts}]` + (changed ? ` [Coverage gaps: ${status.coverage_gaps.join("; ")}]` : '') +
    (total?.length ? ` [Installed coverage gaps: ${total.join('; ')}]` : '');
  return `Setup change: ${scope ? `[${scope}] · ` : ""}Unit ${verdict}${gaps} (${receipt}); Integration ${integration}; ${status.finish_ok ? "finish evidence accepted" : "NOT VERIFIED: finish refused"}` +
    (status.unit.exception ? `; human exception: ${status.unit.exception.reason}` : "") +
    (policyState(status) === "OFF" ? "; Unit requirement OFF" : policyState(status) === "UNKNOWN" ? "; Unit policy UNKNOWN" : "") +
    (["fail", "error", "unverified", "stale", "pending"].includes(status.performance.state) ?
      `; Performance ${status.performance.state.toUpperCase()}${status.performance.state === "stale" ? ` (${older})` : ""} (never blocking)` : "") +
    (status.performance.recommended ? `; Performance recommended: ${status.performance.why} (never blocking)` : "") + evidenceDetails(status);
}

// Small structured display observation; arbitrary summary prose is never classified by a client.
export function testingStatus(status?: Status, error?: string): { id: string; state: "out_of_date" | "unavailable" | "failed" | "ok" } {
  const suites = status ? [status.unit, status.integration] : [];
  const state = error || !status ? "unavailable"
    : suites.some(result => result.state === "fail" && result.current === true) ? "failed"
    : suites.some(result => result.state === "stale" || ["pass", "fail"].includes(result.state) && result.current === false) ? "out_of_date"
    : status.unit.state === "pass" && status.unit.current === true &&
      (status.integration.state === "pass" && status.integration.current === true || status.integration.state === "skipped") ? "ok"
    : "unavailable";
  return { id: "testing", state };
}

// Exported dependency seam: model-free tests exercise the actual hooks, not a reimplementation.
export function installTesting(pi: any, deps: Dependencies) {
  let previous: string | undefined;
  let attempted: string | undefined;
  let current: Status | undefined;
  let policy: Policy | undefined;
  let failedAttempt: { identity: string; receipt: string | null } | undefined;
  let failure: string | undefined;
  let notice: string | undefined;
  let reporting = false;
  let reportedStatus: string | undefined;
  let livePolicyContext: string | undefined;
  let serial: Promise<void> = Promise.resolve();
  let promptCheck: Promise<void> | undefined;
  let sessionGeneration = 0;
  const newLifetime = () => ({ controller: new AbortController(), jobs: new Set<Promise<unknown>>() });
  let lifetime = newLifetime();
  type Lifetime = typeof lifetime;
  const active = (scope: Lifetime) => scope === lifetime && !scope.controller.signal.aborted;
  function owned<T>(promise: Promise<T>, scope: Lifetime): Promise<T> {
    scope.jobs.add(promise);
    void promise.then(() => scope.jobs.delete(promise), () => scope.jobs.delete(promise));
    return promise;
  }
  async function stopLifetime() {
    const scope = lifetime;
    scope.controller.abort();
    await Promise.allSettled([...scope.jobs, serial]); // execute settles only after owned child close.
    promptCheck = undefined;
  }
  let waitResult: { outcome: string; waited_ms: number; runs: { suite: "unit" | "integration"; run_id: string }[] } | undefined;
  const stderr = deps.stderr || ((message: string) => process.stderr.write(message + "\n"));

  function show(ctx: any, message: string) {
    notice = message;
    if (ctx?.hasUI) ctx.ui.setStatus(KEY, message);
    else stderr(message); // Never corrupt RPC/JSON stdout or rely on no-op print-mode UI.
  }

  function checkCancellation(signal?: AbortSignal) {
    if (signal?.aborted) throw new Error("setup finish cancelled");
  }

  async function assessment(timeoutMs?: number, signal?: AbortSignal, scope = lifetime): Promise<Status> {
    checkCancellation(signal); // Do not spawn a helper for an already-cancelled invocation.
    let value: unknown;
    try {
      const request = owned(deps.status(timeoutMs, signal), scope);
      value = await (timeoutMs === undefined && !signal ? request : bounded(request, timeoutMs ?? 30_000, signal));
      checkCancellation(signal);
    }
    catch (error) { if (active(scope)) policy = undefined; throw error; }
    if (!active(scope)) throw new Error("testing session stopped");
    policy = policyEnvelope(value); // Receipt/identity errors do not make a known ON policy optional.
    if (isErrorStatus(value)) throw new Error(`setup evidence unavailable (exit 2): ${(value as any).error}`);
    return parseStatus(value);
  }

  async function waitPending(ctx: any, initial: Status, waitMs: number, signal?: AbortSignal, scope = lifetime): Promise<Status> {
    const suites = ["unit", "integration"] as const;
    const runs = suites.filter(suite => initial[suite].state === "pending").map(suite => {
      const run_id = initial[suite].run_id || (waitMs === 0 ? initial[suite].receipt : undefined);
      if (typeof run_id !== "string" || !run_id || run_id !== initial[suite].receipt) throw new Error("pending run identity unavailable; inspect status, never restart it");
      return { suite, run_id };
    });
    if (!runs.length) return initial;
    const started = performance.now(), deadline = started + waitMs;
    let latest = initial;
    const result = waitResult = { outcome: "timeout", waited_ms: 0, runs };
    try {
      while (true) {
        if (signal?.aborted) throw new Error("pending wait cancelled");
        const remaining = Math.floor(deadline - performance.now());
        if (remaining <= 0) return latest;
        show(ctx, `Setup testing: waiting for existing evidence; ${summary(latest)}`);
        let next: Status;
        try { next = await assessment(remaining, signal, scope); }
        catch (error) {
          if (!active(scope) || signal?.aborted) throw error;
          if (error instanceof PendingTimeout || performance.now() >= deadline) return latest;
          throw error;
        }
        if (token(next) !== token(initial)) throw new Error("setup changed while waiting; fresh evidence required");
        for (const { suite, run_id } of runs) {
          const result = next[suite];
          if ((result.state === "pending" ? result.run_id : result.receipt) !== run_id) throw new Error("pending run changed while waiting; inspect status");
        }
        if (suites.some(suite => next[suite].state === "pending" && !runs.some(run => run.suite === suite))) throw new Error("pending run changed while waiting; inspect status");
        latest = next;
        if (runs.every(({ suite }) => latest[suite].state !== "pending")) {
          result.outcome = "completed";
          return latest;
        }
        // One bounded delay per read, only while this finish invocation owns its deadline.
        const delay = Math.min(1000, Math.max(0, deadline - performance.now()));
        await new Promise<void>((resolve, reject) => {
          const cleanup = () => { clearTimeout(timer); signal?.removeEventListener("abort", abort); };
          const abort = () => { cleanup(); reject(new Error("pending wait cancelled")); };
          const timer = setTimeout(() => { cleanup(); resolve(); }, delay);
          signal?.addEventListener("abort", abort, { once: true });
          if (signal?.aborted) abort();
        });
      }
    } finally { result.waited_ms = Math.round(performance.now() - started); }
  }

  async function inspect(ctx: any, at: string, waitMs = 0, signal?: AbortSignal, scope = lifetime) {
    if (!active(scope)) return;
    if (at === "finish") waitResult = undefined;
    const priorPolicy = policyState(policy);
    show(ctx, "Setup testing: Unit NOT VERIFIED (checking evidence)");
    try {
      checkCancellation(signal);
      const status = await assessment(undefined, signal, scope);
      const identity = token(status);
      // Publish newly observed policy before any slow Unit work; natural context reads never wait for it.
      if (policyState(policy) !== priorPolicy) livePolicyContext = policyRule(policy);
      if (failedAttempt && (identity !== failedAttempt.identity || status.unit.state === "pending" ||
          status.unit.current === true && status.unit.receipt !== failedAttempt.receipt)) failedAttempt = undefined;
      if (failedAttempt && status.require_unit) throw new Error("latest Unit attempt is NOT VERIFIED; an older receipt cannot authorize finish");
      const changed = at !== "baseline" && identity !== previous;
      reporting ||= changed || at === "finish";
      current = status;
      failure = undefined;
      // An observed external attempt is still an attempt: never automatically retry its unknown outcome.
      if (status.unit.state === "pending") attempted = identity;
      if (at !== "baseline" && status.unit.state !== "pending" && attempted !== identity &&
          (changed || (at === "finish" && status.require_unit && ["missing", "stale", "unverified"].includes(status.unit.state)))) {
        // Record the attempt before invocation: timeout/EOF never causes an automatic replay.
        attempted = identity;
        show(ctx, "Setup change: Unit NOT VERIFIED (Unit running)");
        failedAttempt = { identity, receipt: status.unit.receipt };
        checkCancellation(signal); // A cancelled preflight must never dispatch new Unit work.
        const expected = { setup_id: status.setup_id, generation: status.generation, instance: { ...status.instance } };
        const adopted = (result: UnitAdmission) => {
          if (active(scope) && result && failedAttempt?.identity === identity) failedAttempt = undefined;
        };
        if (at === "prompt" || at === "background") {
          // A completion scan must discharge, not consume, a newly observed generation's scheduling obligation.
          const generation = sessionGeneration;
          // Do not hold the serialized status/finish lane while our owned Unit helper runs.
          // Its recorder supplies the exact pending run; a finish can inspect/join that run now.
          const refresh = () => { if (generation === sessionGeneration && active(scope)) return check(ctx, "background"); };
          const failed = (error: unknown) => {
            if (generation !== sessionGeneration || !active(scope) || attempted !== identity || current && token(current) !== identity) return;
            current = undefined;
            failure = String(error);
            reporting = true;
            // A failed admission is not a completion trigger. Report once; only a later external observation can schedule anew.
            try { show(ctx, summary(undefined, failure)); } catch { try { stderr(summary(undefined, failure)); } catch {} }
          };
          void owned(deps.unit(signal, expected), scope).then(result => { adopted(result); return refresh(); }, failed)
            .catch(error => { if (active(scope)) failed(error); });
          previous = identity;
          show(ctx, `Setup change: Unit NOT VERIFIED (Unit running in background for setup ${status.setup_id} generation ${status.generation}); explicit finish still required while policy is ON`);
          return;
        }
        adopted(await owned(deps.unit(signal, expected), scope));
        current = await assessment(undefined, signal, scope);
        if (token(current) !== identity) throw new Error("setup changed during Unit; fresh evidence required");
        failedAttempt = undefined;
      }
      if (at === "finish") {
        const refreshed = await waitPending(ctx, current, waitMs, signal, scope);
        if (!active(scope)) return;
        checkCancellation(signal);
        current = refreshed;
      }
      previous = identity;
      if (policyState(policy) !== priorPolicy) livePolicyContext = policyRule(policy);
      show(ctx, reporting ? summary(current) : summary(current).replace("Setup change:", "Setup testing:"));
    } catch (error) {
      if (!active(scope)) return;
      current = undefined;
      failure = String(error);
      if (policyState(policy) !== priorPolicy) livePolicyContext = policyRule(policy);
      show(ctx, summary(undefined, failure));
    }
  }

  function check(ctx: any, at: string, waitMs = 0, signal?: AbortSignal) {
    const scope = lifetime;
    const linked = signal ? AbortSignal.any([scope.controller.signal, signal]) : scope.controller.signal;
    serial = serial.then(() => inspect(ctx, at, waitMs, linked, scope)).catch((error) => {
      if (!active(scope)) return;
      current = undefined;
      policy = undefined;
      failure = String(error);
      // A broken UI transport must not turn a rejected finish into success.
      notice = summary(undefined, failure);
      livePolicyContext = policyRule(undefined);
      try { stderr(notice); } catch {} // A diagnostic sink cannot orphan a background rejection.
    });
    return serial;
  }

  pi.on("session_start", async (_event: any, ctx: any) => {
    sessionGeneration++;
    await stopLifetime();
    lifetime = newLifetime();
    previous = attempted = undefined;
    reporting = false;
    reportedStatus = undefined;
    livePolicyContext = undefined;
    current = undefined;
    policy = undefined;
    failedAttempt = undefined;
    // Optional evidence must not hold native RPC startup behind a slow core/checker.
    // Keep the initial policy unknown until this owned, serialized observation completes.
    void check(ctx, "baseline");
  });
  pi.on("session_shutdown", async () => { await stopLifetime(); });
  pi.on("before_agent_start", (event: any, ctx: any) => {
    if (!active(lifetime)) return;
    livePolicyContext = undefined;
    if (!promptCheck) {
      const job = check(ctx, "prompt");
      promptCheck = job;
      void job.then(() => { if (promptCheck === job) promptCheck = undefined; });
    }
    // Prompt admission never waits for status, an earlier check or Unit. This is explicitly a sample;
    // background policy changes reach the existing public context hook without another model request.
    return { systemPrompt: `${event.systemPrompt}\n\n${policyRule(policy)}\nSetup observation is refreshing in the background; this prompt acknowledgment is not test completion.` };
  });
  pi.on("context", async (event: any) => {
    if (!active(lifetime) || !livePolicyContext) return;
    // Public per-request context, not a queued steer/follow-up or a provider turn.
    // Keep it across retries; replace only our own earlier ephemeral context.
    return { messages: [...event.messages.filter((message: any) => !(message.role === "custom" && message.customType === "vqro-testing-policy")),
      { role: "custom", customType: "vqro-testing-policy", content: livePolicyContext, display: true, timestamp: Date.now() }] };
  });
  pi.on("tool_result", async (event: any, ctx: any) => {
    // Shell parsing is not reliable: conservatively rescan after any bash/edit/write.
    // Other/custom tools are caught by the mandatory final-boundary rescan.
    if (["bash", "edit", "write", "vqro_call", "vqro_run"].includes(event.toolName?.split(".").pop())) await check(ctx, "tool");
  });
  pi.on("agent_before_settle", async (event: any, ctx: any) => {
    const aborted = event.outcome === "aborted";
    // Background setup runs are session-scoped; turn aborts do not cancel them.
    // Native abort may skip this boundary entirely. Only explicit turn-bound reads/waits use ctx.signal.
    if (!aborted) await check(ctx, "settle", 0, ctx?.signal);
    const vqroStatus = aborted ? undefined : testingStatus(current, failure);
    const statusChanged = vqroStatus !== undefined && vqroStatus.state !== reportedStatus &&
      (reportedStatus !== undefined || vqroStatus.state !== 'ok');
    if (!reporting && !failure && !statusChanged) return;
    reporting = false;
    if (vqroStatus) reportedStatus = vqroStatus.state;
    const content = aborted ? "Turn aborted; background setup runs continue for this session. No fresh finish approval asserted."
      : notice || summary(undefined, failure);
    notice = undefined;
    return { entries: [...event.entries, { type: "custom_message", customType: KEY, content, display: true,
      details: { finish_ok: !aborted && current?.finish_ok === true, status: current || null, error: failure || null,
        ...(vqroStatus ? { vqro_status: vqroStatus } : {}) } }] };
    // Deliberately no continue field: preserve other plugins' proposals without requesting inference.
  });
  pi.registerTool({
    name: "vqro_setup_finish", label: "Finish vqro setup change",
    description: "Inspect current setup policy/evidence; optional wait_ms joins exact already-pending runs for at most 30 seconds (default 0). ON requires this step even with stale evidence; OFF recommends evidence; unknown policy is not OFF or a pass. Follow later policy context updates. No prose veto.",
    parameters: { type: "object", properties: { wait_ms: { type: "integer", minimum: 0, maximum: 30000,
      description: "Wait at most this long for exact already-pending evidence; default 0. Never starts Integration or retries a run." } }, additionalProperties: false },
    async execute(_id: string, args: { wait_ms?: number }, signal: AbortSignal | undefined, _update: unknown, ctx: any) {
      const scope = lifetime;
      if (!active(scope)) throw new Error("testing session stopped");
      const waitMs = args.wait_ms ?? 0;
      if (!Number.isSafeInteger(waitMs) || waitMs < 0 || waitMs > 30000) throw new Error("wait_ms must be an integer from 0 to 30000");
      await check(ctx, "finish", waitMs, signal);
      if (!active(scope)) throw new Error("testing session stopped");
      checkCancellation(signal);
      const details = { finish_ok: current?.finish_ok === true, status: current || null, error: failure || null,
        summary: summary(current, failure), wait: waitResult || null };
      // Throw for an unambiguous failed tool result; do not rely on version-specific return flags.
      if (!details.finish_ok) throw new Error(JSON.stringify(details));
      return { content: [{ type: "text", text: JSON.stringify(details) }], details };
    },
  });
  // Native get_commands reports this command's source path only after all hooks/tool are registered.
  pi.registerCommand("vqro-testing-status", {
    description: "Inspect this launch's vqro setup testing evidence (no model call)",
    handler: async (_args: string, ctx: any) => { await check(ctx, "baseline"); },
  });
}

function execute(script: string, args: string[], timeout: number, signal?: AbortSignal): Promise<Result> {
  return new Promise((done, reject) => {
    if (signal?.aborted) { reject(new Error("setup finish cancelled")); return; }
    // No shell and no inherited Herdr identity. Keep only the explicit setup selectors and tool PATH.
    const env: NodeJS.ProcessEnv = { PATH: process.env.PATH, HOME: process.env.HOME };
    for (const name of ["XDG_STATE_HOME", "VQRO_STATE_DIR", "VQRO_SOCKET", "VQRO_SOCKET_SOURCE", "VQRO_PRINCIPAL"]) {
      if (process.env[name]) env[name] = process.env[name];
    }
    const grouped = process.platform !== "win32";
    const child = spawn("python3", ["-B", script, ...args], { env, detached: grouped, stdio: ["ignore", "pipe", "pipe"] });
    const stop = () => {
      // On Unix the helper and its unittest children share our owned process group.
      if (grouped && child.pid) { try { process.kill(-child.pid, "SIGKILL"); return; } catch {} }
      child.kill("SIGKILL");
    };
    let stdout = "", stderr = "", failed = false;
    let cancelled: Error | undefined;
    const timer = setTimeout(() => { failed = true; stop(); reject(new Error("testing helper timed out; outcome unknown, not retried")); }, timeout);
    const abort = () => {
      failed = true; cancelled = new Error("setup finish cancelled");
      cleanup(); stop(); // Clear the helper deadline now; settle its promise only once the owned child is closed.
    };
    const cleanup = () => { clearTimeout(timer); signal?.removeEventListener("abort", abort); };
    signal?.addEventListener("abort", abort, { once: true });
    if (signal?.aborted) abort();
    child.on("error", (error) => { cleanup(); reject(error); });
    child.stdout.on("data", (chunk) => {
      stdout += chunk;
      if (Buffer.byteLength(stdout) > 1024 * 1024) { failed = true; stop(); reject(new Error("testing helper output exceeds bound")); }
    });
    child.stderr.on("data", (chunk) => { stderr = (stderr + chunk).slice(-4096); });
    child.on("close", (code) => { cleanup(); if (cancelled) reject(cancelled); else if (!failed) done({ code, stdout, stderr }); });
  });
}

// Test seam for owned-helper lifecycle controls; the plugin uses the same implementation.
export { execute as executeTestingHelper };

// Explicit installed-launch selection is a backend-verified input, NOT client qualification or authority.
export type SelectedTestingContext = Readonly<{extensions_dir: string; state_dir: string; socket: string}>;
export default function (pi: any, selectedContext?: SelectedTestingContext) {
  if (selectedContext !== undefined) {
    const text = (value: unknown): value is string => typeof value === "string" && value.length > 0 &&
      Buffer.byteLength(value, "utf8") <= 4096 && !/\p{Cc}/u.test(value) && Buffer.from(value, "utf8").toString("utf8") === value;
    if (!selectedContext || !text(selectedContext.extensions_dir) || !isAbsolute(selectedContext.extensions_dir) ||
        !text(selectedContext.state_dir) || !isAbsolute(selectedContext.state_dir) || !text(selectedContext.socket)) {
      throw new Error("explicit selected testing context required; refusing fallback");
    }
  }
  const here = dirname(fileURLToPath(import.meta.url));
  // The one-argument legacy factory retains its exact selectors/default behavior. A package passes a snapshot
  // explicitly so asynchronous module loading or later environment edits cannot select a different backend.
  const extensions = selectedContext ? selectedContext.extensions_dir : resolve(process.env.VQRO_TESTING_EXTENSIONS_DIR || process.env.VQRO_EXTENSIONS_DIR ||
    (existsSync(join(here, "..", "testing_unit.py")) ? join(here, "..") : join(here, "..", "..", "extensions")));
  const state = selectedContext ? selectedContext.state_dir : process.env.VQRO_TESTING_STATE_DIR || process.env.VQRO_STATE_DIR;
  const socket = selectedContext ? selectedContext.socket : process.env.VQRO_TESTING_SOCKET || process.env.VQRO_SOCKET;
  // A staged tier-1 launch seals the checker runtime beside this plugin, not the
  // installed manifests/tests under assessment. Keep the selected setup path in
  // --extensions-dir; never substitute the bundle as the setup being certified.
  // Explicit installed-package contexts retain their exact no-discovery runtime selection.
  const adjacent = join(here, "..", "testing_unit.py");
  const script = selectedContext ? join(extensions, "testing_unit.py") :
    existsSync(adjacent) ? adjacent : join(extensions, "testing_unit.py");
  const selectors = ["--extensions-dir", extensions, "--socket", socket || "", "--state-dir", state || ""];
  const rpc = process.argv.some((arg, index) => arg === "--mode=rpc" || arg === "--mode" && process.argv[index + 1] === "rpc");
  const scope = rpc ? ["--rpc-principal", process.env.VQRO_PRINCIPAL || ""] : [];
  const selected = () => {
    if (!socket || !state) throw new Error("explicit vqro socket and state directory required; refusing default-install fallback");
  };
  installTesting(pi, {
    async status(timeoutMs = 30_000, signal?: AbortSignal) {
      selected();
      const result = await execute(script, ["--setup-status", "--json", ...selectors, ...scope], Math.min(timeoutMs, 30_000), signal);
      if (result.code !== 0 && result.code !== 2) throw new Error(`setup status unavailable: exit ${result.code}: ${result.stderr}`);
      const value = JSON.parse(result.stdout);
      if (result.code === 2 && !isErrorStatus(value)) throw new Error("invalid setup error-status document on exit 2");
      return value; // Exit 2 can convey fresh policy, never a successful evidence assessment.
    },
    async unit(signal?: AbortSignal, expected?: ExpectedSetup) {
      selected();
      if (!expected) throw new Error("automatic Unit requires the sampled expected setup context");
      const result = await execute(script, ["--json", "--record", "--automatic", JSON.stringify(expected), ...selectors], 180_000, signal);
      if (![0, 1, 77].includes(result.code ?? -1)) throw new Error(`Unit harness unavailable: exit ${result.code}: ${result.stderr}`);
      const receipt = JSON.parse(result.stdout);
      if (receipt.kind === "vqro.test-admission") {
        if (receipt.version === 1 && receipt.suite === "unit" && receipt.outcome === "error" && typeof receipt.reason === "string") {
          throw new Error(`automatic Unit admission failed: ${receipt.reason}`);
        }
        if (receipt.version !== 1 || receipt.suite !== "unit" || !["adopted", "superseded"].includes(receipt.outcome) || !receipt.context ||
            receipt.outcome === "adopted" && (receipt.context.setup_id !== expected.setup_id || receipt.context.generation !== expected.generation ||
              (["socket", "state_dir", "extensions_dir", "epoch"] as const).some(key => receipt.context.instance?.[key] !== expected.instance[key]) ||
              typeof receipt.context.receipt !== "string" || !receipt.context.receipt)) {
          throw new Error("invalid automatic Unit admission response");
        }
        return { outcome: receipt.outcome as "adopted" | "superseded" }; // Not a test verdict; subsequent status remains authoritative.
      }
      if (receipt.kind !== "vqro.test-receipt" || receipt.suite !== "unit") throw new Error("invalid Unit receipt");
      if (receipt.recorded !== true) throw new Error("Unit recording unsupported; finish evidence NOT VERIFIED");
      // The subsequent status call must adopt/validate the receipt; stdout alone never grants finish.
    },
  });
}
