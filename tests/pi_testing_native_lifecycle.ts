// Opt-in source-method control: actual installed AgentSession/Runtime, no constructor/auth/model/session IO.
// bun run tests/pi_testing_native_lifecycle.ts /explicit/pi/package
import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync, readFileSync, existsSync, watch, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { installTesting, executeTestingHelper } from '../integrations/pi/vqro-testing';

const pkg = resolve(process.argv[2] || (() => { throw Error('explicit installed package path required'); })());
const { AgentSession } = await import(pathToFileURL(join(pkg, 'dist/core/agent-session.js')).href);
const { AgentSessionRuntime } = await import(pathToFileURL(join(pkg, 'dist/core/agent-session-runtime.js')).href);
const version = JSON.parse(readFileSync(join(pkg, 'package.json'), 'utf8')).version;
assert.equal(version, '0.87.0', 'qualify another native source version explicitly');
const status = (id = 'a', generation = 0): any => ({ setup_id: id.repeat(64), generation, require_unit: true, finish_ok: false,
  instance: { socket: 'private:fixture', state_dir: '/private/state', extensions_dir: '/private/ext', epoch: 'e' },
  coverage_gaps: [], not_verified_reasons: [], unit: { state: 'stale', receipt: null, verdict: null, exception: null },
  integration: { state: 'missing', receipt: null, skip_reason: null }, performance: { recommended: false, why: '', state: 'missing' } });
let controls = 0;
for (const phase of ['status', 'unit']) for (const boundary of ['reload', 'replace', 'dispose']) {
  const root = mkdtempSync(join(tmpdir(), 'pi-session-methods-'));
  const ready = join(root, 'entered'), script = join(root, 'held.py');
  writeFileSync(script, `import os,pathlib,signal\np=pathlib.Path(${JSON.stringify(ready)})\nt=p.with_suffix('.tmp')\nt.write_text(str(os.getpid()))\nos.replace(t,p)\nsignal.pause()\n`);
  const entered = new Promise<void>(resolve => {
    const observer = watch(root, () => { if (existsSync(ready)) { observer.close(); resolve(); } });
  });
  const emergency = new AbortController();
  let child: Promise<any> | undefined, sampled = status(), holding = false;
  const hooks = new Map<string, Function>(), trace: string[] = [], notices: string[] = [];
  const turn = new AbortController();
  const ctx = { hasUI: true, get signal() { return turn.signal; }, ui: { setStatus(_key: string, text: string) { notices.push(text); } } };
  const held = (signal?: AbortSignal) => child = executeTestingHelper(script, [], 30000, signal || emergency.signal);
  installTesting({ on: (name: string, callback: Function) => hooks.set(name, callback), registerTool() {}, registerCommand() {} }, {
    status: async (_timeout, signal) => { if (holding && phase === 'status') await held(signal); return sampled; },
    unit: async (signal) => { await held(signal); }, stderr: text => notices.push(text),
  });
  const runner = {
    hasHandlers: (name: string) => hooks.has(name), getFlagValues: () => ({}),
    emit: async (event: any) => { trace.push(event.type); return await hooks.get(event.type)?.(event, ctx); },
    emitBoundary: async (event: any) => { trace.push(event.type); return await hooks.get(event.type)?.({ ...event, entries: [], continue: false }, ctx) || { entries: [] }; },
    invalidate: () => { assert.throws(() => process.kill(Number(readFileSync(ready, 'utf8')), 0)); trace.push('invalidate'); },
  };
  const session = Object.create(AgentSession.prototype);
  let releaseRun!: () => void, runEntered!: () => void;
  const activeRun = new Promise<void>(resolve => { releaseRun = resolve; });
  const running = new Promise<void>(resolve => { runEntered = resolve; });
  let aborted = false;
  Object.assign(session, {
    _extensionRunner: runner, _deferredSettledActions: [], _lastActivityOutcome: 'aborted',
    _finishCancelledRetry() {}, _flushPendingBashMessages() {}, _flushPendingCustomMessages() {},
    _commitBoundaryDrafts() {}, _buildBoundaryContext: () => ({ canContinue: false }),
    _emit() {}, abortRetry() {}, abortCompaction() {}, abortBranchSummary() {},
    _handlePostAgentRun: async () => false,
    agent: { state: { tools: [] }, hasQueuedMessages: () => false,
      prompt: async () => { await session._emitExtensionEvent({ type: 'agent_start' }); runEntered(); await activeRun; },
      abort: () => { if (!aborted) { aborted = true; turn.abort(); void session._emitExtensionEvent({ type: 'agent_end', messages: [{ role: 'assistant', stopReason: 'aborted' }] }).then(releaseRun); } },
    },
    dispose: () => { runner.invalidate(); trace.push('dispose'); },
  });
  try {
    await runner.emit({ type: 'session_start' });
    sampled = status('b', 1); holding = true;
    hooks.get('before_agent_start')!({ systemPrompt: 'fixture' }, ctx);
    await entered;
    const pid = Number(readFileSync(ready, 'utf8'));
    // A reported aborted outcome is not session teardown, even if native emits a boundary for it.
    await session._runBeforeSettleBoundary();
    assert.equal(process.kill(pid, 0), true, 'aborted outcome killed a session-owned setup helper');
    trace.length = 0;
    const run = session._runAgentPrompt([]);
    await running;
    await session.abort();
    await run;
    assert.deepEqual(trace, ['agent_start', 'agent_end', 'agent_settled']);
    assert.equal(process.kill(pid, 0), true, 'actual turn abort killed session-owned setup helper');
    holding = false;
    if (boundary === 'reload') {
      Object.assign(session, { settingsManager: { reload: async () => {} }, syncQueueModesFromSettings() {},
        _resourceLoader: { reload: async () => {} }, _extensionUIContext: {},
        _buildRuntime() { session._extensionRunner = { emit: async (event: any) => { trace.push('new:' + event.type); } }; },
        extendResourcesFromExtensions: async () => {},
      });
      await session.reload();
      assert.ok(trace.indexOf('session_shutdown') < trace.indexOf('invalidate'));
      assert.ok(trace.includes('new:session_start'));
    } else {
      const runtime = Object.create(AgentSessionRuntime.prototype); runtime._session = session;
      if (boundary === 'replace') await runtime.teardownCurrent('resume', '/private/replacement.jsonl');
      else await runtime.dispose();
      assert.ok(trace.indexOf('session_shutdown') < trace.indexOf('dispose'));
    }
    await child!.catch(() => {});
    assert.throws(() => process.kill(pid, 0));
    const published = notices.length;
    await Promise.resolve();
    assert.equal(notices.length, published);
    controls++;
  } finally { emergency.abort(); await child?.catch(() => {}); rmSync(root, { recursive: true, force: true }); }
}
console.log(JSON.stringify({ ok: true, native_source: version, controls, scope: 'actual source methods + controlled low-level agent; zero constructors/auth/model/session IO' }));
