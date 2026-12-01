"""Explicit durable archive export, never an automatic response to quota pressure.

A preexisting locator is read/verified, never overwritten. A failed or uncertain
write retains both source evidence and any partial destination for inspection.
"""
import hashlib
import json
import os
from pathlib import Path

MAX_ARCHIVE_BYTES = 9 * 1024 * 1024


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def bundle(archive, records, *, identity="delivery"):
    body_hash = hashlib.sha256(canonical(records)).hexdigest()
    manifest = {"archive": archive, "content_hash": body_hash,
                "records": [{identity: row[identity], "version": row["version"]} for row in records]}
    return {"manifest": manifest, "records": records}


def verify(locator, expected):
    with open(locator, "rb") as source:
        data = source.read(MAX_ARCHIVE_BYTES + 1)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("archive exceeds bounded read")
    if data != canonical(expected):
        raise ValueError("archive bytes differ; retain source evidence and inspect destination")
    return hashlib.sha256(data).hexdigest()


def confirm(locator, expected):
    """Explicitly confirm an existing export; never create a missing destination."""
    if os.name == "nt":
        raise OSError("durable archive confirmation is not supported on native Windows yet")
    path = Path(locator)
    digest = verify(path, expected)
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    if verify(path, expected) != digest:
        raise ValueError("archive changed during confirmation; source retained")
    return digest


def export(destination, archive, records, *, identity="delivery"):
    # Do not claim durable evidence without confirming the new directory entry.
    if os.name == "nt":
        raise OSError("archive export is not supported on native Windows yet; source evidence retained")
    directory = Path(destination)
    if not directory.is_absolute() or not directory.is_dir():
        raise ValueError("archive destination must be an explicit existing absolute directory")
    if not archive or any(character not in "0123456789abcdef" for character in archive):
        raise ValueError("invalid archive identifier")
    document = bundle(archive, records, identity=identity)
    data = canonical(document)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("archive exceeds declared export bound")
    path = directory / (archive + ".json")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # Confirm an uncertain prior export's exact bytes and durability; never
        # overwrite it, and never mistake a readback alone for durable creation.
        verify(path, document)
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    else:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
    # No claim of durable export until the directory entry is confirmed too.
    fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return {"locator": str(path), "manifest_hash": verify(path, document), "archive": archive}
