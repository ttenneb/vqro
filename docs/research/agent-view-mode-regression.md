# Agent pane view modes: relay-107 regression and repair

21 December 2026. Supersedes the **bundled agent producer** axis-selection guidance in
`agent-adaptive.md`; the generic occurrence-local profile mechanism remains unchanged.

## Cause

Collections `99a25c27` forced the real publication to Tools/Thinking Show, then defined Tools
Summary as one folded inline row per tool. Its pager was appended after the entire turn.
`a253088a` reused the reduced Stack axes in ordinary menus/cycling and filtered legacy Thinking
Summary out of preference adoption. The retained legacy field could consequently be shadowed
by newly adopted `values.thinking=hide`. The nonadaptive transcript tests still passed.
Gate C seeded text only, saved Thinking Hide and checked input, not rendered mode semantics.

## Approved producer-only repair

The agents extension builds **one publication per view**, applying modes before publication:

- Ordinary panes: Thinking, Tools and System each Show / Summary / Hide. Summary means the
  existing collapsed per-turn Thinking/Activity group, with its table and nested pager.
- Stack shared Agent view: Tools Summary / Show; Thinking Show / Summary / Hide (human:
  “same as panes”). System remains a pane filter, not a Stack axis. Definitions are shared
  in `extensions/agent_view_settings.py`; the Stack restriction is explicit policy.
- Show preserves native interleaving; Hide changes display, never retained native history.
- Placement is read from one coherent entries-cache cut, including profile documents.
  The nearest explicit Stack binding wins; a missing/invalid selected record uses Stack
  defaults, not another occurrence's choices. An unbound Stack uses Stack defaults.
- **Different occurrences of the same view can disagree.** Until a generic source-ID grouping
  primitive exists, publish the most complete value per axis: **Show > Summary > Hide**.
  Do not pick the first occurrence. The pane's Details explains disagreement; the published
  `view_modes` diagnostic reports effective values, conflicting axes and occurrence count.
  All persisted layouts count, including inactive tabs. Alias views resolve their own placement
  and table cursors but reuse the same native item stream and lazy-thinking detail authority.
- Layout/profile changes invalidate the derived publication. Window-size adaptation remains
  local and size-only; it never reinterprets Summary or switches axis semantics.

This is a deliberate temporary limitation of the bundled agent producer, not a change to the
public generic `presentation_profile@1` contract. A future generic grouping-by-source-ID
mechanism would allow truly occurrence-local group versus inline presentation without copying
payloads. That protocol/core/client feature is **not included** in this regression offer.

## Conservative saved-preference recovery

New adoption accepts all ordinary modes, so unadopted legacy Summary/Hide is preserved.
Existing shadow-shaped records are repaired only with positive retained transaction evidence:

1. The current version chains back to a transaction whose core-derived `actor` and `principal`
   are both `extension:agents`, named `agents: adopt standalone presentation profile values`.
   The transport `author` is opaque (`client:…` on native connections), never identity proof.
2. That transaction's `before` has no generic `values`; all preserved fields match its result.
3. The legacy Thinking Summary was filtered to generic Hide, or legacy Tools Hide to generic
   Summary. These are the two values excluded by the old Stack-only profile. A pane with no
   own field may also have inherited that value: the same retained adoption transaction must
   prove the global before-value. Remove that adoption-inserted pane axis rather than freezing
   its old value, so it inherits the current global (including later human choices). Fence the
   pane's own version, not the global's adoption-era version. Direct own legacy choices restore
   their fixed legacy value. A later user write to a document is never repaired. If the
   inherited cut cannot be proved, keep the visible choice and disclose the conflict in Details.
4. The only permissible intervening writes are exact, authenticated, non-revert History-label
   cleanup transactions whose before/result differ solely by those retired labels.

The repair reads all retained history (at most 500 transactions / 8 MiB, count/byte eviction,
no time TTL; `src/store.rs`). A real supervised-extension/core restart regression checks the
public wire shape and inherited repair (`tests/test_agents_panel_real_contract.py`). Gate C
receipts reference raw public history artifacts with attribution and before/after versions.

Any other write, missing/evicted history, wrong attribution/version or ambiguous evidence leaves the
currently visible choice unchanged. Details reports the count, and restored menus permit an
explicit re-selection. There is no shape-only precedence change that could undo a later choice.
A protected per-document offer precedes each normal undoable CAS transaction. Undo, uncertain
outcomes and restarts never replay an offered repair. Neither repair nor display sends native input.

## Evidence

- `tests/fixtures/agent_view_live_chain.json`: sanitized live transaction chain and current
  preferences. The regression restores six explicit Summary choices, removes six inherited
  overrides, preserves global/r276 user choices and r80, and reports zero unresolved shadows;
  missing history preserves all twelve Hides and reports twelve. The native core restart case
  replays representative inherited/direct preferences, authenticated automatic cleanup, and
  the actual final global/r276 values through a real owner connection.
- `tests/test_relay107_view_modes.py`: real startup/adoption + panel publication, ordinary/Stack
  axis matrices, System independence, conflicting occurrences, moves/profile invalidation,
  alias cursor isolation, both saved eras, ambiguous preferences, Undo/no replay, nested pager.
- `tests/test_thinking_detail_command.py`: whole-thought open/copy survives ordinary and Stack
  publication; existing chunk reconstruction and detail authority tests remain unchanged.
- `tests/agent_view_fixture.py` generates `fixtures/client/agent-view-modes.json` from the real
  Python publisher. Python checks freshness; Rust `agent_adaptive_contract.rs` and OpenTUI
  `conformance.test.ts` check visible rows and pager position through their panel models.
- Gate C `tests/e2e_upgrade.py`: native fake Pi thoughts + 24 tools + final reply, legacy and
  generic preferences plus ambiguous shadow; actual groups/options/pager after install and
  restart; both clients must show collapsed Activity rather than inline Step rows.

No runtime, session, provider capability, composer target or authority changes are involved.
