# relay-137: a delivery chooser outliving its queue entry

`agents.compose` publishes its local queue row before completing the command reply. With the current busy-Auto
policy it then marks that same entry `choosing`, publishes the declared delivery modes, and returns a popup hint.
Local admission (the initial Queued row) is not native acceptance. A slow command reply can therefore show the
row before the chooser even without a receipt race.

There is also a reproducible stale-reply race: after the choice is published, a competing inline `send_choose`
can admit the message before the original compose finishes. Cancellation, a revised choice, or replacing the
entry can likewise invalidate the earlier hint. Previously `compose_record` forwarded that saved popup hint
unconditionally after its final publication. Clients apply a command's popup hint; they do not infer it from a
receipt or automatically activate the queue's Send option chips.

The fix captures the choosing revision and, under the same lock used to construct the reply, requires the exact
retained entry, unchanged revision, and `choosing` stage before forwarding its hint. It performs no native send,
retry, scheduling or receipt inference. Unchanged choices and the explicit `agents.send` chooser are unchanged.
`Agents.auto_mode` isolates the existing policy: start when evidenced idle, otherwise ask. This fix does **not**
change busy Auto to native follow-up.

Evidence: `tests/test_agent_auto_send.py` schedules a competing action at the choosing publisher's lock release.
Four controls fail on the preceding implementation: inline choice accepted, cancellation, changed revision while
still choosing, and replacement. The fixed implementation passes those controls plus unchanged busy choice,
idle/explicit sends, and the independent explicit chooser. Existing send-queue/review/outcome tests remain green.

This is an extension reply-snapshot fence, not a revocation protocol for hints already returned over the transport.
No claim is made that the unnamed human-reported instance has been conclusively identified from runtime logs.
Private fake/real-runtime qualification and independent review are separate release evidence.
