# Pi bridge native termination (relay-85)

The bridge does not translate a native failure into success. Its terminal output identifies the classification
and the observed native numeric exit (or explicitly `unavailable`). A native `0` is bridge `0`; a native numeric
nonzero exit in 1–255 is returned unchanged. Other native numeric statuses map to bridge `70`. Signal termination
(observed wait with no numeric exit) maps to `71`; a wait/status observation unavailable maps to `74`.

Native transport failure takes precedence over a cleanup-induced child status: malformed JSON within the
record bound, invalid envelopes or write failures are `native_protocol` / bridge `72`; stdout EOF while the process remains alive
is `native_stdout_eof` / bridge `73`. An ordinary EOF accompanying observed clean process exit is not a protocol
failure. Startup/account binding unconfirmed while the child was still alive is `startup_unconfirmed` / bridge `75`,
not a signal diagnosis based on our cleanup kill. A native failure observed during startup retains its classification
and status. Registration/configuration errors remain bridge `1`; native spawn failure is `native_spawn_failed` / `1`.

Fixed bridge-owned `phase` identifies `spawn`, `startup_get_state`, `account_binding`, `command_inventory`,
`native_runtime`, `registration_setup`, `runtime_registration` or `bridge_configuration`. The optional version query
reports `phase=native_version_check classification=version_unavailable` if it cannot observe a version; that is not a
launch failure and never gates readiness. No argv, private error chain or free native text is included in these
classifications. Numeric statuses are not a reserved classification namespace: native codes 71 **and 72** are
still native nonzero exits when Pi returns them, not proof of a signal/protocol failure. Fixed plain terminal
wording distinguishes Pi itself exiting unsuccessfully from the bridge's native connection failing protocol
checks; the existing `classification=native_nonzero native_exit=72` versus `classification=native_protocol`
remains the structured distinction. Core reconnect alone is not classified as native exit.

`tests/pi_bridge_exit.rs` uses a credential-free fake native without core/model/auth. It emits a completed assistant
turn before deliberate exit 23, clean exit, signal, malformed stdout or live EOF; it also exits 23 before startup.
On the old bridge all five original controls fail, including exit 23 becoming host success. These are synthetic
lifecycle controls, not a diagnosis of the original production incident.

## Oversized native frames (relay-97)

An offline fake reproduces the size-failure candidate: three 400,000-byte assistant messages each fit the Rust
bridge's 1 MiB native-record cap, but Pi's aggregate `agent_end.messages` repeats them in one >1 MiB record.
Before this fix that produced `native_protocol` / 72. **This does not diagnose r249's exact production cause**;
a bare exit 72 cannot distinguish a protocol failure from Pi's own exit 72.

The Pi codec now opts into bounded discard-to-LF recovery in the shared process reader. The Rust reader retains
at most 1 MiB per native record, then discards the entire oversized record without parsing its payload. Python's
bridge does the same at its existing 4 MiB default (configurable `response_bytes`). Neither raises the cap, retries,
replays input or reconstructs a truncated native reply. **After startup, the bridge never exits on frame size;
at startup, missing verified account/metadata evidence (including an oversized first state reply) still stops the
Rust bridge with exit 75 and a plain reason.** Discard/count state
survives the Rust reader's existing child-exit select cancellation. EOF inside a discarded record is still a
truncated frame; a child that never finishes the line can leave observations unavailable, not cause unbounded retention.

The startup guard is deliberately unchanged: the account or startup information must be verified before an
endpoint is registered. The terminal explicitly identifies this bridge-generated exit 75; it is not protocol 72,
a native exit 75, or evidence of a signal. A hold-alive/unconfirmed startup path or separately bounded essential
metadata projection is follow-up work, not included here, and must never bypass account verification.
`tests/pi_bridge_exit.rs::oversized_first_state_still_refuses_unverified_startup_with_plain_exit_75` covers this
exception. Python's legacy bridge program likewise still requires accepted startup metadata before publication;
its client framing recovery does not waive that prerequisite or adopt Rust's exit-code namespace.

The adapter emits a bounded transcript warning with the omitted record's byte count and limit. Because the
payload was not parsed, it honestly says message/tool/turn metadata may be missing, not a guessed record type.
It marks the transcript incomplete, drops partial-message reconstruction, and revokes cached activity (including
the active-run latch): activity is unknown until fresh native observations, not stuck running. Rust also invalidates
queue/usage and requests native metadata refresh. No settlement or native ACK is fabricated.

Only the envelope type is read from the bounded prefix, never a response id or discarded result. A response or
unknown envelope conservatively retires **all retained pending requests** as incomplete/unknown once the frame
is drained. This releases detached Tickets and queued prompt/session guards as well as ordinary `call` callers;
Ticket writer deadlines alone do not bound `Ticket::reply`. Known non-response events leave unrelated requests
alone. A late ACK remains a late observation, never a replacement success or another native submission.
Python reports the same indeterminate reply outcome and releases its prompt preflight. The discard fallback also covers `message_start`, `message_update`, `message_end`, tool execution updates/results,
metadata responses, and unknown future frame types. JSON validation of the discarded payload is deliberately
unavailable; LF is the only resynchronization boundary.

This is distinct from relay-74's display bound: accepted `message_end`/tool records still run through
`src/bin/vqro-bridge-pi/content.rs`'s per-part fitter, preserving small siblings and giving counted previews.
The new transcript notice uses that same module's encoded-envelope-aware `fit_text`. An individually oversized
wire record loses its whole payload, not just one part; no full native text or diagnostic store is introduced.
Other native codecs retain their strict oversized-record default.

Regression evidence: `tests/fixtures/oversized_native.py` adapts the offline reproduction without sleeps;
`tests/pi_native.rs::oversized_agent_end_and_other_frames_do_not_kill_pi` fences omission/settlement with native
replies and checks subsequent command usability, message/tool/future frames, and unknown oversized responses
through retained `submit` Tickets (not only timeout-protected calls). `tests/pi_admission.rs` covers an oversized
prompt ACK through queued admission: one unknown receipt, zero retained requests/preflights, session guard
available, and no replay. `tests/test_pi_bridge.py` covers Python's matching recovery and transcript warning.
`tests/pi_content_parts.rs` checks bounded visible omission without false settlement; existing relay-74 tests
cover accepted-frame sibling preservation. `tests/pi_bridge_exit.rs` checks Pi's own exits 71/72 pass through
as `native_nonzero`, distinct from bridge-generated protocol 72. Its oversized clean-exit fixture leaves the
inventory request outstanding until EOF: immediately ACKing and exiting permits optional metadata writes to race
normal shutdown, so it is not an isolated test of the frame bound. This avoids that race by an ordered exit barrier,
not by retries, sleeps or raised timeouts.

## Failed-turn presentation (relay-97 item 6)

The Agents frame and list show **turn failed** (error styling in the frame) when a live agent's observed activity
is idle and its last completion explicitly reports `reason:error`. Running, request and lifecycle states still
outrank that historical completion; a subsequent successful/cancelled completion clears the label. This is
extension presentation, not a new activity enum or a change to native idle/admission (`extensions/agents.py`,
`tests/test_agents.py::AgentV0Tests.test_failed_turn_has_distinct_frame_and_list_state_without_error_text_inference`).

No HTTP/rate-limit class is inferred from error prose, even text containing “429”. Pi's published completion
witness currently contains `stopReason`, timestamp and error-message completeness, not an explicit HTTP status
(`src/bin/vqro-bridge-pi/state.rs`, `docs/spec/agent-v0.md`). Therefore this path cannot truthfully add
“rate limited (429)”. Existing explicitly reported availability classes still use their existing blocked labels;
a failed turn alone is not evidence of ongoing account-wide blockage and never triggers a retry.

## Strict privacy / read-only launch observation (review correction)

The initial best-effort native-text export was rejected. **No native/terminal text is copied into `pi.new` replies
or notices, and the launcher never calls `resource.attach` for diagnostics.** A terminal attach is not generally
read-only: supported execution backends can resize even when dimensions are omitted.

The bridge still uses its existing bounded in-memory native stderr tail (64 KiB). Native stderr is untrusted free
text with no positively safe structured schema. A complete retained buffer does not prove unlabelled lines are
outside a credential, prompt or environment block; a capped buffer can omit that block's label entirely. Therefore
all uncertain native lines are withheld, including arbitrary unlabelled prose and continuation lines. The bridge's
own terminal gets only the fixed two-line presentation and `(N lines withheld: could not verify they are free of
private data)`. N counts retained tail lines, not unknown earlier data. Truncation and incomplete stderr drain stay
explicit. No environment/profile credentials are read for heuristic redaction, no terminal escape sequence or native
value can reach the presentation, and no new diagnostic store/supervisor or retention guarantee exists. A future
positive-safe native diagnostic schema is separate follow-up work.

On ready-false, `launch_error` contains only read-only host exit evidence from `resource.list` or the observed launch
result: `classification`, `bridge_exit`, `status_source`, `native_exit_if_observed: null`, a backend resource
`diagnostic_ref`, and `message: open the launch terminal to see its last output`. Host classifications are
`bridge_clean`, `bridge_nonzero`, `bridge_unsuccessful`, `bridge_start_unconfirmed` or `bridge_exit_unavailable`.
A generic host exit cannot prove the native classification/phase; it is never inferred from ambiguous numeric
codes or from missing resources. The failed-launch notice uses the same fixed classification, host status and
open-terminal hint. Spawn is never replayed. Unknown/expired exit evidence remains explicitly unavailable. No
terminal output, stream subscription, resize, input, history-forget or later-agent notice is added to the launcher.

Privacy RED controls demonstrated multiline/profile-owned credential continuation leakage and omitted-label
uncertainty in the old sanitizer. New controls withhold every uncertain line, including truncated prefixes and
terminal escapes. Launcher RED controls demonstrate the default 80×24 attach geometry mutation; GREEN preserves
a live host's 132×47 geometry and performs no attach at all. Later settled/ended launcher notices belong to the
separate notifier work.

## One event-driven termination observation

The bridge joins the existing `Native::exited()` and `Native::drained()` watches inside the original overall
2-second shutdown bound. Only the shared process task calls OS child wait; only the shared reader arbitrates
EOF versus process exit. There is no bridge-owned 100-ms EOF grace, extra 1-second drain timer, polling, or
sequential shutdown budget. Transport loss joins that existing observation before any cleanup kill or optional
metadata writes. A still-live startup timeout/binding refusal stops immediately; its cleanup signal is not the
reported cause. If the joint observation is unavailable at the bound, classification remains nonzero/unknown.
Two structural controls fail on the independent timers and pass on the joint observation; credential-free
runtime fixtures cover native exit, signal, protocol and live EOF behavior.
