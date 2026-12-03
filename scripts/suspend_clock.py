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
MAX_UNCERTAINTY_SECONDS = 0.01
SAMPLE_ATTEMPTS = 5


def sample(system):
    if system != "Linux" or not hasattr(time, "CLOCK_BOOTTIME"):
        return {"status": "unavailable", "reason": "CLOCK_BOOTTIME requires Linux stdlib support"}
    best = None
    try:
        # A delayed read widens the bracket, never invents a precise offset.
        # These bounded acquisition retries do not rerun any gate workload.
        for attempt in range(1, SAMPLE_ATTEMPTS + 1):
            before = time.clock_gettime(time.CLOCK_MONOTONIC)
            boot = time.clock_gettime(time.CLOCK_BOOTTIME)
            after = time.clock_gettime(time.CLOCK_MONOTONIC)
            if not all(math.isfinite(value) for value in (before, boot, after)) or after < before:
                return {"status": "error", "reason": "invalid monotonic acquisition bracket"}
            midpoint, uncertainty = (before + after) / 2, (after - before) / 2
            current = {"status": "available", "boottime_seconds": boot, "monotonic_seconds": midpoint,
                       "monotonic_before_seconds": before, "monotonic_after_seconds": after,
                       "offset_seconds": boot - midpoint, "uncertainty_seconds": uncertainty,
                       "max_uncertainty_seconds": MAX_UNCERTAINTY_SECONDS, "attempts": attempt}
            if uncertainty <= MAX_UNCERTAINTY_SECONDS:
                return current
            if best is None or uncertainty < best["uncertainty_seconds"]:
                best = current
            best["attempts"] = attempt
    except OSError as error:
        return {"status": "error", "reason": str(error)}
    best.update(status="uncertain", reason="suspend check uncertain")
    return best


def compare(start, end, command_exit_code=None, graded_exit_code=None):
    if not isinstance(start, dict) or not isinstance(end, dict):
        raise ValueError("clock samples must be objects")
    result = {"status": "unavailable", "start": start, "end": end, "gap_seconds": None,
              "tolerance_seconds": TOLERANCE_SECONDS, "suspended": False, "uncertainty_seconds": None,
              "command_exit_code": command_exit_code, "graded_exit_code": graded_exit_code}
    if start.get("status") == "error" or end.get("status") == "error":
        result.update(status="error", invalid=True, reason="suspend clock observation failed")
        return result
    if start.get("status") == "unavailable" or end.get("status") == "unavailable":
        result["reason"] = "suspend clock unavailable"
        return result
    if any(entry.get("status") not in ("available", "uncertain") for entry in (start, end)):
        raise ValueError("unknown clock acquisition status")
    values = [entry[key] for entry in (start, end)
              for key in ("boottime_seconds", "monotonic_seconds", "uncertainty_seconds")]
    if not all(isinstance(value, (float, int)) and math.isfinite(value) for value in values):
        raise ValueError("clock samples must contain finite numeric readings")
    if values[2] < 0 or values[5] < 0:
        raise ValueError("clock acquisition uncertainty must be nonnegative")
    gap = (values[3] - values[4]) - (values[0] - values[1])
    uncertainty = values[2] + values[5]
    lower, upper = gap - uncertainty, gap + uncertainty
    result.update(gap_seconds=gap, uncertainty_seconds=uncertainty,
                  gap_lower_bound_seconds=lower, gap_upper_bound_seconds=upper)
    if (any(entry["status"] == "uncertain" for entry in (start, end))
            or max(values[2], values[5]) > MAX_UNCERTAINTY_SECONDS
            or lower <= TOLERANCE_SECONDS < upper):
        result.update(status="uncertain", invalid=True, reason="suspend check uncertain")
    else:
        result.update(status="available", suspended=lower > TOLERANCE_SECONDS)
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
    if result["status"] == "uncertain":
        print(f'uncertain:{result["uncertainty_seconds"]:.6f}')
    else:
        print(f'{result["gap_seconds"]:.6f}' if result["status"] == "available" else "unavailable")
    return INVALID_EXIT if result["suspended"] or result.get("invalid") else 0


if __name__ == "__main__":
    sys.exit(main())
