"""Pure typed compatibility reads. Names never authenticate, install or rewrite evidence."""


def _rows(snapshot):
    if snapshot.get("extension_names_error"):
        return []
    document = snapshot.get("entries", {}).get("doc/vqro/extension-names", {}).get("value", {})
    if not isinstance(document, dict) or set(document) != {"version", "entries"} or type(document.get("version")) is not int or document["version"] != 1:
        return []
    rows = document.get("entries")
    if not isinstance(rows, list) or len(rows) > 256:
        return []
    reserved, backings = {}, set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "backing", "aliases"}:
            return []
        if not isinstance(row["aliases"], list) or len(row["aliases"]) > 16:
            return []
        names = [row["id"], row["backing"], *row["aliases"]]
        if any(not isinstance(name, str) or not name or len(name.encode()) > 128 for name in names):
            return []
        if row["backing"] in backings:
            return []
        backings.add(row["backing"])
        for name in names:
            if name in reserved and reserved[name] != row["backing"]:
                return []
            reserved[name] = row["backing"]
    return rows


def extension_backing(name, snapshot):
    """Resolve a public name to custody/suite identity; receipts and owner strings stay original."""
    for row in _rows(snapshot):
        if name in (row["id"], row["backing"], *row["aliases"]):
            return row["backing"]
    return name


def projected_extension_key(key, snapshot, canonical=False):
    if key.startswith("extension/"):
        for row in _rows(snapshot):
            if key[10:] in (row["id"], row["backing"], *row["aliases"]):
                return "extension/" + row["id" if canonical else "backing"]
    return key


def backing_extension_snapshot(snapshot):
    """One backing row per extension for test/custody consumers, never copies or restamps values."""
    result = dict(snapshot)
    entries = {}
    for key, entry in snapshot.get("entries", {}).items():
        projected = projected_extension_key(key, snapshot)
        if projected in entries:
            raise ValueError("duplicate extension names in snapshot")
        entries[projected] = entry
    result["entries"] = entries
    facts = {}
    for name, value in snapshot.get("extensions", {}).items():
        backing = extension_backing(name, snapshot)
        if backing in facts:
            raise ValueError("duplicate extension facts in snapshot")
        facts[backing] = value
    result["extensions"] = facts
    return result
