"""Collection annotations and observed-launch preparation; layout is the only child list.

Restore hooks join the existing native receipt transaction. None of these helpers
launches, sends, stops, grants authority or adopts a resource by name.
"""
import copy
import uuid

from vqro_ext import VqroError, replace_at, views_in
from vqro_command_args import node_at
from vqro_views import resource_identity

COLLECTIONS = 'doc/collections/stacks/'
MEMBERS = 'doc/collections/annotations/'
RESTORES = 'doc/agent-restore/views/'
SETTINGS = 'doc/settings/collections'
PROFILE = 'agent-view'
PROFILE_DEFAULTS = {'tools': 'summary', 'thinking': 'hide', 'history': 'show'}
PROFILE_AXES = {'tools': ('summary', 'show'), 'thinking': ('show', 'hide'), 'history': ('show', 'hide')}
MAX_MEMBERS = 1024


def mapping(value):
    return value if isinstance(value, dict) else {}


def text(value, field='label', limit=128):
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value.encode()) > limit:
        raise VqroError(field + ' must be nonempty printable text, at most ' + str(limit) + ' bytes', 'invalid')
    return value


def walk(node, path=(), depth=0):
    if depth > 32 or not isinstance(node, dict):
        return
    yield node, list(path)
    for index, child in enumerate(node.get('tabs', [])):
        yield from walk(child.get('node'), (*path, index), depth + 1)
    for index, child in enumerate(node.get('children', [])):
        yield from walk(child, (*path, index), depth + 1)


def endpoint_principal(resource, resources):
    """Endpoint fact, or exact observed core-tagged bridge host; not tool prose."""
    native = mapping(mapping(resource.get('data')).get('agent'))
    explicit = resource.get('principal') or native.get('principal')
    if explicit:
        return explicit
    host = mapping(resources.get(resource.get('host')))
    # resource.host is the core's bridge-terminal relation. Native agent.host
    # instead describes the runtime process (Pi's *.child), NOT this terminal;
    # comparing those different namespaces would reject real Pi launches.
    if (resource.get('kind') == 'agent' and host.get('id') == resource.get('host')
            and host.get('kind') == 'terminal' and host.get('bridge') is True
            and host.get('available') is True and host.get('state') == 'live'
            and isinstance(host.get('principal'), str) and host['principal']
            and native.get('tool_principal') in (None, host['principal'])):
        return host['principal']
    return None


def same_identity(saved, resource, entries, epoch):
    current = resource_identity(resource, entries, epoch)
    if saved == current:
        return True
    # A core restart may retain a fully-qualified backend incarnation, not an
    # incomplete/name/session-only identity. Native epoch/session remain fenced.
    stable = ('resource', 'kind', 'provider', 'instance', 'incarnation', 'backend_ref')
    return (all(saved.get(key) and saved.get(key) == current.get(key) for key in stable)
            and all(saved.get(key) == current.get(key) for key in current if key != 'core_epoch'))


def same_owner(saved, current):
    if not isinstance(saved, dict) or not isinstance(current, dict) or saved.get('principal') != current.get('principal'):
        return False
    left, right = mapping(saved.get('identity')), mapping(current.get('identity'))
    if left == right:
        return True
    stable = ('resource', 'kind', 'provider', 'instance', 'incarnation', 'backend_ref')
    return (all(left.get(key) and left.get(key) == right.get(key) for key in stable)
            and all(left.get(key) == right.get(key) for key in right if key != 'core_epoch'))


def parent_identity(ext, *, required=False):
    caller = ext.caller() or {}
    principal = caller.get('principal')
    if principal and principal == ext.owner():
        if required:
            raise VqroError('human placement requires an explicit Stack target', 'invalid')
        return None
    associated = [row for row in ext.resources.values() if principal and principal != 'undeclared'
                  and (row.get('kind') == 'agent' or (row.get('kind') == 'terminal'
                       and mapping(ext.value('doc/agents/terminals/' + row['id'])).get('app') in ('pi', 'claude', 'codex')))
                  and endpoint_principal(row, ext.resources) == principal]
    rows = [row for row in associated if row.get('available') is True and not row.get('stale') and row.get('state') == 'live']
    if (not principal or principal in ('undeclared', 'owner-unset') or caller.get('actor') != principal
            or caller.get('initiator') != principal or len(rows) != 1):
        if required or associated:
            raise VqroError('Helpers needs a direct uniquely bound parent agent', 'forbidden')
        return None
    return {'principal': principal, 'identity': resource_identity(rows[0], ext.entries, getattr(ext, 'epoch', None))}


def tail_lines(ext):
    value = mapping(ext.value(SETTINGS)).get('expanded_tail_lines', 10)
    return value if type(value) is int and 1 <= value <= 100 else 10


def body_rows(ext):
    return tail_lines(ext) + 4


def entry(ext, view, title):
    return {'id': 'entry-' + uuid.uuid4().hex, 'title': title, 'node': {'view': view},
            'expanded': True, 'size': {'cells': body_rows(ext)}, 'min_rows': 6}


def prepare_launch(ext, args):
    """Capture presentation BEFORE spawn. Explicit placement always wins.

    Internal Helpers preparation is NOT a caller-supplied placement variant; it is
    recomputed from the actual caller. The captured version is never restamped.
    """
    args = copy.deepcopy(args)
    args.pop('_helpers', None)  # never accept a claimed parent/location from a launcher argument
    if 'placement' in args or not hasattr(ext, 'caller'):
        return args
    owner = parent_identity(ext)
    if owner is None:
        return args
    context = args.get('context') or {}
    if not isinstance(context, dict):
        raise VqroError('launch context must be an object', 'invalid')
    if 'layout_version' in context:
        name = context.get('layout')
        expected = context['layout_version']
        if (not isinstance(name, str) or type(expected) is not int
                or ext.version('layout/' + name) != expected):
            raise VqroError('parent occurrence context changed; select placement again', 'conflict')
    candidates = []
    for key, annotation in ext.entries.items():
        value = mapping(annotation.get('value'))
        if key.startswith(COLLECTIONS) and value.get('purpose') == 'helpers' and same_owner(value.get('owner'), owner):
            for layout_key, layout in ext.entries.items():
                if layout_key.startswith('layout/'):
                    for node, path in walk(layout.get('value')):
                        if node.get('presentation') == 'stack' and node.get('id') == value.get('stack'):
                            candidates.append((layout_key, layout, path, node['id']))
    if not candidates:
        # A repeated parent view requires occurrence context; focus/name never
        # decides which occurrence receives the new Helpers sibling.
        for key, layout in ext.entries.items():
            if not key.startswith('layout/') or (context.get('layout') and key != 'layout/' + context['layout']):
                continue
            for node, path in walk(layout.get('value')):
                view = node.get('view')
                if view and mapping(ext.value('view/' + view)).get('resource') == owner['identity']['resource']:
                    if 'path' not in context or context['path'] == path:
                        candidates.append((key, layout, path, None))
    if len(candidates) != 1:
        raise VqroError('parent occurrence/Helpers target is missing or ambiguous; specify placement', 'conflict')
    key, layout, path, stack = candidates[0]
    args['_helpers'] = {'owner': owner, 'layout': key[7:], 'expect': layout['version'], 'path': path, 'stack_id': stack}
    return args


def verified_launch(ext, owner, rid):
    """Read protected authority, never trust a supplied receipt/ordinary document.

    notice.list is a bounded read of the existing coordination domain, whose
    owner validates current child bindings. Compare its public exact parent/host
    descriptor too; importing the protected engine is neither needed nor authority.
    This does not arm a notice or register another receipt.
    """
    result = ext.invoke('coordination.notice.list', {'children': [rid]})
    rows = mapping(result).get('receipts')
    if not isinstance(rows, list) or len(rows) > 32:
        raise VqroError('protected launch receipt unavailable; worker is unplaced', 'unavailable')
    def descriptor(ident):
        resource = mapping(ext.resources.get(ident))
        native = mapping(mapping(resource.get('data')).get('agent'))
        if (resource.get('kind') != 'agent' or resource.get('available') is not True or resource.get('stale')
                or resource.get('state') == 'finished' or native.get('lifecycle') == 'ended'):
            raise VqroError('protected launch identity unavailable; worker is unplaced', 'unavailable')
        host_id = resource.get('host')
        host = mapping(ext.resources.get(host_id))
        if host_id and (host.get('available') is not True or host.get('state') == 'finished'):
            raise VqroError('protected launch host unavailable; worker is unplaced', 'unavailable')
        return {'id': ident, 'incarnation': resource.get('incarnation', ''), 'provider': resource.get('provider'),
                'instance': resource.get('instance'), 'principal': endpoint_principal(resource, ext.resources),
                'host': ({'id': host_id, 'incarnation': host.get('incarnation', ''), 'provider': host.get('provider'),
                          'instance': host.get('instance')} if host_id else None)}
    parent = descriptor(owner['identity']['resource'])
    child = descriptor(rid)
    matches = [row for row in rows if isinstance(row, dict)
               and row.get('extension') in ('pi', 'codex', 'claude-code') and str(row.get('writer', '')).startswith('client:')
               and row.get('core_epoch') == getattr(ext, 'epoch', None)
               and row.get('initiator') == owner.get('principal') and row.get('child') == child
               and mapping(row.get('launcher')).get('kind') == 'agent'
               and mapping(row.get('launcher')).get('agent') == parent
               and isinstance(row.get('receipt'), str) and row['receipt']
               and isinstance(row.get('effect'), str) and row['effect']]
    if len(matches) != 1:
        raise VqroError('no unique protected receipt proving this parent launched this worker; worker is unplaced', 'forbidden')
    return copy.deepcopy(matches[0])


def receipt_member(ext, rid, view):
    resource = ext.resources.get(rid)
    record = mapping(ext.value(RESTORES + str(view)))
    if not resource or resource.get('available') is not True or resource.get('stale'):
        raise VqroError('observed worker unavailable; use the existing resource', 'unavailable')
    identity = resource_identity(resource, ext.entries, getattr(ext, 'epoch', None))
    host = resource.get('host')
    if resource.get('kind') == 'terminal':
        runtime = {'tier1-pi': 'pi', 'tier1-claude': 'claude', 'tier1-codex': 'codex'}.get(record.get('runtime'))
        if not runtime or mapping(ext.value('doc/agents/terminals/' + rid)).get('app') != runtime:
            raise VqroError('terminal worker lacks a declared launch receipt', 'unavailable')
        host = rid
    elif resource.get('kind') != 'agent':
        raise VqroError('not an observed worker', 'invalid')
    if (record.get('resource') != rid or record.get('host') != host
            or record.get('principal') != endpoint_principal(resource, ext.resources)
            or mapping(record.get('session')).get('id') != identity.get('session')):
        raise VqroError('launch receipt does not match this exact worker', 'stale')
    return {'identity': identity, 'receipt': {'view': view, 'record': copy.deepcopy(record)},
            'label': text(resource.get('name') or 'Agent'), 'work': None}


def annotation_matches(ext, child, annotation):
    if annotation.get('entry') != child.get('id'):
        return False
    holder = mapping(annotation.get('binding')) or annotation
    declared_views = views_in(child['node'])
    receipt_view = mapping(holder.get('receipt')).get('view')
    resource_id = mapping(holder.get('identity')).get('resource')
    if receipt_view:
        return receipt_view in declared_views
    return resource_id is not None and any(mapping(ext.value('view/' + view)).get('resource') == resource_id
                                           for view in declared_views)


def binding_ops(ext, view, original, updated, *, resource=None, restored=False):
    resource = resource or ext.resources.get(updated.get('resource'))
    if not resource or resource.get('available') is not True or resource.get('stale'):
        return []
    native = mapping(original.get('session')).get('id')
    current = resource_identity(resource, ext.entries, getattr(ext, 'epoch', None))
    if restored:
        if (not native or updated.get('resource') != resource.get('id')
                or mapping(updated.get('session')).get('id') != native
                or current.get('session') != native and not (resource.get('kind') == 'terminal' and current.get('session') is None)):
            return []
    elif original.get('resource') != updated.get('resource'):
        return []
    ops = []
    for key, row in list(ext.entries.items()):
        if key.startswith(MEMBERS):
            value = copy.deepcopy(mapping(row.get('value')))
            holder = mapping(value.get('binding')) or value
            previous = mapping(holder.get('receipt'))
            record = mapping(previous.get('record'))
            if (previous.get('view') != view or any(record.get(field) != original.get(field)
                    for field in ('resource', 'host', 'runtime', 'principal'))
                    or mapping(record.get('session')).get('id') not in (None, native)):
                continue
            if not restored:
                identity = copy.deepcopy(mapping(holder.get('identity')))
                for field in ('epoch', 'session'):
                    if identity.get(field) is None:
                        identity[field] = current.get(field)
                if identity == holder.get('identity') or not same_identity(identity, resource, ext.entries, getattr(ext, 'epoch', None)):
                    continue
            value['binding'] = {'kind': 'restore' if restored else 'observation', 'identity': current,
                                'receipt': {'view': view, 'record': copy.deepcopy(updated)}}
            ops.append({'op': 'set', 'key': key, 'value': value, 'expect': row['version']})
        elif key.startswith(COLLECTIONS):
            value = copy.deepcopy(mapping(row.get('value')))
            owner = mapping(value.get('owner'))
            identity = mapping(owner.get('identity'))
            if (identity.get('resource') != original.get('resource') or owner.get('principal') != original.get('principal')
                    or identity.get('session') not in (None, native)):
                continue
            if not restored:
                enriched = dict(identity)
                for field in ('epoch', 'session'):
                    if enriched.get(field) is None:
                        enriched[field] = current.get(field)
                if enriched == identity or not same_identity(enriched, resource, ext.entries, getattr(ext, 'epoch', None)):
                    continue
            principal = endpoint_principal(resource, ext.resources)
            if not principal:
                continue
            value['owner'] = {'principal': principal, 'identity': current}
            ops.append({'op': 'set', 'key': key, 'value': value, 'expect': row['version']})
    return ops


def observe_membership_ops(ext, view, original, observed):
    return binding_ops(ext, view, original, observed)


def restore_membership_ops(ext, view, original, restored, *, resource=None):
    return binding_ops(ext, view, original, restored, resource=resource, restored=True)
