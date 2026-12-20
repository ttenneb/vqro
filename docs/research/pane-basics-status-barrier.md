# Pane-basics warning-mark fixture barrier

The full run on `299af636` passed **the core sees the agent working**, failed **a background agent that waits
for you marks its tab ⚠**, then passed the done check. Both failure captures show `sh₁ MYTITLE₂` with no warning.
This is the second shell's OSC7501 fixture (`app=e2e`), not a Pi conversation or a queue-row status.

## Proven missing ordering edge

In the former `tests/e2e_tui_pane_basics.py:207–209`, `prefix("1")` was immediately followed by releasing the
fixture's blocked phase. `keys()`/`prefix()` (`:99–108`) enqueue input and sleep0.4 seconds; they do not observe
that the TUI applied the first-tab layout transaction. `src/tui/mod.rs:3927–3937` performs that asynchronous
selection, while `:2853–2872` only marks inactive tabs. Therefore the fixture could advance before the tab was
actually backgrounded. Input enqueue is not a layout-publication barrier.

The old failure log records neither the active index nor the native blocked state. It cannot establish which
unobserved state was missing in that particular run. This analysis does **not** claim a proven native status
loss or a product mark defect. `src/ui_model/tabbar.rs:137–164` separately explains why done can pass: done/error
are latched transitions, whereas blocked is the current reported level.

The former fixture also used external sleep subprocesses to poll release files after each OSC report
(`tests/e2e_tui_pane_basics.py:200–202`). Such a loop is not proof of native status lifetime: herdr-core can
coalesce/clear status on command completion (`docs/research/herdr-provider.md:49–51`). Whether that happened in
this failed run is unverified, because its blocked/native state was never captured.

## Test-only fix

- A single foreground Python reporter (`tests/fixtures/held_status.py`) emits working, then blocks reading a
  private FIFO. Only explicit controller commands release blocked, done and exit. No polling subprocesses or
  process completion between status phases.
- `tests/e2e_barriers.py:held_status_mark` first observes the first-tab layout publication; only then does it
  release blocked. It requires the exact core status, then the warning frame. All three barriers share the
  **existing10 second** stage budget, rather than each receiving another10 seconds.
- Done is not released if the blocked barrier fails. Once the warning is observed, done is similarly held until
  its native status and ✓ frame are observed, then the reporter is allowed to exit.
- Failure diagnostics include the failed barrier, active tab and current native status, not just a bare tab bar.
- No TUI, backend, status/mark contract, or product code changes. Other UI timing/key helpers are unchanged.

## Deterministic RED/green

`tests/test_pane_mark_barrier.py` extracts and executes the actual e2e warning stage with fake held publications:
input accepted but layout held; exact native status held despite a matching stale frame; correct layout→emit→
native→frame ordering; and one shared10 second budget. All four fail against the old stage. A fifth test confirms
that one reporter stays alive through all three reports and exits only when explicitly released. No native
server, shell, socket, time-based sleep or live workspace is needed for these unit tests.
