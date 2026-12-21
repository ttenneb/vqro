# Pi model settings: catalogue source and native limits

## Evidence (read-only package inspection, 2026-12-19)

The configured `pi1` wrapper selects the separately installed **1.5.2** package and one shared native
configuration directory, regardless of `--provider`. The default `pi` package is **0.87.0**; its equivalent
paths were also inspected, but it is not the executable in the configured launcher.
Paths below are relative to the **Pi1.5.2** package; no live core, credentials, sessions or model requests were inspected.

- `dist/modes/interactive/components/model-selector.js:106`: Pi's native picker starts with
  `modelRuntime.getAvailableSnapshot()`, without a first-64 limit.
- `dist/modes/rpc/rpc-mode.js:387–405`: `set_model` and `get_available_models` use that same
  availability snapshot. `set_model` requires exact provider/ID membership; switching providers is allowed.
- `dist/core/agent-session.js:2110–2127`: native `setModel` also checks provider auth, then updates the
  model/transcript/thinking and emits selection. It does not inherently require a restart for a provider switch.
- `dist/core/model-runtime.js:180–208,332–333`: the snapshot is availability/auth-qualified across providers,
  not filtered to the agent's current provider. Catalogue refresh also asks native providers about auth.
- vqro's `extensions/pi.py:72–92` and `extensions/agent_launch.py:40–49` accept literal launch overrides;
  they do not maintain an independent model catalogue. The launch-settings change in this checkout is
  `8aea0312`, not the unrelated log commit `7bcc0318` mentioned in the original report.

## What the reported launch picker actually is

An explicitly authorized, read-only inspection of **only** `doc/settings/pi` runtime names and nonsecret
model/provider/mode/thinking argv flags found three configured runtime entries. The two normal entries are
`Pi (Opus 5.5)` (`--provider anthropic --model claude-opus-5-5 --thinking medium`) and
`Pi (cheap test: gpt-6-luna)` (`--provider openai-codex --model gpt-6-luna --thinking low`), both `pi1 --mode rpc`.
`extensions/pi.py:76–80` renders these saved runtime entries in its **New Pi agent** chooser. That chooser
is **not** a model catalogue, does not query native availability, and is not proof the running agent can
switch to the saved startup model. No credential, account registry or session file was inspected.

The wrapper uses the same native configuration-directory selector for both normal runtime entries; the
provider/model flags choose startup intent. Named accounts add a native provider alias
(`extensions/pi_accounts/index.mjs:71–77`) but do not remove other provider catalogues. These facts do **not**
prove the particular running agent's available credentials or isolation. Therefore the UI must not claim
“this agent only has Anthropic credentials” or promise restart can select another runtime. Missing native
availability remains unknown; **New Pi agent…** is the existing action for choosing another configured runtime.

Before this change, both `src/bin/vqro-bridge-pi/configuration.rs` and
`extensions/pi_bridge/control.py` took only the first **64** native models, then inserted the current model even
if it was not offered. `extensions/agents.py:settings_panel` rendered only those declarations; it did not filter
OpenAI itself. A provider after that cutoff disappears despite being natively switchable.

This is a proven defect, **not a verified diagnosis of the human's particular running session**. The recorded
457-model Pi 1.5.2 catalogue actually includes eight `openai-codex` models in its first64; its later OpenRouter
OpenAI models were cut. A synthetic catalogue with OpenAI after80 Anthropic models reproduces the reported
symptom. Actual account/auth configuration or native catalogue refresh can independently explain missing models;
these were deliberately not inspected. The recorded catalogue qualifies shape/size, not current access.

## Fix and limits

Both bridges use the native snapshot only. Choices preserve native provider/ID as an opaque JSON pair, group
by provider, and explicitly report `choice_status:"switchable_now"`. The generic Agent settings renderer uses
those optional hints without deriving availability from provider/model names. A read-only `value_label` row
names current-but-unoffered/undisplayed models, never adding them as native switch choices.

Named-account startup metadata is a separate evidenced restriction: the shipped native plugin accepts new
input only on the account's bound alias (`extensions/pi_accounts/index.mjs:50–59`). Other native model choices
stay visible with `status:"not_usable_with_account"` and the explicit new-input warning; setters refuse them
before native transport. Shared-login choices keep the default status. This distinguishes native selection
availability from next-turn usability, without inspecting auth or promising to switch accounts. The binding
stays private adapter state; no new account identity/provenance facts or restart comparison fields are added.

Bounds are **4096 models** and **53,248 bytes** (52 KiB) of compact UTF-8 choice JSON. Pi's inspected native picker
has no comparable count cutoff; these are vqro metadata bounds, not native restrictions. The complete recorded
457-model catalogue fits, including all OpenAI/OpenRouter entries. A second, complete-publication budget
checks **65,536 bytes** using the actual Python SDK UTF-8 JSON separators, conservatively above Rust/core's
compact serialization. This replaces the old Rust drop-all-config guard with checked projection, not a
headroom assumption. The calculation includes native summaries, commands, configuration, per-choice account
warnings and the notice itself. Model choices shrink first with exact **N more models not shown** disclosure;
commands/other configuration shrink with incomplete markers only if no model choices can fit. If necessary,
native summaries become explicitly unknown rather than disconnecting, hiding the notice or claiming answered
requests/empty queues. The native catalogue is retained and choices return when pressure falls. Setters
recheck membership in the current bounded publication as well as native offers; removed choices cannot reach
`set_model`. Exceptional optional-fact overflow is explicitly marked, not a promise of complete observations.

Models absent from this running snapshot cannot be classified per model as another account versus startup
configuration: Pi RPC does not expose that evidence. Settings therefore gives one general Accounts → Sign in… / New Pi agent… /
Restart agent… line, with no promise any action enables a model. Restart preserves the current runtime/model/account;
it is not a model/account-switch workaround. A complete unauthenticated/other-account native catalogue with
qualified per-model requirements remains a separate future adapter/plugin seam, not part of this fix.

## Existing-facts Settings labels (#174 option 1, 2026-12-21)

The agents extension renders native offers as **Can select**, future-turn intent as **Next turn** (Codex), and
positive `not_usable_with_account` restrictions as read-only **Needs another account** badges. Restricted values
are absent from selects and `agents.configure` refuses both direct and stale actions before resource invocation.
Absent/unknown status is **Access unreported**; explicit config without a model declaration (including Claude's
empty config) exposes a read-only **Model catalogue not reported** row without inventing a native setting.
Current-only values and exact omission counts remain visible; long source explanations are in collapsed Details.

Account Details reuses `snapshot`, `selection_problem` and `credential_identity` only for nonsecret reference
metadata: duplicate references count once within the current declared runtime/issuer/kind/host namespace, invalid
routes do not count, and unknown/contradictory registry context stays unreported. Counts do not claim alternatives,
authentication, capacity or model entitlement. No names/prefix heuristics, private-reference output, new models,
credential/native probes, launch/restart action or input replay is added. The full native-catalogue seam is deferred.

## Offline regressions

- `tests/pi_configuration.rs`: all457 recorded choices are switchable; unoffered current model refuses; bounded
  catalogues disclose exact omission counts and stay within both limits.
- `src/bin/vqro-bridge-pi/tests.rs:full_recorded_model_catalogue_survives_resource_facts_budget`: full catalogue
  survives actual resource-facts serialization below60 KiB.
- `tests/test_pi_models.py`: equivalent Python regressions, including OpenAI after the former cutoff, named
  account refusal and actual SDK validation under combined command/request pressure with Unicode/escaping.
- Rust `review_*` component tests: combined publication pressure preserves exact omissions, named-account
  choices remain visible/qualified, and a refused cross-provider setter writes nothing to the fake runtime.
- `tests/test_pi_provider.py`: recorded-catalogue subprocess/provider check, observed setter readback and stale
  refusal, using only the fake Pi runtime.
- `tests/test_agents.py:test_model_choices_group_by_declared_provider_and_report_native_availability`: provider
  groups, per-choice status, account/restart guidance and exact resource/revision guards.

The new behavioural tests were run RED before implementation. No native model calls or real sessions were used.
