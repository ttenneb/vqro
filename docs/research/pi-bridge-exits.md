# Pi bridge native termination (relay-85)

The bridge does not translate a native failure into success. Its terminal output identifies the classification
and the observed native numeric exit (or explicitly `unavailable`). A native `0` is bridge `0`; a native numeric
nonzero exit in 1–255 is returned unchanged. Other native numeric statuses map to bridge `70`. Signal termination
(observed wait with no numeric exit) maps to `71`; a wait/status observation unavailable maps to `74`.

Native transport failure takes precedence over a cleanup-induced child status: malformed/oversized JSON,
invalid envelopes or write failures are `native_protocol` / bridge `72`; stdout EOF while the process remains alive
is `native_stdout_eof` / bridge `73`. An ordinary EOF accompanying observed clean process exit is not a protocol
failure. Startup/account binding unconfirmed while the child was still alive is `startup_unconfirmed` / bridge `75`,
not a signal diagnosis based on our cleanup kill. A native failure observed during startup retains its classification
and status. Registration/configuration errors remain bridge `1`; native spawn failure is `native_spawn_failed` / `1`.

Fixed bridge-owned `phase` identifies `spawn`, `startup_get_state`, `account_binding`, `command_inventory`,
`native_runtime`, `registration_setup`, `runtime_registration` or `bridge_configuration`. The optional version query
reports `phase=native_version_check classification=version_unavailable` if it cannot observe a version; that is not a
launch failure and never gates readiness. No argv, private error chain or free native text is included in these
classifications. Numeric statuses are not a reserved classification namespace: native code 71 is still a native
nonzero exit, not proof of a signal. Core reconnect alone is not classified as native exit.

`tests/pi_bridge_exit.rs` uses a credential-free fake native without core/model/auth. It emits a completed assistant
turn before deliberate exit 23, clean exit, signal, malformed stdout or live EOF; it also exits 23 before startup.
On the old bridge all five original controls fail, including exit 23 becoming host success. These are synthetic
lifecycle controls, not a diagnosis of the original production incident.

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
