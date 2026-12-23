#!/usr/bin/env python3
"""vqro extension: workspaces. Folders you add by hand: git repos (with their worktrees) or plain folders.

Owns the list (`doc/workspaces/list`) and the git facts. It publishes them as live data under the name
`workspaces` (`{"data": [...]}`) for any extension to draw; the sidebar turns them into a tree. Git is
read on changes and on a slow timer, never continuously.

Add workspace uses one prompt for a folder path or a new folder name. Bare names go under the Project
folder in Settings → Workspaces (`doc/settings/workspaces.project_dir`), defaulting to ~/Projects when
that folder exists, otherwise home. Paths expand ~ and are shown resolved in Settings. Existing folders
are added unchanged; a missing folder is created with one mkdir only when its parent exists. Creation
errors name the path and reason and leave the workspace list unchanged; no parents are created.

Each workspace (and each worktree) has its own tabs: its own layout, `layout/ws-<id>`, where `<id>` comes
from the folder's real path, so the same folder always finds the same layout. Opening a workspace shows its
layout in the window you opened it from (the reply's `{"client": {"layout"}}`; other windows keep theirs)
and makes it the shared default where new windows open (`workspace/active`), creating it with one shell in
the folder the first time. The
layout's settings (`doc/layout/<name>` = {cwd, title}) say which folder it starts in; tabs, panes and the
Pi launcher read that, never this extension. Terminals not in any workspace stay in the `main` layout.
Removing a workspace removes only layouts no remaining entry owns, never its terminals: they keep
running and stay reachable from the sidebar and the resource chooser. Removing multiple owned layouts
asks first; script confirmation must carry the observed scope guard. only_this:true unregisters
just the listing, retaining all layouts/views/programs. Explicit interaction controls choose script refusals
or interactive confirmations; neither layout context nor a rendering-client label changes that choice.
"""
import copy
import hashlib
import json
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vqro_ext import Extension, VqroError, first_tabs, is_stack, views_in, spawn_shell  # noqa: E402
from vqro_command_args import required_string
from vqro_views import title  # noqa: E402
from vqro_process import background_kwargs  # noqa: E402
from vqro_scratch import CLAIM, FirstShell, clear_moot_claim, empty as scratch_empty, new_shell_hint, shell_tree, unconfirmed_notice

ext = Extension("workspaces", event_types=["entries", "provider"])  # no resource events: not used here
LIST = "doc/workspaces/list"
MAIN = "main"
PREFS = "doc/settings/workspaces"
bootstrap_lock = threading.Lock()
decorate_pending = [False]
REFRESH_SECS = 20
lock = threading.Lock()
last_data = [[]]  # what scan() last published (this extension doesn't receive its own live data)


def git(path, *args):
    """Read-only git output, or None on failure; observations never take optional index locks."""
    try:
        # status may refresh the index; a timeout under disk stalls must not leave index.lock behind.
        r = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, timeout=10,
                           env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"), **background_kwargs())
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def worktrees(repo):
    out = git(repo, "worktree", "list", "--porcelain")
    if out is None:
        return []
    wts, cur = [], {}
    for line in out.splitlines() + [""]:
        if not line:
            if cur:
                wts.append(cur)
            cur = {}
        elif line.startswith("worktree "):
            cur["path"] = line[9:]
        elif line.startswith("branch "):
            cur["branch"] = line[7:].replace("refs/heads/", "")
        elif line == "detached":
            cur["branch"] = "(detached)"
        elif line == "bare":
            cur["bare"] = True
    for w in wts:
        if not w.get("bare"):
            status = git(w["path"], "status", "--porcelain")
            w["dirty"] = len(status.splitlines()) if status is not None else None
    return wts


def ahead_of(wt, branch):
    """{ahead: n}: commits in the worktree not on the repo's own branch (empty when unknown)."""
    if not branch or branch == "(detached)":
        return {}
    out = git(wt["path"], "rev-list", "--count", f"{branch}..HEAD")
    return {"ahead": int(out)} if out is not None and out.strip().isdigit() else {}


def membership_snapshot():
    """One coherent list/version observation; later cache events cannot restamp this plan."""
    with ext.cache_lock:
        entry = ext.entries.get(LIST)
        value = (entry or {}).get("value") or {}
        return copy.deepcopy(value.get("items", [])), entry["version"] if entry else 0


def entries():
    return membership_snapshot()[0]


def norm(path):
    return os.path.abspath(os.path.expanduser(path))


def layout_name(path):
    """The layout of the workspace at `path`: stable for the folder, the same for every caller."""
    return "ws-" + hashlib.sha256(os.path.realpath(norm(path)).encode()).hexdigest()[:12]


def folder_title(path):
    return os.path.basename(norm(path).rstrip("/" + os.sep)) or norm(path)


def workspace_tree(data):
    """One presentation row per real checkout, without changing saved membership/removal authority.

    Git's common directory identifies a repository even through linked checkouts or path aliases.
    Prefer its primary checkout as parent when saved; otherwise use the first real path in sorted order.
    Both sidebar publication and the switcher use this projection; last_data stays the raw saved list.
    """
    groups = {}
    for item in data:
        identity = item.get("repo") or ("folder", os.path.realpath(item["path"]))
        groups.setdefault(identity, []).append(item)
    result = []
    for group in groups.values():
        saved = {}
        for item in sorted(group, key=lambda w: (os.path.realpath(w["path"]), w["path"])):
            saved.setdefault(os.path.realpath(item["path"]), item)
        primary = os.path.realpath(group[0].get("primary") or group[0]["path"])
        owner = saved.get(primary) or saved[min(saved)]
        row = copy.deepcopy(owner)
        owner_path = os.path.realpath(owner["path"])
        children = {}
        for item in [owner, *group]:
            for child in item.get("worktrees", []):
                path = os.path.realpath(child["path"])
                if path != owner_path:
                    children.setdefault(path, copy.deepcopy(child))
        for path, item in saved.items():
            if path != owner_path:
                child = children.setdefault(path, {})
                child.update({k: copy.deepcopy(v) for k, v in item.items() if k not in ("worktrees", "repo", "primary")})
                child["open"] = True
        if owner.get("git"):
            row["worktrees"] = list(children.values())
        result.append(row)
    return result


def scan():
    with lock:
        data = []
        for e in entries():
            path = os.path.expanduser(e["path"])
            item = {"path": path, "name": e.get("name") or os.path.basename(path.rstrip("/" + os.sep)) or path}
            if not os.path.isdir(path):
                item["missing"] = True
            elif os.path.realpath((git(path, "rev-parse", "--show-toplevel") or "").strip() or "/nonexistent") == os.path.realpath(path):
                # Only a repo's own root counts as a repo; a folder inside one stays a plain folder.
                item["git"] = True
                top = path
                wts = worktrees(top)
                common = (git(top, "rev-parse", "--git-common-dir") or "").strip()
                if common:
                    item["repo"] = os.path.realpath(os.path.join(top, common))
                if wts:
                    item["primary"] = os.path.realpath(wts[0]["path"])
                main = next((w for w in wts if os.path.realpath(w["path"]) == os.path.realpath(top)), None)
                item["path"] = top
                item["branch"] = (main or {}).get("branch")
                item["dirty"] = (main or {}).get("dirty")
                item["worktrees"] = [dict(w, layout=layout_name(w["path"]), **ahead_of(w, item["branch"]))
                                     for w in wts if w is not main and not w.get("bare")]
            # The layout this workspace's tabs live in (it may not exist until first opened).
            item["layout"] = layout_name(item["path"])
            data.append(item)
        last_data[0] = data
        ext.publish("workspaces", {"data": workspace_tree(data), "at": time.time()})


@ext.on_event
def on_event(t, d):
    if t == "missed" or t == "entries" and any(c["key"] == LIST for c in d["changes"]):
        threading.Thread(target=scan, daemon=True).start()
    if t in ("provider", "missed") or t == "entries" and any(c["key"] in (PREFS, "layout/main") for c in d["changes"]):
        # Do not perform effects on the SDK listener: it must keep caches moving, and layout-only
        # CAS retries after an observed spawn must not be reduced to a deferred listener replay.
        threading.Thread(target=refresh_startup, daemon=True).start()
    if t == "entries" and any(c["key"] in ("view/sidebar", "layout/main") for c in d["changes"]):
        decorate_scratch()


def save(items, note, extra=(), *, expect):
    # Required: every caller must bind its plan to the membership snapshot that produced it.
    if type(expect) is not int or expect < 0:
        raise TypeError("expect must be the workspace list snapshot version")
    ext.apply([{"op": "set", "key": LIST, "value": {"items": items}, "expect": expect}, *extra], note)


# -- layouts --------------------------------------------------------------------------------------

def select(name):
    """Ops that make `name` the shared default: the workspace last switched to, where new windows open
    (and what clients without per-window workspaces show). Only if it isn't already."""
    if (ext.value("workspace/active") or {}).get("layout") == name:
        return []
    return [{"op": "set", "key": "workspace/active", "value": {"layout": name}, "expect": ext.version("workspace/active")}]


def shown_in_window(result, name):
    """Ask the invoking window to show layout `name` (other windows keep theirs)."""
    return dict(result or {}, client=dict((result or {}).get("client") or {}, layout=name))


def has_tabs(node):
    return first_tabs(node) is not None


def is_panel(view):
    return (ext.value(f"view/{view}") or {}).get("kind") == "panel"


def frame(node, tabs):
    """The active layout's panels around its tabs (a sidebar, say), holding `tabs` where its tabs were.

    Only panels carry over: terminals and other views beside the tabs stay in their own layout. Without
    a tabs node to replace, the new layout is just `tabs`."""
    if node is None or "tabs" in node or not has_tabs(node):
        return tabs
    kids, sizes, placed = [], [], False
    for i, child in enumerate(node.get("children", [])):
        if not placed and has_tabs(child):
            kept, placed = frame(child, tabs), True
        elif views_in(child) and all(is_panel(v) for v in views_in(child)) and not any(is_stack(n) for n in walk(child)):
            kept = copy.deepcopy(child)
        else:
            continue
        kids.append(kept)
        if "sizes" in node and i < len(node["sizes"]):
            sizes.append(node["sizes"][i])
    if len(kids) == 1:
        return kids[0]
    out = {"split": node["split"], "children": kids}
    if len(sizes) == len(kids):
        out["sizes"] = sizes
    if node.get("resize"):
        out["resize"] = copy.deepcopy(node["resize"])
    return out


def create(name, cwd, label, resource, args=None):
    """Ops for a new layout `name` with one tab showing `resource`, started in `cwd`, and selected."""
    view = f"term-{resource['id']}"
    active = ext.context_layout(args)  # the invoking window's layout lends its panels (the sidebar)
    tabs = {"tabs": [{"title": title(resource, {}), "node": {"view": view}}], "active": 0}
    ops = [] if ext.value(f"view/{view}") else [{"op": "set", "key": f"view/{view}", "value": {"kind": "terminal", "resource": resource["id"]}}]
    root = frame(active[2] if active else None, tabs)
    fixed_sidebar(root)
    ops += [{"op": "set", "key": f"layout/{name}", "value": root, "expect": 0}]
    settings = {k: v for k, v in (("cwd", cwd), ("title", label)) if v}
    if settings and ext.value(f"doc/layout/{name}") != settings:
        ops.append({"op": "set", "key": f"doc/layout/{name}", "value": settings, "expect": ext.version(f"doc/layout/{name}")})
    return ops + select(name)


def add_tab(name, resource):
    """Ops that add a tab showing `resource` to the existing layout `name` (a concurrent creator won)."""
    view = f"term-{resource['id']}"
    root = copy.deepcopy(ext.value(f"layout/{name}"))
    tabs = first_tabs(root)
    ops = [] if ext.value(f"view/{view}") else [{"op": "set", "key": f"view/{view}", "value": {"kind": "terminal", "resource": resource["id"]}}]
    if tabs is None:
        root = {"tabs": [{"title": "main", "node": root}], "active": 0}
        tabs = root
    tabs["tabs"].append({"title": title(resource, {}), "node": {"view": view}})
    tabs["active"] = len(tabs["tabs"]) - 1
    return ops + [{"op": "set", "key": f"layout/{name}", "value": root, "expect": ext.version(f"layout/{name}")}] + select(name)


def walk(node):
    yield node
    for c in node.get("children", []):
        yield from walk(c)
    for t in node.get("tabs", []):
        yield from walk(t["node"])


def open_layout(name, cwd, label, args=None, first_shell=None):
    """Show layout `name` in the invoking window and make it the shared default, creating it with one shell
    (in `cwd`) if missing. Returns (result, created).

    The shell is spawned at most once; only the layout write is retried (compare-and-set), recomputed
    from fresh state, never a second spawn."""
    if ext.value(f"layout/{name}") is not None and first_shell is None:
        def switch():
            if ext.value(f"layout/{name}") is None:
                raise VqroError("that workspace's layout was removed meanwhile", "conflict")
            ops = select(name)
            return ext.apply(ops, f"workspaces: switch to {label}") if ops else {}
        return shown_in_window(ext.retrying(switch, attempts=8), name), False
    spawn = {"cwd": cwd} if cwd else {}
    resource = first_shell.spawn(spawn) if first_shell is not None else spawn_shell(ext.vqro, spawn)["resource"]
    placement_attempted = [False]

    def attempt():
        if first_shell is not None:
            if placement_attempted[0]:  # retrying() refreshed the cache after a placement conflict
                if not scratch_empty(ext):
                    return first_shell.stop_unplaced(resource)
                first_shell.layout_version = ext.version(f"layout/{name}")
            placement_attempted[0] = True
        if ext.value(f"layout/{name}") is None:
            ops = create(name, cwd, label, resource, args)
        elif first_shell is not None:
            view = f"term-{resource['id']}"
            root = shell_tree(ext, ext.value(f"layout/{name}"), {"title": title(resource, {}), "node": {"view": view}})
            ops = [{"op": "set", "key": f"view/{view}", "value": {"kind": "terminal", "resource": resource["id"]}},
                   {"op": "set", "key": f"layout/{name}", "value": root, "expect": ext.version(f"layout/{name}")}] + select(name)
        else:
            ops = add_tab(name, resource)
        if first_shell is not None:
            # Fence the exact empty layout we decided to populate, not a later user's layout.
            for op in ops:
                if op["key"] == f"layout/{name}":
                    op["expect"] = first_shell.layout_version
            ops += first_shell.finish_ops()
        return ext.apply(ops, f"workspaces: open {label}")
    return shown_in_window(ext.retrying(attempt, attempts=8), name), True


# -- empty Scratch startup policy -----------------------------------------------------------------

startup_notice = [""]


def startup_prefs():
    prefs = ext.value(PREFS)
    return prefs if isinstance(prefs, dict) else {}


def open_when_empty():
    return startup_prefs().get("open_shell_when_empty", True) is not False


def project_dir():
    configured = startup_prefs().get("project_dir")
    if isinstance(configured, str) and configured.strip():
        return norm(configured)
    projects = os.path.expanduser("~/Projects")
    return norm(projects if os.path.isdir(projects) else "~")


def publish_settings():
    path = project_dir()
    ext.publish("settings.page.workspaces", {"title": "Workspaces", "items": [
        {"text": "Project folder", "detail": path, "command": "workspaces.project_dir",
         "input": "Project folder path", "prefill": path},
        {"type": "toggle", "text": "Open a shell in an empty Scratch", "checked": open_when_empty(),
         "detail": startup_notice[0] or "Also applies when the core starts without a UI",
         "command": "workspaces.startup", "args": {"value": not open_when_empty()}}]})


def fixed_sidebar(root):
    """Sidebar policy on newly created frames; never borrow a stale per-layout ratio/width."""
    if root.get("split") == "h" and root.get("children") and root["children"][0].get("view") == "sidebar":
        width = (ext.value("doc/settings/sidebar") or {}).get("width", 30)
        if type(width) is not int or not 1 <= width <= 65535:
            width = 30
        sizes = root.get("sizes") or [1] * len(root["children"])
        root["sizes"] = [{"cells": width}] + sizes[1:]
        root["resize"] = {"command": "sidebar.resize"}
    return root


def decorate_scratch():
    if not decorate_pending[0] or ext.value("view/sidebar") is None:
        return
    def attempt():
        with ext.cache_lock:
            root = copy.deepcopy(ext.value("layout/main"))
            version = ext.version("layout/main")
        if root is None or scratch_empty(ext):
            return
        if "sidebar" not in views_in(root):
            ext.apply([{"op": "set", "key": "layout/main", "value": fixed_sidebar({"split": "h", "children": [
                {"view": "sidebar"}, root], "sizes": [1, 1]}), "expect": version}], "Scratch: initial sidebar")
        decorate_pending[0] = False
    ext.retrying(attempt, attempts=8)


def refresh_startup():
    bootstrap()
    publish_settings()


def bootstrap():
    # Queue availability behind an in-flight attempt rather than dropping the only ready event.
    # Centrally owned by this extension, not once per client. Never override a selected workspace.
    bootstrap_lock.acquire()
    try:
        ext.fresh()
        if not scratch_empty(ext):
            clear_moot_claim(ext)
            startup_notice[0] = unconfirmed_notice(ext) if ext.value(CLAIM) is not None else ""
            if startup_notice[0]:
                ext.notify(startup_notice[0], "warn")
            return
        if ext.value(CLAIM) is not None:
            startup_notice[0] = unconfirmed_notice(ext)
            ext.notify(startup_notice[0], "warn")
            return
        selected = (ext.value("workspace/active") or {}).get("layout")
        if not open_when_empty() or selected not in (None, MAIN) and ext.value(f"layout/{selected}") is not None:
            decorate_pending[0] = False
            return
        try:
            with FirstShell(ext) as first:
                if first is None:
                    startup_notice[0] = unconfirmed_notice(ext) if ext.value(CLAIM) is not None else ""
                    return
                result, _ = open_layout(MAIN, None, "Scratch", first_shell=first)
                if result.get("automatic_cancelled"):
                    decorate_pending[0] = False
                    startup_notice[0] = ""
                    return
            decorate_pending[0] = True  # only our successfully placed shell gets the initial sidebar
            startup_notice[0] = ""
            ext.fresh()
            decorate_scratch()
        except VqroError as error:
            decorate_pending[0] = False
            startup_notice[0] = f"No Scratch shell opened: {error}; {new_shell_hint(ext)}"
            ext.notify(startup_notice[0], "warn")
    finally:
        bootstrap_lock.release()


@ext.command("workspaces.startup", "Set whether empty Scratch starts with a shell (args: value)")
def set_startup(args):
    if not isinstance(args.get("value"), bool):
        raise VqroError("value must be true or false", "invalid")
    def attempt():
        prefs = dict(startup_prefs(), open_shell_when_empty=args["value"])
        return ext.apply([{"op": "set", "key": PREFS, "value": prefs, "expect": ext.version(PREFS)}], "workspaces: startup preference")
    result = ext.retrying(attempt, attempts=8)
    ext.fresh()
    bootstrap()
    publish_settings()
    return result


# -- commands -------------------------------------------------------------------------------------

@ext.command("workspaces.project_dir", "Set the project folder for new workspace names (args: text = path)", input="Project folder path")
def set_project_dir(args):
    raw = (args.get("text") or "").strip()
    if not raw:
        raise VqroError("give a project folder path", "invalid")
    path = norm(raw)
    def attempt():
        prefs = dict(startup_prefs(), project_dir=path)
        return ext.apply([{"op": "set", "key": PREFS, "value": prefs, "expect": ext.version(PREFS)}], "workspaces: project folder")
    result = ext.retrying(attempt, attempts=8)
    ext.fresh()
    publish_settings()
    return result


def refuse_add(path, impact):
    ext.refuse(impact, 'open the existing folder (switches focus; creates a shell if its tabs are missing)',
               argv=['vqro', 'run', 'workspaces.open', json.dumps({'path': path})],
               kind='conflict', impact=impact, confirm_args=None)


def refuse_listed_worktree(path, items):
    for item in items:
        if layout_name(path) in owned_layouts(item["path"]) and os.path.realpath(item["path"]) != os.path.realpath(path):
            name = folder_title(item["path"])
            impact = f"already listed as a worktree of {name} — nothing added"
            refuse_add(path, impact)


@ext.command("workspaces.add", 'Add a workspace folder, creating one level if missing; refuses paths already listed as a repo worktree: open them from there (args: text or path). Example: {"path":"./project"}',
             input="Folder path, or a new folder name", execution={'script': True},
             description='Add a folder; listed repositories already include their Git worktrees.',
             args_schema={'type':'object','properties':{'path':{'type':'string'},'text':{'type':'string'}},
                          'anyOf':[{'required':['path']},{'required':['text']}]},
             examples=[{'args':{'path':'./project'}}],
             careful='Creates one missing directory level; already listed Git worktrees are refused.')
def add(args):
    raw = (args.get("text") or args.get("path") or "").strip()
    if not raw:
        raise VqroError("give a folder path", "invalid")
    # A listed folder may have been deleted on disk. Refuse it before any filesystem effect,
    # including when our cache has not yet seen the previous add's entries event.
    ext.fresh()
    bare = not raw.startswith("~") and not any(sep in raw for sep in ("/", os.sep, os.altsep) if sep)
    path = norm(os.path.join(project_dir(), raw) if bare else raw)
    listed, _ = membership_snapshot()
    if any(os.path.realpath(item["path"]) == os.path.realpath(path) for item in listed):
        refuse_add(path, 'already added')
    refuse_listed_worktree(path, listed)
    created = False
    if not os.path.isdir(path):
        try:
            os.mkdir(path)
        except OSError as error:
            raise VqroError(f"cannot create {path}: {error.strerror or error}", "invalid") from error
        created = True

    def attempt():
        # From the cache, which may not have seen a write that just happened (two adds in a row): a conflict
        # reloads it and tries again, so the list is never written without an entry it already has.
        items, version = membership_snapshot()
        if any(os.path.realpath(i["path"]) == os.path.realpath(path) for i in items):
            return False
        refuse_listed_worktree(path, items)
        items.append({"path": path})
        save(items, "workspaces: add", expect=version)
        return True
    try:
        if not ext.retrying(attempt):
            refuse_add(path, 'already added')
    except VqroError as error:
        if created:
            # mkdir already happened before the list write; a later refusal is not clean rejection.
            # RPC data may be any JSON value; do not reinterpret opaque arrays/scalars as mappings.
            data = dict(error.data) if isinstance(error.data, dict) else {'original_error_data': error.data}
            data.update(outcome='indeterminate', created_directory=path,
                        next={'text': 'inspect the original delivery; do not resend.'})
            raise VqroError(f'workspace listing was not confirmed ({error}); directory creation was observed at {path}',
                            error.kind, data=data, wire_error=error.wire_error) from error
        raise
    if not ext.script_mode():
        ext.notify(f"created {path}" if created else f"added {os.path.basename(path)}", "ok")


def owned_layouts(path):
    """An entry owns its checkout plus listed worktrees; git facts are read now, not from the timer."""
    names = {layout_name(path)}
    top = (git(path, "rev-parse", "--show-toplevel") or "").strip()
    if top and os.path.realpath(top) == os.path.realpath(path):
        names.update(layout_name(w["path"]) for w in worktrees(path) if not w.get("bare"))
    return names


REMOVE_CONFIRM = "workspaces.remove-confirm"


@ext.command("workspaces.remove", "Remove a workspace and only unshared layouts (args: path, only_this:true to unregister only; scope-fenced confirm:true for worktree layout removal; files and running programs untouched)",
             execution={'script': True},
             description='Remove a listing and only unshared tabs; only_this retains every layout, view and program.',
             args_schema={'type':'object','properties':{'path':{'type':'string'},'only_this':{'type':'boolean'},
                          'confirm':{'type':'boolean'},'_remove_guard':{'type':'object'}},'required':['path']},
             examples=[{'args':{'path':'./project','only_this':True}}],
             careful='Ordinary removal may drop unshared tabs; programs keep running. only_this unregisters just the listing.')
def remove(args):
    if args.get("cancel"):
        return {"client": {"close": True}}
    path = norm(required_string(args, "path"))
    if "confirm" in args and not isinstance(args["confirm"], bool):
        raise VqroError("confirm must be true or false", "invalid")
    if 'only_this' in args and not isinstance(args['only_this'], bool):
        raise VqroError('only_this must be true or false', 'invalid')

    def attempt():
        ext.fresh()
        listed, version = membership_snapshot()
        if not any(norm(i["path"]) == path for i in listed):
            raise VqroError("workspace is not listed", "not_found")
        items = [i for i in listed if norm(i["path"]) != path]
        kept_names = set().union(*(owned_layouts(i["path"]) for i in items))
        names = owned_layouts(path) - kept_names
        active = (ext.value("workspace/active") or {}).get("layout")
        doomed = sorted(n for n in names if ext.value(f"layout/{n}") is not None)
        extra = []
        if active in doomed:
            if ext.value(f"layout/{MAIN}") is None:
                doomed.remove(active)  # nowhere to go: it stays, listed with the other layouts
            else:
                extra += select(MAIN)
        guard = {LIST: version, **{f"layout/{n}": ext.version(f"layout/{n}") for n in doomed}}
        observed = args.get("_remove_guard")
        if isinstance(observed, dict) and observed.get(LIST) != version:
            impact = "the workspace list changed; nothing removed"
            raise VqroError(f"{impact} — next: try again", "conflict",
                            data={"impact": impact, "next": "try again", "confirm_args": None})
        if observed is not None and observed != guard:
            raise VqroError("workspace layouts changed; reopen removal confirmation", "conflict")
        confirmed = args.get('confirm') and (not ext.script_mode() or args.get('_remove_guard') is not None)
        if not args.get('only_this') and any(n != layout_name(path) for n in doomed) and not confirmed:
            tabs = sum(len(node.get("tabs", [])) for n in doomed for node in walk(ext.value(f"layout/{n}")))
            count = sum(n != layout_name(path) for n in doomed)
            impact = f"would also remove the tabs of {count} worktrees ({tabs} tabs total); programs keep running"
            common = {"path": path, "_remove_guard": guard}
            confirm_args = dict(common, confirm=True)
            alternative = dict(common, only_this=True)
            if ext.script_mode():
                ext.refuse(impact + '; nothing removed.', 'unregister only this listing; retain all layouts, views and programs',
                           argv=['vqro','run','workspaces.remove',json.dumps(alternative)], kind='conflict',
                           impact=impact, confirm_args=confirm_args)
            ext.publish(REMOVE_CONFIRM, {"title": f"Remove {folder_title(path)}?", "items": [
                {"type": "text", "text": impact, "style": "warn"},
                {"type": "text", "text": "Cancel changes nothing; Unregister only keeps all tabs and programs."},
                {"id": "workspace-remove-cancel", "text": "Cancel", "command": "workspaces.remove", "args": dict(common, cancel=True)},
                {"text": "Unregister only", "command": "workspaces.remove", "args": alternative},
                {"text": "Remove", "style": "error", "command": "workspaces.remove", "args": confirm_args}]})
            return {"client": {"popup": {"view": REMOVE_CONFIRM, "width": 64, "reveal": "workspace-remove-cancel"}}}
        if args.get('only_this'):
            doomed, extra = [], []  # Reuse the owned-target observation/guard; never delete a layout or switch focus.
        # Their terminal views go too unless another layout shows them; the programs keep running.
        kept = set()
        for key, entry in list(ext.entries.items()):
            if key.startswith("layout/") and key[len("layout/"):] not in doomed:
                kept.update(views_in(entry["value"]))
        gone = set()
        for n in doomed:
            gone.update(views_in(ext.value(f"layout/{n}")))
            extra.append({"op": "delete", "key": f"layout/{n}", "expect": ext.version(f"layout/{n}")})
            if ext.value(f"doc/layout/{n}") is not None:
                extra.append({"op": "delete", "key": f"doc/layout/{n}", "expect": ext.version(f"doc/layout/{n}")})
        extra += [{"op": "delete", "key": f"view/{v}", "expect": ext.version(f"view/{v}")}
                  for v in sorted(gone - kept) if ext.value(f"view/{v}") is not None and not is_panel(v)]
        save(items, "workspaces: remove", extra, expect=version)
        return {"client": {"close": True}}
    return ext.retrying(attempt)


@ext.command("workspaces.open", 'Switch to a workspace folder, creating tabs with a shell there (args: path). Example: {"path":"./project"}',
             execution={'script': True}, description='Switch focus to a workspace folder.',
             args_schema={'type':'object','properties':{'path':{'type':'string'}},'required':['path']},
             examples=[{'args':{'path':'./project'}}],
             careful='Changes focus; may open a shell when materializing missing tabs.')
def open_workspace(args):
    path = norm(required_string(args, "path"))
    if not os.path.isdir(path):
        raise VqroError(f"not a folder: {path}", "invalid")
    result, _ = open_layout(layout_name(path), path, folder_title(path), args)
    return result


@ext.command("workspaces.shell", "Open a new shell tab in a workspace, switching to it (args: path)")
def shell(args):
    path = norm(required_string(args, "path"))
    if not os.path.isdir(path):
        raise VqroError(f"not a folder: {path}", "invalid")
    name = layout_name(path)
    result, created = open_layout(name, path, folder_title(path), args)
    # The new tab goes to that workspace, wherever the command came from.
    return result if created else shown_in_window(ext.invoke("tabs.open", {"cwd": path, "context": {"layout": name}}), name)


@ext.command("workspaces.main", "Switch to the main tabs (terminals not in a workspace)")
def main_layout(args):
    result, _ = open_layout(MAIN, None, None, args)
    return result


def switcher():
    """The `workspaces.switch` popup: main, then every workspace and worktree. Each window marks the one it
    shows itself (`current_when`): this content is shared."""
    data = workspace_tree(last_data[0])

    def row(text, command, name, args=None, depth=0):
        out = {"id": f"switch:{name}", "text": ("  " * depth) + text, "command": command, "args": args or {},
               "current_when": {"layout": name}}
        if ext.value(f"layout/{name}") is None:
            out["detail"] = "new"
        return out
    items = [row("main", "workspaces.main", MAIN)]
    for w in data:
        items.append(row(w["name"], "workspaces.open", w["layout"], {"path": w["path"]}))
        for t in w.get("worktrees", []):
            child = row(t.get("name") or os.path.basename(t["path"].rstrip("/" + os.sep)), "workspaces.open", t["layout"], {"path": t["path"]}, 1)
            if t.get("open"):
                child["badges"] = [{"text": "open", "style": "dim"}]
                child["menu"] = [{"label": "Remove from workspaces", "command": "workspaces.remove", "args": {"path": t["path"]}}]
            items.append(child)
    items.append({"type": "separator"})
    items.append({"text": "Add workspace…", "command": "workspaces.add", "input": "Folder path, or a new folder name"})
    return {"title": "Switch workspace", "items": items}


@ext.command("workspaces.switch", 'Choose a workspace to switch to (opens a popup). Example: {}',
             description='Open the workspace picker without changing the current selection. Choose a row explicitly to switch.',
             args_schema={"type": "object", "description": "No arguments required; UI context may also be supplied."},
             examples=[{"description": "Open the workspace picker.", "args": {}}])
def switch_cmd(args):
    ext.publish("workspaces.switch", switcher())
    return {"client": {"popup": {"view": "workspaces.switch", "width": 52}}}


@ext.command("workspaces.worktree", "New git worktree (args: repo, text = branch)", input="Branch name (JSON: repo, text)")
def new_worktree(args):
    repo, branch = args.get("repo"), (args.get("text") or "").strip()
    if not repo or not branch:
        raise VqroError("needs a repo and a branch name", "invalid")
    dest = os.path.join(os.path.dirname(repo.rstrip("/" + os.sep)), f"{os.path.basename(repo.rstrip('/' + os.sep))}-{branch.replace('/', '-')}")
    exists = git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}") is not None
    cmd = ["git", "-C", repo, "worktree", "add", dest] + ([branch] if exists else ["-b", branch])
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, **background_kwargs())
    if r.returncode != 0:
        ext.notify(f"worktree failed: {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else r.returncode}", "error")
        raise VqroError(r.stderr.strip() or "git worktree add failed", "backend")
    scan()
    ext.notify(f"worktree {branch} at {dest}", "ok")


@ext.command("workspaces.refresh", "Re-read git state for all workspaces")
def refresh(args):
    scan()


def timer():
    while True:
        time.sleep(REFRESH_SECS)
        try:
            scan()
        except Exception as e:  # keep the timer alive
            ext.log("scan failed:", e)


ext.contribute({
    "view/" + REMOVE_CONFIRM: {"kind": "panel", "title": "Remove workspace?", "items": []},
    "view/workspaces.switch": {"kind": "panel", "title": "Switch workspace", "items": [{"type": "text", "text": "No live content available; inspect extension status."}]},
    "binding/workspaces.switch": {"key": "w", "command": "workspaces.switch", "label": "switch workspace"},
    # Each window names the workspace it shows (its layout's title), from its own context.
    "menu/workspaces.current": {"where": "status", "label": "", "label_context": "layout_title",
                                "icon": {"name": "folder", "text": "▫"}, "command": "workspaces.switch", "order": 1},
})
scan()
bootstrap()
publish_settings()
threading.Thread(target=timer, daemon=True).start()
ext.run()
