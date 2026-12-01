#!/usr/bin/env python3
"""Private new/old/new operational-file compatibility oracle.

Requires two explicit operational-test-core binaries. No live server or provider is
contacted. Reuses the existing oracle's isolated roots, owner credential and RPC.
This is compatibility evidence, not maximum-load/interference qualification.
"""
import argparse
import hashlib
import json
from pathlib import Path
from operational_oracle import Fixture, Refusal, op


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def old_refuses(fixture, path, old_core):
    fixture.stop()
    before = sha(path)
    current_core = fixture.binary
    fixture.binary = str(old_core)
    try:
        fixture.start()
    except Refusal as error:
        assert error.kind == "unavailable", error
    else:
        raise AssertionError("8 MiB reader accepted a 16 MiB declaration")
    catalogue = fixture.peer.call("operational.list", {})
    assert catalogue["read_only"] is True
    assert any(not row["available"] for row in catalogue["domains"])
    assert sha(path) == before, "old reader modified unsupported authority"
    try:
        fixture.peer.call("operational.register", {"name": "replacement"})
    except Refusal as error:
        assert error.kind == "unavailable", error
    else:
        raise AssertionError("old reader recreated authority under another name")
    fixture.stop()
    assert sha(path) == before
    fixture.binary = current_core
    fixture.start()
    return before


def check(core, old_core, out):
    out.mkdir(parents=True, exist_ok=False)
    # Observe the supplied old binary's actual limit rather than trust its name.
    with Fixture(out / "old-limit", old_core) as old:
        metadata = old.peer.call("operational.get", {"domain": "inbox", "key": "operational/inbox/absent"})
        assert metadata["limits"]["max_domain_bytes"] == 8 * 1024 * 1024
    with Fixture(out / "compat", core, domain_bytes=8 * 1024 * 1024) as fixture:
        grown = fixture.peer.call("operational.register", {"name": "inbox", "bytes": 16 * 1024 * 1024})
        assert grown["limits"]["records"] == 8192
        path = fixture.root / "state" / "operational" / "inbox.json"
        # Even an empty file with a larger declaration must fail old validation.
        empty_hash = old_refuses(fixture, path, old_core)
        for n in range(60):
            fixture.peer.call("operational.apply", {"domain": "inbox", "ops": [
                op(f"operational/inbox/{n:03}", "x" * 200000, 0)]})
        assert path.stat().st_size > 8 * 1024 * 1024 + 65536
        snapshot = fixture.peer.call("operational.snapshot", {"domain": "inbox"})
        assert len(snapshot["entries"]) == 60
        fixture.stop()
        # Crash recovery by the new reader preserves entries. Re-registration
        # explicitly advances audit/revision but must not change any entry.
        fixture.start()
        recovered = fixture.peer.call("operational.snapshot", {"domain": "inbox"})
        assert recovered["entries"] == snapshot["entries"]
        large_hash = old_refuses(fixture, path, old_core)
        final = fixture.peer.call("operational.snapshot", {"domain": "inbox"})
        assert final["entries"] == snapshot["entries"]
        assert final["limits"]["bytes"] == 16 * 1024 * 1024
        evidence = {"result": "pass", "core_sha256": sha(core), "old_core_sha256": sha(old_core),
                    "records": 60, "file_bytes": path.stat().st_size,
                    "empty_declaration_before_old_sha256": empty_hash,
                    "large_file_before_old_sha256": large_hash,
                    "old_reader_files_unchanged": True, "new_old_new_entries_unchanged": True}
    (out / "receipt.json").write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps(evidence))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core", required=True, type=Path)
    parser.add_argument("--old-core", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    check(args.core.resolve(), args.old_core.resolve(), args.out.resolve())
