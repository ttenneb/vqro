# tmux control-client shutdown (2026-12-03)

## Observed cause

On `aaa90011`, the fifth private `e2e_same_setup.py` run reproduced both the SAME server and
control client surviving one successful `kill-server` for the existing five-second observation
window. Both processes slept in `poll`, not `write`. Their provider had exited; neither was a respawn.

The server and control client each held the **write** end of the control stdout pipe; scanning
all live `/proc/*/fd` found **no reader**. Both held stdin read ends, with no writer. Kernel stacks
were permission denied; stat/status/wchan/syscall/fd tables were captured before forced cleanup.
`list-clients` returned 1 with `server exited unexpectedly` despite the server remaining alive.

A smaller native 3.7b reproduction independently established the sequence: attach a piped `-C`
client, request output larger than its pipe, observe that pipe full, then close stdout's reader
and stdin's writer. One successful `kill-server` leaves the same two polling processes. Killing
only that exact control client releases the server. No leaked read descriptor is necessary.

Why native EOF/EPIPE does not suffice, from upstream **tmux 3.7b**:

- [`client.c`, `client_send_identify`](https://github.com/tmux/tmux/blob/3.7b/client.c): passes duplicated
  stdin/stdout descriptors to the server via `MSG_IDENTIFY_STDIN`/`MSG_IDENTIFY_STDOUT`.
- [`control.c`](https://github.com/tmux/tmux/blob/3.7b/control.c): `control_start` writes DIRECTLY to that
  stdout descriptor. `control_error_callback` only marks `CLIENT_EXIT`, without emptying buffered
  output; `control_all_done` still requires an empty write buffer.
- [`server-client.c`, `server_client_check_exit`](https://github.com/tmux/tmux/blob/3.7b/server-client.c):
  waits for `control_all_done` before sending the client's exit message.
- [`server.c`, `server_loop`](https://github.com/tmux/tmux/blob/3.7b/server.c): waits for the client list
  to empty before exiting.

The product bug was the provider's lifetime-reader thread calling `process::exit(0)`, bypassing
both normal concurrent `Client::close` and Rust `kill_on_drop`. The supervisor did NOT need to
SIGKILL the provider to cause abandonment.

## Fix and limits

Managed lifetime EOF is a sticky async stop request. The provider closes its transport and joins
concurrent control-client closes, bounded to one second after EOF (inside the supervisor's
1.5-second grace). Expiry reports cleanup unconfirmed, never success. The client retains stdout's
read end until its owned control child has been killed/reaped, then joins reader cancellation.
Native `Exit` is earlier than that completion: the provider moves that handle from active sessions
to a separate closing set, retained until `Disconnected`. EOF snapshots both sets. A session still
closing cannot be reattached, so an old actor's completion cannot remove a newer attachment.
Close does not stop the server or its terminals and never replays pending effects.

A separate native `detach-client` command is unnecessary: it can queue behind stalled native work,
whereas closing our exact child disconnects its peer independently of that queue. Abrupt SIGKILL
still cannot run Rust cleanup; backend lifetime remains native, not a new guarantee from vqro.

Regression: `tests/tmux_provider.rs::lifetime_eof_keeps_the_server_after_the_provider_exits` stops
an observed, attached control child so native EOF alone cannot make it exit. On Linux it also
stops the provider, fills the actual control stdout pipe through native targeted messages, and
observes `FIONREAD == F_GETPIPE_SZ` before closing the lifetime pipe and resuming the provider.
Closing the lifetime pipe must exit the provider within the unchanged supervisor grace, with its control child already
reaped. The server must survive that provider exit, then stop after one native kill-server (through
the existing explicit stop helper), without retrying the destructive command or extending waits.

The secondary review identified an inherited early-removal gap in the new EOF snapshot: the watcher
removed clients on native `Exit`, although the actor publishes that before child reap/reader join.
`vqro-tmux`'s `exit_before_eof_retains_shutdown_ownership_until_disconnected` regression injects
that exact watcher transition with a connected fixture client on a current-thread runtime, then
takes the EOF snapshot before allowing actor teardown to run. It requires the closing handle in
the snapshot, observes its close still pending, and retains ownership until real `Disconnected`
after close completes. This tests the membership seam deterministically, not a claimed native
survivor reproduction for that narrow interleaving.
