# Pi model and thinking at launch

## One script launch rule

Use **`pi.new` with `model:"provider/id"`**. Runtime labels are optional explicit
disambiguators, not model names. Use an actually approved provider/model:

```sh
vqro run pi.new '{"model":"anthropic/claude-sonnet-4-5","thinking":"high","account":"normal"}'
```

1. Exactly one configured runtime with that literal `--provider` wins.
2. Only if none match, exactly one provider-neutral runtime wins. The default
   unpinned `pi` profile supports this native capability.
3. Several matching pins, several neutral profiles, or no compatible profile
   refuse before launch. Different-provider profiles never qualify; labels and
   configured default models never break ties. Add `runtime` only to explicitly
   choose a compatible profile. A conflicting explicit runtime/account refuses.

The checked intent becomes native **`--provider <provider> --model <id>`** in the
selected profile's literal argv. No settings are changed, executable synthesized,
post-launch setter called or prompt sent. Other flags stay literal. `thinking` is
independent: supplying it replaces its own flag; omission preserves the selected
profile's configured level/native defaults. Native resolution/clamping remains
visible, not a promise of model availability or authentication.

`account:"normal"` explicitly uses shared native login. Omit account to retain
existing ask/capacity/round-robin policy, now restricted to named accounts declaring
the requested base provider. With no registered Pi accounts and default ask policy,
omitted account retains the existing shared-login default, not an authentication
claim. A nonempty Pi registry with no compatible account instead asks/refuses,
never silently choosing shared login. A named account uses base `provider/id` plus its separate account ID; the
native plugin selects that model on its account alias. Account aliases are not
another public launch spelling and do not infer an account.

`vqro run` / `vqro call command.invoke` use explicit **script interaction** regardless
of TTY or `context.layout`; placement context cannot enable a chooser. Pre-effect
refusals say nothing launched and carry bounded `data.runtimes`/`data.accounts`
and one display-only `data.next` with literal argv. The CLI prints one separate
`next:` line. Ambiguity suggests an explicit candidate; no compatible profile
points to read-only `vqro help pi.configure`, never a different-provider launch.
Required account choices preserve model/thinking/placement in the next action.
Conflicts and argv admission precede round-robin cursor writes. Later failed/unknown
admitted launches retain the consumed choice and are never automatically replayed.

No-model UI invocations keep the ordinary picker. Existing unqualified selectors
and single-default/explicit-runtime rules remain compatibility behaviour, with
native resolution and the prior configured cross-provider check; they never infer
providers from model names. `tier1.pi` / `terminal-agents.pi` remain the separate
native-TUI route using `doc/settings/tier1`, not this script profile router. Their
independent model/thinking overrides and shared [placement](launch-placement.md)
remain unchanged.

These are argument examples, not approval of a provider, model, account or spend.
Use only the trial owner's approved choices.

- `model`: 1–256 ASCII letters/digits/dot/underscore/slash/hyphen, starting with a
  letter or digit. For routing, the first slash separates a simple provider token
  from a nonempty ID; remaining slashes belong to that ID. Globs,
  whitespace and `:thinking` shorthand are deliberately refused: use the separate
  `thinking` field so model selection cannot implicitly request a different level.
- `thinking`: `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, or `max`.
- Invalid values, oversized resulting argv or an argv `--` end-of-options marker
  refuse before spawn. No option is silently dropped.

The flags and levels were verified with read-only installed `pi --help`
(version **0.87.0**) and `pi1 --help` (**1.5.2**). This qualifies flag spelling,
not model availability, account access, runtime wrappers or native startup on a
particular host. No installed agent/model was started for that check.

## Read what the runtime reported

Every post-spawn outcome includes selection intent, for example
`launch_selection:{runtime:"pi",source:"provider_neutral",provider:"anthropic"}`.
The selected name is plain display text in the notice, for example
`r2 started · Pi (Opus 5.5)` or `r2 started · setup unconfirmed · fake`, and is
retained through starting, partial setup and explicit finish. Scripts use
`launch_selection` and `setup_confirmed`, or the leading `<id> started` completion
state, never the display label. Selection intent is not native authentication/readiness evidence.

With overrides, the result also includes:

```json
{"configuration":{"requested":{"model":"sonnet","thinking":"high"},"observed":{"model":"resolved-native-id","provider":"anthropic","thinking":"medium"},"comparison":{"model":"differs","thinking":"differs"},"state":"observed","source":"runtime-session","session":"native-session-id"}}
```

For named accounts, the observed native provider is the actual account alias.
The existing literal `comparison.model` can therefore say `differs` from a base
provider request even with the correct model/account binding. Inspect the actual
model and account facts; vqro does not normalize aliases or probe authentication.

`observed` comes from a read of the resource's runtime-reported session facts
(`terminal-session` for tier 1); it is never copied from requested argv.
`state` is `observed`, `partial` or `unconfirmed` according to available fields.
Comparisons are `matches`, `differs` or `unknown`. A native fuzzy model selector
may legitimately resolve to a different ID; `differs` is not proof Pi ignored the
flag. Runtime clamping, unavailable facts and unknown provider identity remain
visible. Inspect the actual ID and level **before the first prompt**.

There is no automatic configure, message, retry or second spawn to make a result
match a request. RPC restore records the observed native model/effort, not a
requested value presented as evidence. Tier-1 restore retains the selected
literal argv; session facts, when reported, remain separate evidence.

## First-trial idle configure fallback

Keep the first trial on its fixed approved runtime argv. An existing workaround
is to launch **once**, leave the agent idle, inspect `resource.list {"id":"r2"}`
and its declared configuration choices (also `agents.config` in a UI), then call:

```sh
vqro run agents.configure '{"resource":"r2","id":"model","value":"<one declared model choice>"}'
vqro run agents.configure '{"resource":"r2","id":"thinking_level","value":"high"}'
```

Use only IDs/values declared by that exact agent. Verify idle before each change;
this sequence is not atomic configured-start, and the runtime still owns its idle
admission/race behaviour. Inspect the returned outcome and subsequent session
facts. Accepted/unknown is not proof of application; do not resend an uncertain
configuration operation automatically. Send the first prompt only after the
approved model and thinking are actually observed.

Codex, Claude Code and terminal-hosted Claude model/thinking launch overrides are
**not supported yet** and explicitly refuse before spawn. Their native
capabilities remain deferred, not silently emulated or dropped. Placement itself
is independent of runtime.
