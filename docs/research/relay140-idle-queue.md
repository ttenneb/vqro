# Idle native queue observations and composer copy (relay140)

A normal Pi input invalidates the bridge's queue observation (`main.rs` calls
`invalidate_queue`; `state.rs` stores `queue=None`). A later `agent_settled`
transition does not itself provide a new queue list. Thus current idle/live
facts can legitimately contain `queue:null`, list/clear capabilities, and no
explicit queue incompleteness flag. This is unknown, not an empty native queue
and not proof of an unsupported/old bridge.

The authorized read-only live case confirmed that combination. A guarded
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

This is extension presentation only. Receipt ownership, unknown fences, native
queue knowledge, mode arguments, Clear authority and no-uncertain-replay semantics
are unchanged. The regression and producer fixtures are model coverage; actual
private Pi1.5.2/TUI/E2E qualification is reported separately, never inferred from them.
