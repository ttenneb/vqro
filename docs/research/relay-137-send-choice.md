# relay-137: a delivery chooser outliving its queue entry

`agents.compose` publishes its local queue row before completing the command reply. The former busy-Auto
policy then marked that same entry `choosing`, published the declared delivery modes, and returned a popup hint.
Local admission (the initial Queued row) is not native acceptance. A slow command reply can therefore show the
row before the chooser even without a receipt race.

There is also a reproducible stale-reply race: after the choice is published, a competing inline `send_choose`
can admit the message before the original compose finishes. Cancellation, a revised choice, or replacing the
entry can likewise invalidate the earlier hint. Previously `compose_record` forwarded that saved popup hint
unconditionally after its final publication. Clients apply a command's popup hint; they do not infer it from a
receipt or automatically activate the queue's Send option chips.

The fix captures the choosing revision and, under the same lock used to construct the reply, requires the exact
retained entry, unchanged revision, and `choosing` stage before forwarding its hint. It performs no native send,
retry, scheduling or receipt inference. Unchanged explicit choices and the standalone `agents.send` chooser are unchanged. This is the found second
path: an inline choice consumed before the original compose returned. The approximately 1.9-second live reply
could also explain seeing a locally Queued row before the popup; that incident interpretation remains unproven.

## Human decision: Auto means Queue after work

The subsequent approved policy is isolated in `Agents.auto_mode`: start when evidenced idle; otherwise use only
a declared native `settle` mode (Pi follow-up). Auto never requests a delivery popup. Without native settle or
known capabilities, keep one unsent local row and its inline choices, with no scheduler and no automatic send
when idle is later observed. Explicit mode choices retain their exact semantics and capability/session fences.
The row's message preview names Queue without widening the State column; its details explain when it joins work.
Only a native queued receipt is described as queued in the agent.

Steer remains an existing inline action on locally held rows and a composer choice for **new** input. Pi 1.5.2
reports only native queue list/clear, so an already queued follow-up cannot safely be moved to Steer here. There
is no convert, resend, set-next-send or clear action on that row: resending could duplicate input and clearing
could remove other messages. No native capability or guarantee is emulated.

`tests/test_agent_auto_policy.py` covers native settle selection, no popup before/after queued receipt and idle,
mode visibility, no queued-row conversion, local no-settle/unknown-capability holds, one-step held Steer and exact
idle/explicit sends. `tests/test_agent_auto_send.py` retains the original race with an explicit retained choice
so the revision fence stays exercised after Auto stops opening popups.

Evidence: `tests/test_agent_auto_send.py` schedules a competing action at the choosing publisher's lock release.
Four controls failed on the preceding implementation: inline choice accepted, cancellation, changed revision
while still choosing, and replacement. The fixed implementation passes those controls plus unchanged explicit
retained choice, idle/explicit sends, and the independent explicit chooser. Existing send-queue/review/outcome tests remain green.

This is an extension reply-snapshot fence, not a revocation protocol for hints already returned over the transport.
No claim is made that the unnamed human-reported instance has been conclusively identified from runtime logs.
Private fake/real-runtime qualification and independent review are separate release evidence.
