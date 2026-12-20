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
window. It emits at most128 message/tool/displayed-custom records, stopping at compaction rather than
presenting pre-compaction context as current. Abandoned branches in the window are excluded. Summaries and
non-display custom entries are not fabricated into messages. Omission counts cover only standard messages
on a fully observed parent chain; native `messageCount` also counts custom entries and summaries, so it is
not used. An ancestor outside the bounded window leaves the count unknown. Coverage stays tail, not
complete native-context reconstruction.

### Displayed extension messages (relay-63, 2026-12-14)

Restored `custom_message` entries require `display` to be strictly boolean `true`. They share the same
128-entry count and 512 KiB read window as standard messages, in parent-chain order. Pre-compaction
custom records stay excluded and omitted custom records never increase the "earlier messages" count.
They project as retained `notice` entities (dim in the transcript), not conversation roles or live turns.

Installed Pi's default `modes/interactive/components/custom-message.js:68-85` renders `[customType]`
then string content, or text blocks joined with newlines; non-text blocks are skipped. The bridge uses
that default text/label convention, skipping non-text blocks too. Labels are limited to 64 characters;
entities retain the existing 60 KiB bound, with an explicit content-omitted fallback if exceeded. The
existing transcript row/byte clipping still applies. No `details`, raw media or extension renderer output
is retained. Pi may use an extension's custom renderer instead (`:48-60`); that presentation cannot be
reconstructed by the bridge, which does not execute native TUI renderers.

Native `core/agent-session.js:1521-1524` emits live role `custom` through `message_start`/`message_end`.
The existing bridge already displayed those as `message` entities, but did not check `display`. A separately
approved follow-up filters live custom records before projection unless `display` is strictly boolean true,
including full-message updates. Hidden text/details never enter retained items or the transcript. Displayed
live custom records keep their existing native-kind presentation. This projection metadata does not introduce
an ordinary Agents-pane history tag or History-label setting: relay-104 retired history-only labels/styles for
conversation messages, while retaining native provenance facts.

A giant single record, unreadable file, mismatched/unknown header, malformed records or unusable
tail gets the plain omission notice, not another history fetch. The file read runs off the bridge's
async thread with a2s startup wait; an uninterruptible filesystem read may finish later but never
blocks native registration or causes a retry/model call. The bridge never calls `get_messages`
on resume and never changes its delivery gate.

## Regression evidence

`tests/pi_history.rs` uses an actual private native subprocess whose `get_messages` would emit
1024 messages (over1MiB). Before the correction, requesting it killed/disconnected native RPC
(the RED log is retained with private fixture evidence outside the repository). The corrected production loader reads the bounded
file tail, returns128 messages with an unknown omitted count (ancestors outside the window), and a subsequent real `get_state` succeeds; the
native ledger contains only two `get_state` calls. Other tests cover abandoned branches,
compaction boundaries, unknown counts/formats, unreadable files and a single >512KiB message.
`tests/pi_state.rs` checks the visible notice and that historical projection leaves state idle.
The bridge unit tests in `src/bin/vqro-bridge-pi/tests.rs` also cover strict display filtering, chain order,
dim notices, string/text-block extraction, count/byte/entity bounds and compaction without inflated omission
counts. Live regressions cover hidden/absent/non-boolean display with transcript and item-snapshot leak checks,
unchanged displayed-custom presentation, and continuity of an interleaved assistant message. These are fixture
regressions, not a second installed-Pi/model smoke.
