"""Default migration, presentation hints and one-shot trusted launch attestation.

No general grant is minted. Requested typed-finish consent is confined to the
original trusted Pi callback; the coordination owner independently verifies the managed
launcher connection and the original core-stamped initiator, then stores authority
in its protected domain. Ordinary restore records are only presentation metadata.
"""
import copy
import json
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


def require_parent(ext, expected=None, *, after_selection=False):
    """No new authority: require the notifier's current protected caller binding."""
    next_step = {'text':'inspect your calling-agent binding; ask the owner for a supported vqro launch',
                 'argv':['vqro','run','agents.context','{}']}
    reason = 'unavailable'
    try:
        observed = ext.invoke('agent-notices.prepare', {}, owner='ext:agent-notices')
        if (not isinstance(observed, dict) or observed.get('state') != 'ready'
                or not isinstance(observed.get('parent'), dict) or not observed['parent'].get('id')
                or not isinstance(observed.get('pin'), dict)):
            raise VqroError('caller has no ready protected parent binding', 'unavailable')
        if expected is not None and any(observed.get(key) != expected.get(key) for key in ('parent','pin')):
            raise VqroError('parent changed before spawn', 'conflict')
        return observed
    except Exception as error:
        reason = getattr(error, 'kind', None) or 'unavailable'
    message = 'Parent notices unavailable; no child was created'
    if not ext.script_mode():
        message += ' — next: inspect your calling-agent binding'
    if after_selection:
        # The admitted account policy may already have consumed a rotation choice.
        # Do not mislabel the entire command as rejected-before-effects or roll it back.
        raise VqroError(message, 'notice_unavailable', data={'outcome':'observed','phase':'pre_spawn',
            'child_created':False,'account_choice_may_be_consumed':True,'reason':reason,'next':next_step})
    ext.refuse(message, next_step['text'], argv=next_step['argv'], kind='unavailable',
               child_created=False, reason=reason)


def describe_notices(answer, *, required=False):
    """Pure launch-time projection. Other setup success never implies notice success."""
    if not answer.get('agent'):
        return answer
    notices = answer.setdefault('notices', {'state':'not set up','reason':'setup ended before notice attestation'})
    if not isinstance(notices, dict):
        notices = answer['notices'] = {'state':'unknown','reason':'notice result unavailable'}
    state = ('armed' if notices.get('state') == 'armed' else 'unknown'
             if notices.get('outcome') == 'unknown' or notices.get('state') in ('unknown','unconfirmed','witnessed') else 'not_armed')
    recipient = notices.get('recipient', 'workspace' if notices.get('owner') else
                            'caller' if notices.get('parent') else 'none') if state == 'armed' else 'none'
    gate = notices.get('delivery_gate')
    if not isinstance(gate, dict) or gate.get('state') not in ('open','paused','workspace','unknown'):
        gate = {'state':'workspace' if recipient == 'workspace' else 'unknown'}
    gate = copy.deepcopy(gate)
    if gate['state'] in ('open','paused') and (not isinstance(gate.get('scope'), str) or not gate['scope'].startswith('agent:')):
        gate = {'state':'unknown'}
    answer['finish_notice'] = {'required':required,'state':state,'recipient':recipient,'observation':'launch_setup','delivery_gate':gate}
    permission = notices.get('notice_permission')
    if isinstance(permission,dict):
        answer['finish_notice']['notice_permission'] = copy.deepcopy(permission)
    pair_eligible = (isinstance(permission,dict) and permission.get('state') == 'eligible'
                     and permission.get('scope') == 'typed_child_parent')
    rid = answer['agent']
    if state == 'unknown':
        message, action = 'finish notice unconfirmed', 'inspect the original operation; do not resend'
    elif state != 'armed':
        message, action = 'no finish notice will reach you', 'inspect notices for ' + rid
    elif gate['state'] == 'paused' and pair_eligible:
        message = ('setup incomplete; ' if not answer.get('setup_confirmed', True) else '') + 'finish notice armed; this child has typed-notice permission (general inbox paused)'
        action = 'end your turn; the owner can still pause this notice'
    elif gate['state'] == 'paused':
        message = ('setup incomplete; ' if not answer.get('setup_confirmed', True) else '') + 'finish notice armed but delivery is paused'
        action = 'ask the owner to resume ' + gate['scope']
        gate_next = {'text':action + '; inspect the current scope first',
                     'argv':['vqro','run','coordination.scope',json.dumps({'action':'inspect','scope':gate['scope']})]}
        if answer.get('next') and answer['next'] != gate_next:
            answer.setdefault('setup_next', copy.deepcopy(answer['next']))
        answer['next'] = gate_next
    elif gate['state'] == 'unknown':
        message = ('setup incomplete; ' if not answer.get('setup_confirmed', True) else '') + 'finish notice armed; delivery gate unconfirmed'
        action = 'inspect finish-notice delivery for ' + rid
    elif not answer.get('setup_confirmed', True):
        message, action = 'setup incomplete; finish notice armed', 'inspect launch setup for ' + rid
    else:
        message, action = ('workspace finish notice armed' if recipient == 'workspace' else 'finish notice armed'), 'end your turn'
    answer['notice'] = 'Child ' + rid + ' exists; ' + message + ' — next: ' + action
    answer.setdefault('next', {'text':action, 'argv':['vqro','run','agent-notices.status',json.dumps({'agent':rid})]})
    return answer


def require_notice_result(ext, answer):
    """Required postcondition may fail AFTER spawn; preserve the original effect evidence."""
    notice = answer.get('finish_notice') or {}
    if (answer.get('agent') and notice.get('required') is True
            and (notice.get('state') != 'armed' or notice.get('recipient') != 'caller')):
        message = answer.get('notice', 'Child exists; required finish notice is unconfirmed')
        if ext.script_mode():
            message = message.split(' — next:', 1)[0]
        raise VqroError(message, 'notice_incomplete', data={'outcome':'indeterminate' if notice.get('state') == 'unknown' else answer.get('outcome', 'observed'),
            'phase':'setup','result':copy.deepcopy(answer),'finish_notice':copy.deepcopy(notice),
            'next':copy.deepcopy(answer.get('next') or {'text':'inspect the original launch; do not resend'})})
    return answer


def effect_unknown(error):
    """Keep explicit effect evidence ahead of broad error-kind defaults."""
    data = getattr(error, 'data', None)
    if isinstance(data, dict):
        if data.get('outcome') in ('unknown', 'indeterminate'):
            return True
        if data.get('outcome') == 'rejected' or data.get('sent') is False:
            return False
    return getattr(error, 'kind', 'unknown') not in ('no_grant','forbidden','invalid','unsupported','quota','overloaded','not_found')


def finish_launch(ext, resource, spawn_result, *, requested_finish=None, origin=None):
    """Called ONLY with launch()'s local observed resource.spawn reply, in that callback.

    Child and host come from the local return values, never a parent/receipt/spawn
    argument supplied to pi.new, restore or another launch command. The public
    coordination handler rejects callers not verified as the managed launcher.
    requested_finish is supplied only by Pi's private prepared-parent callable,
    never saved arguments, a deferred finish or arbitrary placement/restore data.
    """
    op, receipt = None, None
    try:
        host = (spawn_result.get('resource') or {}).get('id')
        effect = spawn_result.get('effect')
        if (spawn_result.get('outcome') != 'observed' or resource.get('host') != host
                or not isinstance(effect, str) or not effect):
            raise VqroError('observed spawn result does not bind this child', 'indeterminate')
        window = ext.invoke('coordination.inbox.window', {})
        op = window['epoch'] + ':launch-notice:' + uuid.uuid4().hex
        registration_args = {'op':op,'child':resource['id'],'spawn':host,'effect':effect,
            **({'requested_finish':copy.deepcopy(requested_finish)} if requested_finish is not None else {})}
        if origin is not None:
            origin['registration'].update(state='attempted',op=op,args=copy.deepcopy(registration_args),disposition='unknown')
        registered = ext.invoke('coordination.notice.launch', registration_args)
        if not isinstance(registered, dict) or registered.get('state') != 'recorded':
            raise VqroError('protected launch receipt unconfirmed', 'indeterminate')
        receipt = registered['receipt']
        if origin is not None:
            origin['registration'].update(disposition='recorded',receipt=receipt)
        result = ext.invoke('agent-notices.setup', {'resource': resource['id']})
        if not isinstance(result, dict) or result.get('state') not in ('armed', 'off', 'not set up', 'skipped: gap'):
            raise VqroError('notifier baseline unconfirmed', 'indeterminate')
        caller = (ext.caller() or {}).get('initiator')
        owner = ext.owner() if hasattr(ext, 'owner') else None
        return {'notices': dict(result, receipt=receipt, recipient='workspace' if caller == owner else 'caller')}
    except Exception as error:
        kind = getattr(error, 'kind', 'unknown')
        uncertain = op is not None and effect_unknown(error)
        if origin is not None and origin['registration']['state']=='attempted' and origin['registration'].get('disposition')!='recorded':
            origin['registration'].update(disposition='unknown' if effect_unknown(error) else 'refused',kind=kind)
        result = {'state': 'not set up', 'reason': kind + '; no automatic launch-receipt retry',
                  'outcome':'unknown' if uncertain else 'rejected',
                  **({'receipt':receipt} if receipt else {}), **({'op': op} if op else {})}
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
