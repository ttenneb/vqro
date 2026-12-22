# Pi model and thinking at launch

`pi.new` (RPC) and `tier1.pi` / `terminal-agents.pi` accept independently optional
`model` and `thinking`, alongside the shared [placement](launch-placement.md).
They use the selected, approved runtime's **literal argv**, not a shell command,
new executable, global runtime-settings edit or post-launch automatic configure.
Runtime and account popups preserve both values.

```sh
vqro run pi.new '{"runtime":"pi","model":"anthropic/claude-sonnet-4-5","thinking":"high","account":"normal"}'
vqro run pi.new '{"runtime":"pi","thinking":"high","account":"normal"}'
```

For `pi.new`, explicit **script interaction** requires `runtime` when multiple
runtimes are configured. `vqro run` and `vqro call command.invoke` select it
independently of TTY and `context.layout`; supplying placement context cannot open
a chooser. The pre-effect `invalid` refusal says nothing launched and carries one
`data.next` JSON alternative selecting the first configured runtime, plus literal
`argv`. The CLI displays the refusal and one separate `next:` line. Error
`data.runtimes` lists configured names/providers/models (omitted selectors mean
native defaults). Ordinary interactive UI invocations keep the chooser.
If account policy requires a chooser, script interaction similarly returns
`account required; nothing launched.` and the exact selected-runtime/`account:"normal"`
alternative. Selectable accounts are in `data.accounts`, never a script popup.
Legacy interactive errors keep their existing inline wording. `--legacy-interaction`
is the explicitly named compatibility path, not a script safety guarantee. Known provider conflicts and account-bound argv admission
happen before a round-robin cursor is committed; refused selections consume no turn
in that rotation. Later launch failures retain the existing consumed-choice behaviour.

`pi.new` never changes a pinned `--provider` for a model override. An explicitly
qualified different provider is a `conflict`; so is an unqualified model exactly
configured in another runtime with a different pinned provider. The error names
a matching configured runtime and supplies one safe `data.next` JSON alternative
(displayed on the CLI's second line); full choices remain in error `data.runtimes`. If none matches, the alternative
selects the original runtime without overriding its configured model.
Other unqualified selectors retain native Pi
resolution/error behaviour; these checks do not claim a launch-time model catalogue.
A provider-neutral runtime leaves provider resolution to Pi. This additional
cross-runtime conflict check applies to `pi.new`, not the Tier-1 launchers.

These are argument examples, not approval of a provider, model, account or spend.
Use only the trial owner's approved choices. Omitting either option keeps that
option in the configured argv unchanged. Supplying one replaces only its own
existing `--model VALUE` / `--model=VALUE` or `--thinking` forms, and appends the
native flag and value as separate argv elements. Other flags stay literal.

- `model`: 1–256 ASCII letters/digits/dot/underscore/slash/hyphen, starting with a
  letter or digit. Exact IDs and simple native selectors are supported. Globs,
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

With overrides, the result includes:

```json
{"configuration":{"requested":{"model":"sonnet","thinking":"high"},"observed":{"model":"resolved-native-id","provider":"anthropic","thinking":"medium"},"comparison":{"model":"differs","thinking":"differs"},"state":"observed","source":"runtime-session","session":"native-session-id"}}
```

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
