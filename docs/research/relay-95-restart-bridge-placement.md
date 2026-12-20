# Relay-95: restart capability and unplaced saved views

## Missing running-bridge capability

The pre-guard `0a3d2941` Pi bridge exposes `new_session`, `cycle_model`, `compact` and its native slash catalogue
(`src/bin/vqro-bridge-pi/commands.rs`), not a public native `get_state` read. Its internal startup/admission reads
are not caller-accessible read-only barriers. A private old native subprocess can be genuinely idle while the
old bridge rejects that command without a native write; feeding its captured capabilities into the current
restart preparation reproduces the reported all-skipped result before a waiting ticket exists. Reinstalling code
does not add a capability to an already-running process.

A missing guard/read capability now has dedicated older/custom-bridge wording: waiting until idle cannot add the
missing features. This differs from transient fresh-status failure. The legacy published-idle policy is a separate
human decision; these wording/placement fixes add no fallback, native freshness claim, quiet timer or live read.

## The two supplied unplaced shapes

The owner's read-only findings, not live inspection by this worker, establish:
- `agents-r199` has a saved agent view/record but no layout placement.
- `agents-r201` has no placement; both saved records `agents-r165` and `agents-r201` have `resource:r201`,
  `host:r200`. The former has `pause_reason:restart`, the latter is adopted. Neither stores a view field.

Those are two valid records for one endpoint, **not** proof of an incorrect writer. `pi_restart.PiRestarts.complete`
updates the original view-keyed record and binding together to the observed successor. Reboot restore's
`Restore.commit_binding` does the same. `adopt_live_views` independently creates a missing canonical record for an
observed live canonical agent panel. Thus the old view name may legitimately retain the new resource identity;
identity is never inferred from the old name. Neither record should be deleted or rewritten merely to make the
names agree.

For an unplaced agent, choose its canonical saved view first only when both its actual binding and saved record
match the requested resource; ordinary Pi preparation still verifies the exact native/session/configuration.
Disclose other same-resource record names and leave them untouched. Never borrow an unrelated record. If no
candidate record matches the actual resource, name the candidates and refuse. Placed panes retain priority and
explicit pane context remains exact.

An unplaced, otherwise valid saved view can restart after the same owner confirmation, which explicitly says a
new pane will be opened using normal launch placement. `tabs.show` runs only after successful native readback and
binding. Failed readback opens nothing; a newer human placement is not duplicated. An uncertain placement is
reported separately, never grounds to replay native stop/spawn. Existing layout policy owns placement.

## Private evidence

`tests/test_agent_restart.py` covers the exact r199 and r201 shapes, canonical preference, untouched aliases,
wrong-resource and no-matching-record refusal, several placed panes and exact explicit context.
`tests/test_pi_restart.py` covers post-readback-only placement, failed readback and a newer human placement.
The behavior was RED first. Private old-bridge/core and final clean-pin gate/scan receipts are external artifacts;
no real agent, live core, credentials or install was changed by this investigation.
