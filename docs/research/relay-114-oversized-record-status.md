# relay-114: oversized Pi output and contradictory activity

## Cause and authorized incident observation

The screenshot's **unknown** pane state and **working** sidebar were both explainable from the same bridge
publication: `state.rs::facts` mapped unknown native activity to coarse working, while the pane used
`data.agent.state`. The sidebar trusted the coarse projection. Working was therefore not evidence of native work.

The authorized read-only `resource.list {id:"r298"}` at **14:24 EST, 2026-12-21** confirmed the mismatch persisted:

| Field | Observed, sanitized |
|---|---|
| Resource | r298, live and available |
| Native agent activity | unknown |
| Coarse status | working |
| Incomplete | items, native, native_ui, usage.cost, config.models_or_levels |
| Item coverage | tail |
| Queue / completion / settled | unknown/null |
| Notices | no notice entities exposed by that resource-list reply |

The raw reply is retained privately, not committed. No command invocation, write, stream attach, auto-start,
profile read or native input was used for this observation. It does not establish whether the native runtime
was actually working or its stream had stalled. The original oversized record's type was not retained, so
an aggregate `agent_end` is a likely mechanism, **not a proved diagnosis of r298's exact record**.

A second authorized read at **16:10 EST, 2026-12-21**, exactly `resource.list {id:"r292"}`, found the same
mismatch: live/available, native state unknown, coarse Pi working, the same five incomplete tags, tail item
coverage, unknown queue and no completion/settled evidence. Its reported **1,138,375-byte** record size comes
from the liaison incident, not from this facts-only read. Raw request/reply/stderr stay private (0700/0600);
only this sanitized metadata is committed. No command, write, attach, auto-start or profile read was performed.
As with r298, neither actual native work nor a stalled transport is proved by these facts.

At the base pin `371bbc28`:

- `src/native_process.rs:450-474` drains an oversized JSONL record to LF, retaining a bounded prefix and byte count.
- Pi `native.rs:38-43` retained no original type/ids in the omission record, beyond using type to conservatively
  retire pending replies. Aggregate `agent_end` repeats the whole turn and can exceed the cap even when individual
  message records fit (`tests/fixtures/oversized_native.py`).
- `admission.rs:38-41` cleared run-active, streaming, compacting and metadata for every omission; `state.rs:661-670`
  also discarded the run ID. A later `agent_settled` could not recover the lost completion or compacting=false witness.
- `main.rs:151` woke `metadata_refresh`, but its consumer (`278-285`) fetched **session stats**, not activity state.
- `state.rs:179` falsely projected unknown to working. `extensions/sidebar.py:125-133,243-259` counted that projection.

## Repair and evidence boundaries

**One activity source.** Pi now publishes `status:null` for unknown activity, using the existing nullable provider
contract (`provider-v0.md:437`), not a new status vocabulary. The sidebar's v0 agent labels/counts derive from the
same `data.agent.state` as the pane; unknown is shown locally as unknown and is never counted as working. Existing
legacy terminal status handling remains unchanged.

**Prefix-only recovery, no shared reader change.** The existing 1 MiB transport cap and drain-to-LF mechanism stay.
The Pi codec preserves the known original type, complete small scalar fields, and total record bytes. Selected
message/tool bodies get a bounded beginning plus a counted **more in Pi** marker. Metadata is parsed independently
from complete original-prefix tokens. Closing a cut string is used only to obtain a display preview, never ids,
flags, stop reasons, native replies or lifecycle authority. Repaired content is limited to text/thinking parts,
never a partial image or tool-call object/id; plain-string bodies become ordinary text parts. An unobserved
message role does not create an attributed message. The parser scans only the already bounded prefix;
it does not buffer, parse or reconstruct the discarded suffix.

The projection is bounded by the existing prefix limit, a 16 KiB display-prefix copy, a fixed scalar whitelist
(strings at most 256 bytes), and one level of selected message/event headers. Large metadata collections are
skipped without constructing their Values. The retained entity still goes through existing entity/journal limits.
No transport cap is raised and nothing resends input.

Recognized message/tool/aggregate omission retains the run ID and compaction/activity evidence. Unknown or
response omission keeps the old conservative clearing. **`agent_end` alone never fabricates settlement**: the
separate small native `agent_settled` remains completion authority. A `willRetry`, `stopReason` or `isError` after
the huge body remains unknown. A tool row without an observed error flag is not labelled successful. Repeated
oversized `toolResult` messages annotate the existing uniquely identified call rather than duplicating it or
replacing a fuller result/known completion with a shorter prefix. Ambiguous reused ids are not guessed.

**Fresh activity read.** Omission requests one bounded, coalesced native `get_state`, alongside the existing
stats refresh. There is one refresh workflow at a time. Its own oversized/unclassified replies do not trigger
a self-refresh loop. An unconfirmed read leaves facts unknown; it never authorizes input replay or synthesizes
a settled event. A later valid read can restore activity without inventing a missing completion.

**Notice placement.** One stable notice entity carries the size count. The Agents producer emits an ordinary
status item (`agents:<resource>:oversized-record`, short headline, `display_hint:"status"`, collapsed dim Details).
It is never essential or omit-hinted, has no duplicate trailing warning, and a retained tool row has a record-size
badge. The native compatibility panel uses the same hinted, collapsed shape. Clients without `status_chip@1`
show the item inline at the top; client border-chip support is a separate relay-105 change, not claimed here.
No mandatory feature requirement hides the agent pane on older clients.

## Regression evidence

RED controls cover the original unknown-to-working projection, destroyed run ID, missing prefix/tool identity,
missing status item, tool-size badge and the final Agent-panel warn-to-essential promotion. A private real-core
control additionally reproduced a duplicate tool row (`completed` plus `unknown`) when an oversized tool message
repeated an already completed call; the corrected path retains one row and the fuller original output.

Fresh review found that the compatibility panel could terminate its tail scan before reaching the positionless
size notice. Direct-source row-budget (200 lines) and byte-budget controls both reproduced the missing status
item. It is now extracted independently before conversation fitting; count and collapsed dim Details survive
both saturated tails, with at most one status item and the existing bounded transcript budget unchanged.

A 5 MiB aggregate control feeds **only the bounded prefix** to the real Pi codec, with `messages` both before
and after the type key. Complete prefix ids survive and no messages array is materialised (omission <4 KiB).
If type is visible, the run survives until real settlement and retains its observed end-turn reason. If type
is outside the prefix, conservative clearing remains: no type or completion is guessed. A small real settled
event plus fresh get_state restores idle/coarse idle; a missing completion remains unknown. Total record size
does not change this classification: the shared reader drains to LF, counts bytes and passes the same bounded
prefix, never buffering the whole aggregate (`src/native_process.rs:450-474`).

Targeted qualification (no release gate or installation):

- Rust bridge unit tests plus Pi admission, native transport, state, content-parts and compatibility-panel suites.
  Existing tests that intentionally asserted unknown as working or raw byte internals in the headline were updated
  to the approved null status / collapsed Details contract. One pre-existing native test remains ignored.
- Python sidebar, Agents/panel, content-preview and new oversized-notice regressions.
- Private real core + backend + candidate Rust bridge + existing offline fake Pi. A **1,200,320-byte agent_end**
  settles through the real later native event: state idle, coarse idle, completion end_turn and settled idle.
  Pane and sidebar agree, the status item is collapsed and nonessential, and two native get_state reads are observed
  (startup plus recovery). The repeated-tool control adds a **1,800,171-byte toolResult** and retains exactly one
  completed tool row. The native ledger contains no prompt/steer/follow-up; cleanup is verified separately.

This reuses the existing oversized fake-native fixture instead of introducing a second runtime simulator. All
private roots use isolated HOME, endpoints, backend session and extension copies. Existing r298 is not restarted
or repaired by these tests; updating a running native bridge remains an explicit later installation/restart action.
