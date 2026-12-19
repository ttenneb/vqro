"""Private recorder smoke: finite stderr marker, then obey the core's lifetime pipe."""
import os
import sys

if len(sys.argv) > 1:
    # The in-process fixture uses isolated Python startup, then a private child context.
    os.environ.clear()
    os.environ.update(HOME=sys.argv[1], XDG_RUNTIME_DIR=sys.argv[1], HC_SESSION="private-fixture")

print("fixture-ready", file=sys.stderr, flush=True)
sys.stdin.buffer.read()
