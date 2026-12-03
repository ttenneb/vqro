// Inert Pi package foundations. No config/file/transport/provider work or native registrations.
// Wire types mirror contract §15; A owns policy validation and C resolves the installed snapshot.
// Pass only their projected DTOs, NEVER a raw registry/catalogue or an environment-derived admission.
export type PiRuntime = "pi" | "pi1";
export type Feature = "identity_restore" | "state" | "inbox" | "testing" | "accounts" | "shared_tasks";
export type PackageBinding = Readonly<{
  v: 1; kind: "package"; profile: string; profile_revision: number;
  package_id: string; asset_revision: string; selection: "installed" | "injected";
}>;
export type FeatureProjection = Readonly<{
  profile: string; profile_revision: number; runtime: string; family: string; native_mode: string;
  package_id: string; asset_revision: string; feature: string;
  requested: boolean; supported: boolean; qualified: boolean; admitted: boolean;
  reasons: readonly string[]; qualification: unknown;
}>;
export type Environment = Readonly<Record<string, string | undefined>>;
export type ActivationCandidates = Readonly<{
  owner: "none" | "hand-metadata" | "installed";
  identity_restore: boolean; state: boolean; inbox: boolean; testing: boolean; accounts: boolean;
  reason: string;
}>;

const inactive = (reason: string): ActivationCandidates => ({
  owner: "none", identity_restore: false, state: false, inbox: false, testing: false, accounts: false, reason,
});
const text = (value: unknown, max: number): value is string => typeof value === "string" && value.length > 0 &&
  Buffer.byteLength(value, "utf8") <= max && !/[\u0000-\u001f\u007f]/.test(value);
const sameKeys = (value: object, keys: string[]) => Object.keys(value).sort().join(",") === keys.sort().join(",");

/**
 * Client-side prerequisites ONLY, not activity/authority. Metadata still requires verified observation hello
 * and consumer admission. Launch features still require their native context plus CURRENT server admission
 * (including receive grant for inbox). This function does not fetch/create/repair any of them.
 *
 * It selects the INSTALLED entry only. Injected/legacy handlers retain their separate existing owner.
 */
export function installedCandidates(runtime: PiRuntime, binding: PackageBinding | null,
                                    projections: readonly FeatureProjection[], env: Environment): ActivationCandidates {
  try {
    if (runtime !== "pi" && runtime !== "pi1") return inactive("unsupported_runtime");
    if (!binding) return inactive("no_projected_binding");
    if (!Array.isArray(projections) || projections.length > 16) return inactive("invalid_projected_features");
    const endpoint = env.VQRO_SOCKET;
    if (!text(endpoint, 4096)) return inactive("no_endpoint");
    const observation = text(env.VQRO_OBSERVATION_CONTEXT, 4096);
    const launch = text(env.VQRO_AGENT, 64) && text(env.VQRO_PRINCIPAL, 256) && text(env.VQRO_TIER1_LAUNCH, 128);
    if (!observation && !launch) return inactive("no_vqro_context");
    if (!binding || binding.v !== 1 || binding.kind !== "package" || !text(binding.profile, 64) ||
        !Number.isSafeInteger(binding.profile_revision) || binding.profile_revision <= 0 ||
        binding.package_id !== `vqro.${runtime}` || !text(binding.asset_revision, 128) || binding.selection !== "installed") {
      return inactive("invalid_projected_binding");
    }
    const raw = env.VQRO_PLUGIN_SELECTION;
    let selected = false;
    if (raw !== undefined) {
      if (!text(raw, 2048)) return inactive("invalid_selection");
      const marker = JSON.parse(raw);
      if (!marker || typeof marker !== "object" || Array.isArray(marker) || marker.v !== 1) return inactive("invalid_selection");
      if (marker.source === "injected" && sameKeys(marker, ["v", "source"])) return inactive("injected_owner");
      if (!sameKeys(marker, ["v", "source", "profile", "revision", "package_id", "asset_revision"]) ||
          marker.source !== "installed" || binding.selection !== "installed" || marker.profile !== binding.profile ||
          marker.revision !== binding.profile_revision || marker.package_id !== binding.package_id ||
          marker.asset_revision !== binding.asset_revision) return inactive("selection_mismatch");
      selected = true;
    } else if (env.VQRO_AGENT || env.VQRO_TIER1_LAUNCH) {
      return inactive("legacy_launch_owner");
    }
    const allowed = (feature: Feature) => {
      const rows = projections.filter(row => row.feature === feature);
      if (rows.length !== 1) return false; // duplicate projections are never a preference rule
      const row = rows[0];
      return row.profile === binding.profile && row.profile_revision === binding.profile_revision &&
        row.runtime === runtime && row.family === "pi" && row.package_id === binding.package_id &&
        row.asset_revision === binding.asset_revision && row.requested === true && row.supported === true &&
        row.qualified === true && row.admitted === true;
    };
    return {
      owner: selected ? "installed" : "hand-metadata",
      identity_restore: observation && allowed("identity_restore"),
      state: observation && allowed("state"),
      inbox: selected && launch && allowed("inbox"),
      testing: selected && launch && allowed("testing"),
      accounts: selected && launch && runtime === "pi1" && allowed("accounts"),
      reason: "prerequisites_only_not_authority",
    };
  } catch {
    return inactive("invalid_context"); // no raw env, profile or native value in diagnostics
  }
}

export type NativeState = "running" | "requires_action" | "idle" | "unknown";
/** Native event mapping only. undefined is NotApplicable, never an identity Unknown or synthetic end. */
export function stateForEvent(event: string, ctx: {isIdle?: () => boolean}): NativeState | undefined {
  if (event === "agent_start") return "running";
  if (event === "agent_settled") return "idle";
  if (event === "ui_prompt_start") return "requires_action";
  if (event !== "session_start" && event !== "ui_prompt_end") return undefined;
  try {
    const idle = ctx.isIdle?.();
    return idle === true ? "idle" : idle === false ? "running" : "unknown";
  } catch {
    return "unknown";
  }
}
