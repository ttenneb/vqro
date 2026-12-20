# Stack contract, revision 1

Build contract for the collections slices. This is a compatible optional enhancement, not a stable API claim:
TUI and OpenTUI must independently pass the fixtures before release (D29). Normative detail is in
[core-protocol.md](core-protocol.md), “Stack layout and occurrence contracts”.

## Frozen names and ownership

- Layout: `{presentation:"stack", id, title, tabs:[{id,title,node,expanded?,size?,min_rows?}], active?}`.
  `tabs` is the ONLY child list. Unknown presentation / clients without `layout_stack@1` use ordinary tabs.
  `size` is weight 1–10000 or exact `{cells:1..65535}`; default weight/minimum 1, expanded default true.
  Stack IDs are workspace-unique; entry IDs are container-local. Structure/defaults/sizes transact; current
  expansion, focus, outer anchor and zoom are window-local. No execution or input in layout transactions.
- Round-5 geometry supersedes the old two-row title/rule design: one plain title per child, no title rule;
  expanded children add assigned body rows, then ONE corner-handle row DIRECTLY under the last content row.
  One gap follows an expanded child if another entry follows. Collapsed children occupy only their title.
  Pinned container heading is ONE row; the first child title is on the immediately following row, with no blank
  separator. Rail reserves one column only on overflow. Status is the same dot
  glyph for every state; semantic colour and explicit text convey state. No shape-changing status badges.
- `src/ui_model/stack.rs` is the renderer-independent Rust allocation/guard reference. It consumes list height
  AFTER the one heading row; full inner width BEFORE an overflow rail. The empty fixture is recovery-only;
  a stored ordered container remains nonempty.
- Panels optionally declare `adaptive:{below_rows?,below_cols?,tail_rows?,tail_group?}`;
  `presentation:{profile,axes:{axis:[value,...]},defaults:{axis:value},settings?}`.
  Compact is rows below threshold OR columns below threshold, locally, never a republished view.
  Rows may use `compact:"omit"|{text,description?,fold?}`, `presentation:{when:{axis:[value,...]},otherwise?:"omit"|{text,description?,fold?}}`,
  and `group` for a tail region. One source declaration, stable IDs, one composer; summaries change display
  only. Essential/warning/input context cannot be omitted. `essential:true` prevents omission.
- A Stack's optional `profiles:{profile:"doc/settings-key"}` binds an extension-owned settings record
  `{values:{axis:value}}`. Nearest explicit Stack binding wins, then ancestor, then the view's `settings`,
  then declared defaults. Missing/invalid records use defaults, never an unrelated occurrence's preference.
  `profile` and axes are generic identifiers, not agent-specific client logic. Settings are presentation only.
- The canonical leaf selector is `occurrence:{entries:[{stack_id,stack_entry_id},...],view}`, outermost Stack
  first, plus layout context. IDs remain container-local. Generic focus/reveal/zoom requests and focus/zoom
  command replies accept it. View-only or explicit selectors matching several leaves refuse/pick, NEVER first.
  Reorder and temporary zoom preserve the selector; local state additionally includes layout/composer/leaf
  identity. Repeated view IDs have independent state.
- Before forwarding submit/terminal keys, paste or program mouse, require the visible target label, unresolved
  relevant warnings, complete active composer viewport; for terminals require the ENTIRE assigned logical screen
  and declared cursor. Clipping is NOT resizing. Every forwarded event, including captured motion/release,
  rechecks visibility. Active capture prevents controlled hiding transitions; unavoidable clipping cancels it
  locally with a notice and no synthetic release/replay. First blocked ordinary key may reveal SAME occurrence,
  is consumed and NEVER replayed. Impossible fit stays refused with Zoom / Resize / Enlarge recovery choices.
  Queued chunks/retries retain their admission's occurrence/presentation fence; invalidation stops the remainder,
  even after later Reveal. A resize qualifies only after `outcome:"dispatched"` plus an actual current client paint
  at its new size. Pending/refused/unknown assignments pause input with plain status; a `stream.error` refusal
  revokes qualification. This proves dispatch and client presentation, not that the remote program processed the
  new size. No new wire acknowledgement, blind retry or synthetic shrink is implied.

## Shared fixtures

`tests/fixtures/client/stack.json` is language-neutral JSON with independent allocation, validation, transaction,
presentation/profile and visibility cases. Coordinates are zero-based, half-open logical row intervals; null
means no handle. Allocation `rows` excludes the single pinned heading row (`heading_rows:1`); when supplied,
`viewport_rows` includes it, so `rows = max(0, viewport_rows - 1)`. Title/body/handle offsets are list-relative:
first title offset 0 is the row immediately below the heading. Existing list-height vectors are unchanged.
Expected geometry uses wide checked integers, not terminal u16 rectangles. Rust tests consume
this file; downstream TypeScript/Python conformance must consume the same expected values, not regenerate them
from their own implementation. More cases may be appended without changing existing case semantics.

Contexts add `stack_path`, `stack_id`, `stack_entry_id` and the canonical `occurrence` object alongside normal
layout/version/path/view. `tab_path`/`tab_index` refer to the nearest REAL tab group, skipping Stack ancestors.
Legacy tab/pane destructive writers refuse ambiguous Stack contexts before stopping or spawning anything.
Extension policy, renderers and native capability/identity fences remain outside this slice.

Review clarifications (revision 1, additive): `tests/fixtures/client/stack-occurrence.json` freezes selectors,
menu contexts, reorder/nesting/zoom, ambiguous targeting and legacy fallback. Status reuses existing generic
panel `title_right` + `title_right_style`; entry title wins. Terminals use declared generic running/exited/
unavailable observations; unknown → dim/no guessed state. One fixed dot for all states; status text plain dim.
Generic menu surfaces are `where:"stack"` / `where:"stack_child"`; a structural non-leaf title has
`occurrence:null`, never a fabricated leaf target. Summary `fold` reuses the existing integer line-count hint.
