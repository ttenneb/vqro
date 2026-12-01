# Codex restored history tail (#167)

This follows the transport-safe paused-agent release: native resume still uses
`excludeTurns:true`. No transcript/rollout file, credential, login, or model is
read or invoked by this work. The native app-server is the only history source.

## Native request and projection

After publishing the exact resumed session and idle facts, a background task
requests ONE `thread/items/list {threadId,limit:128,sortDirection:"desc"}` page.
Public source: [openai/codex tag `rust-v0.170.0`](https://github.com/openai/codex/tree/rust-v0.170.0),
commit `29eb79e9866b3262a777fdf8195c1b9e63684c91`, under
`codex-rs/app-server-protocol/schema/json/`:

- [`ClientRequest.json:7322`](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/app-server-protocol/schema/json/ClientRequest.json#L7322)
  declares `thread/items/list`; `:5052` defines `ThreadItemsListParams`.
- [`v2/ThreadItemsListParams.json:75`](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/app-server-protocol/schema/json/v2/ThreadItemsListParams.json#L75)
  defines `limit`; `:84` defines `sortDirection`; `:95` defines `threadId`.
- [`v2/ThreadItemsListResponse.json:1977`](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/app-server-protocol/schema/json/v2/ThreadItemsListResponse.json#L1977)
  defines `ThreadItemEntry` (`item`, `turnId`); `:2352` defines `data`; `:2358` defines `nextCursor`.

The `thread/items/list` method and the fields vqro uses carry no `EXPERIMENTAL`
marker in these pinned public tag files. Separately, the bridge initializes the
native session with `capabilities.experimentalApi:true`
(`src/bin/vqro-bridge-codex.rs:222`): the session runs with that capability enabled,
even though this call and its used fields do not depend on it.
The request does not guess a byte-limit field or read files.

The newest page is projected chronologically, using native scoped item identities,
with `historical:true`, at most 128 items and 512 KiB including conservative
per-record headroom. Oversized individual projected entities remain visibly
incomplete. A further native cursor, projection omission, deferred output or an
incomplete item produces a neutral omission notice; no omitted count is invented.
A too-large native reply produces a size notice and no partial decoded history.
History captures a monotonic activity generation together with the resumed session/epoch.
Owned-input admission and native turn/item activity advance it; returning to idle with
an empty input ledger does not restore the old generation. Completion is applied
through the native drain, after all earlier queued notifications, and is discarded
with a neutral notice if the generation changed. Historical puts additionally never
replace an already-live entity, preserving its content, position and revision.

Registration and the observed session/idle reply never wait for history. The
optional caller waits at most three seconds. Ordinary controls have their own
existing deadlines, including time waiting for native admission.

## Native-only transport mechanism

Only the Codex native Peer opts in. Generic/core/provider links retain their old
fail-closed record framing. Ordinary native calls take shared admission; optional
history takes exclusive admission. Native notifications do not become model input.

When an optional record exceeds the existing cap, the reader keeps at most its
bounded prefix and drains through the next newline without materializing JSON or
allocating for the remainder. A fixed-size structural tokenizer validates strings,
escapes/Unicode, literals, numbers and bounded nesting, retaining only TOP-LEVEL
numeric `id` and top-level `method` presence (keys may follow the huge content).
Only an exact match to the sole optional request/tombstone, with NO method,
returns typed `too_large`. Duplicated/missing/nonmatching ids, unsolicited records,
invalid syntax, ambiguous membership, nonoptional/concurrent calls and EOF inside
a discarded record retain fail-closed behavior. Ordinary-request tombstones are
not introduced. The record cap is unchanged.

A bounded caller timeout/cancellation MUST NOT remove the marked native request:
a worker retains its single-flight tombstone/admission until the native record
arrives or the link closes. Otherwise a late oversized history response could be
mistaken for a subsequent control and disconnect it. A hung history can therefore
delay native controls; their timeout reason is `still loading earlier messages`,
not a silent retry or generic timeout. This is an explicit owner-approved trade-off.

Process-level Stop/close never takes native admission. Codex has no adapter
`agent.stop` capability: the agents extension uses the owning terminal's kill
capability. The bridge's shutdown-only stdin separately calls `native.close()`
directly, waits for its owned native child, then kills/reaps it after the existing
three-second grace if necessary. This behavior is not a new backend lifetime claim.

## Evidence

- Peer tests cover oversized fragmented replies and subsequent control, late
  oversized reply after caller timeout, clear bounded control failure behind a
  tombstone, native close during a hung read, and concurrent/nonoptional requests
  retaining fail-closed behavior. Recovery-disabled fault control returns
  `disconnected` instead of the expected `too_large` (RED).
- Envelope regressions cover id after a >1 MiB result, nested/string id text,
  escaped quotes/keys, invalid UTF-8/escapes/grammar/depth, and oversized unsolicited
  requests/notifications or late ordinary replies. Against the original 7a726a83
  pin the latter three frames wrongly return history `too_large` (RED); corrected
  envelope attribution fails them closed and keeps matching-history recovery.
- Production bridge/provider-wire tests register first, resume through actual
  `agent.session`, show a small historical tail through the credited canonical item
  stream (RED before history integration), and verify a >1 MiB legal native page
  is omitted while the SAME bridge/native control pipe still answers session list.
- A gated native page arrives after the three-second history timeout; a queued
  control gets the explicit loading reason, then the gate releases a >1 MiB page
  and the next native control succeeds without reconnect.
- A hung native history reply cannot block bridge process Stop; the private fake
  native PID is observed reaped within the existing stop grace. History-only RPC
  ledgers assert zero turn/start, turn/steer or resent input; the completed-cycle
  oracle separately permits exactly one explicit synthetic public-send turn.
- Completed-cycle regression holds a history completion, performs a public synthetic
  send through native completion back to empty idle, then applies the late result:
  no historical changes are emitted and a neutral activity notice replaces it.
  Bypassing the activity fence fails that oracle (RED).
- A real-Peer queued-notification regression queues an entire native activity cycle
  BEFORE the history response and starts the runtime drain only afterward. The old
  detached-application source fails the explicit notice barrier (RED); the ordered
  completion source passes. Normal idle history still displays the tail.
- A projection regression proves a historical put cannot replace existing live
  content/position/revision; suppressing that guard fails the oracle (RED).
- Tests use synthetic native children and private core/provider stubs only. No
  real runtime/login/model smoke is part of this follow-up.
