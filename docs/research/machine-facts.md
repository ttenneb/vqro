# D23 machine observations and shared-path proof

## What is actually established

The machine digest is informational, NOT evidence for local filesystem access. Cloned OS/VM images can copy
Linux machine-id, Windows MachineGuid or macOS IOPlatformUUID. Containers may share/bind-mount an id or
have none. Equal id/family therefore never authorizes tier-1 local-path use. Boot ids and namespace/root
numbers cannot solve arbitrary live-state cloning either; no such identity inference is implemented.

The separate read-only nonce probe observes whether this backend connection can read one freshly generated
file at the core's absolute state-directory path on POSIX. A bind-mounted shared state directory can honestly
pass even across containers or machines. Missing/different files do not pass, even with equal machine ids.
It is NOT a shared-machine claim, proof of all arbitrary paths, or a guarantee of future mounts/permissions.
In particular installed hooks/plugins outside the challenged root require their own path/content verification
or staging followed by required-artifact verification; even placement under the root alone does not prove
that another artifact is accessible. A state-root observation must not be promoted into access to every path
on the core host. Selective per-file mounts can defeat broader directory assumptions. Consumers must use the
challenged literal path, not infer backend equivalence of extension-host symlink aliases.

## Informational OS sources / privacy

The core reads its own source once at construction. The herdr adapter reads sources on the actual native
backend execution host once per connection/reconnect. The digest input is UTF-8 bytes of
`vqro.machine.v1\0` + OS source tag (`linux`, `macos`, `windows`) + `\0` + lowercase 32-hex canonical id.
SHA-256 is rendered as 64 lowercase hex characters. No per-workspace salt; independent vqro processes can
compare declared observations. Raw OS ids never enter resource facts, workspace state, diagnostics or logs.
This is an application-namespaced pseudonym, not a hardware attestation or an uncorrelatable random value.

- **Linux:** `/etc/machine-id`, fallback `/var/lib/dbus/machine-id`. Nonzero 32 hex characters; missing,
  empty, `uninitialized`, malformed and oversized sources give no id. Local reads cap at 128 bytes.
  [systemd machine-id documentation](https://www.freedesktop.org/software/systemd/man/latest/machine-id.html)
  defines the format/fallback, warns raw ids are confidential, and describes fresh ids for container/cloud
  images. It recommends an application-keyed hash; this prototype uses the explicitly approved versioned
  namespace digest rather than publishing any part of the source id.
- **macOS:** IOPlatformUUID on IOPlatformExpertDevice, via read-only IOKit/CoreFoundation APIs locally;
  native backend argv `/usr/sbin/ioreg -rd1 -c IOPlatformExpertDevice`. Only the named property and a strict
  UUID are accepted, not the first UUID in output. Object handles/CF objects are released and type checked.
  [Apple IOKit API](https://raw.githubusercontent.com/apple-oss-distributions/IOKitUser/main/IOKitLib.h)
  documents matching, property reads and release ownership;
  [CFString.h](https://raw.githubusercontent.com/apple-oss-distributions/CF/main/CFString.h) defines the UTF-8
  encoding constant and bounded string conversion. The
  [machineid implementation](https://raw.githubusercontent.com/denisbrodbeck/machineid/master/id_darwin.go)
  demonstrates the named IOPlatformUUID source. Native macOS execution remains separately unverified.
- **Windows:** string MachineGuid in 64-bit registry view
  `HKLM\SOFTWARE\Microsoft\Cryptography`. Local `RegGetValueW` requests REG_SZ and the explicit 64-bit
  view with a fixed buffer. Backend argv is `reg.exe query HKLM\SOFTWARE\Microsoft\Cryptography /v MachineGuid /reg:64`.
  [Microsoft RegGetValueW](https://learn.microsoft.com/en-us/windows/win32/api/winreg/nf-winreg-reggetvaluew)
  documents type/view restrictions, size and termination;
  [machineid implementation](https://raw.githubusercontent.com/denisbrodbeck/machineid/master/id_windows.go)
  demonstrates the source. Neither citation guarantees cloned-image uniqueness. Native Windows execution
  remains separately unverified; Linux fixture/cross-compilation checks are not Windows runtime certification.

## Herdr evidence and probe bounds

[herdr-core pinned schema](https://raw.githubusercontent.com/herdrdev/herdr-core/bb8a2f7/schema/hc.openrpc.json)
CoreInfo.id is a random backend-state identity, not an OS machine id. HelloResult, MachineView and StatusResult
provide no OS-machine identity/family. The adapter talks over arbitrary configured stdio, including SSH and
forwarded sockets, so local child/socket-path names cannot prove backend locality. No herdr-core change is made.

The herdr provider first reads the vqro core's public hello state directory/epoch. At each native connection it
creates a new nonce file there (0600, random filename/value), then asks herdr-core's native file.read for the
same absolute path. No backend writes, input, shell strings or native-effect replay. The nonce is removed
immediately after readback, before publishing a result; failed removal cannot yield yes. RAII also removes it
by the worker after cancelled probes/reconnect. A new connection gets a fresh nonce and connection id,
never an old match. Setup (including canonicalization/create/write) and cleanup each have a one-second
caller wait; nonce content is fixed at 65 bytes. A single worker/lease remains occupied until late IO and
cleanup finish, so reconnect cannot grow workers or files when a filesystem stalls. Startup never joins that
worker. Physical syscalls are not safely cancellable: timeout returns unknown, not a success or claimed
rollback. Cleanup is attempted with at most one retry. Unconfirmed cleanup after a setup error or returned
unlink failures keeps the reservation disabled for this adapter; reconnect cannot leave more files. Only a
confirmed removal releases the reservation. Diagnostics set fixed category bits and wake one logger, never
write stderr on the caller or cleanup worker. At most six categories coalesce (plus one mask being drained),
with no per-timeout logging tasks. Blocked/broken sinks may lose/delay best-effort diagnostics, but cannot
block the caller, panic it or prevent the removal retry. Unconfirmed cleanup cannot authorize yes.

OS family is read with native file.read `/proc/sys/kernel/ostype` when available (exact Linux). Only when that
cannot establish family does the probe use argv-only `uname -s`, then the Windows registry query if needed.
Darwin alone selects ioreg. Linux id files use native file.read. One shared three-second RPC deadline covers
the finite native sequence; exec requests have a one-second native limit. Local filesystem steps have
separate one-second caller budgets; late syscalls remain on the bounded worker, never on the startup caller. No method absent from native hello is invoked.
Accepted replies cap at 8 KiB JSON / 4 KiB decoded text, inside the existing native 16 MiB framing cap. Errors,
timeout, missing methods and oversized output become unknown, not a retry loop. Informational id-read failure
does not negate an independently completed same-path/POSIX observation.

Remote inventory resources never inherit the local backend connection's observation. Resource publications
carry core-assigned provider_generation. The helper does not trust SDK caches or subscription intent at all:
it performs one fresh authoritative snapshot read plus hello on a separate read-only connection (two-second
transport budget, 64 KiB hello / 4 MiB snapshot limit, no retries or cache fallback). It requires matching typed
connected provider generation, hello/snapshot/proof epoch, available resource, nonempty probe connection,
exact core state-root path and POSIX family. This closes constructor, degraded-cache, mutable-subscription
and pending-gap custody races without trying to turn cached intent into authority. Stale
resources/provider connections, old epochs, unknown facts and non-POSIX evidence cannot return yes. This is
cooperative provider evidence under D8, not a security boundary against a provider fabricating facts.
