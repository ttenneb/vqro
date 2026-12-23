# Idle native queue observations and composer copy (relay140)

Pi input invalidates the bridge's queue observation (`main.rs` calls
`invalidate_queue`; `state.rs` stores `queue=None`). This does NOT imply it stays
unknown: a real `get_state` response with `pendingMessageCount:0` restores known
`[]` (`state.rs`, get_state handler). The post-ACK admission fence requests that
state if it has not yet observed a native start (`admission.rs::fence`). A later
`agent_settled` transition itself supplies no queue list. The authorized live
idle/null combination below is real, but its originating observation/timing is
not established. Null is unknown, not empty and not proof of an unsupported bridge.

The first private real-Pi qualification attempt completed a normal assistant turn,
but a post-input `get_state` had already restored known `[]`. Its assertion that
idle must still have `None` timed out: a failed harness premise, not an accepted
runtime reproduction of idle/unknown. Cleanup passed; downstream E2Es did not run.
No longer timeout, forced state, dropped event or runtime-guard change is justified.
The approved fallback qualifies actual ordinary/contextual states and keeps unknown
branch proof explicitly model-level if real idle/unknown is not reproduced.

The authorized read-only live case confirmed the idle/null combination. A guarded
`agent.queue` **list** query also returned `outcome:observed`, `queue:null` and
`incomplete:true`; the read interface works, but has no current observation.
No input, clear, restart or configuration change was made. Restart-to-enable is
not justified by these facts.

Presentation now suppresses ordinary unobserved queue UI when the endpoint is
positively idle and there are no local pinned send records/statuses needing
attention. If local choices or retained send reports exist, show one plain dim
callout, retaining its history link and technical explanation under collapsed
Details. A busy/unknown state can still show that plain callout. Explicit queue
incompleteness, stale/unavailable endpoints and over-bound lists stay unavailable;
known items remain independent, bounded observations. No fact is changed to zero,
no new native read is made by rendering, and no delivery association/retry is inferred.

The installed Stage1 models did include idle `queue=None`, but expected the noisy
unavailable section. The actual native matrix emphasized known lists and explicitly
incomplete/unavailable observations with retained local reports; it did not prove
the ordinary idle-after-a-turn/no-local-context UX. New RED tests cover that lifecycle
and the relevant-local callout. Existing stale/incomplete/over-bound controls remain.

The composer producer's default is still `auto`. Its control stays `Send option`
and choices keep the existing `mode_label(mode, descriptor)` hook and exact native
values. Relay132 owns the point-aware plain picker labels and descriptions; its
separate implementation is not assumed installed in this base. Until that lands,
the existing legacy technical wording remains, not a competing new footer mapper.
Whichever stream installs second must restack. Explicit settle is not reset to Auto,
and Auto is not silently converted to settle by this queue presentation fix.

Client composer values are local state: select actions and explicit
`client.composer` set/send actions (including the follow-up shortcut) can retain
`mode:settle`. A read-only server snapshot does not audit which actor selected it.
The observed published default was Auto; no install-default-to-Queue change was
found. Do not reset a prior client selection or claim who clicked it without evidence.

An assistant header can appear on native `message_start` before text deltas.
At inspection the live panel had no empty message-body nodes and its latest
assistant body was nonempty. The historical screenshot has no message id to bind
retroactively, so it is compatible with that in-progress placeholder; it does not
prove a persistent blank leftover. No transcript/header behavior is changed here.

A positive earlier send report is not guaranteed to stay pinned after native work.
`SendQueue.reconcile` marks a record echoed/inserted only on an exact final user
message with the same delivery id. `rows` excludes echoed records from both pinned
and history UI; the bounded retained status API can still report that record.
Queue consumption alone is not that exact placement evidence. The second native
harness wrongly required a report after consumption and later in history; it did
not save the actual post-consumption status/link, so that runtime cause cannot be
retroactively certified. A qualification must save the public delivery status and
actual pane first, then check the appropriate linked or still-unlinked branch,
without changing product lifetime rules or matching by text/count/order.

This is extension presentation only. Receipt ownership, unknown fences, native
queue knowledge, mode arguments, Clear authority and no-uncertain-replay semantics
are unchanged. The regression and producer fixtures are model coverage; actual
private Pi1.5.2/TUI/E2E qualification is reported separately, never inferred from them.
