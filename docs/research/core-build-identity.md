# Running-image identity without startup gating

F4's first candidate e2e54380 computed a process-cached image digest synchronously in Core::new.
The complete Rust run reached158 integration binaries but all15 commit_off_lock fixture bodies were
never reached: their unchanged2s startup channel timed out. Other tests passed. This is a product
startup critical-path regression, not a reason to weaken fixture deadlines.

A bounded private diagnostic of that SAME source linked debug/release timing test binaries:

| image | bytes | direct image hash | first Core::new | cached Core::new |
|---|---:|---:|---:|---:|
| debug |137727336 |1968.0ms |1964.4ms |0.241ms |
| release |3160272 |1.617ms |1.642ms |0.060ms |

These are fresh process/OnceLock observations, not claims of an OS page-cache-cold benchmark or
installed executable timings. Both measurements completed in69.5s under the5min diagnostic bound.
Release being quick on that small image does not justify a synchronous boot requirement.

The corrected mechanism starts one process-scoped worker at boot. Core construction, hello and
snapshot capture do not join or wait for it. Build is absent while pending or failed: unknown, never a
matching placeholder. A held worker control checks250ms constructor/hello/snapshot responsiveness,
then absent-to-known publication; original commit_off_lock startup and RPC budgets stay unchanged.

Extension release uses a single absolute5s preflight metadata budget. It refreshes hello with the
ORIGINAL identity/host-context claims on its existing connection; pending polls are small hello reads,
not repeated full inventories. A known hello triggers a fresh snapshot for image qualification and
workspace CAS. Each write/read (including unrelated notification records) consumes the same deadline.
Unknown at expiry refuses before staging/native work. No mutation/input replay or connection retry.

Linux opens the running image through its process image handle. Other platforms open the startup
executable PATH on the worker and retain that descriptor. It pins later byte/path replacement but is
not independent kernel-image proof if replacement preceded the open; no non-Linux competing-install
qualification is claimed. The public contract now carries this exact limit, not only this research note.
The public image field is not authorization. Protected review and exact qualification remain required.

## Protected-review absolute metadata budget

The first worker candidate76db450d passed full Rust/quick but review found a real boundary error: buffered
readline can perform many receives, each with the same socket timeout. A still-progressing fragmented line
could finish after the supposed absolute budget; missing post-decode/pre-qualification checks then accepted
late matching metadata. Real private socketpair controls were RED on that candidate: fragmented final known
reply and intentionally late JSON decode both qualified, and a progressing partial line then stall took about
0.62s against the test's0.30s budget (0.50s scheduling allowance). These controls are functional synthetic
metadata, never a live endpoint or backend experiment.

The corrected Peer uses unbuffered SocketIO, its own bounded newline record buffer, partial write loop and
select readiness against the SAME monotonic deadline. Metadata I/O is nonblocking; each raw readinto/write
performs at most one recv/send and is bracketed by expiry checks. Decode and the final known-image acceptance
also recheck the absolute deadline. Expired complete data refuses; partial progress cannot renew the budget.
The receive buffer retains extra complete records without mixing buffered and raw reads. Existing small
identity/error mocks adapt to raw I/O; the socketpair controls exercise actual fragmentation, stall, partial
write backpressure and timely success. No Rust changes or timeout/threshold increases are needed.
