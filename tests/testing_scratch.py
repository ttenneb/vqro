"""Checkout-independent private roots for socket-heavy testing controls."""
from pathlib import Path
import tempfile


def scratch_root(prefix):
    # Like the short roots in e2e_providers/check.sh, do not inherit the checkout
    # or TMPDIR: nested sandbox sockets must stay under the Unix path limit.
    # Keep copied binaries and other large artifacts in the agent scratch area.
    parent = Path.home() / ".local/share/herdr/scratch"
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
