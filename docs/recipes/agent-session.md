# Inspect the session behind an agent pane

Open **Agent settings → Session: …**, or type **/session** in a Pi pane's message box.
The local Pi command opens the same panel, even if the native command inventory changes or the agent is busy;
no message is queued or sent. The literal public `agents.send` API remains literal input, not a slash parser.

**Details** starts collapsed. Session id and native file are separate reported values. **Copy path** copies the
exact reported path, including spaces and the execution host's path syntax; vqro never searches a filesystem to
invent it. Display control characters are visibly escaped, not executed; the clipboard payload remains exact.
Fields over64KiB are explicitly omitted, never shortened into a different copy target.

A recognizable UUID filename differing from a reported UUID gets the dim line **“File name doesn't match the
session id (forked or continued session)”**. That naming observation is not session identity or proof of who
wrote the file. Other filename formats are not guessed. A disconnected agent's retained facts may be stale.

The Pi bridge reports `data.agent.session.native.file`. Codex currently reports its native session id/title/cwd,
but no native file; Claude reports its native session id without this file field. The generic panel shows
**File: not reported** and omits Copy path in those cases. No runtime filename convention is invented.

Saved reported Session details and Copy path remain accessible after the endpoint disappears, and after an
extension/core restart. They are historical metadata, not evidence that a runtime has ended or a file is unowned.

**Open in Pi is omitted:** safe single-writer opening is not available yet. The independent interactive/restore
launch paths need shared dispatch protection; session inspection does not add a launch action, native END cache,
claim or lifecycle inference. The panel says so explicitly. Do not infer that copying a path grants ownership.

Export is omitted: installed Pi0.87's native CLI export can rewrite an empty input session while returning
success. It is not a universally read-only operation. Session inspection itself never opens native files.
