# Native retry notes in the agent pane

Display-only grouping in `extensions/agent_transcript.py`: consecutive system messages with
`native.type: auto_retry_start` become one dim collapsed row, keyed by the first retained note.
The latest note supplies its attempt and scheduled delay, without a timer, extrapolation or
carrying missing fields forward. Any intervening timeline item ends the group, including a
non-retry system note, empty message or next turn. Text lookalikes from users/agents do not group.

Source: `src/bin/vqro-bridge-pi/state.rs::runtime_notice` emits the canonical message shape;
`tests/pi_state.rs::fallback_is_derived_from_the_journal_and_native_retries_are_system_notices`
and the native retry cases report the source event fields. Pi preserves attempt/delayMs in
`native`, but the 429 status is only in its rendered errorMessage. The rate-limit label therefore
requires an explicit leading 429 error code in that reported note; unrelated numbers or other
failures remain simply “Retrying”. Invalid/missing numeric fields are omitted. Delay is the
reported estimate, not a live countdown or a promise that native execution will retry.

Each original note remains expandable/copyable with the full canonical value as raw JSON;
large JSON is copyable in chunks. Canonical entities are never edited or deleted. Per the
relay-41 pane-limit rule, oversized details keep oldest/newest material with explicit middle
“N omitted (pane limit)” rows, while the collapsed line retains the latest reported facts.
There is no new archive/paged view. Existing System hide still counts original notes; shown
and summary modes use the already-collapsed retry line without inventing tool counts.

`tests/test_agent_retry_notes.py` covers real canonical shapes, actual pane reconstruction,
updates/removals, unknown facts, raw JSON copies, barriers, view filters and oversized groups.
No native runtime behavior, adapter policy, core contract or credentials/configuration changes.
