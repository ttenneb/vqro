"""Resource-kind navigation policy shared by workspace extensions (not core)."""
import time

from vqro_ext import VqroError, views_in
from vqro_display import label


WORKTREES_DEFAULT = {"limit": 10, "changed_only": False, "hide_detached": False}


def listed_worktrees(workspace, prefs, *, limited=True, expanded=False):
    """Sidebar's existing filter/cut policy, also used for entry-change fact scopes."""
    rows = [row for row in workspace.get("worktrees", [])
            if row.get("open") or (not (prefs["hide_detached"] and row.get("branch") == "(detached)")
            and not (prefs["changed_only"] and not (row.get("dirty") or row.get("ahead"))))]
    limit = prefs["limit"]
    if limited and type(limit) is int and limit > 0 and not expanded and len(rows) > limit:
        opened = [row for row in rows if row.get("open")]
        ordinary = [row for row in rows if not row.get("open")]
        changed = [row for row in ordinary if row.get("dirty") or row.get("ahead")]
        ordinary = changed + [row for row in ordinary if not (row.get("dirty") or row.get("ahead"))]
        kept = opened + ordinary[:max(0, limit - len(opened))]
        return kept, len(rows) - len(kept)
    return rows, 0


def redeclare_view(ext, view, declaration):
    """A same-resource writer replaces its fields, not another extension's metadata.

    Different renderer/resource bindings start from the new declaration, never
    inheriting occurrence annotations or opaque binding versions by view ID.
    """
    previous = ext.value('view/' + view)
    if (isinstance(previous, dict) and isinstance(declaration, dict)
            and declaration.get('resource') is not None and previous.get('resource') == declaration['resource']
            and previous.get('kind') == declaration.get('kind')):
        return dict(previous, **declaration)
    return declaration


def ended(resource):
    return resource is None or resource.get("state") in ("finished", "gone", "ended", "closed")


def resource_identity(resource, entries, epoch):
    """Nonsecret observation guard for an explicitly selected resource, not execution authority."""
    resource = resource if isinstance(resource, dict) else {}
    data = resource.get('data') if isinstance(resource.get('data'), dict) else {}
    agent = data.get('agent') if isinstance(data.get('agent'), dict) else {}
    native = agent.get('session') if isinstance(agent.get('session'), dict) else {}
    host = agent.get('host') if isinstance(agent.get('host'), dict) else {}
    execution_host = {key: host.get(key) for key in ('resource', 'id', 'provider', 'instance', 'incarnation', 'kind', 'owns_lifecycle')}
    if resource.get('kind') == 'terminal':
        entry = entries.get('doc/agents/terminals/' + str(resource.get('id'))) or {}
        value = entry.get('value') if isinstance(entry.get('value'), dict) else {}
        native = value.get('session') if isinstance(value.get('session'), dict) else {}
    return {'resource': resource.get('id'), 'kind': resource.get('kind'), 'provider': resource.get('provider'),
            'host': resource.get('host'), 'instance': resource.get('instance'), 'incarnation': resource.get('incarnation'),
            'backend_ref': resource.get('backend_ref'), 'execution_host': execution_host,
            'core_epoch': epoch, 'epoch': agent.get('epoch'), 'session': native.get('id')}


def title(resource, resources):
    rid = resource.get("id")
    agent = next((r for r in resources.values() if r.get("kind") == "agent" and r.get("host") == rid), None)
    if agent:
        return label(agent.get("name") or "Agent") + " " + agent["id"] + " bridge"
    argv = resource.get("argv")
    command = (argv[0] if argv else "default shell") if isinstance(argv, list) else "unknown command"
    return label(resource.get("name") or command.split("/")[-1])


def terminal_target(ext, rid):
    """Return only an actual terminal; agents route to their UI when it is on.

    Do not turn a failed/uncertain agents.show into a different layout effect.
    The escape hatch is only for an unavailable command, never for arbitrary errors.
    """
    resource = ext.resources.get(rid)
    if resource is None:
        raise VqroError("resource is gone", "not_found")
    if resource.get("kind") == "agent":
        try:
            return None, ext.invoke("agents.show", {"resource": rid})
        except VqroError as error:
            if error.kind not in ("unavailable", "not_found"):
                raise
        resource = ext.resources.get(resource.get("host"))
        if not resource or resource.get("kind") != "terminal":
            raise VqroError("agent UI is off and no bridge terminal is available", "unavailable")
    if resource.get("kind") != "terminal":
        raise VqroError("no view for resource kind " + str(resource.get("kind")), "unsupported")
    return resource, None


def view_resource(ext, view):
    value = ext.value("view/" + view) or {}
    if value.get("kind") == "terminal":
        return value.get("resource")
    if value.get('kind') == 'panel' and (value.get('owner') == 'agents' or value.get('agent_binding') is True):
        return None if value.get('publication_paused') is True else value.get('resource')
    # Native fallback panels have no agents-owned binding. Use the runtime's explicit
    # published view association, never a resource id inferred from the view name.
    if value.get('kind') == 'panel' and isinstance(value.get('bridge'), dict):
        matches = [r['id'] for r in ext.resources.values() if r.get('kind') == 'agent'
                   and view in (r.get('data') or {}).get('views', [])]
        return matches[0] if len(matches) == 1 else None
    return None


def unknown_since(ext, resource):
    """Local "HH:MM" when the resource's provider disconnected (core registry `since`), else None.

    Only a disconnected provider gives a time: that is when vqro stopped knowing the resource's state.
    """
    provider = ext.providers.get(resource.get("provider")) or {}
    since = provider.get("since")
    if provider.get("connected") is False and isinstance(since, (int, float)) and since > 0:
        return time.strftime("%H:%M", time.localtime(since / 1000))
    return None


# ---- closing ends what it closes (human feedback batch 6) ---------------------------------------------------------

# Plain shells close without asking: vqro can't see what runs inside one (no backend reports a foreground process),
# and asking on every shell would add a click to almost every close (the human's choice (a)).
SHELLS = {"sh", "bash", "zsh", "fish", "dash", "ksh", "mksh", "tcsh", "csh", "nu", "pwsh", "elvish", "xonsh"}


def busy(ext, rid):
    """Why closing what shows `rid` should ask first ("cargo is still running.", "Pi r100 is working on a reply."),
    or None: ended, a plain shell, or an idle agent (the human's choice (a), batch 6: only busy things ask). An agent
    is busy while working, blocked or holding queued messages (agent-standard-coord's wording)."""
    r = ext.resources.get(rid)
    if ended(r):
        return None
    if r.get("kind") == "agent":
        facts = (r.get("data") or {}).get("agent") or {}
        state = (r.get("status") or {}).get("state") or facts.get("state")
        queued = len(facts.get("queue") or [])
        name = f"{label(r.get('name') or 'Agent')} {rid}"
        if state == "working":
            return f"{name} is working on a reply."
        if state == "blocked":
            return f"{name} is blocked."
        if queued:
            return f"{name} has {queued} queued message{'s' if queued != 1 else ''}."
        return None

    # A terminal hosting a busy agent (its bridge) is as busy as the agent.
    for agent in ext.resources.values():
        if agent.get("kind") == "agent" and agent.get("host") == rid and busy(ext, agent["id"]):
            return busy(ext, agent["id"])
    if (r.get("status") or {}).get("state") in ("working", "blocked"):
        return f"{title(r, ext.resources)} is {r['status']['state']}."
    program = ((r.get("argv") or [""])[0] or "").rsplit("/", 1)[-1]
    return None if program in SHELLS else f"{title(r, ext.resources)} is still running."


def agent_bridge(ext, rid):
    """A known agent's terminal host is a diagnostic view, never a close-owned program.

    Use resource associations, not argv/names or panel placement. Keep the host
    protected when its endpoint is unavailable or ended; Stop agent owns stopping.
    """
    resource = ext.resources.get(rid) or {}
    return resource.get('kind') == 'terminal' and (resource.get('bridge') is True or any(
        agent.get('kind') == 'agent' and agent.get('host') == rid
        for agent in ext.resources.values()))


def graceful(ext, rid):
    """Whether an agent declares its own stop (agent v0 `agent.stop`); without it, stopping kills its terminal."""
    caps = (((ext.resources.get(rid) or {}).get("data") or {}).get("agent") or {}).get("caps") or {}
    return "agent.stop" in caps


def stop(ext, rid):
    """End a live resource: a terminal's program is killed; an agent is stopped by the agents extension, gracefully
    when it can (`agents.stop` with `how: "auto"`, confirmed by the caller's own popup)."""
    r = ext.resources.get(rid)
    if ended(r):
        return None
    if r.get("kind") == "agent":
        return ext.invoke("agents.stop", {"resource": rid, "confirm": True, "how": "auto"})
    return ext.vqro.call("resource.kill", {"resource": rid})


def shown_resources(ext, layouts):
    """Resources some pane of these layouts (`{key: root}`, overriding the cached ones) shows."""
    roots = {k: e["value"] for k, e in ext.entries.items() if k.startswith("layout/")}
    roots.update(layouts)
    return {view_resource(ext, v) for root in roots.values() if root for v in views_in(root)} - {None}


def close_targets(ext, views, args, after_stop=False):
    """Pin shown endpoint ids and per-view bindings across a close confirmation."""
    bindings = {view: view_resource(ext, view) for view in sorted(set(views))}
    snapshot = {'bindings': bindings, 'resources': sorted({rid for rid in bindings.values() if rid})}
    expected = args.get('_close_targets')
    if args.get('_close_identity') is True or isinstance(expected, dict) and 'identities' in expected:
        snapshot['epoch'] = getattr(ext, 'epoch', None)
        snapshot['identities'] = {rid: resource_identity(ext.resources.get(rid), ext.entries, snapshot['epoch'])
                                  for rid in snapshot['resources']}
        if after_stop and isinstance(expected, dict):
            for rid, captured in expected.get('identities', {}).items():
                if rid in snapshot['identities'] and ended(ext.resources.get(rid)):
                    snapshot['identities'][rid] = captured  # no further stop; allow closing the just-ended target
    if '_close_targets' in args and args['_close_targets'] != snapshot:
        outcome = ('stop was already requested for the original programs; nothing else stopped or closed'
                   if after_stop else 'nothing stopped or closed')
        raise VqroError('view binding or shown programs changed; reopen close confirmation; ' + outcome, 'stale')
    return snapshot


def close_guards(ext, views):
    """Caller holds cache_lock while capturing identities and exact view versions."""
    return {'view/' + view: {'expect': ext.version('view/' + view), 'value': ext.value('view/' + view)}
            for view in set(views)}


def guard_close_ops(ops, guards):
    """Fence every touched view in the SAME transaction as the layout edit."""
    guarded = [dict(op) for op in ops]
    indexed = {op['key']: op for op in guarded}
    for key, captured in guards.items():
        if key in indexed:
            indexed[key]['expect'] = captured['expect']
        elif captured['value'] is None:
            guarded.append({'op': 'delete', 'key': key, 'expect': captured['expect']})
        else:
            guarded.append({'op': 'set', 'key': key, 'value': captured['value'], 'expect': captured['expect']})
    return guarded


def confirm_popup(ext, view, title_, reasons, command, args, stop_label, keep_label, problem=None, *, impact=None, alternative=None):
    """Publish the close confirmation with Cancel as its non-destructive keyboard default.

    Each choice runs `command` with the same pane/tab context and stop, keep or cancel.
    """
    items = [{"type": "text", "text": impact, "style": "warn"}] if impact else []
    if alternative:
        items.append({"type": "text", "text": alternative})
    if problem:
        items.append({"type": "text", "text": problem, "style": "error"})
    items += [{"type": "text", "text": reason, "style": "warn"} for reason in reasons]
    items += [{"id": "close-cancel", "text": "Cancel", "style": "dim", "command": command, "args": dict(args, cancel=True)},
              {"text": keep_label, "command": command, "args": dict(args, keep=True)}]
    if not problem and stop_label:
        items.append({"text": stop_label, "style": "error", "command": command, "args": dict(args, stop=True)})
    ext.publish(view, {"title": title_, "items": items})
    # Reusing a popup otherwise retains its prior selection, which might have been Stop.
    return {"client": {"popup": {"view": view, "width": 64, "reveal": "close-cancel"}}}
