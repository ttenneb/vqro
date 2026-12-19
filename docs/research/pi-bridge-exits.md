# Pi bridge native termination (relay-85)

The bridge does not translate a native failure into success. Its terminal output identifies the classification
and the observed native numeric exit (or explicitly `unavailable`). A native `0` is bridge `0`; a native numeric
nonzero exit in 1–255 is returned unchanged. Other native numeric statuses map to bridge `70`. Signal termination
(observed wait with no numeric exit) maps to `71`; a wait/status observation unavailable maps to `74`.

Native transport failure takes precedence over the cleanup-induced child status: malformed/oversized JSON,
invalid envelopes or write failures are `native_protocol` / bridge `72`; stdout EOF while the process remains alive
is `native_stdout_eof` / bridge `73`. An ordinary EOF accompanying observed clean process exit is not a protocol
failure. Startup/account binding unconfirmed while the child was still alive is `startup_unconfirmed` / bridge `75`,
not a native signal diagnosis based on our cleanup kill. A native failure observed during startup retains its
classification/status. Registration/configuration errors remain bridge `1`.

These are classifications, not a reserved numeric namespace: a native application can itself exit 71–75, so the
printed classification and native status distinguish it from a transport failure. Core reconnect alone is not
classified as native exit. No timeout is raised, no native request is replayed and no new process supervisor exists.

`tests/pi_bridge_exit.rs` drives a credential-free fake native without core/model/auth. The fixture emits a completed
assistant turn before deliberate exit 23, clean exit, signal, malformed stdout or live EOF; it also exits 23 before
startup. On the old bridge all five controls fail, including exit 23 becoming host success. These are synthetic
lifecycle controls, not a diagnosis of the original production incident.

## Failed-launch diagnostics

The bridge prints at most five lines / 2048 UTF-8 bytes of its existing 64-KiB native stderr tail before the exit
classification, on both unconfirmed startup and final native termination. The presentation strips terminal control
sequences, redacts known credential values and labelled credential lines, and suppresses an entire tail containing a
prompt/messages/environment marker (including continuation lines). It never prints argv, environment maps or RPC
records. A capped partial first line is discarded before redaction. The output labels truncation and always labels
stderr drain `incomplete`: process wait/stdout drain do not prove complete stderr capture. Arbitrary unlabelled secrets
cannot be perfectly identified in free text; these are best-effort diagnostics, not an arbitrary-output secrecy boundary.

On `pi.new` ready-false, the launcher reads the existing public `resource.attach` terminal output stream, requesting
six history lines with a 1000-ms backend operation deadline, keeping at most 16 KiB, observing for at most 0.5 seconds
after attach returns, and closing its stream. It sanitizes/redacts again and returns/notifies at most five lines /
2048 UTF-8 bytes. The existing SDK transport deadline still bounds a missing attach reply; no global deadline is raised.
No terminal input, explicit resize, history-forget, launch replay or new process supervisor is involved. Successful
launches do not attach for diagnostics. Other runtime launchers retain their existing behavior.

`launch_error` contains `bridge_exit` (backend-observed numeric code/success when present),
`native_exit_if_observed` (numeric status only if the bridge's terminal report is retained), `output_tail`,
`truncated`, and `diagnostic_ref` identifying the backend resource and `terminal-history` source. Optional
`classification` and `native_exit_source` qualify the bridge report: terminal text is not independent native process
evidence and can be spoofed by child output. Unknown/expired output or status is null, never inferred from a missing
resource. The tail is **terminal output**, not stderr-only: a PTY merges output streams. `truncated` is conservatively
true because a history tail cannot prove earlier output was absent. The same bounded text appears in the failed-launch
notice. A backend-owned diagnostic reference may expire under existing retention; no new retention guarantee, cached
prompt transcript or supervisor store is introduced. The launcher reads before presenting the failed terminal and
never calls `resource.forget`. Existing observed-agent lifecycle retirement remains unchanged.
