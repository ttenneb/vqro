"""One extension-owned launch/show placement choice, using public workspace primitives.

Prepare before spawning or opening a choice popup. Structural placement is pinned to a
layout version; a late conflict never moves a different pane or repeats execution.
"""
import copy

from vqro_ext import VqroError, first_tabs, is_stack, layout_occurrences, replace_at
from vqro_command_args import node_at
from vqro_views import ended, view_resource, redeclare_view
from vqro_empty_tabs import clear_empty_placeholder


def forwarded(args):
    """The same bounded launch choices survive every runtime/account chooser."""
    return copy.deepcopy({k: args[k] for k in
        ('runtime', 'cwd', 'context', 'fresh', 'placement', 'account', '_account_revision', 'model', 'thinking', 'notify_parent') if k in args})


def prepare(ext, args, *, terminal=False):
    args = copy.deepcopy(args)
    if 'placement' not in args:
        return args
    choice = args['placement']
    if not isinstance(choice, dict) or set(choice) - {'where', 'layout', 'path', 'expect', 'stack_id'}:
        raise VqroError('placement must contain where and optional layout, path, expect, stack_id', 'invalid')
    where = choice.get('where')
    if where not in ('tab', 'stack', 'right', 'below', 'replace', 'popup'):
        raise VqroError('placement.where must be tab, stack, right, below, replace or popup', 'invalid')
    if where != 'stack' and 'stack_id' in choice:
        raise VqroError('stack_id is only valid for Stack placement', 'invalid')
    if where == 'popup':
        if ext.script_mode():
            ext.refuse('popup placement requires interactive interaction; nothing placed.',
                       'choose an explicit tab, split, Stack or replace placement with an observed layout')
        if terminal:
            raise VqroError('a terminal cannot open as a popup in this client; choose tab, right, below or replace', 'unsupported')
        if set(choice) != {'where'}:
            raise VqroError('popup placement has no layout, path or expect', 'invalid')
        return args
    context = args.get('context') or {}
    if not isinstance(context, dict):
        raise VqroError('context must be an object', 'invalid')
    name = choice.get('layout', context.get('layout'))
    if name is not None and (not isinstance(name, str) or not name):
        raise VqroError('placement.layout must name an existing layout', 'invalid')
    layout = ext.context_layout({'context': {'layout': name}} if name else args)
    if layout is None or (name is not None and layout[0] != 'layout/' + name):
        raise VqroError('placement layout is gone; nothing placed', 'conflict')
    key, version, root = layout
    expected = choice.get('expect', context.get('layout_version', version))
    if type(expected) is not int or expected < 0:
        raise VqroError('placement.expect must be a layout version', 'invalid')
    if version != expected:
        raise VqroError('placement layout changed; inspect the existing resource, never replay launch', 'conflict')
    path = choice.get('path', context.get('stack_path' if where == 'stack' else 'tab_path' if where == 'tab' else 'path'))
    if path is not None and (not isinstance(path, list) or len(path) > 64 or
                             any(type(index) is not int or index < 0 for index in path)):
        raise VqroError('placement.path must be a list of nonnegative child indices', 'invalid')
    if path is None and where != 'tab':
        raise VqroError('stack/split/replace placement needs a prepared target path', 'invalid')
    target = node_at(root, path) if path is not None else None
    if where == 'stack':
        sid = choice.get('stack_id', context.get('stack_id'))
        if not isinstance(sid, str) or not sid or not is_stack(target) or target.get('id') != sid:
            raise VqroError('Stack placement target changed; select it again', 'conflict')
    elif path is not None and (target is None or (('tabs' not in target or is_stack(target)) if where == 'tab' else 'view' not in target)):
        raise VqroError('placement target is gone or is not a ' + ('tab group' if where == 'tab' else 'view pane'), 'conflict')
    args['placement'] = {'where': where, 'layout': key[len('layout/'):], 'expect': expected,
                         **({'path': path} if path is not None else {}),
                         **({'stack_id': sid} if where == 'stack' else {})}
    return args


def replaced_program(ext, view):
    """A view reference is not execution ownership. Inspect, never stop what replace hides."""
    rid = view_resource(ext, view)
    result = {'view': view, 'stopped': False}
    if not rid:
        return result
    result.update(resource=rid, execution='unknown')
    try:
        rows = ext.vqro.call('resource.list', {'id': rid}).get('resources', [])
        resource = next((row for row in rows if row.get('id') == rid), None)
        data = (resource or {}).get('data')
        native = data.get('agent') if isinstance(data, dict) else None
        native = native if isinstance(native, dict) else {}
        if resource and (ended(resource) or native.get('lifecycle') == 'ended'):
            result['execution'] = 'ended'
        elif resource and resource.get('available') is True and (
                resource.get('state') == 'live' or native.get('lifecycle') == 'live'):
            result['execution'] = 'running'
    except VqroError:
        pass  # Unknown execution is not stopped; placement still does not own it.
    if result['execution'] != 'ended':
        result['notice'] = "the replaced pane's program " + (
            'is still running' if result['execution'] == 'running' else 'may still be running (execution unknown)'
        ) + '; reach it from the resource picker'
    return result


def place(ext, view, title, view_value, args, *, tab_metadata=None, preconditions=None):
    """Place/create a view atomically; optional workspace read fences, never execution or retry."""
    if view_value is not None:
        view_value = redeclare_view(ext, view, view_value)
    args = prepare(ext, args, terminal=(view_value or ext.value('view/' + view) or {}).get('kind') == 'terminal')
    choice = args['placement']
    ops = []
    if view_value is not None and ext.value('view/' + view) != view_value:
        ops.append({'op': 'set', 'key': 'view/' + view, 'value': view_value, 'expect': ext.version('view/' + view)})
    fences = {'preconditions': preconditions} if preconditions is not None else {}
    if choice['where'] == 'popup':
        if ops or preconditions is not None:
            ext.apply(ops, 'placement: popup ' + view, **fences)
        return {'view': view, 'client': {'popup': {'view': view}}}
    key = 'layout/' + choice['layout']
    # prepare paired this copy/version; apply CAS still guards concurrent writes.
    root = copy.deepcopy(ext.value(key))
    path = choice.get('path')
    node = {'view': view}
    where = choice['where']
    replaced = None
    if where == 'stack':
        from collections_state import entry
        group = node_at(root, path)
        clear_empty_placeholder(ext, group)
        group['tabs'].append({**(tab_metadata or {}), **entry(ext, view, title)})
    elif where == 'tab':
        group = node_at(root, path) if path is not None else first_tabs(root)
        tab = {**(tab_metadata or {}), 'title': title, 'node': node}
        if group is None:
            root = {'tabs': [{'title': 'main', 'node': root}, tab], 'active': 1}
        else:
            clear_empty_placeholder(ext, group)
            group['tabs'].append(tab)
            group['active'] = len(group['tabs']) - 1
    elif where == 'replace':
        old_view = node_at(root, path)['view']
        if old_view != view:
            replaced = replaced_program(ext, old_view)
        root = replace_at(root, path, node)
    else:
        old = node_at(root, path)
        root = replace_at(root, path, {'split': 'h' if where == 'right' else 'v',
                                     'children': [old, node], 'sizes': [1, 1]})
    # Activate ancestor tab selections, including nested tab groups.
    parent = root
    for index in path or []:
        if 'tabs' in parent:
            if where != 'stack':
                parent['active'] = index
            parent = parent['tabs'][index]['node']
        else:
            parent = parent['children'][index]
    ops.append({'op': 'set', 'key': key, 'value': root, 'expect': choice['expect']})
    result = dict(ext.apply(ops, 'placement: ' + where + ' ' + view, **fences) or {})
    if replaced:
        result['replaced'] = replaced
        if replaced.get('notice'):
            ext.notify(replaced['notice'], 'warn')
    if where == 'stack':
        return dict(result, view=view, client={})
    occurrence = next(context['occurrence'] for context in layout_occurrences(root, view)
                      if node_at(root, context['path']) is node)
    return dict(result, view=view, client={'layout': choice['layout'], 'reveal': {'occurrence': occurrence},
                                          'focus': {'view': view, 'occurrence': occurrence}})


def failed(ext, resource, error):
    """A launch exists even when the independent placement transaction failed."""
    ext.notify('Resource ' + resource + ' exists; placement failed (' + error.kind +
               '). Use the resource picker; do not replay launch.', 'warn')
    return {'resource': resource, 'placement': {'state': 'failed', 'error': error.kind}}
