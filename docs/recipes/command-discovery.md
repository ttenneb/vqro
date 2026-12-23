# Discover commands without guessing arguments

Start with the checked [identity/inbox recipe](agent-identity-inbox.md) and
[assigned-work return-report recipe](assigned-work-report.md). To wait for an agent
you launched, end your turn and let its settled notice wake you
([parent notices](automatic-parent-notices.md#waiting-for-an-agent-you-started-instead-of-polling)); do not poll. Discovering a command
is read-only; running it can change workspace state or send input. Never execute an
example unchanged against real sessions.

The trial's existing checked declarations cover `workspaces.add`, `workspaces.open`,
`workspaces.switch`, `tabs.show` and `tabs.close`. Their titles include JSON argument
examples; `tests/test_workspace_tabs.py` executes those exact examples on private
fixtures. For an atomic layout move, use the separately checked
[move-tab recipe](move-tab-workspace.md), not a show/close sequence.
For scripted Pi launches, use the [provider/id launch rule](pi-launch-settings.md):
`pi.new` selects one compatible configured runtime; labels only disambiguate.

Layout selection is explicit: `context.layout` names a layout, `context.tab_path`
is the zero-based index path to its tabs node, and `context.tab_index` selects a tab
in that node. These are not filesystem paths or evidence of caller identity. Read
current layout entries before selecting a target; do not guess paths from an old
example. Missing/ill-typed context is `invalid`; an observed target that moved can
be `conflict`.

## Bounded discovery

```text
vqro commands --prefix tabs. --limit 10
vqro commands --extension tabs --text close --details
vqro help tabs.close
vqro help workspaces.add --text
vqro help workspaces.switch
```

These are read-only queries against the configured local endpoint; they do not start
a core. Inventory output is one JSON page, bounded to 32 KiB. `total` counts all
matching live commands; a non-null `next_after` is the exclusive command name for
the next page. Pass it as **one** `--after` argument with the same filters (using
appropriate shell quoting, or an argument-vector API). No automatic page walk occurs;
concurrent registration/removal can change pages. `--extension` matches the verified
registering extension, not a command-name prefix.

Summary pages retain names, titles, owner, availability and input hints. `--details`
and per-command help additionally show extension-authored description, JSON args
schema, examples and an optional `careful` warning, when declared. `tabs.close` and `workspaces.switch` provide
structured versions of their existing checked trial examples. Metadata is optional:
null/empty in help means **not declared**, not that no arguments are needed. The
extension still validates its own arguments; schemas are descriptive and are never
fetched, resolved or executed by discovery. A row that cannot fit is an explicit
`too_large` error, not a shortened example. Older cores without paging support are
refused rather than silently returning an unfiltered inventory.

Default help remains JSON, with a `usage` argument vector and raw JSON `examples`.
`help <command> --text` is the short view: purpose, declared argument names, one literal
argv example, and at most one `Careful:` line. Missing metadata says `not declared`;
large documentation points back to full JSON help. The text example is still an
argument vector, never a shell command to evaluate.
Do not concatenate these values into an executable shell string. Only run an example after
substituting your actual observed selection and checking its effects.

## Non-breaking script invocation

`vqro run` and `vqro call command.invoke` select script interaction regardless
of TTY or layout context. Every command still dispatches without a script declaration;
there is no strict variant or qualification admission check. Script-aware handlers refuse
required choices before effects. Otherwise a returned chooser request becomes an error,
not an opened picker or an unanswered wait. That generic refusal retains the original
result and reports effects unknown: it cannot undo earlier handler work or claim nothing happened.
Older cores may ignore script context; the CLI still refuses their returned chooser requests.
Use `--legacy-interaction` when an interactive client should receive the former chooser
result. Other raw calls remain ordinary recovery/diagnostic primitives.

An error has one message line and one display-only `next:` line. `run --json` instead
returns one structured error object to stderr, nonzero exit and no stdout. Next actions
are never executed. Indeterminate effects require inspection of the original delivery,
not resending. Successful command JSON is unchanged.

## JSON arguments and shell quoting are separate

The CLI accepts an argument vector: `vqro`, `run`, the command name, and **one**
argument containing serialized JSON. In a program, pass those elements directly to
its subprocess argument-vector API. In a shell, use that shell's own quoting rules
so the JSON arrives as one argument. JSON escaping does not replace shell quoting;
there is no universal shell command string across platforms. The single-quoted
examples in older recipes illustrate shells with that quoting convention, not a
wire-protocol requirement.
