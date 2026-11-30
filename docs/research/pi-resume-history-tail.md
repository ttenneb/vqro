# Pi resume history: bounded file tail, not unbounded RPC

Human-approved Pi-only exception (2026-11-30): the bridge may read Pi's own published session
file read-only on the execution host to show a bounded history tail. This does not authorize
reading Claude transcripts or discovering native history paths.

## Native evidence

Pi package `@earendil-works/pi-coding-agent`, paths relative to its installed `dist/` directory:

- `modes/rpc/rpc-types.d.ts:132` declares bare `get_messages` without paging/limit fields.
- `modes/rpc/rpc-mode.js:556-557` returns `{messages: session.messages}` in one response.
- `core/session-manager.js:11` declares session version3; `:170-191` projects message and
  summary entries; `:734-750` indexes entries by id and follows the latest persisted entry.
  `buildContextEntries` / `buildSessionContext` are full in-memory operations, not bounded file reads.

The bridge's native transport cap is1MiB (`src/native_process.rs:14`); an oversized native stdout
record is a protocol error, which ends the native connection/process. Truncating after decoding
cannot fix that. The cap is unchanged.

## Implementation and boundaries

`src/bin/vqro-bridge-pi/history.rs` reads at most4KiB of header and512KiB from EOF, never the whole
file. It validates the published session id and session-v3 header, discards an initial partial
record, retains at most4096 entries, and follows parent ids from the latest entry in the bounded
window. It emits at most128 message/tool records, stopping at compaction rather than presenting
pre-compaction context as current. Abandoned branches in the window are excluded. Summaries and
custom entries are not fabricated into messages. Native `messageCount` supplies the omitted count;
unknown counts remain unknown. Coverage stays tail, not complete native-context reconstruction.

A giant single record, unreadable file, mismatched/unknown header, malformed records or unusable
tail gets the plain omission notice, not another history fetch. The file read runs off the bridge's
async thread with a2s startup wait; an uninterruptible filesystem read may finish later but never
blocks native registration or causes a retry/model call. The bridge never calls `get_messages`
on resume and never changes its delivery gate.

## Regression evidence

`tests/pi_history.rs` uses an actual private native subprocess whose `get_messages` would emit
1024 messages (over1MiB). Before the correction, requesting it killed/disconnected native RPC
(the RED log is retained with private fixture evidence outside the repository). The corrected production loader reads the bounded
file tail, returns128 messages +896 omitted, and a subsequent real `get_state` succeeds; the
native ledger contains only two `get_state` calls. Other tests cover abandoned branches,
compaction boundaries, unknown counts/formats, unreadable files and a single >512KiB message.
`tests/pi_state.rs` checks the visible notice and that historical projection leaves state idle.
These are real-process fake-runtime regressions, not a second installed-Pi/model smoke.
