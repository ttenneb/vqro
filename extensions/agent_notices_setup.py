"""Notice setup policy: one default migration, recorded parents, OWNER-only exact grants.

These helpers run in the caller's extension/command context. They never select
an owner identity, borrow one, write a raw grant, or retry an uncertain effect.
"""
import copy
import uuid
from vqro_ext import VqroError

MIGRATION = 'doc/agent-notices/default-on-migration'
CONFIG = 'doc/agent-notices/config/'
RESTORE = 'doc/agent-restore/views/'
OWNER = 'doc/principals/owner'
GRANTS = 'doc/agents/grants/'
NOTICE_PRINCIPAL = 'extension:agent-notices'


def migration_notice(ext, text, style='warn'):
    ext.log('agent-notices:', text)
    try:
        ext.notify('agent-notices: ' + text, style)
    except Exception:
        pass  # reporting cannot replay either migration transaction


def migrate_default(ext):
    """Management policy, not core defaults. Marker BEFORE enable, both one-shot CAS."""
    try:
        cut = ext.vqro.call('workspace.snapshot', {})
        if cut.get('safe_mode'):
            return {'state': 'safe-mode'}
        entries = cut['entries']
        if MIGRATION in entries:
            return {'state': 'already-attempted'}
        ext.apply([{'op': 'set', 'key': MIGRATION, 'expect': 0, 'value': {'version': 1}}],
                  'agent-notices: default-on migration marker')
        entry = entries.get('extension/agent-notices')
        if not isinstance(entry, dict) or not isinstance(entry.get('value'), dict):
            migration_notice(ext, 'default-on migration recorded; removed extension not recreated')
            return {'state': 'removed'}
        if entry['value'].get('enabled', True) is True:
            return {'state': 'already-enabled'}
        value = dict(copy.deepcopy(entry['value']), enabled=True)
        ext.apply([{'op': 'set', 'key': 'extension/agent-notices', 'expect': entry['version'], 'value': value}],
                  'agent-notices: enable automatic parent observations once')
        migration_notice(ext, 'automatic parent observations enabled once; later Off is respected; settled is not work done', 'ok')
        return {'state': 'enabled'}
    except Exception as error:
        kind = getattr(error, 'kind', 'unknown')
        migration_notice(ext, 'default-on migration unconfirmed (' + kind + '); no automatic retry')
        return {'state': 'unconfirmed', 'reason': kind}


def direct_caller(ext):
    caller = ext.caller() or {}
    principal = caller.get('principal')
    if (not isinstance(principal, str) or principal in ('', 'undeclared', 'owner-unset')
            or caller.get('actor') != principal or caller.get('initiator') != principal):
        return None
    return principal


def is_owner(ext):
    principal = direct_caller(ext)
    entry = ext.vqro.call('workspace.get', {'key': OWNER})
    return principal is not None and principal == (entry or {}).get('value')


def allow_parent(ext, parent):
    """Exactly option A: only actual owner actions may issue this grant, once."""
    if not is_owner(ext):
        raise VqroError('only the owner may allow notices to this parent', 'no_grant')
    rows = ext.vqro.call('resource.list', {'id': parent}).get('resources', [])
    if not any(row.get('id') == parent and row.get('kind') == 'agent' for row in rows):
        raise VqroError('recorded parent agent unavailable', 'not_found')
    identifier = 'agent-notices-' + parent
    value = {'who': NOTICE_PRINCIPAL, 'can': ['send:start'], 'on': 'agent:' + parent}
    entry = ext.vqro.call('workspace.get', {'key': GRANTS + identifier})
    if entry is not None:
        if entry.get('value') != value:
            raise VqroError('existing parent notice grant changed; not overwritten', 'conflict')
        return {'state': 'allowed', 'parent': parent, 'existing': True}
    window = ext.invoke('coordination.inbox.window', {})
    op = window['epoch'] + ':allow-notices:' + uuid.uuid4().hex
    try:
        result = ext.invoke('coordination.grants', {'op': op, 'id': identifier, 'expect': 0, 'value': value})
    except VqroError as error:
        error.data = dict(error.data or {}, op=op)
        raise
    if not isinstance(result, dict) or result.get('state') != 'accepted':
        raise VqroError('parent notice grant unconfirmed; inspect original operation', 'indeterminate', {'op': op})
    return {'state': 'allowed', 'parent': parent, 'op': op}


def finish_launch(ext, resource):
    """Best-effort ONLY: notice setup cannot replay or fail an observed launch."""
    permission = {'state': 'not applicable', 'reason': 'agent launch; only owner actions issue grants'}
    try:
        if is_owner(ext):
            permission = allow_parent(ext, resource['id'])
    except Exception as error:
        permission = {'state': 'not set up', 'reason': 'parent notice permission ' + getattr(error, 'kind', 'unknown'),
                      **({'op': error.data['op']} if isinstance(getattr(error, 'data', None), dict) and error.data.get('op') else {})}
        try:
            ext.notify('agent-notices: not set up: ' + permission['reason'] + '; launch still exists; no retry', 'warn')
        except Exception:
            pass
    try:
        result = ext.invoke('agent-notices.setup', {'resource': resource['id']})
        if not isinstance(result, dict) or result.get('state') not in ('armed', 'off', 'not set up', 'skipped: gap'):
            raise VqroError('notice setup unconfirmed', 'indeterminate')
    except Exception as error:
        result = {'state': 'not set up', 'reason': getattr(error, 'kind', 'unknown') + '; no automatic setup retry'}
    if result.get('state') == 'not set up':
        try:
            ext.notify('agent-notices: not set up: ' + str(result.get('reason', 'unknown')) + '; launch still exists', 'warn')
        except Exception:
            pass
    return {'notices': result, 'notice_permission': permission}


def recorded_parent(ext, resource):
    """Recorded membership first, otherwise one direct evidenced launcher. No membership writes."""
    row = ext.vqro.call('workspace.get', {'key': 'doc/agents/members/' + resource['id']})
    parent = ((row or {}).get('value') or {}).get('reports_to')
    via = 'reports_to'
    if not parent:
        principal = direct_caller(ext)
        owner = ext.vqro.call('workspace.get', {'key': OWNER})
        if not principal or principal == (owner or {}).get('value'):
            return None
        associated = [rid for rid, agent in ext.resources.items() if agent.get('kind') == 'agent'
                      and (agent.get('principal') or ((agent.get('data') or {}).get('agent') or {}).get('principal')) == principal]
        if len(associated) != 1:
            return None
        parent, via = associated[0], 'launcher'
    if not isinstance(parent, str) or parent == resource['id']:
        return None
    views = [key[len(RESTORE):] for key, entry in ext.entries.items() if key.startswith(RESTORE)
             and isinstance(entry.get('value'), dict) and entry['value'].get('resource') == parent]
    result = {'agent': parent, 'via': via}
    if len(views) == 1:
        result['view'] = views[0]
    return result
