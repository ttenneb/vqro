#!/usr/bin/env python3
"""vqro extension: tabs. New tab with a shell, show a resource or view in a tab, rename and close tabs.

Contributes the tab bar `+`, the tab context menu items, and the `n` prefix key.
"""
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vqro_ext import Extension, VqroError, first_tabs, is_stack, select_occurrence, replace_at, views_in, spawn_shell  # noqa: E402
from vqro_command_args import context_fields, required_string, node_at
from vqro_display import label
from vqro_placement import prepare as prepare_placement, place, failed as placement_failed
from vqro_views import agent_bridge, busy, close_guards, close_targets, confirm_popup, ended, guard_close_ops, stop, terminal_target, title, view_resource, redeclare_view
from tab_stacks import convert, migration_picker, moved_focus, stack_entry, stack_target, walk as layout_nodes
from vqro_empty_tabs import EMPTY_PANEL, EMPTY_VIEW, clear_empty_placeholder, placeholder_tab

ext = Extension("tabs", event_types=["entries", "resource", "resource.removed"])


def focus_view(node, view, occurrence=None):
    selected = select_occurrence(node, view, occurrence)
    if selected:
        activate_path(node, selected['path'])
    return selected


def automatic_title_fields(title, resource):
    # Extension-owned provenance, not a client title rule: explicit Rename removes it, even for the same text.
    return {'tabs_auto_title': resource} if title == 'unknown command' and resource else {}


def show(view, title, view_value=None, args=None, *, auto_resource=None):
    """Activate an existing view by default; explicit placement uses the common extension choice."""
    only_unplaced=(args or {}).get('if_unplaced') is True
    if only_unplaced:
        if 'placement' in args:raise VqroError('if_unplaced cannot combine with explicit placement.','invalid')
        ext.fresh()
    automatic = automatic_title_fields(title, auto_resource)
    if args and 'placement' in args:
        return place(ext, view, title, view_value, args, tab_metadata=automatic)
    context = (args or {}).get('context') or {}
    if not isinstance(context, dict):
        raise VqroError('context must be an object', 'invalid')
    requested = (args or {}).get('occurrence')
    context_occurrence = context.get('occurrence')
    if requested is None and isinstance(context_occurrence, dict) and context_occurrence.get('view') == view:
        requested = context_occurrence
    selected = None
    def attempt():
        nonlocal selected
        preconditions=[]
        if only_unplaced:
            layouts={key:row for key,row in ext.entries.items() if key.startswith('layout/')}
            if any(view in views_in(row['value']) for row in layouts.values()):
                return {'placement':'already placed'}
            preconditions=[{'key':key,'expect':row['version']} for key,row in layouts.items()]
            preconditions.append({'key':'workspace/active','expect':ext.version('workspace/active')})
        ops = []
        selection_only = False
        declared = redeclare_view(ext, view, view_value) if view_value is not None else None
        if declared is not None and ext.value(f"view/{view}") != declared:
            ops.append({"op": "set", "key": f"view/{view}", "value": declared, "expect": ext.version(f"view/{view}")})
        tab = {"title": title, "node": {"view": view}, **automatic}
        mark_ended({"tabs": [tab]})
        lay = ext.context_layout(args)  # the invoking window's layout (or the shared one)
        if requested is not None and context.get('layout') and (lay is None or lay[0] != 'layout/' + context['layout']):
            raise VqroError('the occurrence layout is gone; nothing opened', 'conflict')
        if lay is None:
            if requested is not None:
                raise VqroError('that occurrence layout is gone; nothing opened', 'conflict')
            root = {"tabs": [tab], "active": 0}
            selected = select_occurrence(root, view)
            ops += [
                {"op": "set", "key": "layout/main", "value": root, "expect": ext.version("layout/main")},
                {"op": "set", "key": "workspace/active", "value": {"layout": "main"}, "expect": 0},
            ]
        else:
            key, ver, root = lay
            t = first_tabs(root)
            if focus_view(root, view, requested):
                selection_only = not ops  # No view write, new tab, or other structural/content change.
            elif t is None:
                root = {"tabs": [{"title": "main", "node": root}, tab], "active": 1}
            else:
                append_tab(t, tab)
            selected = select_occurrence(root, view, requested)
            ops.append({"op": "set", "key": key, "value": root, "expect": ver})
        if selection_only:
            return ext.apply(ops, f"tabs: show {view}", durability="deferred")
        if only_unplaced:
            return dict(ext.apply(ops,f'tabs: show unplaced {view}',preconditions=preconditions) or {},placement='opened')
        return ext.apply(ops, f"tabs: show {view}")
    # Navigation only: bounded CAS retries recompute from fresh state, never repeat spawn/input.
    # Three attempts proved too little during concurrent layout churn (soak-4).
    if only_unplaced:
        with ext.cache_lock:result=attempt()
    else:result=ext.retrying(attempt, attempts=8)
    if selected is None:
        return dict(result or {}, view=view)
    return dict(result or {}, view=view, client={'reveal': {'occurrence': selected['occurrence']},
        'focus': {'view': view, 'occurrence': selected['occurrence']}})


@ext.command('tabs.show_unplaced','Show a view only if unplaced, with all observed layout versions fenced and no retry')
def show_unplaced(args):
    return show_cmd(dict(args,if_unplaced=True))


def title_of(r):
    return title(r, ext.resources)


@ext.command("tabs.open", "New tab with a shell (args: argv, cwd, name; cwd defaults to the layout's folder)")
def open_tab(args):
    args = prepare_placement(ext, args, terminal=True)
    spawn = {k: args[k] for k in ("argv", "cwd", "name") if k in args}
    if "cwd" not in spawn and ext.layout_folder(args):
        spawn["cwd"] = ext.layout_folder(args)
    r = spawn_shell(ext.vqro, spawn)["resource"]
    # Name this new tab from what we actually requested when native metadata has not arrived yet.
    # This is naming policy only: never fill in or rewrite the resource's observed argv/name.
    named = dict(r)
    if not isinstance(r.get('argv'), list) and isinstance(spawn.get('argv'), list) and spawn['argv']:
        named['argv'] = spawn['argv']
    if not r.get('name') and spawn.get('name'):
        named['name'] = spawn['name']
    try:
        return dict(show(f"term-{r['id']}", title_of(named), {"kind": "terminal", "resource": r["id"]}, args,
                         auto_resource=r['id']), resource=r['id'])
    except VqroError as error:
        return placement_failed(ext, r['id'], error)


@ext.command("tabs.show", 'Show a resource (args: resource, or picked) or view (args: view, title) in a tab. Example: {"view":"term-r0","context":{"layout":"main"}}', execution={'script': True})
def show_cmd(args):
    rid = args.get("resource") or args.get("picked")  # `picked`: from a client's resource picker
    if rid:
        ext.fresh()
        resource, result = terminal_target(ext, rid)
        if resource is None:
            return result
        rid = resource["id"]
        return show(f"term-{rid}", title_of(resource), {"kind": "terminal", "resource": rid}, args, auto_resource=rid)
    if "view" in args:
        view = required_string(args, "view")
        value = ext.value("view/" + view) or {}  # live-only views need no persisted declaration
        # Explicit view navigation preserves its binding and occurrence. Resource-only requests above
        # still use their ordinary canonical-view policy; never normalize a selected view into a new one.
        return show(view, args.get("title") or value.get('title') or view, None, args)
    raise VqroError("missing resource or view (or picked from a resource chooser)", "invalid")


# Established launchers documented in launch-placement.md; this menu only forwards placement.
# Runtime/account/model selection and execution remain entirely in those launchers.
GROUP_LAUNCHERS = (("tabs.open", "New shell"), ("pi.new", "New Pi agent"),
                   ("codex.new", "New Codex agent"), ("claude-code.new", "New Claude Code agent"),
                   ("terminal-agents.pi", "New Pi terminal agent"),
                   ("terminal-agents.claude", "New Claude terminal agent"))


@ext.command("tabs.new_in_group", "New tab in this group (existing launch actions pinned to this layout/group/version). "
             'Example: {"context":{"layout":"main","layout_version":1,"tab_path":[1]}}')
def new_in_group(args):
    fields = ("layout", "layout_version", "tab_path")
    ctx = context_fields(args, *fields)
    if "_group_source" in args:
        pinned = context_fields({"context": args["_group_source"]}, *fields)
        if any(ctx[field] != pinned[field] for field in fields):
            raise VqroError("group picker changed in another window; select the group again; nothing launched", "conflict")
    ext.fresh()
    prepared = prepare_placement(ext, dict(args, placement={
        "where": "tab", "layout": ctx["layout"], "path": ctx["tab_path"], "expect": ctx["layout_version"]}), terminal=True)
    if "launch" in args:
        command = required_string(args, "launch")
        if command not in dict(GROUP_LAUNCHERS):
            raise VqroError("invalid group launch action", "invalid")
        result = ext.invoke(command, {k: v for k, v in prepared.items()
                                      if k not in ("launch", "_group_source")})
        if isinstance(result, dict) and not result.get("client", {}).get("popup"):
            result.setdefault("client", {})["close"] = True
        return result
    available = {row["name"] for row in ext.vqro.call("command.list")["commands"] if row.get("available")}
    pinned = {field: ctx[field] for field in fields}
    ext.publish("tabs.new-group", {"title": "New tab in this group", "items": [
        {"text": label, "command": "tabs.new_in_group",
         "args": dict(prepared, launch=command, _group_source=pinned)}
        for command, label in GROUP_LAUNCHERS if command in available]})
    return {"client": {"popup": {"view": "tabs.new-group", "width": 48}}}


TAB_CONTEXT = ("layout", "tab_path", "tab_index")


def tab_target(args):
    """The tab a tab command acts on, from its invocation context.

    A missing argument and a stale selection are different mistakes: say which one it is."""
    ctx = context_fields(args, *TAB_CONTEXT)
    key = f"layout/{ctx['layout']}"
    root = copy.deepcopy(ext.value(key))
    if root is None:
        raise VqroError(f"layout {ctx['layout']!r} does not exist", "conflict")
    tabs = node_at(root, ctx["tab_path"])
    if is_stack(tabs):
        raise VqroError("this is a Stack child, not a tab; use the explicitly labelled Stack action", "invalid")
    if not tabs or "tabs" not in tabs:
        raise VqroError("that tab is gone: the layout changed since it was selected", "conflict")
    if not isinstance(ctx["tab_index"], int) or not 0 <= ctx["tab_index"] < len(tabs["tabs"]):
        raise VqroError("that tab is gone: the layout changed since it was selected", "conflict")
    return key, ctx.get("layout_version"), root, tabs, ctx["tab_index"]


def orphan_view_deletes(candidates, layouts):
    """Delete only views this action removed, after checking every resulting layout.

    Unreferenced popup/declaration views not closed by the action are not garbage.
    The layout writes and CAS-guarded deletes are committed in one transaction.
    """
    candidates = set(candidates)
    if not candidates:
        return []
    used = set()
    for key, entry in list(ext.entries.items()):
        if key.startswith("layout/"):
            used.update(views_in(layouts.get(key, entry["value"])))
    return [{"op": "delete", "key": "view/"+view, "expect": ext.version("view/"+view)}
            for view in sorted(candidates-used) if "view/"+view in ext.entries]


class Shell:
    """At most one new shell per command, spawned only when a close would leave no tab.

    The spawn is a backend effect (never repeated by CAS retries); the layout change that shows it
    is one transaction with the close. If that transaction finally fails, the shell keeps running
    unshown and the user is told where it is.
    """
    def __init__(self):
        self.resource = None

    def tab(self, cwd=None):
        """A tab showing the new shell, started in `cwd` (the layout's folder) when it is spawned here."""
        if self.resource is None:
            self.resource = spawn_shell(ext.vqro, {"cwd": cwd} if cwd else {})["resource"]
        title = title_of(self.resource)
        return {"title": title, "node": {"view": self.view()}, **automatic_title_fields(title, self.resource['id'])}

    def view(self):
        return None if self.resource is None else f"term-{self.resource['id']}"

    def ops(self, layouts):
        """Declare the new shell's view if a resulting layout shows it (a retry may no longer need it)."""
        if self.resource is None or not any(self.view() in views_in(root) for root in layouts):
            return []
        key = f"view/{self.view()}"
        return [{"op": "set", "key": key, "value": {"kind": "terminal", "resource": self.resource["id"]}, "expect": ext.version(key)}]

    def orphaned(self, error):
        if self.resource is not None:
            ext.notify(f"New shell {self.resource['id']} started but not shown ({error.kind}); open it from the sidebar", "warn")


CLOSE_CONFIRM = "tabs.close-confirm"


@ext.command("tabs.close", "Close a tab and stop its programs (asks first while something is running; args: keep = "
             'close only, they keep running; closing the last tab opens a new shell). Example: {"keep":true,"context":{"layout":"main","tab_path":[1],"tab_index":0}}',
             execution={'script': True},
             careful='Can stop unshared programs; closing a last tab opens a replacement shell, even with keep:true.',
             description='Select a current tab explicitly. keep:true leaves its programs running. Closing the last tab may open a new shell; do not run an example against real sessions unchanged.',
             args_schema={"type": "object", "description": "Ordinary close request; confirmation/cancellation has extension-owned UI fields.",
                          "properties": {"keep": {"type": "boolean"},
                                         "context": {"type": "object", "required": ["layout", "tab_path", "tab_index"],
                                                     "properties": {"layout": {"type": "string", "minLength": 1, "description": "Observed layout name, not a filesystem path."},
                                                                    "tab_path": {"type": "array", "items": {"type": "integer", "minimum": 0}, "description": "Zero-based index path to the tabs node."},
                                                                    "tab_index": {"type": "integer", "minimum": 0, "description": "Zero-based tab index in that node."}}}},
                          "required": ["context"]},
             examples=[{"description": "Illustrative observed selection; keep programs running.", "args": {"keep": True, "context": {"layout": "main", "tab_path": [1], "tab_index": 0}}}])
def close_tab(args):
    """Close ends what it closes (human feedback batch 6), like panes.close: the tab's programs stop and the tab
    closes. One popup lists everything still running first. Programs another tab still shows, and ended ones, are
    left alone; if one won't stop, nothing closes and the popup says why."""
    if args.get("cancel"):
        return {"client": {"close": True}}
    ext.fresh()
    with ext.cache_lock:
        key, ver, root, tabs, i = tab_target(args)
        observed_version = ext.version(key)
        if ver is not None and observed_version != ver:
            raise VqroError('layout changed; reopen close confirmation; nothing stopped or closed', 'conflict')
        ver = observed_version
        if not 0 <= i < len(tabs["tabs"]):
            raise VqroError("that tab is gone", "conflict")
        closing = views_in(tabs["tabs"][i]["node"])
        targets = close_targets(ext, closing, args)
        guards = close_guards(ext, closing)
    guarded = dict(args, _close_targets=targets)
    others = [v for k, e in ext.entries.items() if k.startswith("layout/") for v in views_in(e["value"])]
    for v in closing:
        if v in others:
            others.remove(v)
    still = {view_resource(ext, v) for v in others}
    ending = [] if args.get("keep") else list(dict.fromkeys(
        rid for rid in targets['resources']
        if rid not in still and not agent_bridge(ext, rid) and not ended(ext.resources.get(rid))))
    name = tabs["tabs"][i].get("title") or "tab"
    replacement = len(tabs['tabs']) == 1
    programs = ', '.join(ending[:16]) + (f', … ({len(ending)} programs total)' if len(ending) > 16 else '')
    impact = f'tabs.close: would remove tab "{label(name, 64)}"; ' + ('stop ' + programs if ending else 'keep programs running')
    if replacement:
        impact += '; open a replacement shell'
        alternative = 'Cancel keeps this tab and its programs; closing this last tab opens a replacement shell.'
        next_text, next_argv = 'keep this tab; use its menu for explicit replacement-shell confirmation', ['vqro', 'help', 'tabs.close']
    else:
        alternative = 'Cancel keeps this tab; Keep running closes only the tab, without stopping its programs.'
        next_text = 'keep its programs running instead (keep:true)'
        next_argv = ['vqro', 'run', 'tabs.close', json.dumps({'keep': True,
            'context': dict(args.get('context') or {}, layout_version=ver)}, ensure_ascii=False)]
    script = ext.script_mode()
    reasons = [why for why in (busy(ext, rid) for rid in ending) if why] if not args.get('stop') else []
    # Preserve main's chooser-free script behavior, including an idle last-tab replacement,
    # keep:true and an explicit stop:true. Refuse only where main would ask before stopping.
    if script and reasons:
        ext.refuse(impact + '; nothing stopped or closed.', next_text, argv=next_argv, impact=impact)
    confirm = dict(title_=f"Close tab \"{name}\"?", command="tabs.close",
                   args={'_close_targets': targets, 'context': dict(args.get('context') or {}, layout_version=ver)},
                   impact=impact, alternative=alternative,
                   stop_label=("Close and stop it" if len(ending) == 1 else "Close and stop them") if ending else None,
                   keep_label=("Keep programs running, close tab and open replacement shell" if replacement else
                               "Keep it running, close the tab" if len(ending) == 1 else "Keep them running, close the tab"))
    if not script and (ending or replacement) and not (args.get("stop") or args.get("keep")):
        return confirm_popup(ext, CLOSE_CONFIRM, reasons=reasons, **confirm)
    for rid in ending:
        try:
            stop(ext, rid)
        except VqroError as error:
            return confirm_popup(ext, CLOSE_CONFIRM, reasons=[], problem=f"Couldn't stop {rid}: {error}", **confirm)
    shell = Shell()  # shared by retries: one new shell at most
    try:
        return remove_tab(args, key, ver, root, tabs, i, shell, guards) if not ending else close_after_stop(guarded, closing, shell, guards)
    except VqroError as error:
        shell.orphaned(error)  # only says something when a new shell was started but not shown
        raise


def close_after_stop(args, closing, shell, guards):
    # Stopping changes the layout too, later (this extension marks a tab ended once the exit is seen), so close the
    # tab in the layout as it is now, as long as the same tab is still there; a write that lands between reading
    # and closing is retried on the newer layout.
    def attempt():
        ctx = dict(args.get("context") or {})
        ctx["layout_version"] = ext.version(f"layout/{ctx.get('layout')}")
        key, ver, root, tabs, i = tab_target(dict(args, context=ctx))
        if not 0 <= i < len(tabs["tabs"]) or views_in(tabs["tabs"][i]["node"]) != closing:
            raise VqroError("stopped its programs, but the tab moved meanwhile; close it again", "invalid")
        close_targets(ext, closing, args, after_stop=True)
        return remove_tab(args, key, ver, root, tabs, i, shell, guards)
    ext.fresh()
    return ext.retrying(attempt)


def remove_tab(args, key, ver, root, tabs, i, shell, guards):
    removed = views_in(tabs["tabs"].pop(i)["node"])
    if not tabs["tabs"]:
        if ver is not None and ext.version(key) != ver:
            raise VqroError("the layout changed meanwhile; nothing closed, try again", "conflict")  # before spawning
        tabs["tabs"], tabs["active"] = [shell.tab(ext.layout_folder(args))], 0  # replace the last tab, as `tabs.open` would
    else:
        a = tabs.get("active", 0)
        tabs["active"] = min(a - 1 if a >= i and a > 0 else a, len(tabs["tabs"]) - 1)
    ops = shell.ops([root]) + [{"op": "set", "key": key, "value": root, "expect": ver}]
    ops += orphan_view_deletes(removed, {key: root})
    result = ext.apply(guard_close_ops(ops, guards), "tabs: close")
    client = {"focus": {"view": f"term-{shell.resource['id']}"}} if shell.resource is not None else {}
    if args.get("stop") or args.get("keep"):
        client["close"] = True  # from the popup
    return dict(result or {}, client=client) if client else result

@ext.command("tabs.rename", "Rename a tab (args: text)", input="Tab name")
def rename_tab(args):
    key, ver, root, tabs, i = tab_target(args)
    text = (args.get("text") or "").strip()
    if not text:
        raise VqroError("empty name", "invalid")
    tabs["tabs"][i]["title"] = text
    tabs["tabs"][i].pop('tabs_auto_title', None)
    ext.apply([{"op": "set", "key": key, "value": root, "expect": ver}], "tabs: rename")


@ext.command("tabs.move", "Move a tab (args: to = left | right | <n> counting from 1; a tab drag gives its drop place)")
def move_tab(args):
    key, ver, root, tabs, i = tab_target(args)
    group = tabs["tabs"]
    if not 0 <= i < len(group):
        raise VqroError("that tab is gone", "conflict")
    ctx = args.get("context") or {}
    to = args.get("to", args.get("text"))
    if to is None and isinstance(ctx.get("drop_index"), int):  # the generic mouse.drag gesture (core-protocol.md)
        to = ctx["drop_index"] + 1
    if to in ("left", "right"):
        j = i - 1 if to == "left" else i + 1
        if not 0 <= j < len(group):
            return None  # already at that end: nothing to do
    else:
        try:
            j = int(str(to).strip()) - 1
        except ValueError:
            raise VqroError("move the tab left, right or to a number from 1", "invalid") from None
        if not 0 <= j < len(group):
            raise VqroError(f"there are {len(group)} tabs; pick 1 to {len(group)}", "invalid")
    if j == i:
        return None
    active = group[min(tabs.get("active", 0), len(group) - 1)]
    group.insert(j, group.pop(i))
    tabs["active"] = next(n for n, tab in enumerate(group) if tab is active)  # the shown tab stays shown
    ext.apply([{"op": "set", "key": key, "value": root, "expect": ver}], "tabs: move")


MOVE_WORKSPACE = "tabs.move-workspace"
# An intentional empty group is distinct from initial Scratch: workspaces must not auto-spawn into it
# after the move, which would also change the source layout version and prevent one-step Undo.
@ext.command("tabs.placeholder", "Prepare the tabs-owned empty-group placeholder (no shell, focus or selection)")
def prepare_placeholder(args):
    def attempt():
        ext.fresh()
        value = ext.value("view/" + EMPTY_VIEW)
        expected = dict(EMPTY_PANEL, owner=ext.name)
        if value is None:
            ext.apply([{"op": "set", "key": "view/" + EMPTY_VIEW, "value": expected,
                        "expect": 0}], "tabs: empty placeholder")
        elif value != expected:
            raise VqroError("empty-tabs placeholder was changed; nothing overwritten", "conflict")
        return {"tab": placeholder_tab()}
    return ext.retrying(attempt)


def append_tab(tabs, tab):
    """An intentional empty-group placeholder is not user content; the next tab replaces it."""
    clear_empty_placeholder(ext, tabs, owner=ext.name)
    tabs["tabs"].append(tab)
    tabs["active"] = len(tabs["tabs"]) - 1


def activate_path(root, path):
    """Show an explicitly targeted nested tab group, without changing selection within the moved tree."""
    node = root
    for index in path:
        if "tabs" in node:
            node["active"] = index
            node = node["tabs"][index]["node"]
        else:
            node = node["children"][index]


@ext.command("tabs.move_to_workspace", "Move a complete tab to another workspace/layout (args: destination = existing layout name; "
             "destination_version, destination_path optional; group = true moves its whole tab group; no destination: choose). "
             'Example: {"destination":"other","context":{"layout":"main","tab_path":[1],"tab_index":0}}')
def move_to_workspace(args):
    return move_between(args)


def group_paths(node, path=None, crumbs=None, *, include_stacks=False):
    """Original-tree paths; Stacks are explicit move choices, never implicit tab groups."""
    path, crumbs = path or [], crumbs or []
    if "tabs" in node:
        stack = is_stack(node)
        if include_stacks or not stack:
            yield path, crumbs
        for index, tab in enumerate(node["tabs"]):
            kind = "Child" if stack else "Tab"
            yield from group_paths(tab["node"], path + [index], crumbs + [f"{kind} {index + 1}: {tab.get('title') or kind}"],
                                   include_stacks=include_stacks)
    for index, child in enumerate(node.get("children", [])):
        yield from group_paths(child, path + [index], crumbs + [f"Pane {index + 1}"], include_stacks=include_stacks)


def path_to(node, target, path=None):
    """Find the same object after removal has shifted indices; never re-resolve an old path."""
    path = path or []
    if node is target:
        return path
    children = [tab["node"] for tab in node.get("tabs", [])] if "tabs" in node else node.get("children", [])
    for index, child in enumerate(children):
        found = path_to(child, target, path + [index])
        if found is not None:
            return found
    return None


def selected_view(node):
    """Deterministic focus when a tab-menu context has no focused pane: first visible leaf."""
    if "view" in node:
        return node["view"]
    tabs = node.get("tabs", [])
    if tabs:
        return selected_view(tabs[min(node.get("active", 0), len(tabs) - 1)]["node"])
    return next((view for child in node.get("children", []) if (view := selected_view(child))), None)


@ext.command("tabs.move_to_group", "Move tab to group… (args: destination, destination_version, destination_path; "
             "group=true moves the entire group; no destination: choose; stale selections are never retried). "
             'Example: {"destination":"main","destination_version":1,"destination_path":[1],'
             '"context":{"layout":"main","layout_version":1,"tab_path":[],"tab_index":0,"view":"one"}}')
def move_to_group(args):
    context_fields(args, *TAB_CONTEXT, "layout_version")
    if "destination" in args and "destination_version" not in args:
        raise VqroError("missing destination_version", "invalid")
    try:
        return move_between(args, strict=True)
    except VqroError as error:
        if error.kind == "conflict":
            raise VqroError(f"{error}; select again; nothing moved", "conflict") from error
        raise  # Unknown/durability outcomes never justify claiming no move or replaying it.


@ext.command("tabs.convert_to_stack", "Convert this tab group to Stack (one transaction; Undo restores the exact group). "
             'Example: {"context":{"layout":"main","layout_version":1,"tab_path":[]}}')
def convert_to_stack(args):
    return convert(ext, args, to_stack=True)


@ext.command("tabs.convert_to_tabs", "Convert this Stack to tabs (keeps sizes, IDs and profiles; one Undo). "
             'Example: {"context":{"layout":"main","layout_version":1,"stack_path":[],"stack_id":"helpers"}}')
def convert_to_tabs(args):
    return convert(ext, args, to_stack=False)


@ext.command("tabs.migrate_to_stack", "Convert one existing tab group to Stack… (choose explicitly; no automatic migration; Undo restores it)")
def migrate_to_stack(args):
    return migration_picker(ext, group_paths)


@ext.command("tabs.move_stack_child", "Move Stack child to Stack or tab group… (same group picker; entire subtree; one Undo). "
             "Requires context layout/layout_version/stack_path/stack_id/stack_entry_id; destination versions are never retried.")
def move_stack_child(args):
    if "destination" in args and "destination_version" not in args:
        raise VqroError("missing destination_version", "invalid")
    if args.get("group"):
        raise VqroError("Move Stack child does not move the entire container", "invalid")
    return move_between(args, strict=True, stack_source=True)


def move_between(args, *, strict=False, stack_source=False):
    """One durable multi-key CAS transaction, including recovery if the source group is emptied.

    No program/view is stopped, spawned, deleted or rebound. Stay in the source window; the destination
    selects the moved tab. Version hints fence the initial selection; a CAS retry accepts only the same
    source tab at the same path/index, recomputing both layouts from the refreshed cache.
    Easy-group moves instead fence both complete versions and never retry any absolute path.
    """
    source_fields = (("layout", "stack_path", "stack_id", "stack_entry_id") if stack_source else TAB_CONTEXT)
    ctx = context_fields(args, *source_fields)
    if "_move_source" in args:
        pinned = context_fields({"context": args["_move_source"]}, *source_fields, "layout_version")
        if any(ctx.get(field) != pinned[field] for field in (*source_fields, "layout_version")):
            raise VqroError("source picker changed in another window; reopen it; nothing moved", "conflict")
    if "group" in args and type(args["group"]) is not bool:
        raise VqroError("invalid group: expected true or false", "invalid")
    if "destination_version" in args and (type(args["destination_version"]) is not int or args["destination_version"] < 0):
        raise VqroError("invalid destination_version: expected a non-negative integer", "invalid")
    if "destination_path" in args and (not isinstance(args["destination_path"], list) or
                                       any(type(i) is not int or i < 0 for i in args["destination_path"])):
        raise VqroError("invalid destination_path: expected a list of non-negative indices", "invalid")
    if "destination_stack_id" in args:
        stack_id = required_string(args, "destination_stack_id")
        if len(stack_id.encode("utf-8")) > 128:
            raise VqroError("invalid destination_stack_id", "invalid")
    destination = required_string(args, "destination") if "destination" in args else None
    same_layout = destination == ctx["layout"]
    if same_layout and not strict:
        raise VqroError("source and destination are the same layout; use tabs.move to reorder; nothing moved", "invalid")
    if same_layout and "destination_path" not in args:
        raise VqroError("missing destination_path for a same-layout move", "invalid")
    ext.fresh()
    with ext.cache_lock:
        key, version_hint, root, tabs, index = stack_target(ext, args, child=True) if stack_source else tab_target(args)
        source_path = ctx["stack_path" if stack_source else "tab_path"]
        if version_hint is not None and version_hint != ext.version(key):
            raise VqroError("source layout changed since selection; select the tab again; nothing moved", "conflict")
        moving_group = args.get("group", False)
        selected = copy.deepcopy(tabs if moving_group else tabs["tabs"][index])
        # Picker rows carry a complete original context, not the context of a later popup/palette.
        context = dict(ctx, layout_version=ext.version(key))
        pinned_source = {field: context[field] for field in (*source_fields, "layout_version")}
        destinations = [(k[len("layout/"):], e["version"], copy.deepcopy(e["value"]) if strict else None)
                        for k, e in ext.entries.items()
                        if destination is None and k.startswith("layout/") and (strict or k != key)]
        moved_path = source_path + ([] if moving_group else [index])
        if same_layout and (args["destination_path"] == source_path or
                            args["destination_path"][:len(moved_path)] == moved_path):
            raise VqroError("cannot move a tab/group into itself or a descendant", "conflict")
        if destination is not None:
            destination_key = "layout/" + destination
            if ext.value(destination_key) is None:
                raise VqroError(f"destination layout {destination!r} does not exist; open that workspace first; nothing moved", "conflict")
            if "destination_version" in args and args["destination_version"] != ext.version(destination_key):
                raise VqroError("destination layout changed since selection; choose it again; nothing moved", "conflict")
            destination_group = copy.deepcopy(node_at(ext.value(destination_key), args["destination_path"])) if "destination_path" in args else None
            if "destination_path" in args and (not destination_group or "tabs" not in destination_group):
                raise VqroError("destination tab group is gone or moved; select it again; nothing moved", "conflict")
            if is_stack(destination_group):
                if not strict or args.get("destination_stack_id") != destination_group["id"]:
                    raise VqroError("destination is a Stack, not a tab group; choose its labelled Stack destination; nothing moved", "conflict")
            elif "destination_stack_id" in args:
                raise VqroError("destination Stack is gone or moved; choose it again; nothing moved", "conflict")
    if destination is None:
        items = []
        for name, version, tree in sorted(destinations):
            title = ext.layout_settings(name).get("title") or name
            choices = list(group_paths(tree, include_stacks=True)) if strict else []
            for path, crumbs in choices or [(None, [])]:
                kind = "Stack: " + node_at(tree, path).get("title", "Stack") if path is not None and node_at(tree, path).get("presentation") == "stack" else "Tab group"
                label = " / ".join([f"{title}  ({name})"] + crumbs + ([kind] if path is not None else []))
                current = name == ctx["layout"] and path == source_path
                descendant = name == ctx["layout"] and path is not None and path[:len(moved_path)] == moved_path
                if current or descendant:
                    items.append({"text": label + (" (current group)" if current else " (inside moving tab/group)"),
                                  "disabled": True, "style": "dim"})
                else:
                    command = "tabs.move_stack_child" if stack_source else "tabs.move_to_group" if strict else "tabs.move_to_workspace"
                    target_args = {k: v for k, v in args.items() if k != "destination_stack_id"}
                    if path is not None and is_stack(node_at(tree, path)):
                        target_args["destination_stack_id"] = node_at(tree, path)["id"]
                    items.append({"text": label, "command": command,
                                  "args": dict(target_args, context=context, _move_source=pinned_source,
                                               destination=name, destination_version=version, close=True,
                                               **({"destination_path": path} if path is not None else {}))})
        # Content is shared across windows: fence its source against the popup's actual invocation
        # context, and keep group/tab modes separate. Never trust row.args.context to survive a client.
        picker = ("tabs.move-stack-child" if stack_source else "tabs.move-group" if strict else MOVE_WORKSPACE) + ("-group" if moving_group else "")
        ext.publish(picker, {"title": "Move Stack child to Stack or tab group" if stack_source else ("Move tab group to group" if moving_group else "Move tab to group") if strict else
                             ("Move tab group to workspace" if moving_group else "Move tab to workspace"),
                             "items": items or [{"text": "No other layouts. Open another workspace first.", "style": "dim"}]})
        return {"client": {"popup": {"view": picker, "width": 64}}}

    focus_reply = None

    def attempt():
        nonlocal focus_reply
        # Capture values AND versions under one cache lock. Never stamp an old tree with a new version.
        with ext.cache_lock:
            source = copy.deepcopy(ext.value(key))
            source_version = ext.version(key)
            dest = source if same_layout else copy.deepcopy(ext.value(destination_key))
            dest_version = ext.version(destination_key)
        if strict and (source_version != context["layout_version"] or dest_version != args["destination_version"]):
            raise VqroError("source or destination layout changed since selection", "conflict")
        source_tabs = node_at(source, source_path) if source is not None else None
        current = source_tabs if moving_group else ((source_tabs or {}).get("tabs") or [])[index:index + 1]
        expected = selected if moving_group else [selected]
        if not source_tabs or "tabs" not in source_tabs or (is_stack(source_tabs) and not stack_source) or current != expected:
            raise VqroError("source tab changed or moved; select it again; nothing moved", "conflict")
        if dest is None:
            raise VqroError(f"destination layout {destination!r} does not exist; nothing moved", "conflict")
        if "destination_path" in args:
            destination_tabs = node_at(dest, args["destination_path"])
            if destination_tabs != destination_group:
                raise VqroError("destination tab group changed or moved; select it again; nothing moved", "conflict")
        else:
            destination_tabs = first_tabs(dest)
            if destination_tabs is None:
                dest = {"tabs": [{"title": "main", "node": dest}], "active": 0}
                destination_tabs = dest
        moved = {"title": "tabs", "node": copy.deepcopy(selected)} if moving_group else source_tabs["tabs"].pop(index)
        if destination_tabs.get("presentation") == "stack":
            stack_entry(moved, destination_tabs["tabs"])
        needs_recovery = moving_group or not source_tabs["tabs"]
        if needs_recovery:
            replacement = {"tabs": [placeholder_tab()], "active": 0}
            source = replace_at(source, source_path, replacement)
        else:
            active = source_tabs.get("active", 0)
            source_tabs["active"] = min(active - 1 if active >= index and active > 0 else active, len(source_tabs["tabs"]) - 1)
        append_tab(destination_tabs, moved)
        # Both references were resolved in the original tree. Locate that object only after removal;
        # a source tab before the destination may have shifted every following path component.
        activate_path(dest, path_to(dest, destination_tabs))
        ops = [{"op": "set", "key": key, "value": source, "expect": source_version}]
        if not same_layout:
            ops.append({"op": "set", "key": destination_key, "value": dest, "expect": dest_version})
        if same_layout:
            moved_node = selected if moving_group else selected["node"]
            focus = ctx.get("view") or (None if stack_source else selected_view(moved_node))
            if focus:
                focus_reply = moved_focus(root, moved_path, dest, path_to(dest, moved["node"]),
                                          focus, ctx.get("occurrence"))
        return ext.apply(ops, "tabs: move to workspace")

    try:
        result = attempt() if strict else ext.retrying(attempt, attempts=3)
    except VqroError as error:
        if error.kind == "conflict":
            raise VqroError(f"Move conflicted ({error}); nothing moved; select the tab and destination again", "conflict") from error
        raise  # Unknown/durability outcomes are NOT proof of no move and must never be replayed.
    client = {"close": True} if args.get("close") else {}
    if focus_reply:
        client["reveal"] = {"occurrence": focus_reply["occurrence"]}
        client["focus"] = focus_reply
    return dict(result or {}, client=client) if client else result


def prune_ended(node, shell, cwd=None):
    """Close wholly ended tabs, preserving mixed tabs. A group left with no tab gets a new shell tab
    (started in `cwd`, the layout's folder)."""
    if node.get("presentation") == "stack":
        return  # Stack retention/archive is explicit policy, not legacy tab garbage collection.
    for child in node.get("children", []):
        prune_ended(child, shell, cwd)
    tabs = node.get("tabs", [])
    for tab in tabs:
        prune_ended(tab["node"], shell, cwd)
    if not tabs or is_stack(node):
        return  # Stack membership/archive is not tab cleanup; never spawn to fill it.
    active = tabs[min(node.get("active", 0), len(tabs)-1)]
    def dead(tab):
        if any(n.get("presentation") == "stack" for n in layout_nodes(tab["node"])):
            return False  # Do not implicitly discard an entire Stack through its enclosing tab.
        resources = [view_resource(ext, view) for view in views_in(tab["node"])]
        return bool(resources) and all(rid and ended(ext.resources.get(rid)) for rid in resources)
    kept = [tab for tab in tabs if not dead(tab)] or [shell.tab(cwd)]
    node["tabs"] = kept
    node["active"] = next((i for i, tab in enumerate(kept) if tab is active), 0)


@ext.command("tabs.close_ended", "Close ended/gone resource tabs (programs are never killed; a closed last tab becomes a new shell)")
def close_ended(args):
    shell = Shell()  # shared by retries and layouts: one new shell at most, reused if it is needed again
    def attempt():
        ext.fresh()
        ops, removed, layouts = [], set(), {}
        for key, entry in list(ext.entries.items()):
            if key.startswith("layout/"):
                root = copy.deepcopy(entry["value"])
                prune_ended(root, shell, ext.layout_settings(key[len("layout/"):]).get("cwd"))
                if root != entry["value"]:
                    ops.append({"op": "set", "key": key, "value": root, "expect": entry["version"]})
                    removed.update(set(views_in(entry["value"]))-set(views_in(root)))
                    layouts[key] = root
        ops = shell.ops(layouts.values()) + ops + orphan_view_deletes(removed, layouts)
        result = ext.apply(ops, "tabs: close ended") if ops else {}
        if shell.resource is not None and not any(shell.view() in views_in(root) for root in layouts.values()):
            shell.orphaned(VqroError("no longer needed after a concurrent change", "conflict"))
        return result
    try:
        return ext.retrying(attempt)
    except VqroError as error:
        shell.orphaned(error)
        raise


LEGACY_SUFFIXES = (" [gone]", " [ended]")  # what tab titles carried before the `state` hint; stripped on sight


def mark_ended(node):
    """Tabs whose programs all ended get `state: "ended"` (or `"gone"` when one was removed), which clients draw
    dim (core-protocol.md "Tab bar"); the title stays the user's. Live again: the hint goes."""
    for child in node.get("children", []):
        mark_ended(child)
    for tab in node.get("tabs", []):
        mark_ended(tab["node"])
        if is_stack(node):
            continue  # Runtime status belongs to live view facts, not Stack layout history.
        ids = [view_resource(ext, view) for view in views_in(tab["node"])]
        state = None
        if ids and all(rid and ended(ext.resources.get(rid)) for rid in ids):
            state = "gone" if any(rid not in ext.resources for rid in ids) else "ended"
        if state:
            tab["state"] = state
        else:
            tab.pop("state", None)
        text = tab.get("title", "")
        for old in LEGACY_SUFFIXES:
            if text.endswith(old):
                tab["title"] = text[:-len(old)]
                break
        automatic = tab.get('tabs_auto_title')
        if automatic:
            if tab.get('title') != 'unknown command':
                tab.pop('tabs_auto_title', None)
            elif automatic in ids:
                resource = ext.resources.get(automatic) or {}
                if isinstance(resource.get('argv'), list):
                    tab['title'] = title_of(resource)
                    tab.pop('tabs_auto_title', None)


resource_states = {}


@ext.on_event
def resource_state(kind, event):
    if kind not in ("resource", "resource.removed", "missed", "entries"):
        return
    rid = event.get("id")
    if kind == 'entries':
        # Native facts may precede the transaction that first shows their placeholder. Reconcile on that
        # actual layout/view publication too; never wait for another resource update or a timer.
        if not any(change.get('key', '').startswith(('layout/', 'view/')) for change in event.get('changes', [])):
            return
    elif kind == "resource":
        resource = ext.resources.get(rid) or {}
        argv = resource.get('argv')
        state = (ended(ext.resources.get(rid)), resource.get('name'), tuple(argv) if isinstance(argv, list) else None)
        if rid in resource_states and resource_states[rid] == state:
            return  # High-frequency working/progress facts never scan or write layouts.
        resource_states[rid] = state
    elif kind == "resource.removed":
        resource_states.pop(rid, None)
    else:
        resource_states.clear()
        resource_states.update((rid, (ended(r), r.get('name'), tuple(r['argv']) if isinstance(r.get('argv'), list) else None))
                               for rid, r in ext.resources.items())
    def attempt():
        ops = []
        for key, entry in list(ext.entries.items()):
            if key.startswith("layout/"):
                root = copy.deepcopy(entry["value"])
                mark_ended(root)
                if root != entry["value"]:
                    ops.append({"op": "set", "key": key, "value": root, "expect": entry["version"]})
        if ops:
            ext.apply(ops, "tabs: mark ended/gone")
    ext.retrying(attempt)


# Tab bar look: the shared setting doc/settings/tabs (core-protocol.md "Tab bar"); every client reads it with a
# fallback. Missing means subscript numbers after the name, in chips.
TAB_SETTING = "doc/settings/tabs"
NUMBERS = [("subscript", "Subscript ₁"), ("superscript", "Superscript ¹"), ("plain", "Plain 1"), ("none", "None")]
POSITIONS = [("after", "After the name"), ("before", "Before the name")]


def settings_panel():
    current = ext.value(TAB_SETTING) if isinstance(ext.value(TAB_SETTING), dict) else {}
    numbers = current.get("numbers") if current.get("numbers") in dict(NUMBERS) else "subscript"
    position = current.get("position") if current.get("position") in dict(POSITIONS) else "after"
    chips = current.get("chips") if isinstance(current.get("chips"), bool) else True
    program = current.get("program_titles") if isinstance(current.get("program_titles"), bool) else True
    marks = current.get("marks") is True
    return {"title": "Tabs", "requires": ["select"], "items": [
        {"type": "select", "text": "Number style", "value": numbers, "description": "the small number before each tab's name",
         "options": [{"label": label, "value": value} for value, label in NUMBERS], "command": "tabs.set", "args": {"field": "numbers"}},
        {"type": "select", "text": "Number position", "value": position, "description": "Liaison₁ (after) or ₁ Liaison (before)",
         "options": [{"label": label, "value": value} for value, label in POSITIONS], "command": "tabs.set", "args": {"field": "position"}},
        {"type": "select", "text": "Chips", "value": chips, "description": "padded tabs with a gap (off: the flat 1:name bar)",
         "options": [{"label": "On", "value": True}, {"label": "Off", "value": False}], "command": "tabs.set", "args": {"field": "chips"}},
        {"type": "select", "text": "Program titles", "value": program,
         "description": "a tab still named after its command (zsh) shows the program's own title; renamed tabs keep their names",
         "options": [{"label": "On", "value": True}, {"label": "Off", "value": False}], "command": "tabs.set", "args": {"field": "program_titles"}},
        {"type": "select", "text": "Marks on other tabs", "value": marks,
         "description": "⚠ an agent waits for you, ✗/✓ one failed or finished, • a program's title changed since you looked",
         "options": [{"label": "On", "value": True}, {"label": "Off", "value": False}], "command": "tabs.set", "args": {"field": "marks"}}]}


@ext.command("tabs.settings", "Tab bar settings (number style and position, chips, program titles, marks)")
def tab_settings(args):
    ext.publish("tabs-settings", settings_panel())
    return {"client": {"popup": {"view": "tabs-settings", "width": 64}}}


@ext.command("tabs.set", "Set a tab bar option (args: field numbers|position|chips|program_titles|marks, value)")
def tab_set(args):
    field, value = args.get("field"), args.get("value")
    if not ((field == "numbers" and value in dict(NUMBERS)) or (field == "position" and value in dict(POSITIONS))
            or (field in ("chips", "program_titles", "marks") and isinstance(value, bool))):
        raise VqroError("choose numbers subscript|superscript|plain|none, position after|before, chips, program_titles or marks true|false", "invalid")
    def attempt():
        current = ext.value(TAB_SETTING)
        value_now = dict(current if isinstance(current, dict) else {}, **{field: value})
        ext.apply([{"op": "set", "key": TAB_SETTING, "value": value_now, "expect": ext.version(TAB_SETTING)}], "tabs: bar " + field)
    ext.retrying(attempt)
    ext.publish("tabs-settings", settings_panel())


ext.contribute({
    "view/" + CLOSE_CONFIRM: {"kind": "panel", "title": "Close?", "items": []},
    **{"view/" + base + suffix: {"kind": "panel", "title": "Move tabs", "items": []}
       for base in (MOVE_WORKSPACE, "tabs.move-group", "tabs.move-stack-child") for suffix in ("", "-group")},
    "view/tabs-settings": {"kind": "panel", "title": "Tabs", "items": []},
    "view/" + EMPTY_VIEW: EMPTY_PANEL,
    "view/tabs.migrate-stack": {"kind": "panel", "title": "Convert one tab group to Stack", "items": []},
    "view/tabs.new-group": {"kind": "panel", "title": "New tab in this group", "items": [
        {"text": "No live launch actions available. Select a tab group and try again.", "style": "dim"}]},
    # An icon alone: the label stays empty so a set's `add` glyph replaces the `+`.
    "menu/tabs.new": {"where": "tabbar", "label": "", "icon": {"name": "add", "text": "+"}, "command": "tabs.new_in_group", "order": 0},
    # Right-click menus hold only what the mouse can finish (human feedback batch 5): renaming stays on the r key.
    # Close ends what it closes (batch 6): its programs stop, after a popup while something runs.
    "menu/tabs.close": {"where": "tab", "label": "Close tab", "command": "tabs.close", "order": 10},
    # The tab bar keeps only "+"; other actions live in menus and the command list.
    "menu/tabs.close-ended": {"where": "tab", "label": "Close ended tabs", "command": "tabs.close_ended", "order": 30},
    "menu/tabs.move-left": {"where": "tab", "label": "Move tab left", "command": "tabs.move", "args": {"to": "left"}, "order": 15},
    "menu/tabs.move-right": {"where": "tab", "label": "Move tab right", "command": "tabs.move", "args": {"to": "right"}, "order": 16},
    "menu/tabs.move-workspace": {"where": "tab", "label": "Move tab to workspace…", "command": "tabs.move_to_workspace", "order": 17},
    "menu/tabs.move-group": {"where": "tab", "label": "Move tab to group…", "command": "tabs.move_to_group", "order": 18},
    "menu/tabs.new-in-group": {"where": "tab", "label": "New tab in this group", "command": "tabs.new_in_group", "order": 19},
    "menu/tabs.to-stack": {"where": "tab", "label": "Convert this group to Stack", "command": "tabs.convert_to_stack", "order": 21},
    "menu/tabs.stack-to-tabs": {"where": "stack", "label": "Convert this Stack to tabs", "command": "tabs.convert_to_tabs", "order": 21},
    "menu/tabs.move-stack-child": {"where": "stack_child", "label": "Move child to Stack or tab group…", "command": "tabs.move_stack_child", "order": 18},
    "binding/tabs.new": {"key": "n", "command": "tabs.open", "label": "new shell in a tab"},
    "binding/tabs.rename": {"key": "r", "command": "tabs.rename", "label": "rename tab", "input": "Tab name", "prefill": {"context": "tab_title"}},
    "binding/tabs.move-left": {"key": "<", "command": "tabs.move", "args": {"to": "left"}, "label": "move tab left"},
    "binding/tabs.move-right": {"key": ">", "command": "tabs.move", "args": {"to": "right"}, "label": "move tab right"},
    "binding/tabs.move-to": {"key": ".", "command": "tabs.move", "label": "move tab to number", "input": "Move tab to (1, 2, …)"},
})
resource_state("missed", {})
ext.run()
