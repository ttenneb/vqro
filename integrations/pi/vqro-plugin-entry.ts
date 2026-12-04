// Measured native child template. A renders these expressions; nothing references this source as native config.
// Requested flags are loaded constants, NOT current qualification or grants. Raw observations are consumer-gated.
const CONFIG: any = /* VQRO_PLUGIN_CONFIG */ null;
const PACKAGE_ROOT: string | null = /* VQRO_PLUGIN_PACKAGE_ROOT */ null;

// The optional loader is a unit-test seam, never selected through environment/config or used for discovery.
export default async function entry(pi: any, load: (specifier: string) => Promise<any> = specifier => import(specifier)) {
  const env = process.env;
  const text = (value: unknown, max = 4096) => typeof value === "string" && value.length > 0 &&
    Buffer.byteLength(value, "utf8") <= max && !/\p{Cc}/u.test(value) && Buffer.from(value, "utf8").toString("utf8") === value;
  const endpoint = env.VQRO_SOCKET, proof = env.VQRO_OBSERVATION_CONTEXT;
  const observation = text(proof);
  const launch = text(env.VQRO_AGENT, 64) && text(env.VQRO_PRINCIPAL, 256) && text(env.VQRO_TIER1_LAUNCH, 128);
  // Dormant before ANY module load, filesystem/transport work or native callback registration.
  if (!text(endpoint) || (!observation && !launch) || !CONFIG || CONFIG.v !== 1 || !text(PACKAGE_ROOT) ||
      !["pi", "pi1"].includes(CONFIG.runtime) || !CONFIG.binding || !CONFIG.requested) return;
  const testingSelection = CONFIG.requested.testing === true ? {
    extensions: env.VQRO_TESTING_EXTENSIONS_DIR, state: env.VQRO_TESTING_STATE_DIR, socket: env.VQRO_TESTING_SOCKET,
  } : null;
  const flags = {identity_restore: observation && CONFIG.requested.identity_restore === true,
    state: observation && CONFIG.requested.state === true};
  if (!flags.identity_restore && !flags.state && !CONFIG.requested.inbox && !CONFIG.requested.testing && !CONFIG.requested.accounts) return;
  try {
    const {pathToFileURL} = await load("node:url"), {join, isAbsolute} = await load("node:path");
    const asset = (...relative: string[]) => pathToFileURL(join(PACKAGE_ROOT!, ...relative)).href;
    const helper = (name: string) => asset("integrations", "pi", name);
    const {installedCandidates} = await load(helper("vqro-plugin.ts"));
    // Selection/legacy-owner check ONLY; no fictitious qualification projections are supplied or inferred.
    const owner = installedCandidates(CONFIG.runtime, CONFIG.binding, [], env).owner;
    if (owner !== "installed" && owner !== "hand-metadata") return;
    let version: unknown = null;
    try {version = (await load("@earendil-works/pi-coding-agent")).VERSION;} catch { /* missing native API stays unknown */ }
    const reported = text(version, 128) && version !== "0.0.0";
    // Every feature initialises independently: a missing optional module never disables raw metadata.
    if (flags.identity_restore || flags.state) {
      try {
        const {PiMetadataScopes, PiMetadataWire} = await load(helper("vqro-plugin-metadata.ts"));
        const {randomUUID} = await load("node:crypto"), {performance} = await load("node:perf_hooks");
        const scopes = new PiMetadataScopes(CONFIG.binding, randomUUID(), randomUUID(), version);
        const wire = new PiMetadataWire(), selected = {endpoint, proof};
        for (const name of ["session_start", "session_shutdown", "agent_start", "agent_settled", "ui_prompt_start", "ui_prompt_end"]) {
          pi.on(name, (event: any, ctx: any) => {
            const started = performance.now();
            try {wire.publish(scopes.plan(name, event, ctx, flags), selected, started, name === "session_shutdown");}
            catch { /* no raw values/proof, authority fallback, retry or lifecycle claim */ }
          });
        }
      } catch { /* No repair/discovery; other selected features remain independent. */ }
    }
    if (owner !== "installed" || !launch || !reported) return; // hand metadata NEVER gains inbox authority
    // Availability is not qualification. Pi0 has no account API; no shim/version substitution is attempted.
    if (CONFIG.requested.accounts === true && CONFIG.runtime === "pi1" && version === "1.5.2") {
      try {(await load(asset("extensions", "pi_accounts", "index.mjs"))).default(pi);} catch { /* unavailable */ }
    }
    if (CONFIG.requested.inbox === true) {
      try {
        const {createPlugin} = await load(helper("vqro-pull.ts"));
        // The package's independent observation lanes own BOTH metadata writers, even when either is OFF.
        createPlugin({}, {identity_restore: false, state: false})(pi);
      } catch { /* No grant creation or fallback. Pull's server-side take guard stays authoritative/fresh. */ }
    }
    if (CONFIG.requested.testing === true) {
      // C's installed-launch backend rechecks these exact roots/socket and five existing helpers before exec.
      // Capture all three BEFORE await; never discover/copy a backend, consult registry FS or use live defaults.
      const {extensions, state, socket} = testingSelection!;
      if (text(extensions) && isAbsolute(extensions) && text(state) && isAbsolute(state) &&
          text(socket) && socket === endpoint) {
        const context = {extensions_dir: extensions, state_dir: state, socket};
        try {(await load(helper("vqro-testing.ts"))).default(pi, context);} catch { /* unavailable, no fallback */ }
      }
    }
    // Client-only flags apply at next start; a running agent keeps its loaded set, with no stop promise.
  } catch { /* Bad/missing assets stay inactive. Never repair, probe or discover replacements. */ }
}
