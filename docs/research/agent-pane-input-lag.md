# Agent-pane scroll, animation and typing work (2026-12-19)

## Reproduction and root cause

A synthetic 931,005-byte conversation (~95% of the unchanged 960 KiB panel budget) contains 240 markdown
message cards and 240 tool/action rows. Replies include emphasis, fenced code and GFM tables. The installed-era
`79f9a9d8` and baseline `7bcc0318` have identical panel, selection and spinner rendering paths.

`render_list` measured every conversation row at full width, then again at scrollbar width on every redraw.
`row_lines` parsed/wrapped markdown and laid out tables each time; the existing `prepared` cache only retained
flattened rows. A deterministic RED counted **482 body layouts for three visible rows on one wheel step**.
The same redraw follows a composer key or local spinner tick. Draft/editing state is not a flattening-cache key;
this was unconditional rendering work, not necessary transcript invalidation by the composer.

A live publication also discarded the prepared predecessor, preventing per-row reuse. Held selection validated
fresh rendered cells offscreen before the real frame, paying another whole-conversation layout. Wheel input
caused an immediate redraw per event, allowing input to queue behind this work.

## Release measurements

Optimized TUI renderer/client timers, 120x36 viewport, synthetic content only; ambient host load was not
controlled. These numbers are diagnostics, **not wall-clock pass thresholds**. Static/live wheel samples each
contain twelve three-line steps. The held-selection samples contain eight publications and full client frames,
including immediate selection validation; they are not wheel timings.

| Work | Before median ms | After median ms | Body layouts before / after |
| --- | ---: | ---: | ---: |
| Static wheel step | 95.928 | 0.499 | 482 / 0 |
| Changed message, then wheel step | 123.296 | 1.558 | 482 / 2 |
| Held-selection publication + client frame | 244.395 | 10.591 | whole conversation twice / 2 |

The release diagnostic tests print individual samples. `typing_release_measurement` separately times key
handling and key-plus-frame work over 24 keys crossing a composer's soft-wrap boundary. Its companion
`typing_keys_leave_transcript_layouts_cached` requires **zero transcript body layouts per key** and checks the
resulting draft. Before/after typing samples and private-core/pty results accompany the validation report.

## Mechanism

- Shared UI-model row bodies retain width-qualified layouts. Source equality includes selected body/text,
  markdown and wrapping semantics; prepared-row transfer requires exact source equality. Depth, markers and
  frame/card padding determine effective width. Folding and styling remain outside the cached body.
- One process-wide **32 MiB charged retained-cache budget** covers source strings, nested line/span/string
  capacities and compact height entries, with conservative entry overhead. LRU eviction discards full body
  payloads first. Exact width-specific heights survive payload eviction, so offscreen rows need not be parsed
  again just to scroll. Visible rows recover payloads as needed; block paint clones only the requested window.
  This is not an RSS or transient-allocation limit. Initial/changed content and new widths still need exact
  measurement; oversized payloads can be drawn without retaining them.
- Undrawn and removed views release prepared presentation data, recursively including details. Interaction
  state/drafts remain independent; removed composer identities still undergo reconciliation.
- Queued identical wheel events share a frame, bounded to 64 events. A changed direction, target or modifier
  starts another run, with a real draw/clamp between runs. This preserves Down-then-Up at the end of a list,
  popup or detail pane. Every native terminal wheel event is still forwarded; releases are never consumed.
- The spinner already used a client-local, visible-only 100 ms clock. Ready input retains priority, and each
  bounded input/event batch dispatches at most one due local tick. Neither a continuously ready input queue
  nor a perpetually due timer can starve the other.
- Animation-only frames copy the previous terminal-sized buffer and patch only recorded injected marker
  cells, preserving styles and cursor position. Marker ownership is recorded at row/title/badge paint sites,
  not inferred by scanning equal glyphs. Every opaque popup/menu/editor/toast clear removes covered ownership.
  Ordinary text containing frame glyphs is never animated.
- Toast expiry and eligible terminal retry use absolute maintenance deadlines. Due maintenance invalidates
  animation-only reuse and forces a full frame. Expiry retires its deadline; an ineligible retry cannot create
  a busy loop. Genuine animation-only frames bypass even popup page sizing and perform zero body layouts.

## Core-launch ownership (separate process fix)

Detaching a process group does not reap a child. The old TUI dropped its `std::process::Child` for an auto-started
core. An asynchronous child waiter alone is insufficient: Unix TUI exec-restart destroys that waiter but preserves
the core's parent relationship.

On Unix the TUI now awaits a short-lived `vqro` intermediate. That intermediate spawns the core with literal OS
arguments and inherited redirected stdio, then exits. Init or the session subreaper owns the core before the TUI
can exec. No wait-any reaper, input replay or lifetime guarantee is added. Windows retains direct detached spawn;
Windows process handles do not produce Unix zombies.

The inert-process integration executes the client into a new image, lets its synthetic core exit afterward and
observes the exact PID with `waitid(WNOWAIT)`. It also verifies an unrelated standard child retains its exit status.
`links.open` already reaps with `communicate()` on its worker; TUI clipboard writes use OSC52, not helper processes.

**Existing zombies from an old TUI require that process to actually exit. Exec-in-place is not an exit.** This
change deliberately does not reap untracked predecessor children. Native Windows and arbitrary external
subreaper behavior were not exercised by the Linux fixture.

## Regression coverage and boundaries

Counter/state tests cover static and changing conversations, held selection, per-key composer editing, body
source/width qualification, aggregate budget/LRU/drop accounting, geometry after payload eviction, hidden/removed
presentation retirement, wheel direction reversals in main/popup/detail panes, timer/input fairness, literal and
occluded glyphs, zero-layout animation-only popup frames, and exactly-once toast maintenance/terminal retry.
Existing markdown, folding, reveal, selection, theme and composer suites remain the parity gate.

All core/pty reproductions use private state, HOME, extension and backend endpoints with synthetic fixtures; no
installed core, TUI, agent session or transcript is read or changed. The panel budget is unchanged. This is a
client CPU/ownership fix, not an explanation of the reported core RSS; that requires separate retained-core data.
The process change requires the parent-routed native/process review and full merge gate.
