# Restart agents without replaying a turn

Use **Restart agent…** in an agent pane menu or the command palette. Use **Restart all agents…** in the palette or
**Settings → Agents** for the current core's observed agents across workspaces. Only the authenticated workspace
owner can confirm. The confirmation freezes the list; newly launched agents are not silently added.

Pi resumes the same native conversation/history, configured account context, observed model and thinking level in
the original pane. Idle agents start independently, up to eight replacements at once. Busy/queued/unknown agents
wait until fresh idle evidence is available; cancel waiting work in the report. Cancellation cannot recall an
already-dispatched native stop or spawn. Codex/Claude, missing restore metadata and unsupported execution routes
say why they are skipped. No previous input is resent.

## Which check will run?

- **Native guarded:** the running agent advertises `vqro-restart-quiesce`. Its native guard checks idle, empty
  pending messages and exact session/file/model/thinking before ordinary shutdown. The bridge keeps its admission
  fence through observed native exit. The default managed host launcher loads this guard for both normal and
  named-account launches/resumes, without requiring optional testing hooks.
- **External idle check:** the running agent is **missing the safe restart check**; this is capability evidence,
  not an age/version guess. It needs its separately disclosed risk confirmation. vqro closes and drains its local
  input/queue admission, then performs a synchronous native `get_state` round trip on the same ordered bridge
  channel as earlier admitted sends. Cached idle publications never authorize this stop. If the bridge cannot
  provide that causal read, or current idle/empty-queue/session/model evidence does not match, it refuses.
  An older/custom bridge missing both the native guard and fresh-read capability instead says that waiting
  until idle will not add those capabilities; nothing restarted. A supported fresh read that cannot establish
  current idle says: “This agent cannot prove it is idle right now; restart it after it finishes, or stop it yourself.”
  Another route can still send input between the read and stop, as the confirmation explains.

An explicitly configured **custom `bridge_argv` must load the restart guard itself to get the safe path**. When
it invokes the matching Rust bridge directly, pass its execution-host-local module with
`--account-extension <host extensions directory>/pi_accounts/index.mjs`. Do not substitute a core-host path for
a remote/execution-host path. vqro keeps custom launchers working and trusts only actual running command
advertisement: guarded if available, explicitly confirmed causal external check if supported, otherwise refusal.
The confirmation includes this custom-launcher explanation for a weaker or refused route.

## Read the report

Each agent reports restarted, waiting, skipped or failed, the check used, native exit, resumed-session readback
and original-pane binding. A typed no-effect refusal says **Not restarted** and releases only that attempt's
admission. A missing/uncertain stop reply is not the same thing; it stays fenced and is never retried automatically.
One source cannot be reserved by overlapping single/bulk jobs: the other job says **already restarting**.

A single-pane action pins the selected visible pane; if it changes, restart refuses rather than choosing another.
For several placed agent panes, bulk deterministically selects the first eligible saved pane in layout/tab order
and names it in confirmation/report, including which other panes remain unchanged. Unplaced adopted panels are
ignored when a saved placed pane exists. If a verified saved agent view is not placed in any pane, confirmation
says restart will open it in a new pane using normal launch placement. That placement occurs only after exact
resume/readback and binding; failed readback opens nothing, a newer human placement is not duplicated, and an
uncertain placement is reported rather than replayed. For an unplaced agent with several valid same-resource
records, the canonical saved view is preferred; confirmation names the other records and leaves them unchanged.
An old view name legitimately rebound to its successor is not treated as corrupt identity. An absent saved view, differently owned visible panel and
missing matching resume record have distinct messages. An all-skipped selection has no restart action or
misleading waiting-cancellation footer.

**Launch-notice relations to and from a restarted agent do not carry over yet.** This stage never rewrites a
protected launch receipt or fabricates the old launcher relationship.

Exact pending inbox messages move through existing `coord.handover` only in a live owner callback. If the native
restart finishes later, its pane/report offers **Move N pending messages to the restarted agent** under the
clicking owner's authority. Claimed, inserted and unknown messages never move or replay. Changed selections
refuse; a partial/uncertain move reports confirmed progress and plan references instead of retrying. A newer human
pause is not overridden. Delayed bridge registration has an explicit **Finish this observed restart** action,
which does not spawn another bridge.

Waiting jobs/reports are local to their extension lifetime; losing that state does not replay effects. Pi's
protected operational attempt fence survives launcher loss. The normal install report offers this bulk
confirmation when agent-loaded bridge/plugin bytes change; an offer never restarts agents automatically.
