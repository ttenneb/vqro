# Agents: runtime-neutral UI

`agents` observes every resource with `kind: agent`. It does not launch programs, select a runtime, or contain a runtime-specific bridge import.

- **Agents** on the tab bar lists observed agents. Selecting one invokes `agents.show` and opens/focuses its neutral `agents-rN` panel through the public `tabs.show` command. Sidebar, resource pickers and pane replacement use the same resource-kind routing: agents never become terminal views. With agents off, only an actual host terminal is used as the fallback.
- An agent with a terminal host has a **Bridge terminal** action. The sidebar groups that terminal as a collapsed child of the agent instead of showing it as an unrelated terminal.
- **One idle Pi account choice:** its guarded confirmation offers only distinct registered subscription aliases for the current provider. Selecting one (`agents.restart.account {job,value,_account_revision}`) positively cancels the old unstarted preview and creates a NEW job, so its old button cannot confirm a changed account. The sole primary action is **Restart with account X**, with Details collapsed; current model/API/thinking stay fixed. No shared-login/API-key target, cross-provider change, other runtime or bulk picker is implied. Unverifiable source accounts still refuse without an override.
- **Restart agent…** (pane menu and palette `agents.restart`) and **Restart all agents…** (palette and Settings → Agents) ask the workspace owner to confirm the exact observed list. Pi resumes the same native session/history, account reference, model and thinking in the same pane; no input is replayed. Idle agents start independently (at most eight replacements at once); busy/queued/unknown agents wait for fresh idle evidence, with cancellation. New agents after confirmation are not added. Codex/Claude and missing or ambiguous restore metadata say **not supported yet**.
  The guarded path checks native idle/empty queue/exact session immediately before shutdown. The **external idle check** path is classified only by the actual missing safe-restart capability, never runtime age. It needs explicit per-run risk acceptance, closes/drains shared owned-send admission, then reads native `get_state` synchronously on the same ordered channel as earlier admitted sends. Cached resource facts never authorize its stop. A bridge missing both checks uses the explicitly weaker **bridge publication wait**: ONE live publication must advance `settled.seq` by exactly one and report idle/not starting, empty queue/requests and no owned in-flight input. It means **the agent's bridge reported its turn finished with nothing queued**, not a native event-bound queue sample. Bulk only arms waiting; the live owner may separately confirm **Restart now (I can see it is idle)** for one reported-idle agent, recorded as human authority. Snapshots/quiet timers never supply that authority. Composer, supported CLI and coordination use one bounded actual-caller lease without changing their native effect actors; lease expiry disarms rather than counts as drained. **sends made directly through resource.invoke are not held**. Busy/unknown fresh evidence or changed identity instead refuses plainly: “This agent cannot prove it is idle right now; restart it after it finishes, or stop it yourself.” Another route may still race between that read and stop, as disclosed. One exclusive source reservation spans all jobs; only its owner can release admission. Typed rejected/no-effect SDK errors report **Not restarted** and release that owned reservation; an uncertain stop remains fenced. For legacy routes, only managed Pi may delegate one fixed stop to this service: the revocable watch and physical write share a local lock, released before response waiting. Native actor is honestly **extension:agents**; live effective principal and initiator are forwarded, never forged from a consent record. Pi still owns the protected attempt journal, exit observation, spawn and binding.
  The report distinguishes restarted/waiting/skipped/failed, the path taken, stop/resume/binding evidence and partial failures. Single-pane restart pins its explicit pane. With several placed panes, bulk names the first eligible saved pane in deterministic layout/tab order and discloses that other panes remain unchanged; unplaced adopted panels are ignored when a placed candidate exists. An otherwise verified saved agent view with no placement can restart with explicit new-pane disclosure, using normal placement only after successful readback/binding. Missing saved views, other-owned panels and missing matching resume records are distinct refusals. All-skipped selections have no restart button and no waiting-cancellation footer. Protected launch-notice relations follow only a freshly attested same-session successor: the live owner authorizes exact intent, verified Pi reserves the incident set before stop, and protected lineage is appended without rewriting originals. Both weaker legacy routes use the same owner/reservation/witness/readback boundaries without upgrading their idle evidence; disarmed/aborted work carries nothing. Only never-attempted fixed typed notices follow; current Off/pause and explicit rearm win. Native/session/view and notice outcomes stay separate. Exact ordinary pending inbox messages and name bindings move through `coord.handover` only in a live owner callback; typed notices are excluded. Claimed/inserted/unknown input never moves or replays. A replacement finishing later offers **Move N pending messages to the restarted agent** in its pane/report under the clicking owner's authority. Changed selections refuse; unknown effects are not retried. A delayed observed bridge can be explicitly finished without spawning again. Waiting jobs/tickets are local to their extension lifetime; a restart loses the report rather than replaying effects. A protected Pi attempt fence survives launcher loss.
- **Stop agent…** (agent pane menu, sidebar agent row menu, Agents list row menu) ends an agent the runtime-neutral way: it kills the agent's host (bridge) terminal, which ends the runtime process inside it. It first asks for confirmation in a popup naming that terminal; the confirmed action rechecks that the host is unchanged and reports the honest `resource.kill` outcome (accepted is not "ended"). Agents with no host terminal known to vqro are not stopped; the message says why (stop them where they run). Nothing is resent and undo can't revive the process.
- The agent pane (an agent with an item stream) keeps its chrome small (the human, relay-11): the frame title is
  name · folder, with the reported state at its right end (`title_right`). Nothing sits above the conversation. The only
  button is **⚙** at the bottom, beside the composer's Input button (a composer `button` control; a one-chip row at
  the bottom on clients without composer buttons) and `agents.pane` opens a popup with the view filters (thinking, tools, system, senders, layout, summary fields,
  make default; the pane keys t/T/s still cycle them), then Agent settings…, Bridge terminal and Stop agent… (also in
  the pane menu). The composer has one **Send option** control and Enter sends. **Auto** starts when the agent is
  evidenced idle; otherwise it uses the runtime's declared **Queue after work** (`settle`; Pi native follow-up),
  without opening a chooser. The queue row names that mode. If native settle/capabilities are not declared, Auto
  holds one unsent local row with inline choices and no popup; later idle observations never send it automatically.
  Script callers instead get a refusal plus next action before admitting that human-choice row; declared native
  settle/start still work in script Auto. This includes the composer's preflight, not just direct agents.send.
  Agent/script callers should explicitly pass `mode:"auto"`; omitted script mode still refuses, never defaults.
  A definite synchronous literal-send refusal before admission is returned to the script/bound agent caller,
  with no failed-send row in the recipient pane. Owner-typed composer failures keep their existing reports;
  admitted or uncertain deliveries remain correlated and are never silently removed or automatically resent.
  **Steer** remains available in the composer's existing control for new input and as an inline choice on locally
  held rows. An already native-queued Pi message cannot be converted to Steer here: Pi 1.5.2 declares only native
  queue list/clear, not per-message move/replace. Its row offers no convert, resend or clear action; it says the
  message waits in the agent for after current work. Explicit delivery choices never fall back to another mode.
  A file a tool call names opens in an editor from that tool line's menu (`links.open`, only on a click).
- Tool details start with the full main argument, dim and wrapped; the short **Target** preview is unchanged.
  **Copy command** copies that exact bounded main argument separately from the existing **Copy output/input**.
  Ordinary tool item rows expose **[View]** inline and the identical **View** entry in their menu; text rows stay passive.
  Show keeps its wrapped main argument and output only in the explicitly opened body, never auto-expanded.
  View opens a read-only command/output popup, also from the Tool Use table's row menu.
  Selection binds the exact resource, its current reported epoch, retained stream epoch and tool id.
  A rebound pane refuses instead of retargeting; an earlier/unknown session or evicted tool shows no output,
  never a rerun. Only shell tools receive a shell prompt; paths and queries stay raw arguments. Exit and
  duration appear only when reported, not inferred from failure text or local clocks. Command and output
  each retain at most 8 KiB, with exact locally omitted UTF-8 byte counts; a native record's reported total
  size is disclosed separately and never guessed to be an output cut count. A cut command is not offered
  as a full copy. Transcript fields are nested under `transcript`, never the executable root `command` field.
  Terminal-row copy belongs to the client. Older clients show only a short passive popup caption; the tool
  row's expanded full-main details and explicit Copy command menu remain their fallback. Ordinary row
  expansion, file links and output copy remain.
- Start-up uses one identity row; its existing menu opens each native inventory in the same read-only Details popup.
  Large inventories use the existing Prev/Next toolbar and table cursor mechanism, bounded per page. Anchors follow
  source-derived entry identities, not shifting ordinals; an unidentifiable/pruned anchor is reported explicitly.
  Paging reads only retained SDK data, never queries or sends input to the runtime.
- **Queue** is one section for runtime-reported items and locally held/unsettled entries: one plain line per item,
  sender · time (when known) · state · preview, with details collapsed and no table header. When native observation
  is unavailable, the count says **local only**; ordinary unknown observations without local context stay quiet.
  Finished command feedback and earlier positive handoff reports are not counted as queued. Native items are
  read-only. The pane shows the newest five lines, with older items under a dim collapsed **N more queued**
  row. Older local lines open their existing full-message view; standalone history stays separate.
  Identical occurrences remain distinct.
  Display attribution uses a unique same-target delivery/submission ID, or exact complete text and mode uniquely
  matching one dispatched send within 60 seconds of the queue snapshot's first local observation. Pi's qualified
  256-byte preview bound permits text matching only below 253 UTF-8 bytes (clipping can leave three unused bytes);
  other adapters need an explicit complete-preview fact. Candidate uniqueness is checked on both sides of the
  full item/submission graph. First sightings stay fixed across unrelated queue changes, gaps and reappearance;
  a bounded 256-signature display cache per target epoch refuses new text matches when full (ID matching remains).
  Edited, clipped, duplicate or out-of-window text never supplies sender/time. Unmatched lines say
  **From this pane · earlier · waiting for Pi · …**, without inventing a time; known senders/times replace those fields.
  The ordinary follow-up state is the shorter **waiting for Pi** (or the reported agent name).
  Positive handoff rows remain in sent history/Details, including after placement becomes unknown. Only unmatched
  earlier reports contribute the hint **1 earlier message may be in this list** (pluralized as needed).
  Matching changes display only: no receipt, delivery stage, retry/clear permission or capacity changes.
  Unknown/stale queue details are not an empty queue. Saved testing-status chips are hidden while the testing
  extension is off; when on, an unavailable status includes the reported reason or says no current result was reported.
  **Clear agent's queue** remains the separate whole-native-queue action; there is no per-item edit/cancel/reorder.
  For literal sends, inspect declared modes first: Pi's `settle`, when declared, queues in Pi itself while working
  and follows its declared idle policy; `start` requires evidenced readiness and does not wait. No local idle-holding
  outbox is added here. This help improvement alone does not complete the separate failed-message popup work.
- Transcript sender lines keep a known recorded owner/agent origin authoritative. Otherwise, the same bounded
  same-target send ledger may supply display attribution by mutually unique delivery ID, or mutually unique exact
  complete final text within 60 seconds of dispatch and the native message's reported timestamp. Missing time,
  edited/partial/media text, stale epoch/session/incarnation and duplicates never guess a sender. Unattributed
  matches may show their actual sender, but collapsed **Sender details** states the basis, for example
  **Matched to your send at 13:28 by its exact text (no delivery id recorded).** Agent matches name the actual
  bound sender's send. A recorded owner/agent origin remains authoritative without a spurious inferred basis.
  Any missing/ambiguous attribution has no sender caption, only its reported time in normal user-turn styling. Collapsed
  **Sender details** says **Sender not recorded (typed in the Pi pane or from before vqro recorded senders).**
  Pi is named only when the runtime reports it; otherwise the explanation says **the agent pane**.
  Old history follows the same quiet rule. During the producer lifetime, duplicate occurrence/ambiguous-report
  witnesses remain with their retained send report even after rows/reports disappear; an echoed
  report cannot be recycled for a later unidentified occurrence. No receipt/stage/retry/permission changes result.
  Only an exact delivery plus matching receipt/origin and declared `attributed_user`/`sender_header` proof may move
  the bridge's unknown-sender preface out of the visible body. The resolved sender stays plainly visible; the agent's
  original preface remains under collapsed **Sender details**, and **Copy source** keeps the complete original text.
  Literal look-alike text, owner/human literal paths, missing proof and unknown native framing stay untouched.
- **Clear failed** on the Queue header appears only for two or more eligible failed reports and selects those exact
  deliveries and revisions. A row's **Dismiss** targets only that report; an unconfirmed selection asks once, Cancel
  first. For **message rows**, delivered messages, locally Waiting drafts and every retained positive native handoff
  are unchanged, including after a disconnect changes its label.
  **Command reports** follow their own lifecycle: settled native failures can be cleared from feedback/history even
  after native acceptance; Compacted/Done/No change reports can be explicitly cleared with `states:["settled"]`
  (a command-only filter), or retire automatically as below. No answer after observed command progress requires
  confirmation, Cancel first: **may still finish in Pi — clear anyway?** Clearing never stops or resends native work.
  Cleared commands retain their correlation in the bounded ledger; a late actual result appears only in retained
  history, never repinned or resent. Until it settles, that hidden correlation is not capacity-pruned; clearing
  reporting does not release native mutation fences or guarantee free ledger capacity.
  Scripts use `agents.queue_dismiss {resource, states:["failed","not_sent","unconfirmed"], preview:true}`, then invoke
  the returned **`apply_args` object unchanged**. It includes exact ids and row revisions; `confirm:true` alone refuses.
  Any changed/new/missing matching row refuses atomically with a next step. Replies list removed entries and a one-line
  next step. This is separate from `agents.clear_queue`, which clears the runtime's **native** queue.
- Ended resources and gone agent tabs are visibly marked. **Close ended tabs** removes wholly ended tabs and mixed/live panes stay; a tab group left with no tab gets one new shell tab instead. **Sidebar view → Close/hide ended items** also hides ended sidebar resources. **Show ended items** restores them. These actions never kill programs or erase backend data. Disconnected/stale resources are unavailable, not falsely called gone.
- A disconnected agent says which case it is: its bridge terminal has finished (it can't come back; the `retention` extension forgets it at once), or its state is **unknown since HH:MM** (when its provider disconnected, from the core provider registry). Unknown agents stay until they reconnect, are stopped, or are explicitly forgotten: **Forget agent** (agent pane menu; sidebar and Agents list rows while unavailable) calls `resource.forget_cached`, which drops only vqro's cached facts and sends nothing to the runtime. A bridge that later reconnects shows up again. Retention never forgets an agent by time (stopgap until bounded tombstones arrive with the agent standard).
- On that panel, the pane menu (normally prefix `m`) offers native operations declared by that resource's provider: prompt, steer, follow-up, abort, clear queue and answer. Direct commands also reject undeclared operations before sending anything. Other extensions may add their own public-command actions.
  Live `menu_context.agent_error` reports a currently available idle native error completion; `agent_app` is the reported status app name (or null). They are generic presentation hints, not permission to restart/send. Accounts uses them for a Pi error's human-judged account-choice menu; the command rechecks native state and owner authority.
- Agent settings…: for agents that declare `data.agent.config` / `data.agent.commands` (agent v0 6.3, with the matching
  `agent.configure` / `agent.command` capability), the pane menu, a row on the agent panel and `agents.config` open a popup of select rows
  (model, thinking level, …) and command rows; `agents.configure {id, value, rev}` / `agents.command {name, text?}` send
  only declared values (a choice from an outdated popup is rejected as stale) and report the outcome honestly (`observed` vs not yet confirmed). Agents without
  declarations show nothing.
- **Work** in the conversation shows native child agents, background tasks, goals and plan/todo lists when the adapter
  reports them. Child rows follow reported parent relationships, including nested children; missing/cyclic relations
  remain visible rather than being invented. Status, roles, usage, task owners/progress and list items come from the
  item stream. A Goal is a separate runtime objective, showing only reported budget/usage; it is never converted
  into plan steps or an invented percentage. Unknown states remain unknown, absent sections stay absent, and clipping is explicit. This is derived
  observation, not a second task store, coordination inbox or an editable todo list. Every plan entity is rendered
  as its whole installed current list; `update: items` describes the runtime's granularity, not a client-side merge.
  Native `incomplete` reports are labelled; an incomplete list with no items is not presented as an empty plan.
  **Open view** follows a child endpoint through ordinary agent navigation (its own capabilities apply), or opens
  an explicitly scoped child in a read-only popup using the parent's stream. Tagged child messages/tools are not
  flattened into the main conversation. Scoped tools stay inline; parent-only tool tables and a message composer
  are not offered there. Requests remain ordinary requests handled through existing parent/native controls.
  Retained activity is labelled possibly stale during reconstruction/disconnection or a resource/item epoch mismatch;
  the child display shares the inventory's full freshness predicate. Item-only updates refresh open
  child popups. Display-only children do not acquire invented endpoints or controls. Opening a child does not grant
  send/stop authority or imply that stopping its parent stops it. Pi gets no synthetic children/tasks/plans.
- **Customizations** in Agent settings is a read-only native startup inventory (skills, prompt templates/commands,
  extensions, plugins and MCP servers), including reported sources and incomplete lists. An open view refreshes on
  startup item revisions, removal and epoch changes. The frame warns when input may be transformed; each message's
  historical possibility note comes from its own receipt, never today's inventory. Native `message.invoked` alone
  supplies the transcript's “ran template/skill/command” label.
- **Explicit slash invocation in the message box:** the composer submits `agents.compose`, not the public literal-data
  command `agents.send`. Its vqro grammar is deliberately not a runtime parser: `/` immediately followed by an exact
  advertised invocation name; the first ASCII space separates arguments, and everything after that space is passed
  unchanged (including repeated spaces, tabs, newlines and Unicode). No trimming, short skill aliases or native
  whitespace emulation. For example, use `/skill:review notes` when `skill:review` is the advertised spelling, not
  `/review`. A template/command actually advertised as `review` still uses `/review`. A tab immediately following the
  name is not the argument separator. Unmatched text remains literal `agents.send` data; a native refusal is shown.
  The composer placeholder makes this command intent visible. Invocation requires idle **auto/start**; other selected
  delivery modes are refused with an explanation, not silently bypassed (`agent.command` has no delivery-mode field).
  Capabilities revision and startup epoch/revision plus advertised command declarations are fenced against the
  displayed composer; changed declarations send nothing and require reviewing the current message box again.
  The installed item epoch must match the current resource epoch when reported; loading, broken, disconnected or
  partial-snapshot inventory cannot authorize invocation. Each new stream attachment requests a full snapshot;
  invocation readiness requires a complete, error-free reconstruction on that attachment, not merely a stream ID.
  Any SDK decode/parse/control error revokes that witness until a subsequent clean snapshot completes. Retained
  entities remain available for display, labelled as possibly stale; non-lossy errors do not create a reset/retry loop.
  The displayed epoch is also passed to `agent.command`
  as its downstream admission precondition, protecting a subsequent native epoch change. A skill display name
  without an advertised invocation key remains visible but is not callable.
  `agents.compose` is explicit invocation intent, not an authentication boundary: callers wanting literal data must
  use `agents.send`, which never promotes slash text to commands. No new core/client primitive is involved.
  A supported command keeps one reporting row: requested is not completion; Pi's native compaction start
  shows **Compacting…**, its end shows **Finishing…**, and its actual response settles the same row as
  **Compacted** or **Failed** with a plain result; a failure points to Details for the exact native reason.
  Details stay collapsed and use command-specific wording, without Edit. Raw command/phase/outcome fields
  and reasons remain under **Technical details**; plain summaries never turn uncertain delivery into “not sent”. Pi's exact
  already-compacted/nothing-to-compact reasons display dim **No change**, not an error or a retry prompt;
  the actual native failure is preserved. A stream gap invalidates old in-progress reporting.
  Unconfirmed transport
  or result evidence says to check Pi before trying again; no command is automatically resent.
  An unanswered command reaches **No answer** at its caller deadline with “check the conversation; do not
  resend”. Its original native operation and mutation fence remain in place; a late native result updates
  that same row. This is a reporting deadline, not proof that Pi stopped or a reason to send another command.
  Settled commands never occupy the Queue. OK command reports (**Compacted**, **No change**, **Done**) appear
  as dim, unpinned conversation feedback before the one activity row, never with a spinner. That feedback leaves
  on the next admitted message or command from that same pane, or after ten minutes, whichever comes first;
  bounded settled history retains it. Failed command feedback keeps its error/actions outside Queue. Unsettled
  **No answer**/**Not confirmed** command reports stay in Queue. These unresolved/failed reports stay until explicitly cleared and
  are never silently pruned to admit more commands. Cleared final reports may be pruned with bounded history;
  cleared unsettled commands keep their late-result correlation. The Action column appears only when a visible row has actions.
- Delivery descriptions use plain words for declared boundaries, not protocol field names. An unreported or
  unfamiliar boundary stays unknown rather than being guessed. Usage shows its sample age in plain words;
  its exact timestamp/source remain in collapsed **Technical details**, and usage never determines activity.
  `agent_wording.py` supplies separate plain summaries and diagnostic rows for menu builders; public result,
  receipt and `delivery_evidence` fields remain unchanged for scripts. Send history is bounded to 32 entries /
  256 KiB; restarting clears that live history, never automatically resending unresolved messages.
- Prefix `P` (Shift-p) opens Agent settings for the agent in the focused pane (`binding/agents.config`, same `when`).
- Prefix `p` prompts the agent in the focused pane (`binding/agents.prompt`, `when: {"resource_kind": "agent"}`): on any other pane the key does nothing and says so, before asking for text. A keymap profile's `p` still wins when selected.
- Prompt-like actions use input. Answer opens a pending-request picker: confirm/select choices, input/editor text, explicit cancellation. Editor uses existing single-line input, not a new multiline editor.
- Notifications preserve native outcomes: acceptance is not settlement; dispatched answers do not invent acknowledgement. Effects are never automatically replayed.

The panel uses resource/provider facts and optionally references provider output read-only, never mirroring its
rows into a second publication. Runtime-neutral `data.views` may advertise up to eight ordered view names;
otherwise the existing `agent-rN` convention is used. Generic `embedded_views` client composition preserves the
extension's own controls and warnings while keeping native status/transcript publications independent.
Optional runtime-neutral `data.failure.message` and `data.retry` (`active`, `attempt`, `max_attempts`, `delay_ms`,
`success`) facts are rendered as bounded semantic error/retry rows, including alongside native output. Only
reported attempt counts are shown; the UI never implements retries. Providers remain responsible for mapping
native failed-turn/settlement events into resource status; settlement alone does not imply success. Without that optional native output, it renders generic status, availability and data; arbitrary runtimes need no transcript/run/queue fields. It stays bounded to32KiB, with explicit clipping and stale/unavailable warnings. Panel output is live content, not transaction history.

Native capabilities come from the public provider registry, cached by `vqro_ext` from snapshots and provider events. No capability is inferred from a runtime name or mode. Menus/panels are reconciled by ownership and lifecycle/capability changes, never on every status update.

Launchers are separate extensions. The `pi` extension supplies New Pi agent and Pi runtime settings (`pi.md`). Disabling a launcher does not stop its backend-owned agents or neutral controls. Disabling agents removes its UI/commands, not the underlying processes: real backend terminal resources remain available.

The former agents.new/settings/configure contributions move to pi.new/settings/configure and owner pi; activation reconciliation removes stale agents-owned launch entries. Pi performs the non-destructive settings migration.

Verification: `tests/test_agents.py` includes a non-specific provider with only abort; private E2E also uses an independent non-Pi wire provider, checks independent disabling and terminal fallback, and drives actual TUI keys using fake runtimes only. No real model call is needed. `tests/pi_provider_e2e.py --run --agents-ui --probe-terminal-invoke --vqro ABS_VQRO --hc ABS_HC`; the full release gate includes it.
