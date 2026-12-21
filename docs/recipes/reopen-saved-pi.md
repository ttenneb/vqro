# Reopen a closed saved Pi session

Candidate: private real-Pi/UI qualification must pass before installation or human use.

This owner action is for a **missing pane** with a retained Pi restore record. It is not Restart of a live
agent, arbitrary-file import, account-cutover recovery, or a promise to recover the original tab position.

1. Quit every other Pi using that same saved file, at idle, and wait for its own shell prompt. Do not start
   another copy during recovery. Verify the outside Pi used this file, not a different fork/session.
2. Open **Reopen saved Pi session…** from commands, then choose the saved Pi pane.
3. Check the confirmation (configuration, session ID and file are in **Details**). **Cancel** is selected
   initially. Only when ready, choose **Reopen in vqro**.
4. A **new tab**, still paused, shows the recovered session. Check its saved history, then choose **Unpause**.

The saved configuration, account observation and original per-agent testing selection are retained, rather
than guessed from today's defaults. Saved model/thinking are restored; settings selected in an outside Pi
are not inferred. Native authentication, entitlement and a subsequent model turn are not proven by opening
history. The file's current branch/recent bounded history is loaded; divergent cached branches are not merged.

## Refusals and uncertain outcomes

- Only the human workspace owner can select, confirm or cancel. A confirmation is bound to that owner,
  core epoch, owner revision, exact record/version, selected runtime definition and destination layout
  version. Changing or replacing the pane/layout wins.
- Current backend inventory and environment capability are required. Any published managed holder of the
  session ID/file or original endpoint/host refuses, including unavailable or retained ended holders.
  Undeclared/pending bridges, path aliases and unmanaged normal Pis may not be visible. **This is not an
  atomic all-process file lock**; quitting outside copies and avoiding concurrent launches is essential.
- Reopen is admitted at most once per original restore-record version. Protected claim ACK, view CAS and
  normal restore admission precede native effects. View and tab are placed atomically before dispatch so
  the normal stale-panel pruner cannot remove a transient unplaced pane. Existing attempts are never reset, including old-epoch
  or unknown ones. An uncertain reply, changed version or restarted extension does not authorize replay.
- If a pane opens with an unconfirmed restore notice, or placement acknowledgement is unknown, inspect the
  existing resource/view and claim. Placement uncertainty stops before this handler dispatches native resume. Do not keep pressing Reopen, edit restore claims, or restart the core to retry it. A confirmed
  native resume stays default-denied until the ordinary protected **Unpause** accepts.
- Earlier input is not replayed. This action does not invoke account recovery, fabricate a cutover claim,
  borrow an owner callback, create a fixed `--session` runtime or send a model prompt.

See `tests/test_agent_restore_reopen.py` for owner, Cancel-default, version/binding races, managed writer,
configuration/testing preservation, Unpause and unknown-ACK/restart fences.
