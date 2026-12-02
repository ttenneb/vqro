#!/usr/bin/env python3
"""One explicit task call through `vqro run`; never a queue, authority or retry loop.

Usage: python3 tasking_cli.py [--vqro EXECUTABLE] COMMAND '{"id":"..."}'
With no JSON argument read one object from stdin. The native CLI owns platform
endpoint selection and core caller/host-context resolution. No core is started.
"""
import argparse
import json
import os
import subprocess
import sys
from tasking_tools import COMMANDS, MAX_ARGUMENT_BYTES, arguments, client_environment


def invoke(command, args, *, executable="vqro", env=None, runner=subprocess.run):
    try:
        wire, mutation = arguments(command, args)
    except (ValueError, TypeError, OverflowError, RecursionError) as error:
        return {"ok": False, "error": "invalid", "sent": False, "message": str(error)}, 2
    operation = args.get("op") if mutation else None
    try:
        completed = runner([executable, "run", "tasking." + command, wire],
                           env=client_environment(os.environ if env is None else env),
                           capture_output=True, text=True, encoding="utf-8", timeout=65, check=False)
    except (OSError, UnicodeError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        # Even a killed client does not cancel a command already admitted by core.
        return {"ok": False, "error": "client_unavailable", "operation": operation,
                "wrapper_confirmation": "absent", "message": str(error),
                "inspect": {"command": "op", "args": {"op": operation}} if mutation else None,
                "retry": "Never resend automatically; inspect original op/task first"}, 3
    if completed.returncode != 0:
        return {"ok": False, "error": "cli_reported_error", "exit_code": completed.returncode,
                "diagnostic": completed.stderr[:8192], "diagnostic_truncated": len(completed.stderr) > 8192,
                "operation": operation, "wrapper_confirmation": "absent",
                "inspect": {"command": "op", "args": {"op": operation}} if mutation else None}, 3
    try:
        result = json.loads(completed.stdout, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    except (ValueError, RecursionError):
        return {"ok": False, "error": "invalid_cli_reply", "operation": operation,
                "wrapper_confirmation": "absent", "inspect": {"command": "op", "args": {"op": operation}} if mutation else None}, 3
    # `ok` means the CLI returned decoded data, NOT task acceptance or all-clear.
    return {"ok": True, "result": result, "operation": operation}, 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vqro", default="vqro", help="Explicit native CLI; no installation/discovery fallback")
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("json", nargs="?")
    options = parser.parse_args(argv)
    raw = options.json if options.json is not None else sys.stdin.read(MAX_ARGUMENT_BYTES + 1)
    try:
        if len(raw.encode("utf-8")) > MAX_ARGUMENT_BYTES:
            raise ValueError("Task tool argument envelope exceeds 16 KiB")
        args = json.loads(raw, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
        result, code = invoke(options.command, args, executable=options.vqro)
    except (ValueError, TypeError, RecursionError) as error:
        result, code = {"ok": False, "error": "invalid", "sent": False, "message": str(error)}, 2
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
