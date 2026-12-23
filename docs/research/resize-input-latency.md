# Captured resize latency (relay-136)

## Measured cause and release boundary

Split, tab-group, sidebar and collection resizing already had local motion: **zero motion transactions,
one durable release save and one exact Undo**. The lag was not a reason to weaken persistence.

The decoded input queue accumulated pointer positions while expensive interactive frames were painted one per
packet. Collection heights also lost their only temporary geometry at release, before the save finished;
relay-120 already protected delegated split/sidebar release previews.

The client now consumes the newest consecutive queued point of a captured resize, preserving release, key and
modifier boundaries (`src/tui/mod.rs:505`). Captured resize frames use the existing 60 Hz budget
(`src/tui/mod.rs:657`); this is a ceiling, not a claim of 60 FPS. Shared `ResizePreview` generations and target
variants retain split or collection geometry through raw/delegated settlement, rejecting stale window,
connection and gesture replies. Raw success adopts committed layout events; refusal/no-op restores saved geometry.
Collection release remains one durable workspace transaction (`src/tui/stack.rs:2359`).

Paint-time inspection reuses the existing immutable content/flattening projection
(`src/ui_model/panel.rs:177`), not cached pixels, geometry or selection. Every frame still reads current selection
and size. Regression tests change content, selection and width during each of the four drag kinds and require
new content and geometry on the next frame.

## Same-fixture before/after evidence

The comparison uses installed relay-120 base `b60009b2`, then the source later committed as `ecc04d84` on that
same base. Diagnostic instrumentation records bounded mouse metadata and monotonic decode/process/draw times,
not keys or content. The fixture has two generic 8,000-row retained panels and a 160-column native TUI.

Forty intended-120-Hz motion packets are FIFO-accounted as dispatched or explicitly coalesced. A superseded
point's latency ends at the first draw after its newer representative is dispatched; obsolete points are **not**
claimed to have been painted. The new parser reproduces every original input-clock metric in all 16 baseline trials.
Independent screen observations are upper bounds, not physical presentation timestamps.

| Kind | Normal FPS | Normal max input→draw ms | Own-quota FPS | Own-quota max input→draw ms |
| --- | --- | --- | --- | --- |
| Pane split | 17.49 → 18.00 | 2014 → 116 | 2.83 → 3.32 | 13986 → 601 |
| Tab-group split | 18.00 → 18.41 | 1948 → 111 | 3.02 → 3.72 | 13092 → 594 |
| Sidebar after relay-120 | 35.91 → 36.20 | 812 → 58 | 6.41 → 7.06 | 5884 → 301 |
| Collection height | 8.37 → 8.03 | 4569 → 247 | 1.52 → 1.65 | 27305 → 1209 |

Busy emulation is **25% CPU quota on only the owned test service**, including its core/TUI/driver. It is not
machine-wide load generation or a claim about global load 10. No CPU workers or other processes were changed.

Forty points produce 7/8/13/4 motion draws normally and 3/3/5/2 under quota, rather than 40 full frames. Across
four-kind smoke plus eight normal and eight quota trials, all four previews remain stable through a 1.25-second
fsync barrier; every trial retains zero motion transactions, one release request/save and one exact Undo.
Collection snapback is fixed in both conditions. The final pre-restack Rust run passed 402 tests, with two
existing ignored tests; all six new regression functions were listed and ran successfully.

The patch was subsequently restacked onto installed relay-124 `d95e176d`. Two manual `Prepared` conflict unions
retain all upstream current-row fields/computation and add the status projection. This is **not** an all-equal
carry: original comparison receipts stay pinned to the earlier base, and installed-base qualification is separate.
A later live install moved to relay-121/128 `535862a1`; its superseded d95-based Gate C was stopped, not passed.
Replaying both resize commits onto that installed base was conflict-free, with both range-diff entries equal and no
manual resolution. Collection framing/folding and upstream upgrade-harness changes are retained. Qualification
of that newer pin is separate from the historical d95 and b600 evidence.
Earlier harness transport/window-selection failures, build-environment and test-compilation failures, and a
recovered baseline quota-reset spelling failure remain recorded; none is relabelled as a pass. The successful
native wrapper reset quota with an empty `CPUQuota=` assignment, restored production source hashes and exited zero.

## Explicit residual: relay-136b

**Full-frame throughput is essentially unchanged:** roughly 18 FPS for these panes and 8 FPS for the collection
normally, lower under the owned quota. Queue latency is now bounded to roughly two frames, but expensive frames
still matter. Prepared inspection reuse did not materially reduce frame cost; it is not evidence of a throughput fix.

A read-only trace identifies all-retained-row height measurement at actual width and, on overflow, width minus
one (`src/tui/panel.rs:694`). This is a concrete linear work site, not a measured attribution of the remaining
milliseconds. The existing body cache already retains two widths per row under a 32 MiB process-wide budget
(`src/ui_model/panel_body.rs:1–8`); do not invent a single-width-thrashing cause. Published panel source is also
cached (`src/tui/mod.rs:1710`). Stage-level measurement is needed before choosing further rendering changes.
Frame throughput is the separate relay-136b follow-up, not silently declared fixed by this release.
