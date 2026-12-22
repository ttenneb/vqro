#!/usr/bin/env python3
"""vqro extension: panes. Split, rename, close, kill, show another terminal in a pane, and rearrange
panes: swap, rotate, resize, break out to a tab, move to another tab, and layout presets.

All actions arrive with the client's context (layout, layout_version, path, view, resource) and edit
the layout with compare-and-set, so a pane that moved meanwhile is reported instead of mangled.
"""
import copy
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vqro_ext import Extension, VqroError, is_stack, stack_ancestor, layout_occurrences, select_occurrence, replace_at, views_in, spawn_shell  # noqa: E402

from vqro_command_args import context_fields, required_string, node_at
from vqro_placement import prepare as prepare_placement, place, failed as placement_failed
from vqro_views import agent_bridge, busy, close_guards, close_targets, confirm_popup, ended, graceful, guard_close_ops, stop, terminal_target, title, view_resource

ext = Extension("panes", event_types=["entries", "resource", "resource.removed"])


def target(args):
    ctx = context_fields(args, "layout", "path")
    key = f"layout/{ctx['layout']}"
    root = ext.value(key)
    if root is None:
        raise VqroError(f"layout {ctx['layout']!r} does not exist", "conflict")
    pane = node_at(root, ctx["path"])
    if pane is None or (ctx.get("view") and pane.get("view") != ctx["view"]):
        raise VqroError("that pane is gone or moved: the layout changed since it was selected", "conflict")
    ancestor = stack_ancestor(root, ctx["path"])
    if ancestor and (ctx.get("stack_id") != ancestor[1].get("id") or ctx.get("stack_entry_id") != ancestor[2].get("id")):
        raise VqroError("ambiguous legacy Stack occurrence; reveal it and use its labelled pane/Stack action", "conflict")
    return ctx, key, ctx.get("layout_version"), root


@ext.command("panes.split", "Split a pane with a new shell in the layout's folder (args: dir = right | down; argv, cwd to start another program)")
def split(args):
    explicit = 'placement' in args
    if not explicit:
        target(args)  # preserve pane-command missing/stale-context diagnostics before spawn
        args = dict(args, placement={'where': 'below' if args.get('dir') == 'down' else 'right'})
    args = prepare_placement(ext, args, terminal=True)
    folder = args.get("cwd") or ext.layout_folder(args)  # else the pane's layout's starting folder, if it names one
    spawn = {"cwd": folder} if folder else {}
    if isinstance(args.get("argv"), list) and args["argv"] and all(isinstance(a, str) for a in args["argv"]):
        spawn["argv"] = args["argv"]
    r = spawn_shell(ext.vqro, spawn)["resource"]
    view = f"term-{r['id']}"
    try:
        result = place(ext, view, title(r, ext.resources), {'kind': 'terminal', 'resource': r['id']}, args)
        if explicit:
            return dict(result, resource=r['id'])
        if 'argv' in spawn:
            return {'client': {'focus': {'view': view}}}
    except VqroError as error:
        return placement_failed(ext, r['id'], error)


@ext.command("panes.rename", "Rename a pane (args: text; empty resets)", input="Pane name")
def rename(args):
    ctx, key, ver, root = target(args)
    view = ctx.get("view") or node_at(root, ctx["path"]).get("view")
    if not view:
        raise VqroError("selected node is not a view pane", "invalid")
    vkey = f"view/{view}"
    v = dict(ext.value(vkey) or {})
    text = (args.get("text") or "").strip()
    if text:
        v["title"] = text
    else:
        v.pop("title", None)
    ops = [{"op": "set", "key": vkey, "value": v, "expect": ext.version(vkey)}]
    # A pane that is a whole tab renames its tab too.
    path = ctx["path"]
    if path and text:
        parent = node_at(root, path[:-1])
        if "tabs" in parent:
            parent["tabs"][path[-1]]["title"] = text
            ops.append({"op": "set", "key": key, "value": root, "expect": ver})
    ext.apply(ops, "panes: rename")


def new_shell(key, ver, cwd=None):
    """Spawn the shell that replaces the only pane or last tab (once; only after the layout check), in the
    layout's folder when it names one."""
    if ver is not None and ext.version(key) != ver:
        raise VqroError("the layout changed meanwhile; nothing closed, try again", "conflict")
    r = spawn_shell(ext.vqro, {"cwd": cwd} if cwd else {})["resource"]
    return r, f"term-{r['id']}"


CLOSE_CONFIRM = "panes.close-confirm"


@ext.command("panes.close", "Close a pane and stop its program (asks first while something is running; args: keep = "
             "close only, the program keeps running; closing the only pane opens a new shell)")
def close(args):
    """Close ends what it closes (human feedback batch 6): the pane's program stops and the pane closes, in one
    step. While a program is running (`vqro_views.busy`: anything but a plain shell, a working or blocked agent)
    a popup asks first: stop and close, keep it running and close only the pane, or cancel. A program another pane
    still shows, or one already ended, is left alone. A program that won't stop leaves the pane open, and the popup
    says why."""
    if args.get("cancel"):
        return {"client": {"close": True}}
    ext.fresh()
    ctx, key, ver, root = target(args)
    if ver is not None and ext.version(key) != ver:
        raise VqroError('layout changed; reopen close confirmation; nothing stopped or closed', 'conflict')
    root = copy.deepcopy(root)
    parent = node_at(root, ctx['path'][:-1]) if ctx['path'] else None
    if is_stack(parent):
        raise VqroError("use the explicitly labelled Stack remove/stop action; pane close does not own Stack membership", "invalid")
    view = (node_at(root, ctx['path']) or {}).get('view')
    if ctx.get('view') and ctx['view'] != view:
        raise VqroError('pane changed; reopen close confirmation; nothing stopped or closed', 'stale')
    ctx = dict(ctx, view=view)
    with ext.cache_lock:
        targets = close_targets(ext, [view] if view else [], args)
        guards = close_guards(ext, [view] if view else [])
    guarded = dict(args, _close_targets=targets)
    replacement = {}  # one known successful fallback shell, retained outside CAS retries
    rid = targets['bindings'].get(view)
    elsewhere = [v for k, e in ext.entries.items() if k.startswith("layout/") for v in views_in(e["value"])]
    if view in elsewhere:
        elsewhere.remove(view)  # this pane
    still_shown = any(view_resource(ext, v) == rid for v in elsewhere)
    bridge = agent_bridge(ext, rid)
    ending = (rid if rid and not bridge and not ended(ext.resources.get(rid))
              and not still_shown and not args.get("keep") else None)
    agent = (ext.resources.get(ending) or {}).get("kind") == "agent" if ending else False
    # An agent pane uses agent-standard-coord's wording, OKed by the human (batch 6).
    confirmation_args = {'_close_targets': targets}
    if args.get('ask') is True or 'identities' in targets:
        confirmation_args['context'] = ctx  # a conflict card can be invoking for a DIFFERENT pane
    if args.get('ask') is True and not ending and not bridge and not args.get('stop') and not args.get('keep'):
        raise VqroError('the program is already ended or is still shown in another pane; nothing stopped or closed', 'unavailable')
    confirm = dict(title_="Close pane?", command="panes.close", args=confirmation_args,
                   stop_label="Stop and close" if agent else "Close and stop it",
                   keep_label="Keep running, just close the pane" if agent else "Keep it running, close the pane")
    if ending and not args.get("stop"):
        why = busy(ext, ending)
        if not why and args.get('ask') is True:
            why = 'This explicitly requested stop closes this pane and ends its program.'
        if why:
            if agent:
                queued = len((((ext.resources.get(ending) or {}).get("data") or {}).get("agent") or {}).get("queue") or [])
                why += " Closing stops it" + (f"; {queued} queued message{'s' if queued != 1 else ''} will not be sent" if queued else "") \
                    + "." + ("" if graceful(ext, ending) else " vqro will kill its terminal.")
            return confirm_popup(ext, CLOSE_CONFIRM, reasons=[why], **confirm)
    if ending:
        try:
            stop(ext, ending)
        except VqroError as error:
            return confirm_popup(ext, CLOSE_CONFIRM, reasons=[], problem=f"Couldn't stop it: {error}", **confirm)
        # Stopping changes the layout too, later (the tabs extension marks a tab ended once the exit is seen), so
        # close the pane in the layout as it is now, as long as it still shows the same view there; a write that
        # lands between reading and closing is retried on the newer layout.
        def attempt():
            with ext.cache_lock:
                now_version = ext.version(key)
                now = copy.deepcopy(ext.value(key))
            if now is None or (node_at(now, ctx["path"]) or {}).get("view") != view:
                raise VqroError("stopped it, but the pane moved meanwhile; close it again", "invalid")
            close_targets(ext, [view] if view else [], guarded, after_stop=True)
            return remove_pane(args, ctx, key, now_version, now, guards, replacement)
        ext.fresh()
        reply = ext.retrying(attempt) or {"client": {}}
    else:
        reply = remove_pane(args, ctx, key, ver, root, guards, replacement) or {"client": {}}
    if args.get("stop") or args.get("keep"):
        reply["client"]["close"] = True  # from the popup
    return reply if reply["client"] else None


def remove_pane(args, ctx, key, ver, root, guards, replacement):
    path = ctx["path"]
    shell = None
    parent = node_at(root, path[:-1]) if path else None
    i = path[-1] if path else None
    if not path or ("tabs" in parent and len(parent["tabs"]) <= 1):
        # The only pane (or the last tab's whole content): replace it with a new shell, as tabs.open would.
        if not replacement:
            replacement['resource'], replacement['view'] = new_shell(key, ver, ext.layout_folder(args))
        shell, view_id = replacement['resource'], replacement['view']
        if not path:
            root = {"view": view_id}
        else:
            parent["tabs"][i] = {"title": title(shell, ext.resources), "node": {"view": view_id}}
    elif "children" in parent:
        parent["children"].pop(i)
        if "sizes" in parent and i < len(parent["sizes"]):
            parent["sizes"].pop(i)
        if len(parent["children"]) == 1:
            root = replace_at(root, path[:-1], parent["children"][0])
    else:
        parent["tabs"].pop(i)
        a = parent.get("active", 0)
        parent["active"] = min(a - 1 if a >= i and a > 0 else a, len(parent["tabs"]) - 1)
    ops = [{"op": "set", "key": key, "value": root, "expect": ver}]
    if shell:
        ops.insert(0, {"op": "set", "key": f"view/{view_id}", "value": {"kind": "terminal", "resource": shell["id"]}})
    view = ctx.get("view")
    used = set(views_in(root))
    for k, e in ext.entries.items():
        if k.startswith("layout/") and k != key:
            used.update(views_in(e["value"]))
    if view and view not in used:
        ops.append({"op": "delete", "key": f"view/{view}"})
    try:
        ext.apply(guard_close_ops(ops, guards), "panes: close")
    except VqroError as error:
        if shell:
            ext.notify(f"New shell {shell['id']} started but not shown ({error.kind}); open it from the sidebar", "warn")
        raise
    if shell:
        return {"client": {"focus": {"view": view_id}}}
    return None


# ---- rearranging panes (all one layout transaction with compare-and-set) -----------------------------------

def scope_of(ctx):
    """The path of the node whose panes are rearranged: the pane's innermost tab, else the whole layout."""
    if isinstance(ctx.get("tab_path"), list) and isinstance(ctx.get("tab_index"), int):
        return ctx["tab_path"] + [ctx["tab_index"]]
    return []


def units(node, path):
    """Paths of the movable panes under a node, in reading order. A nested tab group moves as one."""
    if "children" in node:
        return [p for i, child in enumerate(node["children"]) for p in units(child, path + [i])]
    return [path]


def arrange(args):
    """(ctx, key, ver, root, scope, units, index of the invoking pane) for a rearranging command."""
    ctx, key, ver, root = target(args)
    root = copy.deepcopy(root)
    scope = scope_of(ctx)
    if scope:
        group = node_at(root, ctx["tab_path"])
        if not group or is_stack(group) or not 0 <= ctx["tab_index"] < len(group.get("tabs", [])):
            raise VqroError("that tab is gone: the layout changed since it was selected", "conflict")
    ancestor = stack_ancestor(root, ctx['path'])
    if ancestor and len(scope) <= len(ancestor[0]):
        scope = ctx['path'][:len(ancestor[0]) + 1]  # Arrange inside this entry, never its whole Stack.
    found = units(node_at(root, scope), scope)
    path = ctx["path"]
    here = next((i for i, p in enumerate(found) if path[:len(p)] == p), None)
    if here is None:
        raise VqroError("that pane is gone", "conflict")
    return ctx, key, ver, root, scope, found, here


def follow(ctx):
    """Keep focus on the pane that moved."""
    if not ctx.get('view'):
        return None
    focus = {'view': ctx['view']}
    if ctx.get('occurrence'):
        focus['occurrence'] = copy.deepcopy(ctx['occurrence'])
    return {'client': {'focus': focus}}


def follow_moved(ctx, root, leaf):
    """Preview the destination selector BEFORE committing; a selector change transfers no draft state."""
    if not ctx.get('view'):
        return None
    matches = [context for context in layout_occurrences(root, ctx['view'])
               if node_at(root, context['path']) is leaf]
    if len(matches) != 1:
        raise VqroError('moved pane destination is ambiguous; nothing moved', 'conflict')
    selector = matches[0]['occurrence']
    select_occurrence(root, ctx['view'], selector)  # Even an explicit selector must have one match.
    return {'client': {'reveal': {'occurrence': selector}, 'focus': {'view': ctx['view'], 'occurrence': selector}}}


def put(root, paths, nodes):
    for p, n in zip(paths, nodes):
        root = replace_at(root, p, n)
    return root


@ext.command("panes.swap", "Swap a pane with the next or previous one in its tab (args: dir = next | prev)")
def swap(args):
    ctx, key, ver, root, _, found, i = arrange(args)
    if len(found) < 2:
        raise VqroError("only one pane here", "invalid")
    j = (i + (-1 if args.get("dir") == "prev" else 1)) % len(found)
    a, b = (copy.deepcopy(node_at(root, found[k])) for k in (i, j))
    ext.apply([{"op": "set", "key": key, "value": put(root, [found[i], found[j]], [b, a]), "expect": ver}], "panes: swap")
    return follow(ctx)


@ext.command("panes.rotate", "Rotate the panes in a tab one place (args: dir = next | prev)")
def rotate(args):
    ctx, key, ver, root, _, found, _ = arrange(args)
    if len(found) < 2:
        raise VqroError("only one pane here", "invalid")
    nodes = [copy.deepcopy(node_at(root, p)) for p in found]
    nodes = nodes[1:] + nodes[:1] if args.get("dir") == "prev" else nodes[-1:] + nodes[:-1]
    ext.apply([{"op": "set", "key": key, "value": put(root, found, nodes), "expect": ver}], "panes: rotate")
    return follow(ctx)


def take_out(root, path):
    """Remove the node at path from its split (dropping its size; a split left with one child becomes it)."""
    parent = node_at(root, path[:-1])
    i = path[-1]
    node = parent["children"].pop(i)
    if "sizes" in parent and i < len(parent["sizes"]):
        parent["sizes"].pop(i)
    if len(parent["children"]) == 1:
        root = replace_at(root, path[:-1], parent["children"][0])
    return root, node


def tab_group(root, ctx):
    """The pane's tab group and its tab index; a layout without tabs gets one (its content as tab `main`)."""
    if scope_of(ctx):
        group = node_at(root, ctx["tab_path"])
        if is_stack(group):
            raise VqroError("a Stack is not a tab group; use a labelled Stack move", "invalid")
        return root, group, ctx["tab_index"]
    group = {"tabs": [{"title": "main", "node": root}], "active": 0}
    return group, group, 0


@ext.command("panes.make_group", "Make tab group here (wrap this pane; no program is started). "
             'Example: {"context":{"layout":"main","layout_version":1,"path":[0],"view":"one"}}')
def make_group(args):
    context_fields(args, "layout", "layout_version", "path")
    ext.fresh()
    with ext.cache_lock:
        ctx, key, ver, root = target(args)
        if ver != ext.version(key):
            raise VqroError("pane selection changed; select again; nothing wrapped", "conflict")
        root = copy.deepcopy(root)
        pane = node_at(root, ctx["path"])
        if "view" not in pane:
            raise VqroError("select a view pane to make a tab group", "invalid")
        view = pane["view"]
        value = ext.value("view/" + view) or {}
        resource = ext.resources.get(value.get("resource"))
        name = ctx.get("title") or value.get("title") or (title(resource, ext.resources) if resource else view)
        root = replace_at(root, ctx["path"], {"tabs": [{"title": name, "node": pane}], "active": 0})
    result = ext.apply([{"op": "set", "key": key, "value": root, "expect": ver}], "panes: make tab group")
    return dict(result or {}, client={"focus": {"view": view}})


@ext.command("panes.break", "Move a pane out to a new tab of its own")
def break_out(args):
    ctx, key, ver, root, scope, found, i = arrange(args)
    leaf = node_at(root, ctx['path'])
    unit = found[i]
    if unit == scope:
        raise VqroError("this pane is already a whole tab", "invalid")
    root, node = take_out(root, unit)
    root, group, t = tab_group(root, ctx)
    # A terminal's tab gets the automatic name tabs.open would give, so it can show the program's title.
    resource = ext.resources.get(ctx.get("resource") or "")
    name = title(resource, ext.resources) if resource and ctx.get("kind") == "terminal" and "title" not in (ext.value(f"view/{ctx.get('view')}") or {}) else None
    group["tabs"].insert(t + 1, {"title": name or ctx.get("title") or "pane", "node": node})
    group["active"] = t + 1
    reply = follow_moved(ctx, root, leaf)
    ext.apply([{"op": "set", "key": key, "value": root, "expect": ver}], "panes: break out")
    return reply


MOVE_PICK = "panes.move-to"


@ext.command("panes.move", "Move a pane into another tab, beside its panes (args: to = <n> counting from 1, or text; "
             "none: choose the tab from a list)")
def move(args):
    ctx, key, ver, root, scope, found, i = arrange(args)
    if not scope_of(ctx):
        raise VqroError("this layout has no real tab group to move a pane to; use the labelled Stack move action", "invalid")
    if found[i] == scope and stack_ancestor(root, ctx['path']):
        raise VqroError("use the labelled Stack move action for a whole child entry", "invalid")
    tabs = node_at(root, ctx["tab_path"])["tabs"]
    if args.get("to") is None and args.get("text") is None:
        # From a right-click menu: the tabs as a list to click (no typing; human feedback batch 5). Each row runs
        # this command again with `to`, in the same pane's context (popups keep the context that opened them).
        here = ctx["tab_index"]
        ext.publish(MOVE_PICK, {"title": "Move pane to tab", "items": [
            {"text": f"{n + 1}  {t.get('title') or 'tab'}", "command": "panes.move", "args": {"to": n + 1, "close": True}}
            if n != here else {"text": f"{n + 1}  {t.get('title') or 'tab'}  (here)", "style": "dim", "disabled": True}
            for n, t in enumerate(tabs)]})
        return {"client": {"popup": {"view": MOVE_PICK, "width": 50}}}
    try:
        to = int(str(args.get("to", args.get("text"))).strip()) - 1
    except ValueError:
        raise VqroError("move the pane to a tab number from 1", "invalid") from None
    here = ctx["tab_index"]
    if not 0 <= to < len(tabs) or to == here:
        raise VqroError(f"pick another tab, 1 to {len(tabs)}", "invalid")
    leaf = node_at(root, ctx['path'])
    unit = found[i]
    destination = tabs[to]
    if unit == scope:  # the pane is the whole tab: the tab goes away
        node = tabs.pop(here)["node"]
        to -= to > here
    else:
        root, node = take_out(root, unit)
        tabs = node_at(root, ctx["tab_path"])["tabs"]
    destination["node"] = {"split": "h", "children": [destination["node"], node], "sizes": [1, 1]}
    group = node_at(root, ctx["tab_path"])
    group["active"] = to
    reply = follow_moved(ctx, root, leaf) or {'client': {}}
    ext.apply([{"op": "set", "key": key, "value": root, "expect": ver}], "panes: move to tab")
    if args.get("close"):
        reply["client"]["close"] = True
    return reply


RESIZE_AXIS = {"left": "h", "right": "h", "up": "v", "down": "v"}


@ext.command("panes.resize", "Move a pane's edge (args: dir = left | right | up | down, by = percent or fixed cells, default 5)")
def resize(args):
    """Like tmux resize-pane: the pane's right (bottom) divider moves that way, its left (top) one if it has none.

    A step is relative, so it applies to the newest layout (retried on a concurrent change) as long as the same pane
    is still at that path: repeated keys (binding `repeat`) arrive faster than the client sees each result."""
    ctx = context_fields(args, "layout", "path")
    axis = RESIZE_AXIS.get(args.get("dir"))
    if axis is None:
        raise VqroError("resize left, right, up or down", "invalid")
    by = args.get("by", 5)
    if not isinstance(by, int) or not 1 <= by <= 50:
        raise VqroError("`by` is a whole percent from 1 to 50", "invalid")
    key, path, scope = f"layout/{ctx['layout']}", ctx["path"], scope_of(ctx)

    def attempt():  # from the extension's cache; a conflict reloads it (ext.retrying)
        with ext.cache_lock:
            root = copy.deepcopy(ext.value(key))
            version = ext.version(key)
        here = node_at(root, path) if root is not None else None
        if here is None or (ctx.get("view") and here.get("view") != ctx["view"]):
            raise VqroError("that pane moved; nothing resized", "conflict")
        ancestor = stack_ancestor(root, path)
        if ancestor and (ctx.get('stack_id') != ancestor[1].get('id') or ctx.get('stack_entry_id') != ancestor[2].get('id')):
            raise VqroError("ambiguous legacy Stack occurrence; use its labelled resize action", "conflict")
        boundary = max(len(scope), len(ancestor[0]) + 1 if ancestor else 0)
        for depth in range(len(path) - 1, boundary - 1, -1):
            split = node_at(root, path[:depth])
            if split.get("split") == axis and len(split["children"]) > 1:
                break
        else:
            raise VqroError("no divider that way", "invalid")
        n, c = len(split["children"]), path[depth]
        d = c if c + 1 < n else c - 1  # the divider between children d and d + 1
        sizes = split.get("sizes") if len(split.get("sizes") or []) == n else [1] * n
        grow, shrink = (d, d + 1) if args["dir"] in ("right", "down") else (d + 1, d)
        fixed = [isinstance(s, dict) and type(s.get("cells")) is int for s in sizes]
        if fixed[grow] or fixed[shrink]:
            # Fixed geometry is a cell count, not a percentage of a ratio. The renderer reserves the
            # other children even if the requested width exceeds the current window.
            step = min(by, 65535 - sizes[grow]["cells"] if fixed[grow] else by,
                       max(0, sizes[shrink]["cells"] - 3) if fixed[shrink] else by)
            if step <= 0:
                return None
            if fixed[grow]:
                sizes[grow] = {"cells": sizes[grow]["cells"] + step}
            if fixed[shrink]:
                sizes[shrink] = {"cells": sizes[shrink]["cells"] - step}
        else:
            total = sum(s for s, f in zip(sizes, fixed) if not f)
            if total < 100:  # small weights such as [1, 1]: rescale so a step can be a few percent
                sizes = [s if f else max(1, round(s * 1000 / max(1, total))) for s, f in zip(sizes, fixed)]
                total = sum(s for s, f in zip(sizes, fixed) if not f)
            step = min(max(1, total * by // 100), sizes[shrink] - max(1, total // 20))
            if step <= 0:
                return None
            sizes[grow] += step
            sizes[shrink] -= step
        command = (split.get("resize") or {}).get("command")
        if command:
            available = ext.vqro.call("command.list")["commands"]
            if any(c.get("name") == command and c.get("available") for c in available):
                # Once invoked, no handler error (including timeout/unavailable) permits a raw replay.
                return ext.invoke(command, {"sizes": sizes, "divider_index": d,
                                            "context": dict(ctx, path=path[:depth], layout_version=version)})
        split["sizes"] = sizes
        return ext.apply([{"op": "set", "key": key, "value": root, "expect": version}], "panes: resize")
    return ext.retrying(attempt)


PRESETS = ["even-h", "even-v", "main-v", "main-h", "tiled"]


def even(axis, nodes):
    return nodes[0] if len(nodes) == 1 else {"split": axis, "children": nodes, "sizes": [1] * len(nodes)}


def preset_node(name, nodes):
    if name in ("even-h", "even-v"):
        return even(name[-1], nodes)
    if name in ("main-v", "main-h"):  # the first pane large, the rest beside (main-v) or below it (main-h)
        outer, inner = ("h", "v") if name == "main-v" else ("v", "h")
        return {"split": outer, "children": [nodes[0], even(inner, nodes[1:])], "sizes": [1, 1]}
    rows = math.ceil(math.sqrt(len(nodes)))
    cols = math.ceil(len(nodes) / rows)
    return even("v", [even("h", nodes[r * cols:(r + 1) * cols]) for r in range(rows) if nodes[r * cols:]])


@ext.command("panes.layout", "Arrange a tab's panes (args: preset = even-h | even-v | main-v | main-h | tiled | next)")
def layout(args):
    ctx, key, ver, root, scope, found, _ = arrange(args)
    if len(found) < 2:
        raise VqroError("only one pane here", "invalid")
    name = args.get("preset", "next")
    if name == "next":  # cycle from the preset this tab was last given (remembered on its node)
        last = node_at(root, scope).get("preset")
        name = PRESETS[(PRESETS.index(last) + 1) % len(PRESETS)] if last in PRESETS else PRESETS[0]
    if name not in PRESETS:
        raise VqroError("presets: " + ", ".join(PRESETS + ["next"]), "invalid")
    node = preset_node(name, [copy.deepcopy(node_at(root, p)) for p in found])
    node["preset"] = name
    ext.apply([{"op": "set", "key": key, "value": replace_at(root, scope, node), "expect": ver}], f"panes: layout {name}")
    ext.notify(f"layout: {name}", "ok")
    return follow(ctx)


@ext.command("panes.kill", "Kill the program in a pane")
def kill(args):
    ctx = context_fields(args, "resource", "kind")
    if 'layout' in ctx and 'path' in ctx:
        target(args)  # Refuse an ambiguous old Stack occurrence before any stop effect.
    # Panels may name the resource they show (agent panels); only a terminal pane's program is killed.
    if ctx.get("kind") != "terminal":
        raise VqroError("no program here", "invalid")
    return ext.vqro.call("resource.kill", {"resource": ctx["resource"]})


@ext.command("panes.show", "Show another resource in a pane (args: picked)")
def show(args):
    picked = required_string(args, "picked")
    ctx = context_fields(args, "view")
    vkey = f"view/{ctx['view']}"
    ext.fresh()
    v = dict(ext.value(vkey) or {})
    if not v:
        raise VqroError("that pane is gone: the view no longer exists", "conflict")
    if v.get("kind") != "terminal":
        raise VqroError("pick a terminal for a terminal pane", "invalid")
    resource, result = terminal_target(ext, picked)
    if resource is None:
        return result
    v["resource"] = resource["id"]
    ext.apply([{"op": "set", "key": vkey, "value": v, "expect": ext.version(vkey)}], "panes: show")


ext.contribute({
    "view/" + CLOSE_CONFIRM: {"kind": "panel", "title": "Close?", "items": []},
    "view/" + MOVE_PICK: {"kind": "panel", "title": "Move pane to tab", "items": []},
    # Right-click menus hold only what the mouse can finish (human feedback batch 5): no item that asks for typing.
    # Rename stays in the command list; typing a tab number stays on the M key.
    # Clients that can zoom say whether the pane is zoomed (`zoomed` in the pane context); others show neither.
    "menu/panes.zoom": {"where": "pane", "label": "Zoom", "command": "client.zoom", "when": {"zoomed": False}, "order": 15},
    "menu/panes.unzoom": {"where": "pane", "label": "Unzoom", "command": "client.zoom", "when": {"zoomed": True}, "order": 15},
    "menu/panes.split-right": {"where": "pane", "label": "Split right (new shell)", "command": "panes.split", "args": {"dir": "right"}, "order": 20},
    "menu/panes.split-down": {"where": "pane", "label": "Split down (new shell)", "command": "panes.split", "args": {"dir": "down"}, "order": 21},
    "menu/panes.make-group": {"where": "pane", "label": "Make tab group here", "command": "panes.make_group", "order": 29},
    # Whole Stack children use their labelled membership actions, not ordinary pane moves.
    "menu/panes.break": {"where": "pane", "label": "Move to a new tab", "command": "panes.break", "when": {"stack_entry_id": None}, "order": 30},
    "menu/panes.move": {"where": "pane", "label": "Move to tab…", "command": "panes.move", "when": {"stack_entry_id": None}, "order": 31},
    "menu/panes.show": {"where": "pane", "label": "Show another resource", "command": "panes.show", "pick": "resource", "when": {"kind": "terminal"}, "order": 35},
    # Close ends what it closes (human feedback batch 6): one item, asking first while something runs. Keeping a
    # program running is the popup's choice; panes.kill stays a command.
    "menu/panes.close": {"where": "pane", "label": "Close", "command": "panes.close", "when": {"stack_entry_id": None}, "order": 40},
    "binding/panes.menu": {"key": "m", "command": "client.menu", "args": {"where": "pane"}, "label": "pane menu"},
    # h/v follow the layout's split names: "h" puts panes side by side, "v" stacks them.
    "binding/panes.split-h": {"key": "h", "command": "panes.split", "args": {"dir": "right"}, "label": "split side by side"},
    "binding/panes.split-v": {"key": "v", "command": "panes.split", "args": {"dir": "down"}, "label": "split stacked"},
    "binding/panes.close": {"key": "x", "command": "panes.close", "label": "close pane (stops its program; asks while it runs)"},
    "binding/panes.zoom": {"key": "z", "command": "client.zoom", "label": "zoom pane (toggle)"},
    "binding/panes.scroll": {"key": "[", "command": "client.scroll", "label": "scroll back and search (terminal)"},
    "binding/panes.last": {"key": ";", "command": "client.focus", "args": {"dir": "last"}, "label": "last pane"},
    "binding/panes.swap-prev": {"key": "{", "command": "panes.swap", "args": {"dir": "prev"}, "label": "swap with previous pane"},
    "binding/panes.swap-next": {"key": "}", "command": "panes.swap", "args": {"dir": "next"}, "label": "swap with next pane"},
    "binding/panes.rotate": {"key": "C-o", "command": "panes.rotate", "args": {"dir": "next"}, "label": "rotate panes"},
    "binding/panes.break": {"key": "b", "command": "panes.break", "label": "break pane out to a tab"},
    "binding/panes.move": {"key": "M", "command": "panes.move", "label": "move pane to tab", "input": "Move pane to tab (1, 2, …)"},
    "binding/panes.layout": {"key": "Space", "command": "panes.layout", "args": {"preset": "next"}, "label": "next pane layout"},
    **{f"binding/panes.resize-{d}": {"key": f"C-{d.capitalize()}", "command": "panes.resize", "args": {"dir": d}, "hidden": d != "left", "repeat": True,
                                     "label": "resize pane (Ctrl-arrows)" if d == "left" else f"resize {d}"} for d in ("left", "right", "up", "down")},
})
ext.run()
