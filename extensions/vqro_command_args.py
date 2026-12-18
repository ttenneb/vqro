"""Bundled command diagnostics, not a core argument schema or authority check."""
from vqro_ext import VqroError, node_at as _node_at


def node_at(root, path):
    """A well-shaped path may have gone stale since the client selected it."""
    try:
        return _node_at(root, path)
    except IndexError:
        return None


def required(args, *names, prefix=""):
    missing = [prefix + name for name in names if name not in args]
    if missing:
        raise VqroError("missing " + ", ".join(missing), "invalid")


def context_fields(args, *names):
    ctx = args.get("context", {})
    if not isinstance(ctx, dict):
        raise VqroError("invalid context: expected an object", "invalid")
    required(ctx, *names, prefix="context.")
    # Check supplied optional selection fields too; malformed input is not a stale selection.
    for name in ("layout", "view", "resource", "kind"):
        if name in ctx and (name in names or ctx[name] is not None) and (not isinstance(ctx[name], str) or not ctx[name]):
            raise VqroError("invalid context." + name + ": expected a non-empty string", "invalid")
    for name in ("path", "tab_path"):
        if name in ctx and (name in names or ctx[name] is not None) and (not isinstance(ctx[name], list) or
                            any(type(i) is not int or i < 0 for i in ctx[name])):
            raise VqroError("invalid context." + name + ": expected a list of non-negative indices", "invalid")
    for name in ("tab_index", "layout_version"):
        if name in ctx and (name in names or ctx[name] is not None) and type(ctx[name]) is not int:
            raise VqroError("invalid context." + name + ": expected an integer", "invalid")
    return ctx


def required_string(args, name):
    required(args, name)
    value = args[name]
    if not isinstance(value, str) or not value.strip():
        raise VqroError("invalid " + name + ": expected a non-empty string", "invalid")
    return value
