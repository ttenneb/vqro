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
those optional hints without deriving availability from provider/model names. Current-but-unoffered models
remain visible as current state, never as a native switch choice.

Bounds are **4096 models** and **53,248 bytes** (52 KiB) of compact UTF-8 choice JSON. Pi's inspected native picker
has no comparable count cutoff; these are vqro metadata bounds, not native restrictions. The complete recorded
457-model catalogue fits, including all OpenAI/OpenRouter entries. The byte bound reserves12 KiB inside the core's
64 KiB data cap; the Rust bridge's existing outer60 KiB publication guard remains unchanged. Each omitted
record is disclosed as **N more models not shown**, with the numeric limits, never silently dropped. Revisions
and native membership guards are preserved; an unknown/unoffered choice is rejected before `set_model`.

Models absent from this running snapshot cannot be classified per model as another account versus startup
configuration: Pi RPC does not expose that evidence. Settings therefore gives one general Accounts → Sign in… / New Pi agent… /
Restart agent… line, with no promise any action enables a model. Restart preserves the current runtime/model/account;
it is not a model/account-switch workaround. A complete unauthenticated/other-account native catalogue with
qualified per-model requirements remains a separate future adapter/plugin seam, not part of this fix.

## Offline regressions

- `tests/pi_configuration.rs`: all457 recorded choices are switchable; unoffered current model refuses; bounded
  catalogues disclose exact omission counts and stay within both limits.
- `src/bin/vqro-bridge-pi/tests.rs:full_recorded_model_catalogue_survives_resource_facts_budget`: full catalogue
  survives actual resource-facts serialization below60 KiB.
- `tests/test_pi_models.py`: equivalent Python regressions, including OpenAI after the former cutoff.
- `tests/test_pi_provider.py`: recorded-catalogue subprocess/provider check, observed setter readback and stale
  refusal, using only the fake Pi runtime.
- `tests/test_agents.py:test_model_choices_group_by_declared_provider_and_report_native_availability`: provider
  groups, per-choice status, account/restart guidance and exact resource/revision guards.

The new behavioural tests were run RED before implementation. No native model calls or real sessions were used.
