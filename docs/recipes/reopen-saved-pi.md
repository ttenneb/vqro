# Reopen a saved Pi session

Candidate: private real-Pi/UI qualification must pass before installation or human use.

This owner action is for a **missing pane** with a retained Pi restore record, or an **existing paused
pane with durable proof that its superseded restore never reached native dispatch**. A state named
“superseded” alone is not that proof. It is not Restart of a live agent, arbitrary-file import,
account-cutover recovery, or a promise to recover a closed pane's original tab position.

1. Quit every other Pi using that same saved file, at idle, and wait for its own shell prompt. Do not start
   another copy during recovery. Verify the outside Pi used this file, not a different fork/session.
2. Open **Reopen saved Pi session…** from commands, then choose the saved Pi pane.
3. Check **Last recorded model** and **Last recorded thinking**, separately from **Launch profile**
   (the profile, session ID and file are also in **Details**). These are saved observations, not current-file
   claims; missing fields say **not observed**, and old records may be stale. **Cancel** is selected
   initially. Only when ready, choose **Reopen in vqro**.
4. A **new tab** opens for a missing pane. A proven pre-launch superseded pane is reused in place,
   without adding a tab or closing anything. Wait for the resumed/paused confirmation and choose **Unpause**. Verify the latest saved history before entering new work. Input stays paused until
   Unpause accepts; a default-denied card can hide history until then.

The saved configuration, account observation and original per-agent testing selection are retained, rather
than guessed from today's defaults. Testing is off by default under D31: the current global test-unit OFF
switch suppresses hooks even for saved `testing_enabled:true` without rewriting that saved value. Details
says “Testing is off; hooks not restored”. While globally ON, only the saved true selection attempts hooks;
false/unknown never becomes an opt-in. Fresh available managed Pi native model/thinking changes, even
within the same session, update both saved model fields together through the existing record CAS; identical
or status-only observations do not churn records. The opaque launch profile and user title are not model
facts. Existing retired records are not backfilled from files or titles.

Reopen requests the positively known saved model/thinking, not settings guessed from an outside Pi.
After launch, known model/thinking/provider/API fields must match actual native readback. A mismatch or
missing required readback remains launched-but-unconfirmed/default-denied, with the claim consumed and no
retry or input. Unknown saved fields are not invented. Native authentication, entitlement and a subsequent model turn are not proven by opening
history. The file's current branch/recent bounded history is loaded; divergent cached branches are not merged.

## Refusals and uncertain outcomes

- Only the human workspace owner can select, confirm or cancel. A confirmation is bound to that owner,
  core epoch, owner revision, exact record/version and selected runtime definition. A new tab also fences
  its destination layout version; an existing pane fences its semantic binding, including publication hold,
  restore token and collection binding. A real retarget or owner/binding change wins; derived card text alone
  is not a new native launch authority.
- Current backend inventory and environment capability are required. Any published managed holder of the
  session ID/file or original endpoint/host refuses, including unavailable or retained ended holders.
  Undeclared/pending bridges, path aliases and unmanaged normal Pis may not be visible. **This is not an
  atomic all-process file lock**; quitting outside copies and avoiding concurrent launches is essential.
- Unconfirmed previews expire after five minutes. Opening another replaces the previous preview, so
  ordinary Esc/q dismissal cannot exhaust slots. Replaced, expired, cancelled or used tokens never become
  reusable. This UI cleanup never expires or releases a protected native attempt.
- The confirmed settings version reaches the real Pi parameter builder and is checked again before launch;
  a later same-name runtime/bridge/profile definition cannot silently replace the confirmed parameters.
- Reopen is admitted at most once per original restore-record version. Protected claim ACK, view CAS and
  normal restore admission precede native effects. View and tab are placed atomically before dispatch so
  the normal stale-panel pruner cannot remove a transient unplaced pane. An existing paused pane is admitted
  only with an acknowledged protected `not_started` dispatch phase, matching epoch/source, exact saved
  record/version/fingerprint and binding identity, and no native resource, pending/uncertain attempt or
  consumed retry intent. Its prior proof is retained inside the new protected one-shot intent, never cleared.
  The dispatch phase is durably advanced before invoking native restore. Legacy minimal superseded markers,
  post-dispatch, old-epoch and unknown attempts remain refused. An uncertain reply, changed record or
  restarted extension does not authorize replay.
  Only acknowledged intent data crosses to a fresh managed worker; no owner invocation context is copied.
  The normal restore actor records the pause where granted. Without that revocable grant, a positively
  confirmed native restore remains default-denied and the existing owner Unpause path is still required.
  No grant is fabricated; unchanged principal/receipt/default-denied checks protect Unpause.
- If a pane opens with an unconfirmed restore notice, or placement acknowledgement is unknown, inspect the
  existing resource/view and claim. Placement uncertainty stops before this handler dispatches native resume. Do not keep pressing Reopen, edit restore claims, or restart the core to retry it. A confirmed
  native resume stays default-denied until the ordinary protected **Unpause** accepts.
- Earlier input is not replayed. This action does not invoke account recovery, fabricate a cutover claim,
  borrow an owner callback, create a fixed `--session` runtime or send a model prompt.

See `tests/test_agent_restore_reopen.py` and `tests/test_agent_restore_regressions.py` for owner,
Cancel-default, version/binding races, managed writer, configuration/testing preservation, Unpause,
pre-dispatch proof retention and unknown-ACK/restart fences.
