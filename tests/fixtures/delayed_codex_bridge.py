#!/usr/bin/env python3
"""Private E2E bridge gate: the test releases one byte before bridge exec.

No timer, credentials or native input. The terminal is observable while the
bridge has not started, so its own native-initialize fence has not begun either.
"""
import argparse
import os
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--gate', type=Path, required=True)
parser.add_argument('--bridge', type=Path, required=True)
args, remaining = parser.parse_known_args()
with args.gate.open('rb', buffering=0) as gate:
    if gate.read(1) != b'x':
        raise SystemExit('bridge registration gate closed without release')
os.execv(str(args.bridge), [str(args.bridge), *remaining])
