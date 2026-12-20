"""Default migration, presentation hints and one-shot trusted launch attestation.

No grant is minted. The coordination owner independently verifies the managed
launcher connection and the original core-stamped initiator, then stores authority
in its protected domain. Ordinary restore records are only presentation metadata.
"""
import copy
import uuid
from vqro_ext import VqroError, views_in

MIGRATION = 'doc/agent-notices/default-on-migration'
CONFIG = 'doc/agent-notices/config/'
RESTORE = 'doc/agent-restore/views/'
OWNER = 'doc/principals/owner'


def preference_key(entries, rid):
    """Presentation preference only, never relationship or recipient authority."""
    bound = [key[len(RESTORE):] for key, row in entries.items() if key.startswith(RESTORE)
             and isinstance(row.get('value'), dict) and row['value'].get('resource') == rid]
    placed = {view for key, row in entries.items() if key.startswith('layout/')
              for view in views_in(row.get('value') or {})}
    candidates = [view for view in bound if view in placed] or bound
    return candidates[0] if len(candidates) == 1 else 'resource-' + rid


def migration_notice(ext, text, style='warn'):
    ext.log('agent-notices:', text)
    try:
        ext.notify('agent-notices: ' + text, style)
    except Exception:
        pass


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


def finish_launch(ext, resource, spawn_result):
    """Called ONLY with launch()'s local observed resource.spawn reply, in that callback.

    Child and host come from the local return values, never a parent/receipt/spawn
    argument supplied to pi.new, restore or another launch command. The public
    coordination handler rejects callers not verified as the managed launcher.
    """
    op = None
    try:
        host = (spawn_result.get('resource') or {}).get('id')
        effect = spawn_result.get('effect')
        if (spawn_result.get('outcome') != 'observed' or resource.get('host') != host
                or not isinstance(effect, str) or not effect):
            raise VqroError('observed spawn result does not bind this child', 'indeterminate')
        window = ext.invoke('coordination.inbox.window', {})
        op = window['epoch'] + ':launch-notice:' + uuid.uuid4().hex
        registered = ext.invoke('coordination.notice.launch', {'op': op, 'child': resource['id'], 'spawn': host, 'effect': effect})
        if not isinstance(registered, dict) or registered.get('state') != 'recorded':
            raise VqroError('protected launch receipt unconfirmed', 'indeterminate')
        receipt = registered['receipt']
        result = ext.invoke('agent-notices.setup', {'resource': resource['id']})
        if not isinstance(result, dict) or result.get('state') not in ('armed', 'off', 'not set up', 'skipped: gap'):
            raise VqroError('notifier baseline unconfirmed', 'indeterminate')
        return {'notices': dict(result, receipt=receipt)}
    except Exception as error:
        result = {'state': 'not set up', 'reason': getattr(error, 'kind', 'unknown') + '; no automatic launch-receipt retry',
                  **({'op': op} if op else {})}
        try:
            ext.notify('agent-notices: not set up: ' + result['reason'] + '; launch still exists', 'warn')
        except Exception:
            pass
        return {'notices': result}


def recorded_parent(ext, resource):
    """Presentation hint ONLY. It cannot authorize any notice or protected receipt."""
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
