# A paused agent pane is not an extension-health observation (19 December 2026)

## Read-only incident evidence

At 12:26 EST, one TUI pane showed the agents declaration's static not-running
fallback while another agent pane continued working. No live core request,
attachment, session operation or install was used in this investigation.

The narrowly inspected persisted binding history shows:

- `view/agents-r241` was paused before transaction 2330 at 03:17:34.198 EST.
- That transaction rebound it to `r243`; before transactions 2331 and 2351 it
  still had `agent_binding:true, publication_paused:true, resource:r243`.
- The matching restore record names `r243` and `pause_reason:restart`.
- Transaction 2351 at 12:29:35.988 EST removed the view. This investigation
  cannot infer a cause for that removal from a transaction's metadata alone.
- `view/agents-r205` was an ordinary, unpaused agent view.

`events.jsonl:1027` records `extension.start` for agents, generation 1, at
10:08:44.935 EST in core epoch `66d7537c55d697e9ae888c035730ee48` (event 8).
No later agents exit, start or restart was recorded through the screenshot.
`events.jsonl:1259` records `effect.result` for `r205`, indeterminate, at
12:26:16.988 EST (event 240). `ext-agents.log:473` and
`client-timing.log:34` independently record the same slow-send trace at that
instant. The earlier multi-second sends in that extension log are overnight,
not all from 12:2x.

## Mechanism and bounded conclusion

`extensions/agents.py`, `Agents.declarations`, previously stored an unconditional
not-running assertion. It was not an extension supervisor check. Core restart
loses derived live content but retains workspace declarations and bindings
(`src/core.rs`, `Core.live`; `extensions/agents.py`, `Agents.__init__`).
`Agents.publish_panel` and `Agents.publish_gone` deliberately do not publish over
a persisted publication hold. Restarting agents therefore cannot clear this
pane's fallback, nor should it silently rebind or resume it. The TUI joins live
content over the declaration (`src/tui/compose.rs`, `resolve`); a later live
publication would replace the fallback, not leave a permanently cached row.

The evidence supports a per-view publication hold, not a second agents instance
or a crash around 12:26. It does not prove whether there was any short hang.
The recorder intentionally does not record view content or health heartbeats.
Why agent-restore did not reconstruct its live recovery card remains a separate
follow-up requiring its receipt/pass evidence. No recovery effect is replayed.

## Recorder completeness

In the 12:30 EST read, retained records included 3 `core.start`, 2 `core.stop`,
83 `extension.start`, 55 `extension.exit`, 43 `provider.connect`,
56 `provider.disconnect`, 42 `agent.epoch`, 20 `transaction.reject`,
143 `transaction.commit` and 820 `effect.result`. The last 100 were only
`effect.result` and `transaction.commit`: exactly the offline reader's default
limit, not filtering out lifecycle events. The installed offline reader returned
lifecycle events when explicitly selected with `--kind`.

Projection seams are present in `src/event_log.rs` (`Recorder.open`, core start),
`src/server.rs` (ordered shutdown, core stop), `src/ext.rs` (observed start/exit
and requested restart), and `src/core.rs` (`on_adapter_event`, provider
connect/disconnect and changed agent epoch). `src/logs/reader.rs` admits these
kinds. An explicit stop is represented by the existing `extension.exit`
projection; slice 1 has no separate `extension.stop` kind. No extension restart
was observed in this retained sample; its absence alone is not evidence of a
missing projection. This remains a bounded, lossy recorder, not proof that every
possible lifecycle event or sudden termination was persisted.

## Small fix and evidence

Reconstruct static fallback items from each retained binding at agents startup
and entries refresh. Paused panes say they are paused and reuse an already
contributed view-specific Unpause/Show action if present. Other declarations
say they are loading; the existing gone-resource publication remains unchanged.
Do not claim extension health, take live publication ownership, clear holds,
rebind, resume, attach or resend.

Regression coverage:

- `tests/test_agents.py`: paused rebound binding across content loss; explicit
  later bind publishes normally; loading is not an extension-health assertion;
  entries refresh reuses an existing recovery action without native effects.
- `tests/agent_panel_fallback.py`: actual private core shutdown/restart drops a
  previous live card, retains a paused binding, starts managed agents and checks
  the declaration after its command-registration event barrier. It fails on the
  original declaration and passes with the fix. No sleeps or raised timeouts.
