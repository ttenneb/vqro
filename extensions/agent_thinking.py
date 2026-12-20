"""Verify bounded item-backed text; never join across ownership, epoch, generation or offset holes."""
import json
from vqro_display import plain

KIND = "_content_chunk"
MAX_BYTES = 512 * 1024
PAGE_BYTES = 12 * 1024  # room for navigation under the 16 KiB detail-page publication budget


def resolve(entities, owner, part, child=None):
    ref = part.get("text_ref")
    if not isinstance(ref, dict):
        return None
    for key, limit in (("id", 64), ("generation", 64), ("epoch", 256)):
        if not isinstance(ref.get(key), str) or not 0 < len(ref[key]) <= limit:
            return None
    if not all(type(ref.get(key)) is int for key in ("part", "bytes", "kept", "chunks")):
        return None
    if not (0 <= ref["part"] < 4096 and 0 <= ref["kept"] <= MAX_BYTES and
            ref["kept"] <= ref["bytes"] < 2 ** 64 and 0 <= ref["chunks"] <= 512):
        return None
    if type(ref.get("complete")) is not bool or ref["complete"] and ref["kept"] != ref["bytes"]:
        return None
    output, offset = [], 0
    for index in range(ref["chunks"]):
        key = (KIND, f'{ref["id"]}:{ref["generation"]}:{index}')
        record = entities.get(key)
        if not isinstance(record, (list, tuple)) or len(record) != 2 or not isinstance(record[1], dict):
            return None
        value = record[1]
        if (value.get("epoch") != ref["epoch"] or value.get("generation") != ref["generation"] or
                value.get("group") != ref["id"] or value.get("child") != child or
                value.get("owner") != {"kind": owner[0], "id": owner[1], "part": ref["part"]} or
                type(value.get("offset")) is not int or value["offset"] != offset or
                not isinstance(value.get("text"), str)):
            return None
        try:
            if len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()) > 31 * 1024:
                return None
            data = value["text"].encode()
            remaining = ref["kept"] - offset
            if remaining < 0 or len(data) > remaining and index + 1 != ref["chunks"]:
                return None
            # Append-only generations can publish a longer last fragment before the next manifest.
            data = data[:remaining]
            output.append(data.decode())
            offset += len(data)
        except (UnicodeError, ValueError, TypeError):
            return None
    return ("".join(output), ref["complete"]) if offset == ref["kept"] else None


def pages(text):
    """Every source character occurs on exactly one page; copy always carries raw source, not painted text."""
    result, start = [], 0
    while start < len(text):
        end = min(len(text), start + 4096)
        while True:
            value = text[start:end]
            row = {"type": "text", "text": plain(value), "copy": value, "wrap": True, "style": "dim"}
            if len(json.dumps(row, ensure_ascii=False).encode()) <= PAGE_BYTES:
                break
            end = start + max(1, (end - start) // 2)
        result.append(row)
        start = end
    return result
