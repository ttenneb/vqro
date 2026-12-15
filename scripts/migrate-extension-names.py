#!/usr/bin/env python3
"""Explicit preview/apply/undo of a policy-supplied public-name index, using public RPC only.

No default names, endpoint discovery, installation, native effects or mutation retries.
See docs/extension-name-migration.md for the plan and rollback contracts.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import sys

KEY = "doc/vqro/extension-names"
LEDGER = "doc/vqro/defaults"
BOOK = "doc/vqro/extension-name-migration"


def validate_index(document, installed, previous=None):
    if not isinstance(document, dict) or set(document) != {"version", "entries"} or type(document["version"]) is not int or document["version"] != 1:
        raise ValueError("unsupported public-name index schema")
    if len(json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()) > 65536:
        raise ValueError("index exceeds 64 KiB")
    rows = document["entries"]
    if not isinstance(rows, list) or len(rows) > 256:
        raise ValueError("at most 256 index rows")
    reserved, backings = {}, set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "backing", "aliases"}:
            raise ValueError("invalid index row")
        aliases = row["aliases"]
        if not isinstance(aliases, list) or len(aliases) > 16 or any(not isinstance(n, str) for n in aliases):
            raise ValueError("invalid aliases")
        if len(aliases) != len(set(aliases)):
            raise ValueError("duplicate alias")
        for name in [row["id"], row["backing"], *aliases]:
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", name):
                raise ValueError("invalid identifier")
        if not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", row["id"]):
            raise ValueError("canonical ID must be lowercase kebab-case")
        backing = row["backing"]
        if backing in backings:
            raise ValueError("multiple canonical names for one backing")
        backings.add(backing)
        if backing not in installed and row not in (previous or {}).get("entries", []):
            raise ValueError("new mapping needs an installed backing")
        for name in [row["id"], backing, *aliases]:
            if name in reserved and reserved[name] != backing:
                raise ValueError("name collision, alias chain or cycle")
            reserved[name] = backing
    if any(name in reserved and reserved[name] != name for name in installed):
        raise ValueError("public name collides with another declaration")


def bundled_plan(root):
    """Read installed naming policy from defaults; select no names in the migration mechanism.

    Retain program paths and legacy manifests for undo. Fingerprint every referenced artifact
    before preview; a custom declaration still fails the ordinary exact recognition check.
    """
    root = Path(root).resolve()
    defaults_path = root / "defaults.json"
    defaults = json.loads(defaults_path.read_text(encoding="utf-8"))
    index = defaults.get("extension_names", {"version": 1, "entries": []})
    validate_index(index, {r["backing"] for r in index["entries"]})
    specs = {e["name"]: e for e in defaults["extensions"]}
    entries = []
    for row in index["entries"]:
        spec = specs.get(row["id"]) or specs.get(row["backing"])
        if spec is None:
            raise ValueError("name policy has no bundled declaration")
        argv = [str(root / a) if a.endswith(".py") and not Path(a).is_absolute() else a for a in spec["argv"]]
        expected = {"argv": argv, **{k: spec[k] for k in ("cwd", "manifest") if k in spec}}
        paths = [defaults_path, root / "manifests" / (row["id"] + ".json"), root / "manifests" / (row["backing"] + ".json")]
        paths += [Path(a) for a in argv if a.endswith(".py")]
        artifacts = [{"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in paths]
        entries.append({**row, "expected": expected, "artifacts": artifacts})
    return {"version": 1, "entries": entries}


def preview(snapshot, plan, artifact_root):
    """Pure read-only plan construction. Every snapshot conclusion is fenced by the one apply."""
    if not isinstance(plan, dict) or set(plan) != {"version", "entries"} or type(plan["version"]) is not int or plan["version"] != 1:
        raise ValueError("unsupported migration plan")
    if not isinstance(plan["entries"], list) or len(plan["entries"]) > 256:
        raise ValueError("invalid migration rows")
    epoch = snapshot.get("epoch")
    if not isinstance(epoch, str) or not epoch:
        raise ValueError("preview requires the snapshot epoch")
    entries = snapshot["entries"]
    installed = {key[len("extension/"):] for key in entries if key.startswith("extension/")}
    defaults = entries.get(LEDGER, {}).get("value", {})
    offered = defaults.get("installed", [])
    if not isinstance(offered, list):
        raise ValueError("invalid defaults ledger")
    original = entries.get(KEY, {}).get("value", {"version": 1, "entries": []})
    validate_index(original, installed, original)
    document = copy.deepcopy(original)
    ops, checks, skipped = [], {}, []

    def fence(key):
        checks[key] = entries.get(key, {}).get("version", 0)

    # Fence the whole declaration namespace: an intervening added declaration could collide.
    # The core also validates namespace collisions atomically when apply reaches queue head.
    for key in entries:
        if key.startswith("extension/"):
            fence(key)
    for key in (KEY, LEDGER, BOOK):
        fence(key)
    seen = set()
    for item in plan["entries"]:
        if not isinstance(item, dict) or set(item) - {"id", "backing", "aliases", "expected", "artifacts", "manifest"}:
            raise ValueError("invalid migration item")
        row = {key: item[key] for key in ("id", "backing", "aliases")}
        backing = row["backing"]
        if backing in seen:
            raise ValueError("duplicate migration backing")
        seen.add(backing)
        key = "extension/" + backing
        fence(key)
        if key not in entries:
            skipped.append({"backing": backing, "reason": "removed" if backing in offered else "never-installed"})
            continue
        if backing not in offered:
            raise ValueError(f"{backing}: not a recognized bundled installation")
        actual = entries[key]["value"]
        expected = item["expected"]
        if not isinstance(expected, dict) or set(expected) - {"argv", "cwd", "manifest"} or not expected.get("argv"):
            raise ValueError(f"{backing}: expected argv/cwd/manifest required")
        if any(actual.get(field) != expected.get(field) for field in ("argv", "cwd", "manifest")):
            raise ValueError(f"{backing}: custom argv/cwd/manifest conflict; no changes")
        artifacts = item.get("artifacts")
        if not isinstance(artifacts, list) or not artifacts:
            raise ValueError(f"{backing}: recognized artifact fingerprints required")
        checked = set()
        for artifact in artifacts:
            if not isinstance(artifact, dict) or set(artifact) != {"path", "sha256"}:
                raise ValueError("invalid artifact fingerprint")
            path = Path(artifact["path"])
            path = path if path.is_absolute() else Path(artifact_root) / path
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != artifact["sha256"]:
                raise ValueError(f"{backing}: artifact fingerprint conflict: {path}")
            checked.add(path.resolve())
        if "manifest" in item:
            path = Path(item["manifest"])
            path = path if path.is_absolute() else Path(artifact_root) / path
            if path.resolve() not in checked or json.loads(path.read_text(encoding="utf-8")).get("name") not in [row["id"], backing, *row["aliases"]]:
                raise ValueError(f"{backing}: target manifest not validated")
            # Explicit absolute core-host paths avoid any cwd or platform bootstrap dependency.
            value = copy.deepcopy(actual)
            value["manifest"] = str(path.resolve())
            if value != actual:
                ops.append({"op": "set", "key": key, "value": value, "expect": entries[key]["version"]})
        existing = next((r for r in document["entries"] if r["backing"] == backing), None)
        if existing is not None and existing != row:
            raise ValueError(f"{backing}: existing name mapping differs")
        if existing is None:
            document["entries"].append(row)
    validate_index(document, installed, original)
    if document != original:
        ops.append({"op": "set", "key": KEY, "value": document, "expect": checks[KEY]})
    if ops:
        ops.append({"op": "set", "key": BOOK, "value": {"version": 1, "plan_sha256": hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}, "expect": checks[BOOK]})
    if len(checks) > 1024:
        raise ValueError("migration needs more than 1024 version fences")
    result = {"epoch": epoch, "ops": ops, "preconditions": [{"key": key, "expect": version} for key, version in sorted(checks.items())], "note": "explicit extension public-name migration", "skipped": skipped}
    result["preview_digest"] = hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", required=True, help="explicit approved core endpoint; no discovery")
    policy = parser.add_mutually_exclusive_group()
    policy.add_argument("--plan", type=Path)
    policy.add_argument("--bundled", type=Path, help="installed extensions root: build an index-only plan from its defaults policy")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true")
    action.add_argument("--undo", type=int, metavar="TRANSACTION", help="revert one migration (or undo transaction for redo)")
    parser.add_argument("--backup", type=Path, help="new snapshot backup file; mandatory before any mutation")
    parser.add_argument("--expect-preview", help="exact reviewed preview_digest, required for --apply")
    args = parser.parse_args()
    if args.undo is None and args.plan is None and args.bundled is None:
        parser.error("--plan or --bundled is required for preview/apply")
    if (args.apply or args.undo is not None) and args.backup is None:
        parser.error("mutation requires --backup (a new file)")
    if args.apply and not args.expect_preview:
        parser.error("--apply requires --expect-preview from the reviewed preview")
    if args.expect_preview and not args.apply:
        parser.error("--expect-preview is only valid with --apply")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extensions"))
    from vqro_ext import Vqro
    rpc = Vqro(args.socket, lambda *_: None, principal="undeclared")
    try:
        hello = rpc.call("hello", {"client": "extension-name-migration"})
        if "ability/vqro.extension-names@1" not in hello.get("provides", []):
            raise ValueError("core lacks extension-name compatibility; no fallback")
        snapshot = rpc.call("workspace.snapshot")
        if args.undo is None:
            plan = bundled_plan(args.bundled) if args.bundled else json.loads(args.plan.read_text(encoding="utf-8"))
            result = preview(snapshot, plan, args.bundled if args.bundled else args.plan.parent)
            if args.apply and args.expect_preview != result["preview_digest"]:
                raise ValueError("preview changed (epoch, operations, fences or skipped declarations); review a fresh preview before apply")
        else:
            if args.undo < 0:
                raise ValueError("transaction must be unsigned")
            result = {"txn": args.undo}
        if args.apply or args.undo is not None:
            fd = os.open(args.backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(snapshot, stream, ensure_ascii=False, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            if args.undo is not None:
                result = rpc.call("workspace.revert", result)
            elif result["ops"]:
                result = rpc.call("workspace.apply", {key: value for key, value in result.items() if key in ("ops", "preconditions", "note")})
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    finally:
        rpc.sock.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError) as error:
        sys.exit(str(error))
