"""Cooperative callback attribution for restart requests, not process authentication.

This only scopes a caller to its job/ticket. Coordination independently owns the
protected direct-launch relation and stop-admission permission.
"""
from vqro_ext import VqroError


def requester(ext, expected=None, *, waiting=False, owner_override=False):
    entry = ext.vqro.call('workspace.get', {'key': 'doc/principals/owner'})
    owner = (entry or {}).get('value')
    caller = ext.caller() or {}
    principal = caller.get('principal')
    valid_owner = isinstance(owner, str) and owner not in ('', 'undeclared', 'owner-unset')
    if not valid_owner:
        raise VqroError('Workspace owner attribution is unavailable; nothing dispatched.', 'forbidden')
    worker = waiting and expected is not None and all(caller.get(key) == 'extension:agents'
                                                   for key in ('actor', 'principal', 'initiator'))
    if worker:
        return entry, expected  # exact protected intent still checked by managed Pi
    direct = (isinstance(principal, str) and principal not in ('', 'undeclared', 'owner-unset', 'system')
              and not principal.startswith(('extension:', 'host:', 'system:'))
              and caller.get('initiator') == principal
              and (principal == owner or caller.get('actor') in (principal, 'extension:agents', 'extension:pi')))
    if not direct or expected is not None and principal != expected and not (owner_override and principal == owner):
        raise VqroError('Restart belongs to its configured requester; no authority was borrowed.', 'forbidden')
    return entry, principal
