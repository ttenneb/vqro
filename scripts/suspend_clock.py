#!/usr/bin/env python3
"""Observe suspend via Linux BOOTTIME minus MONOTONIC; never change test budgets."""
import argparse
import json
import math
import sys
import time
from pathlib import Path

INVALID_EXIT = 79
TOLERANCE_SECONDS = 1.0


def sample(system):
    if system != "Linux" or not hasattr(time, "CLOCK_BOOTTIME"):
        return {"status": "unavailable", "reason": "CLOCK_BOOTTIME requires Linux stdlib support"}
    try:
        return {"status": "available", "boottime_seconds": time.clock_gettime(time.CLOCK_BOOTTIME),
                "monotonic_seconds": time.clock_gettime(time.CLOCK_MONOTONIC)}
    except OSError as error:
        return {"status": "error", "reason": str(error)}


def compare(start, end, command_exit_code=None, graded_exit_code=None):
    if not isinstance(start, dict) or not isinstance(end, dict):
        raise ValueError("clock samples must be objects")
    result = {"status": "unavailable", "start": start, "end": end, "gap_seconds": None,
              "tolerance_seconds": TOLERANCE_SECONDS, "suspended": False,
              "command_exit_code": command_exit_code, "graded_exit_code": graded_exit_code}
    if start.get("status") == "error" or end.get("status") == "error":
        result.update(status="error", invalid=True, reason="suspend clock observation failed")
        return result
    if start.get("status") != "available" or end.get("status") != "available":
        result["reason"] = "suspend clock unavailable"
        return result
    values = [entry[key] for entry in (start, end) for key in ("boottime_seconds", "monotonic_seconds")]
    if not all(isinstance(value, (float, int)) and math.isfinite(value) for value in values):
        raise ValueError("clock samples must contain finite numeric readings")
    before = values[0] - values[1]
    after = values[2] - values[3]
    gap = after - before
    result.update(status="available", gap_seconds=gap, suspended=gap > TOLERANCE_SECONDS)
    if result["suspended"]:
        result["reason"] = "host suspended"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    measure = commands.add_parser("sample")
    measure.add_argument("system")
    classify = commands.add_parser("compare")
    classify.add_argument("start", type=Path)
    classify.add_argument("end", type=Path)
    classify.add_argument("output", type=Path)
    classify.add_argument("--command-exit", type=int)
    classify.add_argument("--graded-exit", type=int)
    args = parser.parse_args()
    if args.command == "sample":
        print(json.dumps(sample(args.system)))
        return 0
    try:
        result = compare(json.loads(args.start.read_text()), json.loads(args.end.read_text()),
                         args.command_exit, args.graded_exit)
    except (OSError, ValueError, KeyError, TypeError) as error:
        result = {"status": "error", "invalid": True, "suspended": False, "gap_seconds": None,
                  "reason": "suspend clock observation failed: " + str(error),
                  "command_exit_code": args.command_exit, "graded_exit_code": args.graded_exit}
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(f'{result["gap_seconds"]:.6f}' if result["status"] == "available" else "unavailable")
    return INVALID_EXIT if result["suspended"] or result.get("invalid") else 0


if __name__ == "__main__":
    sys.exit(main())
