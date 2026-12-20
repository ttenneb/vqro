# Agent pane retention window (relay-86 part 1)

## Cause and scope

The intentional three-attempt stop comes from the Agents conversation's incompatible-stream handling.
`ItemView._admit` rejects a put/append when either retained entity count or encoded entity bytes exceed its bounds;
`Conversation.data` counts that rejection, and `incompatible_note` previously explained the eventual stop.
This happens **before transcript rendering**: neither the 960 KiB transcript budget, its per-row bounds, nor the
core's 1 MiB live-value cap can produce this `over_bound` stop path.

The viewer clamps a producer's declaration to 4096 entities / 4 MiB. The current Rust Pi bridge declares and
prunes to 512 entities / 512 KiB (`src/bin/vqro-bridge-pi/state.rs`, `ENTITY_COUNT`, `ENTITY_TOTAL`, `store`).
The human's original rejection object was not supplied, so its precise count-versus-byte cap is **unverified**;
no human session or live core was used to infer it. The tests below independently isolate both viewer caps.

## Fix

`AgentItemView` implements display retention above the strict SDK parser. It drops oldest timeline positions,
bounds non-timeline state independently so that it cannot starve the latest live tail, and shows one updating counted
history omission note plus a separate state-loss note when needed. Oversized bodies use
the renderer's existing `_display_note` shape, not edited command arguments. No bounds are raised and no retry
or timer is added. Updates to deliberately omitted bodies keep the contiguous display cursor following;
malformed records, unknown operations and genuine sequence/revision gaps still use existing error handling.
A windowed snapshot installs only at a valid end. Any loss of non-timeline inventory revokes native readiness.

The SDK adds only a strict `_store` retention hook; its default rejection/cursor behavior and shared vectors are
unchanged. This SDK touch requires the usual secondary review before merge.

## Reproduction and evidence

`tests/agent_pane_window.py` starts a private fake core with only Agents enabled and a credited fake bridge.
It emits 6000 Pi-shaped message/tool entities, then four separately sequenced live messages. Its provider's
8192-entity / 8 MiB declaration intentionally exceeds the viewer clamp; these are synthetic envelopes, **not**
a claim that the normal Rust Pi bridge retains 6000 entities. A read-only public command callback fences batches
so the fixture does not accidentally test a burst-induced `slow_consumer` gap instead of entity retention.

To run, use a short, previously nonexistent private root, a built core, and an environment without inherited
Herdr/VQRO connection state:

```sh
env -i HOME="$HOME" PATH="$PATH" python3 tests/agent_pane_window.py \
  --vqro target/debug/vqro --root .run/window-bytes
env -i HOME="$HOME" PATH="$PATH" python3 tests/agent_pane_window.py \
  --vqro target/debug/vqro --root .run/window-count --body-bytes 300
```

For RED, save the predecessor's `extensions/agents.py` and pass `--agents-before FILE` to the identical fixture.
Each root retains `receipt.json`, `last-panel.json`, `fixture.json`, and the private extension's rejection/stream-end
facts when applicable. No real backend is started (`VQRO_HERDR` is false; HOME/runtime/socket/session are private).

Observed RED:
- 2048-byte bodies: `over_bound` with 1887 retained entities / 4192581 bytes; the **4194304-byte** cap fires next.
- 300-byte bodies: `over_bound` at **4096 entities**, with only 1943373 bytes retained.
- Both stop visibly after three attachments, without installing the oversized snapshot.

Observed GREEN:
- Both fixtures install the retained window and reach live fence 4 on **one attachment**, with exactly one counted
  omission note. The large-body panel is 975903 encoded bytes, below the unchanged core live-value cap.
- `tests/test_agent_window.py` covers snapshot/live count and byte pressure, positional order, oversized bodies,
  appends/removes for omitted history, bounded clipping metadata, incomplete snapshots, native inventory loss,
  tiny declarations, and malformed records/unknown operations/gaps.
- Existing strict SDK vectors and genuine incompatible-stream stop tests remain in place.

## Review corrections

The first candidate failed independent source review: protected state could starve new output, eviction scanned
all retained entities, scoped clipping lost its envelope, and a tool's omission note was folded. The follow-up
has independent RED regressions for mixed count/byte pressure, no dictionary scan on live eviction, child message
and tool scope, and visible tool notes in summary/show/hide modes. It also tests continued live output across
state loss and a clean same-epoch reconstruction.

State is capped at half the declared/clamped count and bytes; under shared byte pressure it may lose more to
preserve the last timeline entity. State omission revokes native inventory readiness, not stream progress, and
has its own tracked count and native-control warning, not a separate visible history counter. Body clipping
preserves scope, position and attribution. Since relay-104, proven timeline/body/envelope loss joins one short
`Earlier messages not shown` notice; the former counter labels are retired and unknown coverage alone is not loss.

Live retention uses age-ordered `OrderedDict` indices and cached byte totals. Snapshot admission uses a bounded
positional heap (O(log N), approved separately) to handle out-of-order wire input without scanning history; one
sort at valid snapshot end prepares the O(1) live eviction index. Stale heap entries are periodically compacted
within a bound proportional to the retained index. Neither path keeps a session-length omitted-ID ledger.

Notices and receipts remain in the display-history retention family, including records without `position`.
Pi's notices are positioned (`src/bin/vqro-bridge-pi/state.rs:289-291,336-340`), while Claude's restore notice
is unpositioned (`src/claude_code/state.rs:289`); both are text the human reads. Receipts are not standalone rows,
but supply the message's queued/unconfirmed/rejected caption (`extensions/agent_transcript.py:400-405,1698-1699`).
Pi (`state.rs:236-244`), Claude (`state.rs:1016-1022`) and Codex (`src/codex.rs:758-781`) publish them without a
timeline position. Keeping these display facts in the timeline family avoids applying the new control-state
half-cap/readiness penalty to them. Live age follows first publication, so a fresh unpositioned notice cannot
become its own eviction victim merely because its missing position defaults below retained messages.

## Empty-history correction (relay-100)

The `state_dropped` reserve counter counts non-timeline state, not lost conversation items. The Pi producer
could already have removed all messages: every native status/widget/title/editor publication received a fresh
`qN` entity and shared the history pruning FIFO. Private producer tests against both the old implementation
and current source reproduce 20 messages becoming zero under either repeated status updates or distinct widgets.
The notice/receipt retention correction above does not prevent that upstream deletion.

Pi now replaces natural UI keys and bounds private observations separately to 64 entities / 64 KiB within the
unchanged journal. UI can evict only UI; incoming conversation/native controls reclaim UI first. Count pressure,
byte pressure and natural-key separation have independent regressions in `tests/pi_state.rs`. A saved-session
fixture also verifies the existing read-only startup restoration path (matching v3 file/id; bounded recent tail),
not recovery of input absent from the saved session.

A clean matching snapshot is distinct from exhaustive native control inventory. Only the latter is revoked by
state loss; positive receipt or exact final delivery-linked message evidence can still settle the local send
ledger on a clean current stream. Controls remain fenced. The pane now explains omitted controls separately
from unconfirmed updates, and offers `agents.refresh_history`: read-only replacement snapshot, late-callback
fencing, retained display until a valid end, no native input/restart/resend. It cannot restore producer-pruned
history and says to restore a saved session if the reported tail stays empty.

Finally, `workspace.get` reads a persisted entry, not live content. The old static Pi fallback said reconnecting
even on initial healthy setup; it cannot establish a reconnect. The replacement makes no connection or
publication claim and points to Show agent or the bridge terminal (a read-only RPC monitor).
