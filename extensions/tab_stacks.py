"""Stack/group organization policy. Layout-only transactions, never execution or migration on startup."""
import copy
import uuid

from vqro_ext import VqroError
from vqro_command_args import context_fields, node_at

AGENT_PROFILE_DEFAULTS = {"tools": "summary", "thinking": "hide", "history": "show"}


def identifier(value):
    return isinstance(value, str) and 0 < len(value.encode("utf-8")) <= 128


def new_id(used):
    while (value := uuid.uuid4().hex) in used:
        pass
    return value


def stack_entry(entry, siblings):
    """Keep presentation metadata; IDs are container-local, so repair only a collision/missing ID."""
    used = {e.get("id") for e in siblings if isinstance(e.get("id"), str)}
    if not identifier(entry.get("id")) or entry["id"] in used:
        entry["id"] = new_id(used)
    return entry


def stack_target(ext, args, *, child=False):
    fields = ("layout", "layout_version", "stack_path", "stack_id") + (("stack_entry_id",) if child else ())
    ctx = context_fields(args, *fields)
    path = ctx["stack_path"]
    if not isinstance(path, list) or any(type(i) is not int or i < 0 for i in path):
        raise VqroError("invalid context.stack_path: expected a list of non-negative indices", "invalid")
    for field in ("stack_id", "stack_entry_id") if child else ("stack_id",):
        if not identifier(ctx[field]):
            raise VqroError("invalid context." + field + ": expected a bounded non-empty identifier", "invalid")
    key = "layout/" + ctx["layout"]
    root = copy.deepcopy(ext.value(key))
    node = node_at(root, path) if root is not None else None
    if (ext.version(key) != ctx["layout_version"] or not node or
            node.get("presentation") != "stack" or node.get("id") != ctx["stack_id"]):
        raise VqroError("Stack changed or moved; select it again", "conflict")
    if not child:
        return key, ctx["layout_version"], root, node, None
    index = next((i for i, entry in enumerate(node["tabs"]) if entry["id"] == ctx["stack_entry_id"]), None)
    if index is None:
        raise VqroError("Stack child changed or moved; select it again", "conflict")
    return key, ctx["layout_version"], root, node, index


def convert(ext, args, *, to_stack):
    # Picker rows choose another group/layout, independently of the window's current pane context.
    # Clients may overwrite args.context when invoking a row, so pin this selection separately.
    if "_conversion_target" in args:
        args = dict(args, context=args["_conversion_target"])
    ext.fresh()
    profile_op = None
    with ext.cache_lock:
        if to_stack:
            ctx = context_fields(args, "layout", "layout_version", "tab_path")
            key = "layout/" + ctx["layout"]
            version = ctx["layout_version"]
            root = copy.deepcopy(ext.value(key))
            node = node_at(root, ctx["tab_path"]) if root is not None else None
            if ext.version(key) != version or not node or "tabs" not in node or node.get("presentation") == "stack":
                raise VqroError("Tab group changed or moved; select it again", "conflict")
            # Keep recognized metadata for a lossless tabs -> Stack -> tabs toggle, and unknown metadata.
            used = {n.get("id") for k, e in ext.entries.items() if k.startswith("layout/")
                    for n in walk(e["value"]) if n.get("presentation") == "stack"}
            if not identifier(node.get("id")) or node["id"] in used:
                node["id"] = new_id(used)
            node.setdefault("title", "Stack")
            for index, entry in enumerate(node["tabs"]):
                stack_entry(entry, node["tabs"][:index])
            node["presentation"] = "stack"
            # Match Helpers' one shared presentation profile, never standalone/per-child copies.
            profiles = node.setdefault("profiles", {})
            if not isinstance(profiles, dict):
                raise VqroError("Stack profiles must be an object", "invalid")
            profile_key = profiles.setdefault("agent-view", "doc/collections/profiles/" + node["id"])
            if (not isinstance(profile_key, str) or not profile_key.startswith("doc/") or
                    not 4 < len(profile_key.encode("utf-8")) <= 512):
                raise VqroError("agent-view profile must name a bounded doc/ key", "invalid")
            if ext.value(profile_key) is None:
                profile_op = {"op": "set", "key": profile_key, "expect": ext.version(profile_key),
                              "value": {"values": dict(AGENT_PROFILE_DEFAULTS)}}
        else:
            key, version, root, node, _ = stack_target(ext, args)
            # Retain IDs, sizes, saved expansion, profiles and unknown metadata for converting back.
            del node["presentation"]
    ops = [{"op": "set", "key": key, "value": root, "expect": version}]
    if profile_op:
        ops.append(profile_op)
    result = ext.apply(ops, "tabs: convert to " + ("Stack" if to_stack else "tabs"))
    return dict(result or {}, client={"close": True})


def moved_focus(before, old_path, after, new_path, view, occurrence=None):
    """Transfer focus only when both the source leaf and resulting selector are unambiguous."""
    from vqro_ext import layout_occurrences
    sources = [c for c in layout_occurrences(before, view) if c["path"][:len(old_path)] == old_path
               and (occurrence is None or c["occurrence"] == occurrence)]
    if len(sources) != 1:
        return None
    path = new_path + sources[0]["path"][len(old_path):]
    destinations = layout_occurrences(after, view)
    target = next((c for c in destinations if c["path"] == path), None)
    if target and sum(c["occurrence"] == target["occurrence"] for c in destinations) == 1:
        return {"view": view, "occurrence": target["occurrence"]}
    return None


def walk(node):
    yield node
    for child in node.get("children", []):
        yield from walk(child)
    for entry in node.get("tabs", []):
        yield from walk(entry["node"])


def migration_picker(ext, group_paths):
    """A deliberate one-at-a-time migration. Opening/refreshing the picker never changes a layout."""
    ext.fresh()
    items = []
    with ext.cache_lock:
        for key, entry in sorted(ext.entries.items()):
            if not key.startswith("layout/"):
                continue
            name = key[len("layout/"):]
            title = ext.layout_settings(name).get("title") or name
            for path, crumbs in group_paths(entry["value"]):
                items.append({"text": " / ".join([f"{title} ({name})"] + crumbs + ["Tab group → Stack"]),
                              "command": "tabs.convert_to_stack", "args": {"_conversion_target": {
                                  "layout": name, "layout_version": entry["version"], "tab_path": path}}})
    ext.publish("tabs.migrate-stack", {"title": "Convert one tab group to Stack · Undo restores it", "items": items or [
        {"text": "No ordinary tab groups to convert.", "style": "dim"}]})
    return {"client": {"popup": {"view": "tabs.migrate-stack", "width": 64}}}
