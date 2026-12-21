import { describe, test, expect } from "bun:test";
import plugin, { installTesting, executeTestingHelper, testingStatus } from "../integrations/pi/vqro-testing";
import { mkdtempSync, readFileSync, writeFileSync, rmSync, mkdirSync, watch, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

function status(id = "a", generation = 0, patch: any = {}): any {
  return { setup_id: id.repeat(64), generation, require_unit: true, finish_ok: true,
    instance: { socket: "/private/core.sock", state_dir: "/private/state", extensions_dir: "/private/ext", epoch: "epoch-1" }, coverage_gaps: [],
    unit: { state: "pass", receipt: "/private/unit.json", verdict: "pass", current: true, exception: null },
    integration: { state: "pass", receipt: "/private/integration.json", skip_reason: null, current: true },
    performance: { recommended: false, why: "", state: "missing" }, not_verified_reasons: [], ...patch };
}

function fixture(initial: any = status()) {
  const handlers = new Map<string, Function>();
  const tools = new Map<string, any>(), commands = new Map<string, any>();
  const statuses: string[] = [], stderr: string[] = [], calls: string[] = [];
  let value = initial, units = 0, providerRequests = 0;
  let unit: (signal?: AbortSignal, expected?: any) => Promise<any> = async () => {
    value = status(value.setup_id[0], value.generation);
  };
  let read: (timeout?: number, signal?: AbortSignal) => Promise<unknown> = async () => value;
  const pi = {
    on: (event: string, handler: Function) => handlers.set(event, handler),
    registerTool: (tool: any) => tools.set(tool.name, tool),
    registerCommand: (name: string, command: any) => {
      expect(tools.has("vqro_setup_finish")).toBe(true);
      for (const event of ["session_start", "before_agent_start", "context", "tool_result", "agent_before_settle"]) expect(handlers.has(event)).toBe(true);
      commands.set(name, command);
    },
    sendMessage: () => { providerRequests++; throw new Error("must not queue model work"); },
    sendUserMessage: () => { providerRequests++; throw new Error("must not queue model work"); },
  };
  const ctx: any = { hasUI: true, ui: { setStatus: (_key: string, message: string) => statuses.push(message) } };
  installTesting(pi, {
    status: async (timeout, signal) => { calls.push("status"); return read(timeout, signal); },
    unit: async (signal, expected) => { calls.push("unit"); units++; return await unit(signal, expected); },
    stderr: (message) => stderr.push(message),
  });
  return {
    ctx, statuses, stderr, calls, handlers, commands,
    get units() { return units; }, get providerRequests() { return providerRequests; },
    set: (next: any) => { value = next; },
    unit: (next: (signal?: AbortSignal, expected?: any) => Promise<any>) => { unit = next; },
    read: (next: (timeout?: number, signal?: AbortSignal) => Promise<unknown>) => { read = next; },
    emit: (event: string, data: any = {}) => handlers.get(event)!(data, ctx),
    finish: (args: any = {}, signal?: AbortSignal) => tools.get("vqro_setup_finish").execute("call", args, signal, undefined, ctx),
  };
}

describe("model-free Pi testing policy", () => {
  test("relay105 structured status follows evidence, not notice text", () => {
    expect(testingStatus(undefined, "private checker failure")).toEqual({ id: "testing", state: "unavailable" });
    expect(testingStatus(status())).toEqual({ id: "testing", state: "ok" });
    expect(testingStatus(status("a", 0, { unit: { state: "stale", current: false } }))).toEqual({ id: "testing", state: "out_of_date" });
    expect(testingStatus(status("a", 0, { unit: { state: "fail", current: true } }))).toEqual({ id: "testing", state: "failed" });
    expect(testingStatus(status("a", 0, { unit: { state: "fail", current: false } }))).toEqual({ id: "testing", state: "out_of_date" });
    expect(testingStatus(status("a", 0, { unit: { state: "pending" } }))).toEqual({ id: "testing", state: "unavailable" });
    expect(testingStatus(status(), "newer read failed")).toEqual({ id: "testing", state: "unavailable" });
    expect(testingStatus(status("a", 0, { unit: { state: "fail", current: true },
      integration: { state: "stale", current: false } }))).toEqual({ id: "testing", state: "failed" });
    expect(testingStatus(status("a", 0, { unit: { state: "missing", current: false } }))).toEqual({ id: "testing", state: "unavailable" });
    expect(testingStatus(status("a", 0, { integration: { state: "skipped", current: false } }))).toEqual({ id: "testing", state: "ok" });
  });
  test("relay105 settle exposes status changes and clears a recovered condition without inference", async () => {
    const f = fixture();
    f.read(async () => { throw new Error("private checker failure"); });
    const failed = await f.emit("agent_before_settle", { entries: [], outcome: "completed" });
    expect(failed.entries[0].details.vqro_status).toEqual({ id: "testing", state: "unavailable" });
    expect(failed.entries[0].content).toContain("private checker failure");
    f.read(async () => status());
    const recovered = await f.emit("agent_before_settle", { entries: [], outcome: "completed" });
    expect(recovered.entries[0].details.vqro_status).toEqual({ id: "testing", state: "ok" });
    const aborted = await f.emit("agent_before_settle", { entries: [], outcome: "aborted" });
    expect(aborted?.entries?.at(-1)?.details?.vqro_status).toBeUndefined();
    expect(f.providerRequests).toBe(0);
  });
  test("optional baseline cannot hold native RPC startup behind an unavailable checker", async () => {
    const f = fixture();
    let release!: (value: unknown) => void;
    let entered!: () => void;
    const checking = new Promise<void>(resolve => entered = resolve);
    const evidence = new Promise(resolve => release = resolve);
    f.read(async () => { entered(); return evidence; });
    const startup = f.emit("session_start");
    await checking;
    let returned = false;
    void startup.then(() => returned = true);
    // A scheduling boundary, not a sleep: the checker remains deliberately fenced.
    await new Promise<void>(resolve => setImmediate(resolve));
    try {
      expect(returned).toBe(true);
      expect(f.units).toBe(0);
      expect(f.providerRequests).toBe(0);
    } finally {
      release(status());
      await startup;
      await f.emit("session_shutdown");
    }
  });
  test("native inventory marker registers after hooks and tool; status command never requests inference", async () => {
    const f = fixture();
    expect([...f.commands.keys()]).toEqual(["vqro-testing-status"]);
    await f.commands.get("vqro-testing-status").handler("", f.ctx);
    expect(f.units).toBe(0);
    expect(f.providerRequests).toBe(0);
  });
  test("real CLI transport uses explicit selectors and --record, with no chosen filename", async () => {
    const root = mkdtempSync(join(tmpdir(), "pi-testing-cli-"));
    const names = ["VQRO_EXTENSIONS_DIR", "VQRO_TESTING_EXTENSIONS_DIR", "VQRO_TESTING_SOCKET", "VQRO_TESTING_STATE_DIR", "HERDR_SOCKET", "VQRO_EXTENSION_TOKEN"];
    const saved = Object.fromEntries(names.map(name => [name, process.env[name]]));
    try {
      const ext = join(root, "ext"); mkdirSync(ext);
      const state = join(root, "state"); mkdirSync(state);
      process.env.VQRO_EXTENSIONS_DIR = join(root, "wrong-ambient-extensions");
      process.env.VQRO_TESTING_EXTENSIONS_DIR = ext;
      process.env.VQRO_TESTING_SOCKET = "opaque:selected-test-endpoint";
      process.env.VQRO_TESTING_STATE_DIR = state;
      process.env.HERDR_SOCKET = "must-not-leak";
      process.env.VQRO_EXTENSION_TOKEN = "must-not-leak";
      writeFileSync(join(ext, "testing_unit.py"), `import json, os, pathlib, sys
root=pathlib.Path(__file__).parent
args=sys.argv[1:]
assert args[args.index('--socket')+1]=='opaque:selected-test-endpoint'
assert args[args.index('--state-dir')+1]==str(root.parent/'state')
assert not any(k.startswith(('HERDR_', 'HC_')) or k=='VQRO_EXTENSION_TOKEN' for k in os.environ)
with (root/'calls').open('a') as f: f.write(json.dumps(args)+'\\n')
generation=int((root/'generation').read_text()) if (root/'generation').exists() else 0
if '--record' in args:
 assert '--out' not in args
 (root/'recorded').write_text(str(generation))
 expected=json.loads(args[args.index('--automatic')+1])
 assert expected['generation']==generation and expected['setup_id']=='b'*64
 if generation==2:
  print(json.dumps({'kind':'vqro.test-admission','version':1,'suite':'unit','outcome':'adopted','context':dict(expected,receipt='checker-owned.json')}))
 else:
  print(json.dumps({'kind':'vqro.test-receipt','suite':'unit','recorded':True,'receipt':'checker-owned.json'}))
else:
 passed=not generation or (root/'recorded').exists()
 print(json.dumps({'setup_id':('a' if generation==0 else 'b')*64,'generation':generation,'require_unit':True,'finish_ok':passed,
 'unit':{'state':'pass' if passed else 'stale','receipt':'checker-owned.json' if passed else None,'verdict':'pass' if passed else 'unverified','exception':None,'current':passed},
 'integration':{'state':'skipped','receipt':None,'skip_reason':'fixture only'},
 'performance':{'recommended':False,'why':'','state':'missing'},'not_verified_reasons':[], 'coverage_gaps':[],
 'instance':{'socket':'opaque:selected-test-endpoint','state_dir':str(root.parent/'state'),'extensions_dir':str(root),'epoch':'fixture'}}))
`);
      const handlers = new Map<string, Function>(), tools = new Map<string, any>();
      plugin({ on: (name: string, fn: Function) => handlers.set(name, fn), registerTool: (tool: any) => tools.set(tool.name, tool), registerCommand() {} });
      const ctx = { hasUI: true, ui: { setStatus() {} } };
      await handlers.get("session_start")!({}, ctx);
      writeFileSync(join(ext, "generation"), "1");
      await handlers.get("tool_result")!({ toolName: "write" }, ctx);
      const result = await tools.get("vqro_setup_finish").execute("call", {}, null, null, ctx);
      expect(result.details.finish_ok).toBe(true);
      const calls = readFileSync(join(ext, "calls"), "utf8").trim().split("\n").map(line => JSON.parse(line));
      expect(calls.filter(args => args.includes("--record"))).toHaveLength(1);
      expect(calls.every(args => !args.includes("--out"))).toBe(true);
      expect(calls.filter(args => args.includes("--setup-status"))).toHaveLength(4);
      // A winning external completion in the status/admission gap returns an admission, not a new receipt.
      writeFileSync(join(ext, "generation"), "2");
      await handlers.get("tool_result")!({ toolName: "write" }, ctx);
      expect((await tools.get("vqro_setup_finish").execute("call", {}, null, null, ctx)).details.finish_ok).toBe(true);
    } finally {
      for (const name of names) { if (saved[name] === undefined) delete process.env[name]; else process.env[name] = saved[name]; }
      rmSync(root, { recursive: true, force: true });
    }
  });
  test("sealed runtime checks the selected installed setup instead of bundled assets", async () => {
    const root = mkdtempSync(join(tmpdir(), "pi-testing-sealed-"));
    const names = ["VQRO_TESTING_EXTENSIONS_DIR", "VQRO_TESTING_STATE_DIR", "VQRO_TESTING_SOCKET"];
    const saved = Object.fromEntries(names.map(name => [name, process.env[name]]));
    try {
      const installed = join(root, "installed"), sealed = join(root, "sealed"), state = join(root, "state");
      mkdirSync(installed); mkdirSync(sealed); mkdirSync(state); mkdirSync(join(sealed, "tier1"));
      const staged = join(sealed, "tier1", "vqro-testing.ts");
      writeFileSync(staged, readFileSync(new URL("../integrations/pi/vqro-testing.ts", import.meta.url)));
      writeFileSync(join(installed, "testing_unit.py"), "raise RuntimeError('must use the sealed runtime, not installed executable code')\n");
      const value = status("a", 0, { instance: {socket:"private:fixture", state_dir:state, extensions_dir:installed, epoch:"e"} });
      writeFileSync(join(sealed, "testing_unit.py"), `import json, pathlib, sys\n(root:=pathlib.Path(__file__).parent).joinpath('calls').write_text(json.dumps({'script':__file__,'args':sys.argv[1:]}))\nprint(${JSON.stringify(JSON.stringify(value))})\n`);
      const module = await import(pathToFileURL(staged).href);
        process.env.VQRO_TESTING_EXTENSIONS_DIR = installed;
        process.env.VQRO_TESTING_STATE_DIR = state;
        process.env.VQRO_TESTING_SOCKET = "private:fixture";
        const handlers = new Map<string, Function>(), commands = new Map<string, any>();
        module.default({ on: (name: string, fn: Function) => handlers.set(name, fn), registerTool() {}, registerCommand(name: string, command: any) { commands.set(name, command); } });
        const ctx = { hasUI: true, ui: { setStatus() {} } };
        await handlers.get("session_start")!({}, ctx);
        // Startup no longer waits for evidence. The explicit status command joins its serialized observation.
        await commands.get("vqro-testing-status").handler("", ctx);
        const call = JSON.parse(readFileSync(join(sealed, "calls"), "utf8"));
        expect(call.script).toBe(join(sealed, "testing_unit.py"));
        expect(call.args[call.args.indexOf("--extensions-dir")+1]).toBe(installed);
        expect(call.args[call.args.indexOf("--state-dir")+1]).toBe(state);
    } finally {
      for (const name of names) { if (saved[name] === undefined) delete process.env[name]; else process.env[name] = saved[name]; }
      rmSync(root, { recursive: true, force: true });
    }
  });
  test("baseline, dirty tool, Unit, status, final entry; never an additional provider request", async () => {
    const f = fixture();
    await f.emit("session_start");
    await f.commands.get("vqro-testing-status").handler("", f.ctx);
    expect(f.units).toBe(0);
    const rule = await f.emit("before_agent_start", { systemPrompt: "original" });
    expect(rule.systemPrompt).toStartWith("original");
    expect(rule.systemPrompt).toContain("vqro_setup_finish");
    f.set(status("b", 1));
    await f.emit("tool_result", { toolName: "write" });
    expect(f.calls).toEqual(["status", "status", "status", "status", "unit", "status"]);
    const existing = { type: "custom", customType: "inbox-control", data: {} };
    const final = await f.emit("agent_before_settle", { entries: [existing], continue: true });
    expect(final.entries[0]).toBe(existing);
    expect(final.entries.at(-1).display).toBe(true);
    expect(final.entries.at(-1).content).toContain("Unit PASS");
    expect(final).not.toHaveProperty("continue");
    expect(f.units).toBe(1);
    expect(f.providerRequests).toBe(0);
    expect((await f.finish()).details.finish_ok).toBe(true);
  });

  test("before-agent prompt follows ON, OFF, unknown, unavailable and stale assessments", async () => {
    const cases = [
      { name: "ON", value: status(), required: true },
      { name: "OFF", value: status("a", 0, { require_unit: false }), required: false },
      { name: "UNKNOWN", value: status("a", 0, { setup_id: null, require_unit: false, finish_ok: false, policy_state: "unknown" }), required: false },
      { name: "UNKNOWN-IDENTITY", value: status("a", 0, { setup_id: null, finish_ok: false }), required: true },
      { name: "UNAVAILABLE", value: status(), unavailable: true, required: false },
      { name: "STALE-UNIT", value: status("a", 0, { finish_ok: false,
        unit: { state: "stale", receipt: "/old.json", verdict: "pass", exception: null } }), required: true },
      { name: "STALE-INTEGRATION", value: status("a", 0, { finish_ok: false,
        integration: { state: "stale", receipt: "/old-integration.json", skip_reason: null } }), required: true },
      { name: "MALFORMED", value: status("a", 0, { require_unit: false, finish_ok: false, policy_state: "unknown",
        not_verified_reasons: ["require_unit setting is not boolean; enforcement cannot be established"] }), required: false },
    ];
    for (const item of cases) {
      const f = fixture(item.value);
      if (item.unavailable) f.read(async () => { throw new Error("checker unavailable"); });
      await f.emit("session_start");
      await f.commands.get("vqro-testing-status").handler("", f.ctx);
      const prompt = (await f.emit("before_agent_start", { systemPrompt: "base prompt" })).systemPrompt;
      expect(prompt).toStartWith("base prompt");
      expect(prompt).toContain("at every step of a vqro setup change");
      expect(prompt).toContain("Research and project commits that do not change the vqro setup are excluded");
      expect(prompt).not.toContain("policy at every step.");
      if (item.required) {
        expect(prompt).toContain("policy ON");
        expect(prompt).toContain("vqro_setup_finish is required");
      } else {
        expect(prompt).not.toContain("vqro_setup_finish is required");
        expect(prompt).toContain("Unit and Integration evidence are recommended");
        expect(prompt).toContain(item.name === "OFF" ? "policy OFF" : "UNKNOWN/UNAVAILABLE");
      }
      expect(f.providerRequests).toBe(0);
    }
  });

  test("tool-time ON and OFF transitions reach public context without another provider request", async () => {
    for (const [start, end] of [[true, false], [false, true]]) {
      const f = fixture(status("a", 0, { require_unit: start }));
      await f.emit("session_start");
      const initial = (await f.emit("before_agent_start", { systemPrompt: "base" })).systemPrompt;
      expect(initial).toContain("Follow the CURRENT authoritative testing policy");
      f.set(status("b", 1, { require_unit: end }));
      f.unit(async () => {}); // Do not let the fixture's default Unit action reset policy to ON.
      await f.emit("tool_result", { toolName: "write" });
      const inbox = { role: "custom", customType: "vqro-inbox", content: "preserved", timestamp: 1 };
      const next = await f.emit("context", { messages: [inbox] });
      expect(next.messages[0]).toBe(inbox);
      const guidance = next.messages.at(-1);
      expect(guidance.role).toBe("custom");
      expect(guidance.customType).toBe("vqro-testing-policy");
      expect(guidance.content).toContain("at every step of a vqro setup change");
      expect(guidance.content).toContain("Research and project commits that do not change the vqro setup are excluded");
      expect(guidance.content).toContain(end ? "Current setup policy ON" : "Current setup policy OFF");
      if (end) expect(guidance.content).toContain("vqro_setup_finish is required");
      else expect(guidance.content).toContain("evidence are recommended");
      const retry = await f.emit("context", { messages: next.messages });
      expect(retry.messages.filter((m: any) => m.customType === "vqro-testing-policy")).toHaveLength(1);
      expect(f.providerRequests).toBe(0);
    }
  });

  test("settle-time policy transition is available to any natural next context", async () => {
    const f = fixture();
    await f.emit("session_start");
    await f.emit("before_agent_start", { systemPrompt: "base" });
    f.set(status("b", 1, { require_unit: false }));
    f.unit(async () => {});
    const final = await f.emit("agent_before_settle", { entries: [] });
    expect(final).not.toHaveProperty("continue");
    const next = await f.emit("context", { messages: [] });
    expect(next.messages.at(-1).content).toContain("Current setup policy OFF");
    expect(f.providerRequests).toBe(0);
  });

  test("malformed legacy policy envelope is unknown, never inferred OFF", async () => {
    const f = fixture(status("a", 0, { require_unit: false, finish_ok: false,
      not_verified_reasons: ["require_unit setting is not boolean; enforcement cannot be established"] }));
    await f.emit("session_start");
    const prompt = (await f.emit("before_agent_start", { systemPrompt: "base" })).systemPrompt;
    expect(prompt).toContain("UNKNOWN/UNAVAILABLE");
    expect(prompt).not.toContain("Current setup policy OFF");
    await expect(f.finish()).rejects.toThrow("Unit policy UNKNOWN");
  });

  for (const phase of ["status", "unit"]) test(`owned background ${phase} closes with its session, not an aborted turn`, async () => {
    for (const boundary of ["shutdown", "restart", "abort"]) {
      const root = mkdtempSync(join(tmpdir(), "pi-testing-lifetime-"));
      const ready = join(root, "entered"), script = join(root, "held.py");
      writeFileSync(script, `import os, pathlib, signal\np=pathlib.Path(${JSON.stringify(ready)})\nt=p.with_suffix('.tmp')\nt.write_text(str(os.getpid()))\nos.replace(t,p)\nsignal.pause()\n`);
      let watcher: ReturnType<typeof watch> | undefined;
      const entered = new Promise<void>(resolve => { watcher = watch(root, () => { if (existsSync(ready)) resolve(); }); });
      const emergency = new AbortController();
      let owned: Promise<any> | undefined;
      const held = (signal?: AbortSignal) => owned = executeTestingHelper(script, [], 30000, signal || emergency.signal);
      const f = fixture(); await f.emit("session_start");
      f.set(status("b", 1, { finish_ok: false }));
      if (phase === "status") f.read(async (_timeout, signal) => { await held(signal); return status("b", 1); });
      else f.unit(async signal => { await held(signal); });
      try {
        await f.emit("before_agent_start", { systemPrompt: "base" });
        await entered;
        const pid = Number(readFileSync(ready, "utf8"));
        f.read(async () => status("b", 1)); // A replacement session's baseline is independently available.
        const before = f.calls.length;
        const queuedFinish = phase === "status" ? f.finish().then(() => "unexpected success", error => String(error)) : undefined;
        if (boundary === "shutdown") await f.emit("session_shutdown", { reason: "reload" });
        else if (boundary === "restart") await f.emit("session_start");
        else {
          await f.emit("agent_before_settle", { outcome: "aborted", entries: [] });
          expect(process.kill(pid, 0)).toBe(true);
          await f.emit("session_shutdown", { reason: "quit" });
        }
        await owned!.catch(() => {});
        expect(() => process.kill(pid, 0)).toThrow();
        if (queuedFinish) expect(await queuedFinish).toContain("testing session stopped");
        expect(f.calls.length - before).toBe(boundary === "restart" ? 1 : 0);
      } finally {
        emergency.abort(); await owned?.catch(() => {}); watcher?.close();
        rmSync(root, { recursive: true, force: true });
      }
    }
  });

  test("shutdown of an adopted external run neither cancels it nor publishes late checks", async () => {
    const root = mkdtempSync(join(tmpdir(), "pi-testing-external-"));
    const ready = join(root, "entered"), script = join(root, "held.py");
    writeFileSync(script, `import os, pathlib, signal\np=pathlib.Path(${JSON.stringify(ready)})\nt=p.with_suffix('.tmp')\nt.write_text(str(os.getpid()))\nos.replace(t,p)\nsignal.pause()\n`);
    const controller = new AbortController();
    let watcher: ReturnType<typeof watch> | undefined;
    const entered = new Promise<void>(resolve => { watcher = watch(root, () => { if (existsSync(ready)) resolve(); }); });
    const external = executeTestingHelper(script, [], 30000, controller.signal).catch(() => {});
    try {
      await entered;
      const pid = Number(readFileSync(ready, "utf8"));
      const f = fixture(status("a", 0, { finish_ok: false, unit: { state: "pending", receipt: "/private/external.json", run_id: "/private/external.json",
        started_at: null, elapsed_ms: null, verdict: null, exception: null } }));
      await f.emit("session_start");
      await f.emit("before_agent_start", { systemPrompt: "base" });
      await f.emit("session_shutdown", { reason: "quit" });
      expect(process.kill(pid, 0)).toBe(true);
      const calls = [...f.calls], published = f.statuses.length;
      await f.emit("before_agent_start", { systemPrompt: "late" });
      expect(f.calls).toEqual(calls);
      expect(f.statuses.length).toBe(published);
      expect(f.units).toBe(0);
    } finally { controller.abort(); await external; watcher?.close(); rmSync(root, { recursive: true, force: true }); }
  });

  test("prompt acknowledgment does not wait for status or Unit, and finish joins the one pending run", async () => {
    const f = fixture(); await f.emit("session_start");
    f.set(status("b", 1, { finish_ok: false, unit: { ...status().unit, state: "stale", current: false } }));
    let enter!: () => void, release!: () => void;
    const entered = new Promise<void>(resolve => { enter = resolve; });
    const blocked = new Promise<void>(resolve => { release = resolve; });
    f.unit(async () => {
      f.set(status("b", 1, { finish_ok: false, unit: { state: "pending", receipt: "/private/background.json", run_id: "/private/background.json",
        started_at: null, elapsed_ms: null, verdict: null, exception: null } }));
      enter(); await blocked;
      f.set(status("b", 1, { unit: { ...status().unit, receipt: "/private/background.json" } }));
    });
    let acknowledged = false;
    const prompt = Promise.resolve(f.emit("before_agent_start", { systemPrompt: "base" })).then(value => { acknowledged = true; return value; });
    try {
      await entered; // Unit is held indefinitely, not just until a timing threshold.
      expect(acknowledged).toBe(true);
      expect(f.units).toBe(1);
      await expect(f.finish({ wait_ms: 0 })).rejects.toThrow('"run_id":"/private/background.json"');
      expect(f.units).toBe(1);
    } finally { release(); await prompt; }
    expect((await f.finish()).details.finish_ok).toBe(true);
    expect(f.units).toBe(1);
  });

  test("recurring admission fault reports once and never drives a completion retry chain", async () => {
    const f = fixture(); await f.emit("session_start");
    f.set(status("b", 1, { finish_ok: false }));
    let enter!: () => void, reject!: (error: Error) => void;
    const entered = new Promise<void>(resolve => { enter = resolve; });
    const held = new Promise<void>((_resolve, fail) => { reject = fail; });
    f.unit(async () => { enter(); if (f.units === 1) await held; throw new Error("recurring admission fault"); });
    await f.emit("before_agent_start", { systemPrompt: "base" });
    await entered;
    // The old fallback manufactured a newer generation. Failure must not use it as a completion trigger.
    f.set(status("c", 2, { finish_ok: false }));
    const reacted = new Promise<void>(resolve => {
      f.ctx.ui.setStatus = (_key: string, message: string) => {
        f.statuses.push(message);
        if (message.includes("recurring admission fault") || message.includes("running in background") && message.includes("generation 2")) resolve();
      };
    });
    reject(new Error("recurring admission fault"));
    await reacted;
    expect(f.units).toBe(1);
    expect(f.statuses.filter(message => message.includes("recurring admission fault"))).toHaveLength(1);
  });

  test("old Unit completion schedules a newer generation once without consuming its obligation", async () => {
    const f = fixture(); await f.emit("session_start");
    let latest = status("b", 1, { finish_ok: false, unit: { ...status().unit, state: "stale", current: false } });
    f.read(async () => latest);
    let enter!: () => void, release1!: () => void, release2!: () => void, scanned!: () => void;
    const entered = new Promise<void>(resolve => { enter = resolve; });
    const held1 = new Promise<void>(resolve => { release1 = resolve; });
    const held2 = new Promise<void>(resolve => { release2 = resolve; });
    const refreshed = new Promise<void>(resolve => { scanned = resolve; });
    const generations: number[] = [];
    f.unit(async (_signal, expected) => {
      generations.push(expected.generation);
      if (expected.generation === 1) { enter(); await held1; }
      else {
        latest = status("c", 2, { finish_ok: false, unit: { state: "pending", receipt: "/private/g2.json", run_id: "/private/g2.json",
          started_at: null, elapsed_ms: null, verdict: null, exception: null } });
        await held2;
        latest = status("c", 2, { unit: { ...status().unit, receipt: "/private/g2.json" } });
      }
    });
    try {
      await f.emit("before_agent_start", { systemPrompt: "G1" });
      await entered;
      latest = status("c", 2, { finish_ok: false, unit: { ...status().unit, state: "stale", current: false } });
      f.read(async () => { scanned(); return latest; });
      release1();
      await refreshed;
      await f.emit("before_agent_start", { systemPrompt: "G2" });
      await f.commands.get("vqro-testing-status").handler("", f.ctx); // Drain serialized observations, not the held Unit.
      expect(generations).toEqual([1, 2]);
      await expect(f.finish()).rejects.toThrow('"run_id":"/private/g2.json"');
      expect(generations).toEqual([1, 2]);
      release2();
      expect((await f.finish()).details.finish_ok).toBe(true);
    } finally { release1(); release2(); await f.commands.get("vqro-testing-status").handler("", f.ctx); }
  });

  test("automatic helper receives the exact sampled generation and adoption still requires fresh evidence", async () => {
    const f = fixture(); await f.emit("session_start");
    f.set(status("b", 1));
    let expected: any;
    let admitted!: () => void;
    const decision = new Promise<void>(resolve => { admitted = resolve; });
    f.unit(async (_signal, sample) => { expected = sample; admitted(); return { outcome: "adopted" }; });
    await f.emit("before_agent_start", { systemPrompt: "base" });
    await decision;
    expect(expected).toEqual({ setup_id: "b".repeat(64), generation: 1, instance: status().instance });
    expect((await f.finish()).details.finish_ok).toBe(true);
    expect(f.units).toBe(1);
  });

  test("slow prompt status is background-only and an exact-generation external pending run is adopted", async () => {
    const f = fixture(); await f.emit("session_start");
    const pending = status("b", 1, { finish_ok: false, unit: { state: "pending", receipt: "/private/external.json", run_id: "/private/external.json",
      started_at: null, elapsed_ms: null, verdict: null, exception: null } });
    let enter!: () => void, release!: () => void;
    const entered = new Promise<void>(resolve => { enter = resolve; });
    const blocked = new Promise<void>(resolve => { release = resolve; });
    f.read(async () => { enter(); await blocked; return pending; });
    let acknowledged = false;
    const prompt = Promise.resolve(f.emit("before_agent_start", { systemPrompt: "base" })).then(value => { acknowledged = true; return value; });
    try {
      await entered;
      expect(acknowledged).toBe(true);
      await f.emit("before_agent_start", { systemPrompt: "second prompt" });
      expect(f.calls.filter(call => call === "status")).toHaveLength(2); // Baseline + one coalesced prompt scan.
      expect(f.units).toBe(0);
    } finally { release(); await prompt; }
    await expect(f.finish({ wait_ms: 0 })).rejects.toThrow('"run_id":"/private/external.json"');
    expect(f.units).toBe(0);
  });

  test("background refresh replaces a sampled ON policy with unknown without blocking prompt admission", async () => {
    const f = fixture();
    await f.emit("session_start");
    const published = new Promise<void>(resolve => {
      f.ctx.ui.setStatus = (_key: string, message: string) => { if (message.includes("assessment went away")) resolve(); };
    });
    f.read(async () => { throw new Error("assessment went away"); });
    const prompt = (await f.emit("before_agent_start", { systemPrompt: "base" })).systemPrompt;
    expect(prompt).toContain("refreshing in the background");
    await published;
    const context = await f.emit("context", { messages: [] });
    expect(context.messages.at(-1).content).toContain("UNKNOWN/UNAVAILABLE");
    expect(context.messages.at(-1).content).not.toContain("vqro_setup_finish is required");
  });

  test("unchanged conversations do not run Unit or announce a fabricated setup change", async () => {
    const f = fixture();
    await f.emit("session_start");
    expect(await f.emit("agent_before_settle", { entries: [], continue: false })).toBeUndefined();
    expect(f.units).toBe(0);
    expect(f.providerRequests).toBe(0);
  });

  test("first finish status cancellation stops its owned helper and clears both deadlines before any Unit", async () => {
    const root = mkdtempSync(join(tmpdir(), "pi-finish-cancel-"));
    const ready = join(root, "entered"), script = join(root, "status.py");
    writeFileSync(script, `import os, pathlib, signal\np=pathlib.Path(${JSON.stringify(ready)})\nt=p.with_suffix('.tmp')\nt.write_text(str(os.getpid()))\nos.replace(t,p)\nsignal.pause()\n`);
    const f = fixture();
    await f.emit("session_start");
    const controller = new AbortController();
    let owned: Promise<any> | undefined;
    let observedSignal: AbortSignal | undefined;
    f.read(async (timeout, signal) => {
      observedSignal = signal;
      owned = executeTestingHelper(script, [], timeout || 30000, signal || controller.signal);
      return JSON.parse((await owned).stdout);
    });
    let watcher: ReturnType<typeof watch> | undefined;
    const entered = new Promise<void>(resolve => { watcher = watch(root, () => { if (existsSync(ready)) resolve(); }); });
    const timers = new Set<any>();
    const set = globalThis.setTimeout, clear = globalThis.clearTimeout;
    globalThis.setTimeout = ((callback: any, ms: any, ...args: any[]) => {
      const timer = set(callback, ms, ...args); timers.add(timer); return timer;
    }) as any;
    globalThis.clearTimeout = ((timer: any) => { timers.delete(timer); return clear(timer); }) as any;
    try {
      const finish = f.finish({ wait_ms: 1000 }, controller.signal);
      // Install the rejection handler before releasing the native-entry barrier.
      const rejected = finish.then(() => "unexpected success", error => String(error));
      await entered;
      const pid = Number(readFileSync(ready, "utf8"));
      expect(observedSignal).toBeInstanceOf(AbortSignal);
      controller.abort();
      expect(observedSignal!.aborted).toBe(true);
      expect(await rejected).toContain("cancelled");
      await owned!.catch(() => {}); // Owned helper promise settles only after child close.
      expect(() => process.kill(pid, 0)).toThrow();
      expect(timers.size).toBe(0);
      expect(f.units).toBe(0);
      expect(f.providerRequests).toBe(0);
    } finally {
      controller.abort();
      await owned?.catch(() => {});
      globalThis.setTimeout = set; globalThis.clearTimeout = clear;
      watcher?.close(); rmSync(root, { recursive: true, force: true });
    }
  });

  test("already-aborted finish dispatches neither status helper nor Unit, and read-time abort prevents Unit", async () => {
    const f = fixture(); await f.emit("session_start");
    const before = [...f.calls];
    const aborted = new AbortController(); aborted.abort();
    await expect(f.finish({}, aborted.signal)).rejects.toThrow("cancelled");
    expect(f.calls).toEqual(before);
    const during = new AbortController();
    f.read(async () => { during.abort(); return status("b", 1); });
    await expect(f.finish({}, during.signal)).rejects.toThrow("cancelled");
    expect(f.units).toBe(0);
  });

  test("pending finish waits only for the existing run without starting another Unit", async () => {
    const pending = status("b", 1, { finish_ok: false, unit: { state: "pending", receipt: "/private/run.json", run_id: "/private/run.json",
      started_at: "2026-12-18T00:00:00Z", elapsed_ms: 100, verdict: null, exception: null } });
    const f = fixture();
    await f.emit("session_start");
    f.set(pending); // Even a newly observed setup must not duplicate the already-running Unit.
    let reads = 0;
    f.read(async () => ++reads < 3 ? pending : status("b", 1, { unit: { ...status().unit, receipt: "/private/run.json" } }));
    const result = await f.finish({ wait_ms: 3000 });
    expect(result.details.finish_ok).toBe(true);
    expect(result.details.wait.outcome).toBe("completed");
    expect(f.units).toBe(0);
    expect(f.providerRequests).toBe(0);
  });

  test("pending timeout exposes exact run, start, elapsed and never guesses an ETA", async () => {
    const f = fixture(status("a", 0, { finish_ok: false, unit: { state: "pending", receipt: "/private/run.json", run_id: "/private/run.json",
      started_at: "2026-12-18T00:00:00Z", elapsed_ms: 100, verdict: null, exception: null } }));
    await f.emit("session_start");
    await expect(f.finish({ wait_ms: 10 })).rejects.toThrow('"outcome":"timeout"');
    expect(f.statuses.at(-1)).toContain("/private/run.json");
    expect(f.statuses.at(-1)).toContain("elapsed 100 ms");
    expect(f.units).toBe(0);
    await expect(f.finish({ wait_ms: 0 })).rejects.toThrow('"run_id":"/private/run.json"');
  });

  test("wait refuses changed generation, epoch, replacement run and unrelated completed receipt", async () => {
    for (const change of ["generation", "epoch", "run", "receipt"]) {
      const pending = status("a", 0, { finish_ok: false, unit: { state: "pending", receipt: "/private/run.json", run_id: "/private/run.json",
        started_at: null, elapsed_ms: null, verdict: null, exception: null } });
      const f = fixture(pending);
      await f.emit("session_start");
      let reads = 0;
      const next = structuredClone(pending);
      if (change === "generation") next.generation++;
      if (change === "epoch") next.instance.epoch = "epoch-2";
      if (change === "run") next.unit.run_id = next.unit.receipt = "/private/replacement.json";
      if (change === "receipt") { next.unit = status().unit; next.finish_ok = true; }
      f.read(async () => ++reads === 1 ? pending : next);
      await expect(f.finish({ wait_ms: 1000 })).rejects.toThrow(change === "generation" || change === "epoch" ? "setup changed while waiting" : "pending run changed while waiting");
      expect(f.units).toBe(0);
    }
  });

  test("bounded pending wait cancels, rejects invalid budgets and bounds a stuck status read", async () => {
    const pending = status("a", 0, { finish_ok: false, unit: { state: "pending", receipt: "/private/run.json", run_id: "/private/run.json",
      started_at: null, elapsed_ms: null, verdict: null, exception: null } });
    const f = fixture(pending);
    await f.emit("session_start");
    for (const wait_ms of [-1, 30001, 1.5, "5"]) await expect(f.finish({ wait_ms })).rejects.toThrow("wait_ms");
    const abort = new AbortController(); abort.abort();
    await expect(f.finish({ wait_ms: 1000 }, abort.signal)).rejects.toThrow("cancelled");
    const during = new AbortController();
    const cancel = setTimeout(() => during.abort(), 5);
    const cancelStart = performance.now();
    try { await expect(f.finish({ wait_ms: 1000 }, during.signal)).rejects.toThrow("cancelled"); }
    finally { clearTimeout(cancel); }
    expect(performance.now() - cancelStart).toBeLessThan(500);
    let reads = 0;
    f.read(async () => ++reads === 1 ? pending : new Promise(() => {}));
    const start = performance.now();
    await expect(f.finish({ wait_ms: 20 })).rejects.toThrow('"outcome":"timeout"');
    expect(performance.now() - start).toBeLessThan(500);
    expect(f.units).toBe(0);
  });

  test("Integration remains explicit, and only its exact pending receipt is awaited", async () => {
    const pending = status("a", 0, { finish_ok: false, integration: { state: "pending", receipt: "/private/integration-run.json",
      run_id: "/private/integration-run.json", started_at: null, elapsed_ms: null, skip_reason: null } });
    const f = fixture(pending);
    await f.emit("session_start");
    let reads = 0;
    f.read(async () => ++reads === 1 ? pending : status("a", 0, { integration: { ...status().integration, receipt: "/private/integration-run.json" } }));
    expect((await f.finish({ wait_ms: 1000 })).details.finish_ok).toBe(true);
    expect(f.units).toBe(0);
    expect(f.providerRequests).toBe(0);
  });

  test("observing an external pending Unit prevents automatic retry after its unknown outcome", async () => {
    const f = fixture(status("a", 0, { finish_ok: false, unit: { state: "pending", receipt: "/private/run.json", run_id: "/private/run.json",
      started_at: null, elapsed_ms: null, verdict: null, exception: null } }));
    await f.emit("session_start");
    await expect(f.finish()).rejects.toThrow('"outcome":"timeout"');
    f.set(status("a", 0, { finish_ok: false, unit: { state: "unverified", receipt: "/private/run.json", verdict: null, exception: null } }));
    await expect(f.finish({ wait_ms: 100 })).rejects.toThrow('"finish_ok":false');
    expect(f.units).toBe(0);
  });

  test("legacy pending evidence can be inspected without waiting but cannot be joined without run identity", async () => {
    const f = fixture(status("a", 0, { finish_ok: false, unit: { state: "pending", receipt: "/private/legacy-run.json", verdict: null, exception: null } }));
    await f.emit("session_start");
    await expect(f.finish()).rejects.toThrow("elapsed unknown");
    await expect(f.finish({ wait_ms: 100 })).rejects.toThrow("pending run identity unavailable");
    expect(f.units).toBe(0);
  });

  test("epoch and invalidation diagnostics reach the plugin summary", async () => {
    const f = fixture(status("a", 0, { invalidation: { reason: "observed setup entries changed", changed_keys: ["doc/settings/control"], changed_fields: ["settings"] },
      epoch_transition: { from: "epoch-0", to: "epoch-1", reason: "unchanged setup; receipts remain applicable" } }));
    await f.emit("session_start");
    const result = await f.finish();
    expect(result.details.summary).toContain("Core epoch epoch-0 → epoch-1");
    expect(result.details.summary).toContain("observed setup entries changed");
    expect(result.details.summary).toContain("doc/settings/control");
  });

  test("instance epoch changes are observed even if identity and generation were reused", async () => {
    const f = fixture();
    await f.emit("session_start");
    const next = status(); next.instance.epoch = "epoch-2";
    f.set(next);
    f.unit(async () => {});
    await f.emit("tool_result", { toolName: "write" });
    expect(f.units).toBe(1);
  });

  test("coverage gaps are shown but never independently block finishing", async () => {
    const f = fixture(status("a", 0, { coverage_gaps: ["the sample extension (backend: Terminals in sample-core) has no tests installed"] }));
    await f.emit("session_start");
    const result = await f.finish();
    expect(result.details.finish_ok).toBe(true);
    expect(result.details.summary).toContain("Coverage gaps: the sample extension (backend: Terminals in sample-core) has no tests installed");
  });

  test('zero changed gaps still shows all installed no-tests gaps without a new gate', async () => {
    const gap = 'the sample extension (backend: Terminals in sample-core) has no tests installed';
    const f = fixture(status('a', 0, { coverage_gaps: [], coverage_gaps_total: [gap] }));
    await f.emit('session_start');
    const result = await f.finish();
    expect(result.details.finish_ok).toBe(true);
    expect(result.details.summary).toContain('0 of the extensions changed since the last check have no tests');
    expect(result.details.summary).toContain('1 installed extension has no tests in total');
    expect(result.details.summary).toContain(gap);
  });

  test('legacy absent and explicit unknown totals are unknown, not zero; attested zero is zero', async () => {
    for (const extra of [{}, { coverage_gaps_total: null }, { coverage_gaps_total: [] }]) {
      const f = fixture(status('a', 0, extra));
      await f.emit('session_start');
      const result = await f.finish();
      expect(result.details.finish_ok).toBe(true);
      expect(result.details.summary).toContain('coverage_gaps_total' in extra && Array.isArray(extra.coverage_gaps_total)
        ? '0 installed extensions have no tests in total' : 'installed extensions with no tests in total: unknown');
    }
  });

  test('malformed installed total cannot be presented as verified evidence', async () => {
    const f = fixture(status('a', 0, { coverage_gaps_total: 0 }));
    await f.emit('session_start');
    await expect(f.finish()).rejects.toThrow('no tests in total: unknown');
  });

  test("RPC required-followup scope notice is not hidden by an accepted finish", async () => {
    const reason = "NOT VERIFIED: rule not active for vqro-launched Pi agents yet";
    const f = fixture(status("a", 0, { not_verified_reasons: [reason] }));
    await f.emit("session_start");
    expect((await f.finish()).details.summary).toContain(reason);
  });

  test("stale Performance is disclosed as NOT VERIFIED but never blocks finish", async () => {
    const f = fixture(status("a", 0, { performance: { recommended: false, why: "", state: "stale" } }));
    await f.emit("session_start");
    const result = await f.finish();
    expect(result.details.finish_ok).toBe(true);
    expect(result.details.summary).toContain("Performance STALE (NOT VERIFIED: result is from an older setup)");
    expect(result.details.summary).toContain("never blocking");
  });

  test("unknown setup identity cannot grant a clean finish", async () => {
    const f = fixture(status("a", 0, { setup_id: null }));
    await f.emit("session_start");
    await expect(f.finish()).rejects.toThrow("setup identity is unknown");
    expect(f.units).toBe(0);
  });

  test("unknown/custom tool changes are caught by final-boundary rescan", async () => {
    const f = fixture();
    await f.emit("session_start");
    f.set(status("c", 2));
    await f.emit("tool_result", { toolName: "custom_installer" });
    expect(f.units).toBe(0);
    await f.emit("agent_before_settle", { entries: [] });
    expect(f.units).toBe(1);
  });

  test("checker error remains NOT VERIFIED and finish is a real tool error", async () => {
    const f = fixture();
    f.read(async () => { throw new Error("endpoint unavailable"); });
    await f.emit("session_start");
    const final = await f.emit("agent_before_settle", { entries: [] });
    expect(final.entries.at(-1).content).toContain("NOT VERIFIED");
    expect(final.entries.at(-1).details.finish_ok).toBe(false);
    await expect(f.finish()).rejects.toThrow('"finish_ok":false');
    expect(f.providerRequests).toBe(0);
  });

  test("Unit failure is not retried for the same identity and cannot finish cleanly", async () => {
    const failed = status("b", 1, { finish_ok: false, unit: { state: "fail", receipt: "/private/fail.json", verdict: "fail", exception: null } });
    const f = fixture();
    await f.emit("session_start");
    f.set(failed);
    f.unit(async () => {});
    await Promise.all([f.emit("tool_result", { toolName: "edit" }), f.emit("tool_result", { toolName: "bash" })]);
    const final = await f.emit("agent_before_settle", { entries: [] });
    expect(final.entries.at(-1).content).toContain("Unit FAIL");
    expect(f.units).toBe(1);
    await expect(f.finish()).rejects.toThrow('"finish_ok":false');
    expect(f.units).toBe(1);
  });

  test("timed out Unit is unknown, not replayed, and a concurrent setup change is not blessed", async () => {
    const f = fixture();
    await f.emit("session_start");
    f.set(status("b", 1));
    f.unit(async () => { throw new Error("Unit timed out"); });
    await f.emit("tool_result", { toolName: "bash" });
    expect(f.statuses.at(-1)).toContain("NOT VERIFIED");
    // Recovery cannot reuse the old PASS after an uncertain latest attempt.
    f.set(status("b", 1));
    await expect(f.finish()).rejects.toThrow('"finish_ok":false');
    expect(f.units).toBe(1);
    const prompt = (await f.emit("before_agent_start", { systemPrompt: "base" })).systemPrompt;
    expect(prompt).toContain("Current setup policy ON");
    expect(prompt).toContain("vqro_setup_finish is required");
    f.set(status("b", 1, { unit: { state: "pass", current: true, receipt: "/fresh-unit.json", verdict: "pass", exception: null } }));
    expect((await f.finish()).details.finish_ok).toBe(true);
    expect(f.units).toBe(1); // A different fresh receipt resolves uncertainty; no command replay.
    f.set(status("c", 2));
    f.unit(async () => { f.set(status("d", 3, { finish_ok: false })); });
    await f.emit("tool_result", { toolName: "write" });
    expect(f.statuses.at(-1)).toContain("setup changed during Unit");
    expect(f.statuses.at(-1)).toContain("NOT VERIFIED");
  });

  test("malformed/inconsistent status and stale exceptions never grant finish", async () => {
    for (const invalid of [{}, status("a", 0, { unit: { state: "missing", receipt: null, exception: null } }),
      status("a", 1, { unit: { state: "fail", receipt: "/fail", exception: { reason: "accepted", setup_id: "a".repeat(64), generation: 0, accepted_by: "owner" } } })]) {
      const f = fixture(invalid);
      await f.emit("session_start");
      await expect(f.finish()).rejects.toThrow('"finish_ok":false');
    }
  });

  test("a stale Integration path is not mistaken for current evidence", async () => {
    const f = fixture(status("a", 0, { finish_ok: false, integration: { state: "stale", receipt: "/old.json", skip_reason: null } }));
    await f.emit("session_start");
    await expect(f.finish()).rejects.toThrow('"finish_ok":false');
    expect(f.statuses.at(-1)).toContain("NOT VERIFIED: result is from an older setup");
    f.set(status("a", 0, { integration: { state: "stale", receipt: "/old.json", skip_reason: null } }));
    await expect(f.finish()).rejects.toThrow("inconsistent finish approval");
  });

  test("Integration absence refuses finish; explicit skip and current human exception are reported", async () => {
    const f = fixture(status("a", 0, { finish_ok: false, integration: { state: "missing", receipt: null, skip_reason: null } }));
    await f.emit("session_start");
    await expect(f.finish()).rejects.toThrow('"finish_ok":false');
    f.set(status("a", 0, { unit: { state: "fail", receipt: "/fail", verdict: "fail", exception: { reason: "human reviewed", setup_id: "a".repeat(64), generation: 0, accepted_by: "owner" } },
      integration: { state: "skipped", receipt: null, skip_reason: "theme-only change" } }));
    const result = await f.finish();
    expect(result.details.finish_ok).toBe(true);
    expect(result.details.summary).toContain("Unit FAIL");
    expect(result.details.summary).toContain("theme-only change");
  });

  test("requirement defaults off only by backend policy; OFF is not a fabricated pass", async () => {
    const f = fixture(status("a", 0, { require_unit: false, finish_ok: true,
      unit: { state: "missing", receipt: null, verdict: null, exception: null } }));
    f.ctx.hasUI = false;
    await f.emit("session_start");
    const result = await f.finish();
    expect(result.details.finish_ok).toBe(true);
    expect(result.details.summary).toContain("NOT VERIFIED");
    expect(result.details.summary).toContain("requirement OFF");
    expect(f.stderr.length).toBeGreaterThan(0);
    expect(f.units).toBe(0);
  });
});
