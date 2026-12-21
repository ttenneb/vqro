# Closed Pi reopen and delayed binding observations (2026-12-21)

A stopped Pi can retain `doc/agent-restore/views/<view>` after its resource, bridge host, pane and placement
are gone. Reopen is explicit owner intent to use that saved descriptor, not account-cutover recovery or
arbitrary-file import. See `../recipes/reopen-saved-pi.md` for the candidate owner flow and limitations.

## Existing restore-path defect exposed by the private UI/native test

The private real-Pi/real-SDK sequence confirmed native resume and atomically committed a configured,
`testing_enabled:true` descriptor plus successor binding. A delayed older view-entry observation then
made `Restore.follow_binding` mistake cache lag for a new human retarget. Main104b7dcc's shared follower
checked only cached descriptor/binding facts before replacing the record. It wrote unknown old-endpoint
metadata; a later successor observation adopted the canonical descriptor with configuration:null and no
original testing selection. Reconcile removed the Unpause menu, causing Agents' paused fallback to change
version; the unchanged Unpause guard correctly refused that newer binding.

Private durable history establishes the ordering: native binding commit, presentation bind, descriptor
downgrade, menu removal, canonical adoption and paused fallback change. This is evidence from a synthetic
private conversation, not attribution of any earlier human session incident.

**Broader impact:** the follower runs from ordinary `Restore.reconcile`, and normal native restoration
uses the same `commit_binding` path. This defect is not specific to Reopen. The necessary condition is a
changed resource binding plus the older view/record observation arriving after a causally newer ACK/cache
update. It does not affect every restore. It can lose future-recovery configuration/testing metadata or
block later Unpause/restart; it does not authorize replay or defeat the protected attempt fences.

## Small corrective boundary

A cached mismatch is only a trigger to read, never evidence of a new binding. Before following it, fetch
the exact authoritative view and restore record and reject stale cached pairs. A genuinely current
retarget keeps the existing descriptor-adoption logic, but its record transaction now fences both the
record version and the exact view version. Collection annotation writes stay in that same transaction.
No global SDK ordering assumption, version tolerance, authority promotion or pause/Unpause relaxation is
introduced. Additional reads occur only on a potential resource retarget, not for every observed pane.

Regression tests in `tests/test_agent_restore_reopen.py` cover delayed old view, delayed old record,
a view changing between the read cut and write, and the same normal-restore path without Reopen.

Other real-path findings remain separate: the paused template must match Agents' normal declaration;
view and new tab must be created atomically before dispatch so the stale-panel pruner cannot remove an
unplaced orphan; native restore runs as the managed actor rather than inheriting the owner callback.
The absence of a managed pause grant retains the existing positively confirmed default-denied branch,
not a fabricated grant. Settings-version fencing and unconfirmed-preview replacement/expiry are reviewed
separately. None of these mechanisms proves OS-wide absence of outside session writers.
