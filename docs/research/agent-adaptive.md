# Ordinary agent size adaptation

> **21 December, relay-107:** the historical axis/profile-selection guidance below is
> superseded for the bundled agent producer by [the regression repair](agent-view-mode-regression.md).
> Modes are producer-resolved from placement; adaptation remains size-only. Ordinary panes
> restore all three modes; Stack Thinking now also offers Summary. This dated description
> records the collections implementation that caused the regression, not its approved semantics.

The agents extension declares one bounded source for the ordinary agent panel. It
never receives window dimensions or publishes a resource at one window's size.
Graphical clients select optional `adaptive_panel` and `presentation_profile` hints
locally using the Stack occurrence contract in `../spec/stack-contract.md`.

- Profile `agent-view`: `tools=summary|show`, `thinking=show|hide`;
  declaration defaults are fixed Summary, Hide. History labels are retired (relay-104).
  Standalone preferences use `doc/agents/view/<resource>.values`, or
  `doc/settings/agents.values` when no own axis profile exists. Optional adoption
  adds `values` while preserving old fields and inherited axes. It has at most
  **four passes**, each covering at most 128 records and 128 KiB of workspace
  operations. Global defaults are considered first. Each pass uses ONE protected
  operational record (`offered`/`done`, pass ID, ordered boundary and key/version
  digest), independent of the number of documents. The offered boundary is durable
  BEFORE that pass's undoable workspace transaction. Undo restores records exactly;
  restart/uncertain results never replay an offered range. Newly introduced legacy
  keys behind that boundary are conservatively left legacy too.
  Oversized/excess records and ANY claim/adoption failure leave ordinary controls
  running; one plain log/notice explains the skipped adoption. Remaining legacy
  records use global view defaults until the user explicitly edits a setting.
  No render-time settings writes or per-Stack preference copies occur. Legacy own
  records with no axis preferences also select global defaults without being
  copied or rewritten. Existing
  “Make these defaults” updates that ordinary standalone preference source.
  Explicit Stack bindings and settings menus belong to the collections extension. Agent
  settings actions with Stack context (including legacy tab-fallback paths) route
  to that shared menu. A resource/view-only invocation naming stacked occurrences
  opens its occurrence picker instead of selecting the first match.
- One ordinary text tool row owns its summary, retained output, copy payload and
  actions. Show uses that source without a fold hint; Summary overlays its header
  with the existing numeric `fold:1` hint. Compact fitting does not reset the profile.
  The existing retained-window pager remains available without a duplicate Activity
  transcript. Thinking remains authorized declared material even when an occurrence
  hides it. Restored and live messages use identical rows, without a history tag;
  native user messages display `You`, retaining their original provenance identity key.
- `adaptive` selects below 18 body rows or 72 columns, with the `agent-output` group
  and the collections preference `expanded_tail_lines` (default 10, valid 1–100).
  The client budgets **rendered lines**, preserves manual scrolling and supplies
  truthful local earlier-output disclosure. Only unresolved send/target warnings
  and the original fenced composer are essential pre-submit context. History,
  coverage, paging and budget disclosures use the ordinary `agent-coverage` group:
  publication preserves them outside the fitted output tail, but scrolling past
  them must not block typing (relay-102).
- The pane menu, not a per-child gear, owns options. The selected native input choice
  and original arguments, capability/inventory/epoch fences and admission behavior
  stay unchanged. The composer row ID is stable across ordinary status, inventory,
  model and display changes, but changes with the evidenced session/incarnation or
  native stream epoch. It uses the existing resource observation identity, not a
  label or inventory revision. Clients must keep an old-target draft copy-only;
  no draft is transferred by this publisher. Compact controls, safe fitting,
  retained-draft fallback and clipping guards remain client responsibilities.
  The submission ledger and explicit Edit recovery address this same target-scoped
  row ID; Edit refuses a retired stream target rather than transferring text.
- Startup inventories use their existing detail/category popups through the pane
  menu on adaptive clients; old clients retain the readable inline fallback.
- Frame status always uses `●` plus explicit text: running accent,
  idle/available/settled ok, needs answer warn, unavailable/error error, ended dim.
  Clients colour only the dot, not the title or textual state. Settled is not done.

## Retired history preference migration (relay-104)

Before ordinary publication/adoption, an optional one-time cleanup drops `history`
and `history_label` at the record and `values`/`view` levels in `doc/agents/view/*`,
`doc/settings/agents`, and `doc/collections/profiles/*`. Other fields are preserved.
One protected `history-axis-removal/v1` cursor offers each ordered key/version cut
BEFORE its undoable workspace transaction. An offered range is never replayed,
including after an uncertain result or Undo/restart. The cursor is marked complete
when finished; no per-document claims or four-pass truncation of this cleanup.
Batches cover at most 128 documents and normally 128 KiB; a larger existing valid
document is processed alone instead of silently skipped. Claim/write failures are
nonfatal and reported once; retired values are ignored even if cleanup cannot run.

Only proven local omissions produce one shared `Earlier messages not shown` row.
Item-window, pane and aggregate publication gaps use the same ID and are deduplicated.
`tail` includes unknown completeness, and `state_only` does not prove prior messages
exist, so neither flag alone invents a gap. Complete conversation has no history
notice. Native coverage/provenance metadata remains available, but is not a UI axis.
Actual control/stream safety warnings and read-only Refresh history recovery remain;
always-on send-ledger restart disclaimers are removed.

## Evidence and limits

`tests/test_agent_adaptive.py` checks the actual publication and shared client
example `tests/fixtures/client/agent-adaptive.json`, original fences, profile
routing, retained hidden material, preference bounds and semantic status roles.
`tests/agent_adaptive_contract.rs` subjects that example to core panel admission.
`tests/test_agent_composer_identity.py` distinguishes target replacement from
ordinary updates while checking that the original argument fences remain present.
The agent pane, menu and retained-window paging regressions exercise the existing
ordinary paths; they use in-memory events rather than sleeps or real sessions.
`tests/test_agent_display.py` covers 128 rich values, membership growth,
complete questions, external usage, large bodies/copy payloads, wrapper charges,
rebalancing and unknown-publication reconciliation.

This publisher work is not a claim that a client fits, clips or guards input
correctly: joined TUI/OpenTUI acceptance must test both windows against the actual
source. Local fitting saves no publication bytes.

`agent_display.Publisher` therefore budgets the sum of this extension's actual
encoded `(view, content)` values, including aliases and popups. Ordinary panels
share a 6 MiB ceiling after reserving complete popup/control values; other live
usage can lower it further with 512 KiB race headroom. Existing panels shrink
before new growth. Equal/smaller refreshes of an already-admitted value need no new
reservation. If competing publishers fill the cap (including changes absent from a
filtered cache), a growing ordinary source falls back to its previous accepted
charge with current output and a gap disclosure. Known pre-admission refusals are
not unknown writes; unknown outcomes still require a fresh read. Mandatory warnings
and composers are never cut; one large
optional body/copy is bounded as well as the number of rows. A visible disclosure
says when retained material is outside the common published display window. The
native retained model, stream limits, requested layout sizes and user retention
preferences are unchanged. Dedupe caches reference that same admitted source,
not a separate full/compact transcript pair.

Complete questions/control popups that cannot be admitted refuse rather than
publishing truncated decisions. There is no cross-extension reservation: racing
publishers can still receive a core admission refusal. An uncertain publication
requires a fresh read before the next write; it is not automatically replayed.
