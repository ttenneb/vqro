# Bind before history loading — candidate mechanism

The startup order is now state-directory preparation → existing process-held state
lock → native endpoint bind → workspace/selected sidecar recovery → bootstrap/defaults
and Core construction → adapter/extension start → RPC serving. Binding is not hello
readiness and does not make filesystem recovery faster or establish a startup SLA.

The same Arc<File> state fence is kept in the startup scope and attached to the
loaded Store/writer snapshots. It is declared before the Listener, so error unwinding
retires the endpoint before dropping the last startup fence. The private loader seam
uses the same startup path; deterministic tests hold its real Store-load invocation
with a valid selected-history fixture, prove early raw transport binding/state
exclusion, then release and observe the recovered history and workspace over RPC.
No request/partial Core is dispatched while loading.

Listener now owns best-effort Unix node cleanup on Drop, reusing transport::unlink.
It records device/inode at bind and only attempts unlink while symlink_metadata still
reports that socket node. Already-observed replacement sockets, regular files and
symlinks are left alone. This check is not an atomic conditional unlink or protection
against a trusted same-user process racing filesystem renames. Normal serving keeps
its existing explicit shutdown unlink; Windows retains native handle-owned pipe
lifetime and endpoint validation. Native Windows runtime validation is still pending.

No workspace/history format, retention/compaction rule, writer ownership, transaction
identity, admission capacity, recovery fallback or state-lock wait is changed.
The in-process locked-open test helpers use the same fenced Store constructor.
New controls cover held loading, fatal load cleanup/restart, state-lock refusal before
endpoint effects, own-node Drop, and observed replacement-node/file/symlink retention.
Source is a protected CORE-review candidate, not an offer or install authorization.
