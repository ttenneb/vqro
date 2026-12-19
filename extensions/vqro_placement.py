"""One extension-owned launch/show placement choice, using public workspace primitives.

Prepare before spawning or opening a choice popup. Structural placement is pinned to a
layout version; a late conflict never moves a different pane or repeats execution.
"""
import copy

from vqro_ext import VqroError, first_tabs, replace_at
from vqro_command_args import node_at


def forwarded(args):
    """The same bounded launch choices survive every runtime/account chooser."""
    return copy.deepcopy({k: args[k] for k in
        ('runtime', 'cwd', 'context', 'fresh', 'placement', 'account', '_account_revision', 'model', 'thinking') if k in args})


def prepare(ext, args, *, terminal=False):
    args = copy.deepcopy(args)
    if 'placement' not in args:
        return args
    choice = args['placement']
    if not isinstance(choice, dict) or set(choice) - {'where', 'layout', 'path', 'expect'}:
        raise VqroError('placement must contain where and optional layout, path, expect', 'invalid')
    where = choice.get('where')
    if where not in ('tab', 'right', 'below', 'replace', 'popup'):
        raise VqroError('placement.where must be tab, right, below, replace or popup', 'invalid')
    if where == 'popup':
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
    path = choice.get('path', context.get('tab_path' if where == 'tab' else 'path'))
    if path is not None and (not isinstance(path, list) or len(path) > 64 or
                             any(type(index) is not int or index < 0 for index in path)):
        raise VqroError('placement.path must be a list of nonnegative child indices', 'invalid')
    if path is None and where != 'tab':
        raise VqroError('split/replace placement needs path or context.path', 'invalid')
    target = node_at(root, path) if path is not None else None
    if path is not None and (target is None or ('tabs' not in target if where == 'tab' else 'view' not in target)):
        raise VqroError('placement target is gone or is not a ' + ('tab group' if where == 'tab' else 'view pane'), 'conflict')
    args['placement'] = {'where': where, 'layout': key[len('layout/'):], 'expect': expected,
                         **({'path': path} if path is not None else {})}
    return args


def place(ext, view, title, view_value, args):
    """Place an already existing resource/view; no execution effects or absolute-path retry."""
    args = prepare(ext, args, terminal=(view_value or ext.value('view/' + view) or {}).get('kind') == 'terminal')
    choice = args['placement']
    ops = []
    if view_value is not None and ext.value('view/' + view) != view_value:
        ops.append({'op': 'set', 'key': 'view/' + view, 'value': view_value, 'expect': ext.version('view/' + view)})
    if choice['where'] == 'popup':
        if ops: ext.apply(ops, 'placement: popup ' + view)
        return {'view': view, 'client': {'popup': {'view': view}}}
    key = 'layout/' + choice['layout']
    # prepare paired this copy/version; apply CAS still guards concurrent writes.
    root = copy.deepcopy(ext.value(key))
    path = choice.get('path')
    node = {'view': view}
    where = choice['where']
    if where == 'tab':
        group = node_at(root, path) if path is not None else first_tabs(root)
        tab = {'title': title, 'node': node}
        if group is None:
            root = {'tabs': [{'title': 'main', 'node': root}, tab], 'active': 1}
        else:
            group['tabs'].append(tab)
            group['active'] = len(group['tabs']) - 1
    elif where == 'replace':
        root = replace_at(root, path, node)
    else:
        old = node_at(root, path)
        root = replace_at(root, path, {'split': 'h' if where == 'right' else 'v',
                                     'children': [old, node], 'sizes': [1, 1]})
    # Activate ancestor tab selections, including nested tab groups.
    parent = root
    for index in path or []:
        if 'tabs' in parent:
            parent['active'] = index
            parent = parent['tabs'][index]['node']
        else:
            parent = parent['children'][index]
    ops.append({'op': 'set', 'key': key, 'value': root, 'expect': choice['expect']})
    result = ext.apply(ops, 'placement: ' + where + ' ' + view)
    return dict(result or {}, view=view, client={'layout': choice['layout'], 'focus': {'view': view}})


def failed(ext, resource, error):
    """A launch exists even when the independent placement transaction failed."""
    ext.notify('Resource ' + resource + ' exists; placement failed (' + error.kind +
               '). Use the resource picker; do not replay launch.', 'warn')
    return {'resource': resource, 'placement': {'state': 'failed', 'error': error.kind}}
