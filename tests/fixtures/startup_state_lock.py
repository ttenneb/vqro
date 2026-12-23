"""Private auto-start regression: a real fork inherits the previous core's lock."""
import fcntl
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time

binary, directory, case, bound = sys.argv[1:]
root = Path(directory)
wait = float(bound)  # Store::STATE_LOCK_WAIT, not a second startup timeout.
for name in ("state", "extensions/clients", "runtime"):
    (root / name).mkdir(parents=True)
(root / "extensions/clients/probe.json").write_text(json.dumps({
    "name": "probe", "kind": "client", "argv": ["/bin/true"],
}))
env = {
    "HOME": str(root), "PATH": os.environ["PATH"],
    "XDG_RUNTIME_DIR": str(root / "runtime"),
    "HC_SOCKET": str(root / "h"), "HC_SESSION": "startup-lock-test",
    "VQRO_STATE_DIR": str(root / "state"), "VQRO_SOCKET": str(root / "s"),
    "VQRO_EXTENSIONS_DIR": str(root / "extensions"), "VQRO_HERDR": '["/bin/false"]',
}
fd = os.open(root / "state/.workspace.lock", os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
release_read, release_write = os.pipe()
child = os.fork()
if child == 0:
    os.close(release_write)
    os.read(release_read, 1)
    os._exit(0)
os.close(fd)  # Only the child's inherited descriptor now owns the lock.
os.close(release_read)


def release():
    global child
    if child is not None:
        os.close(release_write)  # EOF releases the child without a sleep.
        assert os.waitpid(child, 0)[1] == 0
        child = None


ui = None
try:
    started = time.monotonic()
    ui = subprocess.Popen([binary, "ui", "probe"], env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if case == "release":
        try:
            out, error = ui.communicate(timeout=wait / 2)
        except subprocess.TimeoutExpired:
            # Race process completion against half the EXISTING wait. An immediate
            # probe fails RED before release; the bounded wait stays pending.
            release()
            out, error = ui.communicate(timeout=wait * 3)
        else:
            raise AssertionError(f"auto-start did not wait for inherited lock: {ui.returncode}: {error}")
        assert ui.returncode == 0, (out, error)
        assert (root / "s").is_socket(), "auto-start must actually start the private core"
    else:
        assert case == "held"
        out, error = ui.communicate(timeout=wait * 3)
        assert time.monotonic() - started >= wait, "held-lock refusal must use serve's existing wait"
        assert ui.returncode == 1, (out, error)
        expected = ("workspace state still in use (possibly a late durable write); "
                    "wait for the previous core to finish, do not replay: "
                    "lock acquisition failed because the operation would block (invalid)\n"
                    "next: inspect usage with vqro --help\n")
        assert error == expected, error
        assert not (root / "state/serve.log").exists(), "held lock must refuse before spawning"
        assert not (root / "state/serve.pid").exists(), "held lock must not start a core"
    print(json.dumps({"case": case, "exit": ui.returncode, "stderr": error,
                      "elapsed": time.monotonic() - started, "bound": wait}))
finally:
    if ui is not None and ui.poll() is None:
        ui.kill()
        ui.communicate()
    release()
    pidfile = root / "state/serve.pid"
    if pidfile.exists():
        pidfd = os.pidfd_open(int(pidfile.read_text()))
        try:
            stopped = subprocess.run([binary, "stop"], env=env, capture_output=True,
                                     text=True, timeout=wait * 3)
            assert stopped.returncode == 0, stopped.stderr
            assert select.select([pidfd], [], [], wait * 3)[0], "private core did not exit"
            assert not (root / "s").exists(), "private socket not removed"
        finally:
            os.close(pidfd)
