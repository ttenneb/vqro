# Claude transcript history extra (#164)

This is a read-only extra, not a native conversation-history capability. No profile, credential,
other session, or native transcript was opened during development; tests use synthetic files.

## Documented reader checked first

The [Agent SDK TypeScript reference](https://platform.claude.com/docs/en/agent-sdk/typescript#getsessionmessages)
documents `getSessionMessages(sessionId, {dir, limit, offset, includeSystemMessages})`. It reads a
past transcript and returns role, UUID, session id and raw message payload. Omitting `dir` searches
all projects, which is forbidden here. Its documented limit is messages returned, not bytes read;
there is no documented 512 KiB tail-I/O bound or caller-supplied config-home option.

The pinned Claude Code 2.1.329 distribution contains `sdk-tools.d.ts`, not an Agent SDK module or
history-reader export. Adding a new SDK installation, depending on a newer SDK's internal reader,
or scanning through `listSessions` is not part of this change. Therefore the bridge uses the small,
version-qualified parser below. This is not a claim that the SDK has no reader.

## Pinned implementation evidence

Source strings were inspected in the pinned Linux x64 executable, SHA-256
`30e2724e2aecb1bf5dc9f3130901afb71c5fa229051c190a6d7ad9aff6378d6d`.
Byte offsets identify the inspected embedded JavaScript, not a stable API:

- 310016857: `w(e)` replaces `/[^a-zA-Z0-9]/g` with `-`; `QL` uses that name directly up to
  200 characters, then a separate hash variant. We refuse the long variant, rather than guess.
- 310030243: `Ym()` is `join(et(), "projects")`; `aA(cwd)` joins that with `aP(cwd)`.
  310025737 constructs the exact `${session}.jsonl` filename. Native fallback link/directory
  searches are deliberately NOT reproduced.
- 308499946–308500207: `CLAUDE_CODE_PROJECT_DIR_NAME` may override the directory segment in
  some configurations. This reader refuses that override. Config home comes from the exact
  child launch environment (`CLAUDE_CONFIG_DIR`, else platform home plus `.claude`); no
  ambient profile discovery. The exact inspected config expression at offset 308499946 is
  `(hAt() ?? join(O(), ".claude")).normalize("NFC")`, where `hAt()` returns the raw
  `CLAUDE_CONFIG_DIR` environment value. `Ym()` and `aA()` use Node path joining, which
  normalizes lexical dot segments. Rather than emulate NFC or choose a different candidate,
  this reader **refuses** explicit empty config, every non-ASCII config directory, home or cwd, any literal
  `.` or `..` path component, and repeated separators before opening a file. The supported
  ASCII subset is already NFC. Cwd comes from the bridge's canonical launch directory.
  All Windows transcript paths are currently unqualified and refused, including ASCII paths;
  the agent continues normally with a visible could-not-be-shown notice. The slug encoder
  retains JavaScript UTF-16 semantics, but this does not qualify non-ASCII path inputs.
- 320252892 and 320305584: persisted envelopes contain `cwd`, `sessionId`, `version`,
  `parentUuid`, `isSidechain` and the native message. Every projected root message must match
  the exact session, cwd and supported version; sidechains are not folded into root history.
- 320308808: file-history snapshots have `messageId`, `snapshot`, `isSnapshotUpdate`.
- 320511756: queue operations have `operation`, `timestamp`, `sessionId`; the local writer
  uses `enqueue`, `dequeue`, `remove`. Their content is not projected.
- 320284355: checkpoint records `last-prompt`, `custom-title`, `ai-title` carry session identity.
  The inspected leaf writer excerpt is:
  ```javascript
  if (this.currentSessionLastPrompt !== void 0 || this.currentSessionLeafUuid !== void 0) {
    z.push({type:"last-prompt",
      ...this.currentSessionLastPrompt && {lastPrompt:this.currentSessionLastPrompt},
      ...this.currentSessionLeafUuid && {leafUuid:this.currentSessionLeafUuid},sessionId:y});
    if (this.currentSessionLeafUuid) this.noteCheckpointWritten(this.currentSessionLeafUuid,y);
  }
  ```
  This is evidence for the current leaf **at checkpoint write time only**, not permission to
  treat that marker as authoritative after newer conversation records on another branch.
- 325808726: system `turn_duration` has a numeric duration and UUID. Its content is not projected.

Recognition table v1, qualified only for CLI 2.1.329:

| Record | Required recognition | Projection |
|---|---|---|
| user / assistant | exact version/session/cwd, root flag, UUID, matching message role, text string or known block list | text; tool names summarized; tool results summarized; thinking omitted with a plain marker |
| file-history-snapshot | message id, snapshot object, update boolean | none |
| queue-operation | matching session, timestamp, known operation | none |
| last-prompt / custom-title / ai-title | matching session and corresponding string field | none |
| system / turn_duration | matching session, numeric duration, UUID | none |

Unknown types (including unqualified progress/compaction variants), unknown blocks, wrong identity,
malformed JSON/UTF-8 or unsupported native versions reject the entire candidate tail with the plain
unrecognised-format notice. No raw JSON or guessed content is shown. Metadata recognition does not
claim that ignored nested data was understood. Format additions require new evidence and tests.

## Bounds and integration

Only one exact candidate file is inspected; no directory/session enumeration. Missing, non-regular
or ambiguous candidates fail visibly. The reader seeks from the end and reads at most 512 KiB,
drops a partial first line, validates the whole remaining tail, then keeps at most 128 items.
Only the active parent chain is projected, never a flat append tree: the latest explicit
`last-prompt.leafUuid` checkpoint (writer at byte 320284355) selects the leaf. Without such a
checkpoint, the graph must have exactly one leaf (necessarily the newest message in a valid
append order). Any conversation record newer than an explicit checkpoint makes its freshness
ambiguous and rejects the projection, even when the newer record is on another branch.
An absent/ambiguous leaf, stale non-leaf checkpoint, cycle, out-of-order parent,
or interior missing parent rejects the whole projection. A missing parent is accepted only for
the oldest message in an explicitly truncated byte window; the pane then says earlier messages
could not be shown beyond that window. No branch is inferred from titles, timestamps or text.
Text and per-message projected block counts are independently bounded; the normal item journal
adds its own byte/entity limits. A notice says when content was omitted.

A detached read-only worker never owns native admission or a state lock during disk I/O. The
runtime waits asynchronously for at most two seconds; timeout/error publishes a notice, never
stops the Claude process, and late read results are discarded. History is attempted once per
restored owned process, only after native initialization supplies a qualified version. The apply
fence checks process generation, endpoint epoch, session if observed, and the activity counter
since resume (including new input receipts). New activity discards the result rather than
appending old messages after live activity. History uses dedicated item ids, `historical:true`,
and a source label rendered in dim style; existing live entities are never replaced.
