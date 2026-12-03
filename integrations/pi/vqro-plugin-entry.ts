// Measured native child template. A renders these expressions; nothing references this source as native config.
// Requested flags are loaded constants, NOT current qualification or grants. Raw observations are consumer-gated.
const CONFIG: any = /* VQRO_PLUGIN_CONFIG */ null;
const PACKAGE_ROOT: string | null = /* VQRO_PLUGIN_PACKAGE_ROOT */ null;

// The optional loader is a unit-test seam, never selected through environment/config or used for discovery.
export default async function entry(pi: any, load: (specifier: string) => Promise<any> = specifier => import(specifier)) {
  const env = process.env;
  const text = (value: unknown) => typeof value === "string" && value.length > 0 &&
    Buffer.byteLength(value, "utf8") <= 4096 && !/\p{Cc}/u.test(value);
  const endpoint = env.VQRO_SOCKET, proof = env.VQRO_OBSERVATION_CONTEXT;
  // Dormant before ANY module load, filesystem/transport work or native callback registration.
  if (!text(endpoint) || !text(proof) || !CONFIG || CONFIG.v !== 1 || !text(PACKAGE_ROOT) ||
      !["pi", "pi1"].includes(CONFIG.runtime) || !CONFIG.binding || !CONFIG.requested) return;
  const flags = {identity_restore: CONFIG.requested.identity_restore === true, state: CONFIG.requested.state === true};
  if (!flags.identity_restore && !flags.state) return;
  try {
    const {pathToFileURL} = await load("node:url"), {join} = await load("node:path");
    const helper = (name: string) => pathToFileURL(join(PACKAGE_ROOT!, "integrations", "pi", name)).href;
    const {installedCandidates} = await load(helper("vqro-plugin.ts"));
    // Selection/legacy-owner check ONLY; no fictitious qualification projections are supplied or inferred.
    const owner = installedCandidates(CONFIG.runtime, CONFIG.binding, [], env).owner;
    if (owner !== "installed" && owner !== "hand-metadata") return;
    let version: unknown = null;
    try {version = (await load("@earendil-works/pi-coding-agent")).VERSION;} catch { /* missing native API stays unknown */ }
    const {PiMetadataScopes, PiMetadataWire} = await load(helper("vqro-plugin-metadata.ts"));
    const {randomUUID} = await load("node:crypto"), {performance} = await load("node:perf_hooks");
    const scopes = new PiMetadataScopes(CONFIG.binding, randomUUID(), randomUUID(), version);
    const wire = new PiMetadataWire(), selected = {endpoint, proof};
    for (const name of ["session_start", "session_shutdown", "agent_start", "agent_settled", "ui_prompt_start", "ui_prompt_end"]) {
      pi.on(name, (event: any, ctx: any) => {
        const started = performance.now();
        try {wire.publish(scopes.plan(name, event, ctx, flags), selected, started, name === "session_shutdown");}
        catch { /* no raw native values/proof, authority fallback, retry or lifecycle claim */ }
      });
    }
    // Inbox/testing/accounts composition is a subsequent source slice, not claimed active by this metadata entry.
    // They use baked requested flags at next start; inbox authority additionally remains fresh server-enforced.
  } catch { /* Bad/missing assets stay inactive. This loader does not repair, probe or discover replacements. */ }
}
