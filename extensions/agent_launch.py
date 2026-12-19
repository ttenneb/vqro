"""Shared extension launch mechanism: one backend spawn, observed agent, recoverable UI.

Runtime selection, authentication and request-routing defaults remain launcher policy.
"""
import copy
import time
import uuid

from vqro_ext import VqroError
from vqro_display import label
from vqro_placement import prepare as prepare_placement, failed as placement_failed


def valid_argv(argv):
    return isinstance(argv, list) and 1 <= len(argv) <= 64 and all(
        isinstance(arg, str) and arg and '\0' not in arg and len(arg.encode()) <= 32768 for arg in argv)


def runtimes(value, *, brand='Agent'):
    rows = value.get('runtimes') if isinstance(value, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 32:
        raise VqroError(brand + ' runtimes must be a nonempty list (at most 32)', 'invalid')
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('name'), str) or not row['name'].strip() \
                or len(row['name']) > 64 or row['name'] in seen:
            raise VqroError('runtime names must be unique, nonempty strings (at most 64 characters)', 'invalid')
        if not valid_argv(row.get('argv')):
            raise VqroError('runtime argv must be a nonempty list of literal argument strings', 'invalid')
        if 'bridge_argv' in row and not valid_argv(row['bridge_argv']):
            raise VqroError('bridge_argv must be literal argv for the terminal host', 'invalid')
        env = row.get('bridge_env', {})
        if not isinstance(env, dict) or any(not isinstance(k, str) or not k or '=' in k or '\0' in k
                or not isinstance(v, str) or '\0' in v for k, v in env.items()):
            raise VqroError('bridge_env must map host environment names to strings', 'invalid')
        seen.add(row['name'])
    return rows


def launch_cwd(ext, args):
    context = args.get('context') or {}
    source_id = context.get('resource')
    for prefix in ('agents-', 'agent-'):
        if not source_id and str(context.get('view', '')).startswith(prefix):
            source_id = context['view'][len(prefix):]
    cwd = args.get('cwd')
    if not cwd and source_id:
        scoped = ext.vqro.call('resource.list', {'id': source_id})
        source = next((r for r in scoped.get('resources', []) if r.get('id') == source_id), {})
        cwd = source.get('cwd')
    return cwd or ext.layout_folder(args)


def initialize_request_route(ext, agent, *, brand):
    """Actual SDK caller chooses the AS10c default; never a claimed role or launcher type."""
    try:
        window = ext.invoke('coord.inbox.window', {})
        if not isinstance(window, dict) or not isinstance(window.get('epoch'), str) or not window['epoch']:
            raise VqroError('coordination window unavailable', 'unavailable')
        initialized = ext.invoke('coord.request_route', {'op': window['epoch'] + ':' + brand.lower() + '-route:' + uuid.uuid4().hex,
            'action': 'initialize', 'agent': agent, 'expect': 0})
        if not isinstance(initialized, dict) or initialized.get('state') != 'accepted':
            raise VqroError('request route initialization not confirmed', 'unavailable')
        route = ext.invoke('coord.request_route', {'action': 'inspect', 'agent': agent})
        if not isinstance(route, dict) or route.get('configured') not in ('human', 'coordinator', 'both') \
                or route.get('route') not in ('human', 'coordinator', 'both'):
            raise VqroError('request route inspection unavailable', 'unavailable')
        if route.get('fallback_reason'):
            ext.notify(brand + ' agent ' + agent + ': human request fallback (' + route['fallback_reason'] + ').', 'warn')
        return {'configured': route['configured'], 'route': route['route'], 'confirmed': True,
                **({'fallback_reason': route['fallback_reason']} if route.get('fallback_reason') else {})}
    except VqroError as error:
        ext.notify(brand + ' agent ' + agent + ' exists; request route initialization unconfirmed (' + error.kind
                   + '); use human Control and do not replay the launch.', 'warn')
        return {'confirmed': False}


def terminal(ext, host, args=None):
    try:
        return ext.invoke('tabs.show', dict(args or {}, resource=host))
    except VqroError as error:
        if args and 'placement' in args:
            return placement_failed(ext, host, error)
        ext.notify('Terminal ' + host + ' still exists; tabs unavailable. Use the resource picker.', 'warn')


def launch(ext, params, *, brand, initialize_route, show_terminal=None, expected_agents=None, restore=None,
           show_agent=None, placement_args=None):
    prepared = prepare_placement(ext, placement_args or {})
    presentation = {k: prepared[k] for k in ('placement', 'context') if k in prepared}
    placement_result = {}
    result = ext.vqro.call('resource.spawn', params)  # exactly once; never retried
    if not isinstance(result, dict) or not isinstance(result.get('resource'), dict) or not isinstance(result['resource'].get('id'), str):
        raise VqroError('Launch result is unconfirmed; do not blindly retry.', 'indeterminate')
    host = result['resource']['id']
    # A custom restore presenter keeps its original view. Only new launches carry a choice.
    show_terminal = show_terminal or (lambda rid: terminal(ext, rid, presentation))
    if presentation:
        show_terminal = lambda rid: terminal(ext, rid, presentation)
    end = time.monotonic() + 12
    lookup_problem = None
    while True:
        try:
            scoped = ext.vqro.call('resource.list', {'host': host})
            rows = scoped.get('resources', [])
            lookup_problem = None
        except VqroError as error:
            lookup_problem = label(f'{error} ({error.kind})', 256)
            rows = []
            if error.kind not in ('timeout', 'overloaded', 'unavailable', 'disconnected'):
                break
        found = [r for r in rows if r.get('kind') == 'agent' and r.get('host') == host and r.get('available')]
        if found:
            if expected_agents is not None and len(found) != expected_agents:
                lookup_problem = 'Unexpected number of hosted agents; select the terminal explicitly'
                break
            resource = found[0]
            route = initialize_route(resource['id'])
            try:
                shown = show_agent(resource['id']) if show_agent else ext.invoke('agents.show', dict(presentation, resource=resource['id']))
            except VqroError as error:
                if 'placement' in presentation:
                    placement_result = placement_failed(ext, resource['id'], error)
                    shown = None
                else:
                    if error.kind not in ('unavailable', 'not_found'):
                        ext.notify(brand + ' agent ' + resource['id'] + ' exists; view unavailable (' + error.kind + ').', 'warn')
                    shown = show_terminal(host)
            # Persist only observed launches, using the authenticated command caller.
            # Recording failure must never replay a successfully spawned runtime.
            try:
                from agent_restore import record_launch
                if show_agent is None:
                    # Route initialization may create the native session (Codex).
                    # Observe again; the original spawn inventory predates it.
                    try:
                        current = ext.vqro.call('resource.list', {'id': resource['id']})
                        observed = next((row for row in current.get('resources', []) if row.get('id') == resource['id']), resource)
                    except VqroError:
                        observed = resource  # session observer can fill a delayed ref
                    observed = copy.deepcopy(observed)
                    metadata = copy.deepcopy(restore)
                    view = (shown or {}).get('view') or 'agents-' + resource['id']
                    for attempt in range(2):
                        try:
                            record_launch(ext, observed, view, brand, metadata, create=attempt > 0)
                            break
                        except VqroError:
                            if attempt:
                                raise
                            # A lost write reply is not a clean failure. Inspect
                            # the exact record before a bounded CAS-only retry;
                            # never repeat spawn, routing or native session setup.
                            from agent_restore import PREFIX
                            saved = ext.vqro.call('workspace.get', {'key': PREFIX + view})
                            if saved is not None:
                                # Presence is not proof of crash durability. Keep
                                # the warning even for matching in-memory state;
                                # never replay an adopted or newer record.
                                raise
                            # The retry's absent-key CAS is independent of cache
                            # updates arriving after this read. Never erase them.
            except VqroError as error:
                ext.notify(brand + ' agent exists; restart record unconfirmed (' + error.kind + '). Do not replay launch.', 'warn')
            ext.notify(brand + ' agent ' + resource['id'] + ' created (observed); no prompt sent.', 'ok')
            answer = {'outcome': result['outcome'], 'host': host, 'agent': resource['id'],
                      'client': dict((shown or {}).get('client') or {})}
            if not answer['client'].get('popup'):
                answer['client']['close'] = True
            if placement_result:
                answer['placement'] = placement_result['placement']
            if route is not None: answer['request_route'] = route
            return answer
        if time.monotonic() >= end:
            break
        time.sleep(.1)
    detail = ' Status unavailable: ' + lookup_problem + '.' if lookup_problem else ''
    ext.notify('Terminal ' + host + ' spawned; ' + brand + ' agent not ready.' + detail + ' Do not blindly retry.', 'warn')
    shown = show_terminal(host)
    return {'outcome': result['outcome'], 'host': host, 'ready': False,
            **({'placement': shown['placement']} if shown and 'placement' in shown else {}),
            'client': (shown or {}).get('client', {})}
