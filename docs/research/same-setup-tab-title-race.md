# Same-setup parity: a persisted early command placeholder

The failed `e2e-same-setup` run on `43c87317` differed at `layout.children[1].tabs[3].title` and
`text_client[3]`: herdr showed `sh`, tmux showed `unknown command`. This is the fourth, **plain shell tab**
created with `argv: ["/bin/sh"]` in `tests/e2e_same_setup.py:255`, not the fifth Pi tab or its spinner. It
emits no OSC title. The resource comparisons already agreed apart from the expected provider names.

## Causal path (pre-fix source)

1. `src/bin/vqro-tmux.rs:354–355` reports `argv: null` until it has either the recorded `@vqro_argv` pane
   option or its local spawn argv map. `spawn()` creates the native window first, then records the options and
   map (`:529–557`). Native structural notifications can trigger a reconciliation during that interval.
2. The later complete argv upsert is a notification, not a core-adoption ACK
   (`src/provider_client.rs:840–845`). A spawn reply can therefore race adoption of that later observation.
3. `src/core.rs:735–741` deliberately preserves an existing published identity/observation when recording a
   spawn reply. Creation is not authority to roll back concurrent facts. This behavior is not changed.
4. `extensions/tabs.py:95–97` used the immediate spawn resource to choose a durable tab title.
   `extensions/vqro_views.py:35–37` maps absent argv to `unknown command`. Thus a truthful temporary unknown
   resource observation could become a **persisted** automatic title.
5. The former resource callback (`extensions/tabs.py:649–668`) tracked only ended/live changes; the later
   known argv did not repair the title. A later capture, longer timeout, or waiting for sidebar/agent publication
   cannot repair that persisted value. The text client renders the same stored title, so its discrepancy has
   the same source. Program OSC-title substitution is unrelated (`src/ui_model/tabbar.rs:94–109`).

## Product fix, approved after the finding

The parity fixture remains unchanged: no sleep, longer deadline, title normalization, or barrier that hides
the product defect.

- `tabs.open` uses the actual requested nonempty argv/name as its **tab naming policy** when those backend
  fields are not yet reported. It never fills or changes resource facts. For an omitted/default command it
  continues to report an unknown label until the native command is known; it does not guess the host's shell.
- A genuinely automatic unknown title gets extension-owned `tabs_auto_title: <resource id>` metadata on its
  tab. This travels with ordinary tab transactions and explicit tab placement; it is not a new core/client rule.
- The resource listener now notices changes to name/argv as well as lifecycle, and repairs only a still-unknown
  marked title whose view still includes that exact resource. Status/progress-only changes remain write-free.
- Layout/view entries publications also reconcile placeholders: argv may be published before the transaction
  that first creates the tab. Both event orders work without a timer or hoping for another resource event.
- `tabs.rename` removes the marker atomically even when the user deliberately types `unknown command`.
  Unmarked legacy placeholders are conservatively left alone: old automatic labels cannot safely be
  distinguished from user-assigned names. A title changed to any other text is never overwritten.
- The shared placement helper only copies optional extension-owned tab metadata; it does not gain naming policy.

## Deterministic proof

`tests/test_tab_title_publication.py` runs the real tabs extension over the existing fake public core and holds
native argv publication. Before the fix, requested command/name and late-placeholder-repair tests fail. It
releases the exact update (without sleeps) and verifies resource facts remain untouched, no spawn replay,
user/legacy names preserved, explicit placement, resource/view correlation, and argv-before-layout ordering.
The argv-before-layout test was also RED before adding entries-event reconciliation.
