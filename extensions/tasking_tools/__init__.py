"""Thin tasking clients: public native CLI owns endpoint and caller resolution."""
import json
from pathlib import Path

COMMANDS = tuple(json.loads(Path(__file__).with_name("commands.json").read_text()))
MAX_ARGUMENT_BYTES = 16 * 1024


def arguments(command, args):
    if command not in COMMANDS or not isinstance(args, dict):
        raise ValueError("Known tasking command and JSON object required")
    wire = json.dumps(args, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(wire.encode("utf-8")) > MAX_ARGUMENT_BYTES:
        raise ValueError("Task tool argument envelope exceeds 16 KiB")
    read = command in ("status", "get", "list", "op") or command == "export" and args.get("action") == "inspect"
    if not read and (not isinstance(args.get("op"), str) or not args["op"] or len(args["op"].encode()) > 256):
        raise ValueError("Mutation requires an explicit original operation id; inspect status/op, never mint a retry id automatically")
    return wire, not read


def client_environment(env):
    # Never forward supervision/bridge secrets as tool authority. Retain the
    # STANDARD CLI selectors, including terminal-marker/state-dir precedence.
    public = {"VQRO_SOCKET", "VQRO_SOCKET_SOURCE", "VQRO_STATE_DIR", "VQRO_PRINCIPAL", "VQRO_HOST_CONTEXT"}
    return {key: value for key, value in env.items()
            if not key.startswith("HERDR_") and (not key.startswith("VQRO_") or key in public)}
