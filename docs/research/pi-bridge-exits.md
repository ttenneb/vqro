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
