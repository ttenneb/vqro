# Herdr initial terminal size (2026-12-08)

The adapter sent `terminal.run {cols, rows}`. HC0.1.21 ignores those unknown top-level fields and starts at its configured headless size. A request for120x40 therefore produced200x120 before a viewer attached. Resizing afterwards would hide the protocol mismatch, not fix initial geometry.

## Native history

Official https://github.com/herdrdev/herdr-core commit
`da37a962b2a6b227ad9eec26787b498dd0a163c7` introduced optional `RunParams.size: Option<InitialSize>` and consumes `size.cols/size.rows` before creating the PTY (`crates/herdr-core/src/api/{types,run}.rs`). The first containing release is **v0.1.18**; v0.1.19–v0.1.21 retain it. Source v0.1.21 is `1b0393f80c35b1dae34f37934d33d0144a8fc8d7`.

Inspected RunParams in the initial commit `ca5699a` and every published tag v0.1.10–v0.1.21: NONE declares flat cols/rows. Initial/v0.1.10–v0.1.17 declare neither initial-size form. No older supported native API needing the flat fields was found, so no flat aliases are retained. This does not invent initial-size support for pre0.1.18 cores.

## Change and evidence

`src/adapter/herdr.rs` sends nested size only when at least one dimension was requested. With neither, the native headless configuration remains authoritative; incomplete/invalid geometry is left to native validation, not filled with guessed defaults. No new terminal host, post-spawn resize, stty wrapper or capability emulation.

`tests/herdr_provider.rs::spawn_size_is_native_at_birth` uses actual private HC0.1.21 and the actual provider. HOME, XDG state/config/runtime, HC_SOCKET and HC_SESSION are private; no real endpoint or inherited Herdr environment is used. Native configuration is73x19. Before any attach/resize, the child measures its own PTY: explicit120x40 must yield120x40; absent geometry must yield73x19. Before the fix the explicit assertion was RED (73x19); after it both controls PASS. This is backend geometry evidence, not an agent/model/plugin qualification. Other platforms/native versions were not executed.

## Test teardown custody follow-up193

The inherited helper's reported-PID `/proc` polling and bare-PID KILL fallback were unsafe authority: a reused number could refer to unrelated work. They are removed. Ordinary fixtures now start foreground `HC serve` and retain its `std::process::Child`; after exactly one private native stop they kill/wait only that unreaped owned handle. Restart fixtures obtain a new retained Child before restarting their provider. No numeric PID is used for signal or lifetime inference.

The explicit backend-autostart identity test remains truly autostarted, never prestarted. It closes its private owner connection, makes one native stop, observes native stop CLI exit through a bounded Child-wait event and checks the private endpoint is gone, then observes its provider/proxy exit without a test-sent signal. HC0.1.21 `server.rs` removes the endpoint before final flush/runtime teardown; endpoint presence after the CLI exit is therefore an explicit `quiescence unknown` failure, not a reason to sleep longer or signal a daemon. Waits use five-second event bounds, not longer PID polling. Native-stop uncertainty is not replayed by Drop, and owned cleanup is still attempted if the stop request fails.

These autostart observations are NOT a strong detached-daemon lifetime handle/scope; testing-lead follow-up193 remains open. The mock negative control requires a remaining endpoint to fail loudly after one stop and confirms owned cleanup is not skipped after native failure. All seven non-copy private HC/provider opt-in tests, including geometry, actual autostart and restart cases, passed on Linux/HC0.1.21. The realistic-state-copy opt-in was not run or newly authorized.
