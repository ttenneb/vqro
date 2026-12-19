# Optional runtime notices

`agent-notices` is **disabled by default**. Enable it explicitly through extension
settings, then arm each source agent separately. These are extension-authored
observations, **not messages from the source agent** and never work reports.
Continue requiring the [explicit report and ACK](../docs/recipes/assigned-work-report.md).

Only Pi currently declares `agent.settled {v:0}`. Claude/Codex are **not supported**;
status/completion text is not a substitute for the native transition seam.

## Setup (owner or exact parent)

Use the existing coordination grant mechanism to provision the extension's exact
`send:start` right to the observed parent, for example the ordinary configuration
row `{who:"extension:agent-notices",can:["send:start"],on:"agent:r2"}` under
`doc/agents/grants/<chosen-id>`. This is a configuration example, not permission for
an agent to edit grants. No agent delegation, broad grant, identity borrowing or
new authorization mechanism is needed. Scope/membership/gates still apply.

After qualifying the resource/epoch/session identities, the owner or uniquely
bound parent invokes:

```sh
vqro run agent-notices.arm '{"agent":"r1","to":{"agent":"r2","incarnation":"i2","session":"s2"}}'
vqro run agent-notices.status '{"agent":"r1"}'
vqro run agent-notices.disarm '{"agent":"r1"}'
```

Substitute current exact identities. The arm is per agent, not global; no launch
or prompt is sent. It records the current transition watermark and source/parent
resource, incarnation, provider generation, epoch and session. Owner/parent must
call directly: a forwarded/delegated identity is not proof of setup authority.
Arming requires that exact extension-to-parent row with `can:["send:start"]`;
wildcard subjects/rights and broad team/project/workspace targets do not substitute.
Generic coordination validation still applies; the command never grants a right.

## Observations and limits

A new native Pi settlement after a witnessed run creates a single generic
`settled/<run>` item plus `data.agent.settled` latest observation. Duplicate native
settlement records do not create another transition. A notice quotes that
observation: resource, incarnation, epoch, session, run/item, sequence, observed
state and reason. It says **work completion not asserted**, keeps unknown state
unknown, and never includes prompt, response, tool text, raw error or session path.
“Cancelled” means native abort; “error” means the runtime reported an error, not
that an assignment has failed or finished. Native queue/background work can remain
unknown even while the observed foreground state is idle.

The extension sends as `extension:agent-notices` through
`coordination.inbox.send`, low-priority **start**, expiring after 60 seconds. A busy
parent's coordination inbox can hold it until eligible; an admitted/held record is
not arrival. Inspect the original `op`/delivery from status with the report
recipe. No fallback mode, resend or retry follows pending_exists, refusal,
timeout or an indeterminate outcome. Explicitly inspect/re-arm when appropriate;
re-arming discards history rather than retrying it. The actual author/actor remains
the extension, never the observed agent or a claimed human.

Arms are ephemeral (maximum 32); the pending worker queue holds at most 32 offers,
with one bounded <=2 KiB content body per send. Each observed transition is consumed
before offering/sending, not debounced by time. Repeated identical publications
are ignored. Gaps in sequence, event loss, unavailable/replaced resources,
identity/session/epoch/provider-generation changes and overflow revoke the arm;
queued notices are discarded. Known SDK degradation also discards pending offers
before a successful resync can deliver its missed-event callback; status records
“notice skipped: event stream gap” once. Arming any source refreshes the SDK snapshot,
so all existing arms advance their baselines to that cut and drop pending offers;
snapshot metadata never becomes a new offer on an unrelated event. Only a live
source publication carrying the settled seam past its baseline is eligible.
Re-arm explicitly after a gap. Routing cycles are refused so
notice-generated turns cannot continuously notify one another. Restart has no
arms, no replay and no inferred completion. A fast sequence coalesced before a
resource publication can be lost; a later sequence gap is exposed rather than
reconstructed. This is a bounded convenience, not guaranteed delivery.

The generic seam is independent of this extension: flight-recorder consumers use
the same epoch-qualified `settled` items/reference and ignore snapshots/history
for fresh notifications. No second idle detector or core task lifecycle exists.
