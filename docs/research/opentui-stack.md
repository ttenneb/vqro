# OpenTUI Stack client implementation

Slice O implements the optional contract in `docs/spec/stack-contract.md`, without an agent-specific renderer or
parallel collection publication. `extensions/clients/opentui/src/stack.ts` owns wide allocation, geometry cache bounds,
qualified selectors and guard conformance; `adaptive.ts` derives display-only rows from the one declaration.

The client assigns ordinary children real logical bodies and clips at ancestor intersections. One plain entry title,
a fixed status dot, and an expanded child's corner row replace duplicate leaf frames. The corner row is directly below
the assigned content. Its entire visible width supports hover and local resize preview; Escape cancels and release
makes one version-fenced transaction (or one declared resize-command invocation), without fallback/retry on refusal.
The single pinned heading row is followed immediately by the first child title. Entry chrome retains a leading blank;
plain names are followed by dim ` · status` text, while only the fixed dot takes the status colour. Hover hints are
centered in the corner row. Native terminal default backgrounds inherit the terminal palette; explicit ANSI
backgrounds remain opaque.

Local state follows layout, stable Stack/entry chain, leaf path, view and composer identity. Qualified public selectors
are independent of positions; ambiguous view-only and exact-but-still-ambiguous selectors refuse or use a local picker.
Structural menus carry a null occurrence. Reply Reveal is applied before Focus, against subsequent frame geometry,
without a timer. Temporary zoom keeps the same occurrence. Hiding preserves declarations and pending drafts/outcomes.

A retired composer keeps its non-empty text as local **Copy-only** recovery, available from the recovery prefix even
when the original view is gone. No command, target arguments or live submit token is saved with that text. Replacement
in the same declaration-order composer slot starts the new row ID empty, including across a publication gap; ordinary
non-composer notices do not change that slot. The slot detects replacement only: live drafts remain keyed by occurrence
and composer row ID, and a stable row ID submits the latest declared arguments. Copying never restores or submits to a
new input. Copies remain local until explicitly removed or the window closes; they are not a durable archive or a paint
cache that may silently evict drafts.

Adaptive panels inherit the nearest profile binding. Summaries change display only; warning/input/interactive rows
and their ancestors cannot be omitted. Compact tail budgets count wrapped rendered lines and retain ordinary local
scrolling. Numeric folding keeps retained content, with local disclosure state. The compact composer uses the same
native choice, arguments and admission path: one shaded editor, visible submit/newline hints, and no duplicate editor
or hidden-control keyboard activation. Too-small surfaces retain their draft and offer explicit enlargement/zoom.
Local draft keys and paste never require native admission: Alt-Enter and following literal text remain in that same
input even before its enlarged surface is repainted. Submit, native row/scoped effects and terminal input still
require the existing current painted context; local editing is not permission to send.

Terminal streams remain ordered while hidden. Native viewport dimensions are separate from outer clipping. Only an
explicit structural/window/zoom assignment can request a deduplicated resize; outer Reveal/scroll and drag preview
cannot. A rejected/unconfirmed resize pauses input. Input checks target, warnings and complete active surface before
admission and again before queued dispatch; composer admission measures the exact painted row and detail owner in
root, detail or popup viewports, including ordinary adaptive panes. Hidden warnings and unpainted/read-only composer
surfaces refuse native effects without changing the draft. Connection/stream generations retire queued work without replay. Every
program mouse event is guarded. Controlled hiding refuses during capture; unavoidable clipping ends capture locally,
without synthesizing a release. Recovery stays reachable.

Pure text wrapping is shared by measurement and paint through a bounded LRU (`wrap-cache.ts`, 512 entries and
2 MiB estimated retained UTF-16/layout bytes). Immutable text content identifies its revision; format and effective
width distinguish layouts. Card/frame padding and tree indentation enter that effective width; colours and fold
slices are applied afterward. No row IDs, arguments, owner state, paint evidence or native authority is cached.
Oversize values bypass retention. Updating only one child leaves its unchanged sibling's production wrap count at
zero; the native probe observes the ordinary wrapper on first paint, so this is not a disabled-instrumentation pass.

## Reproducible checks

From `extensions/clients/opentui`:

- `bun test src/conformance.test.ts`: shared geometry, profiles, omission safety, clipping, title sources, qualified
  selectors/contexts/replies/legacy fallback, input event sequences, local expansion and existing client regressions.
- `bun tests/stack-renderer.ts`: actual OpenTUI terminal and panel drawing, pinned-heading clipping, corner geometry,
  whole-row preview/cancel, zero navigation/preview terminal resize, capture cancellation, queued-input reset fencing,
  and the small shaded native composer with unchanged target/mode arguments. In-memory RPC only; no real sessions.
- `bun tests/stack-attach.ts`: held real-native attach/size-change reconciliation, pending/refused/unknown resize gates.
- `bun tests/stack-wrap.ts`: actual native unchanged-sibling wrap probe; optional `STACK_WRAP_RECEIPT` captures counts.
- `bun test src/wrap-cache.test.ts`: content/width/format identity, LRU entry/byte eviction and oversize bypass.
- `bun node_modules/typescript/bin/tsc --ignoreConfig --noEmit --target ESNext --module Preserve --moduleResolution
  bundler --lib ESNext --types bun --strict --skipLibCheck --noImplicitAny false src/main.ts tests/stack-renderer.ts`:
  source and native harness typecheck independently of existing model-test typing diagnostics.

The native harness can write its exact character frames and RPC transcript to an external evidence file selected by
`STACK_CAPTURE`. No captured frame claims a real agent, native send outcome, measured performance or visual approval.
Joined stress/two-window/restore/Undo/safe-mode and approved-look acceptance remain the joined release stage.
