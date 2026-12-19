"""Private recorder smoke: finite stderr marker, then obey the core's lifetime pipe."""
import sys

print("fixture-ready", file=sys.stderr, flush=True)
sys.stdin.buffer.read()
