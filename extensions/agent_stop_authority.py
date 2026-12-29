"""Daily Stop authority over current cooperative C2 attribution, not process auth.

No effect, grant, restart intent or cached permission is created here. The caller
checks again at its final dispatch cut; popup confirmation is consent, not a grant.
"""
import copy
import time

from agent_restart_caller import requester
from coordination_launch_notices import binding, pin
from coordination_policy import OWNER, Policy, PolicyError
from vqro_display import label
from vqro_ext import VqroError
from vqro_views import resource_identity


def refuse(resource):
    name = label(resource.get('name') or resource.get('id') or 'Agent')
    raise VqroError(name + ' was started by someone else — next: ask its owner or launcher to stop it',
                    'not_authorized')


def current(descriptor, resources, providers):
    """A current endpoint/host observation, not authority derived from a title."""
    for endpoint in (descriptor, descriptor.get('host')):
        if endpoint is None:
            continue
        row = resources.get(endpoint['id'], {})
        provider = providers.get(endpoint['provider'], {})
        if (not endpoint.get('incarnation') or provider.get('connected') is not True
                or provider.get('synced') is not True
                or type(row.get('provider_generation')) is not int
                or type(provider.get('generation')) is not int
                or row['provider_generation'] != provider['generation']
                or provider.get('instance') != endpoint.get('instance')):
            return False
    return True


def own_endpoint(principal, rid, resources, providers):
    observed = []
    for other, resource in resources.items():
        if resource.get('kind') != 'agent':
            continue
        native = (resource.get('data') or {}).get('agent') or {}
        try:
            descriptor = binding(resources, other)
        except PolicyError as error:
            if error.kind == 'conflict' and principal in (resource.get('principal'), native.get('principal'),
                    native.get('tool_principal'), resources.get(resource.get('host'), {}).get('principal')):
                return False
            continue
        if descriptor.get('principal') == principal:
            if other == rid and not current(descriptor, resources, providers):
                return False
            observed.append(other)
    return observed == [rid]


def require(ext, targets):
    """Authorize ALL exact affected endpoints from fresh facts, or refuse before effects."""
    targets = list(targets)
    if not targets:
        return
    ext.fresh()
    try:
        owner_entry, principal = requester(ext)
    except VqroError:
        refuse(targets[0])
    with ext.cache_lock:
        entries, resources, providers = copy.deepcopy((ext.entries, ext.resources, ext.providers))
        epoch = getattr(ext, 'epoch', None)
    # An authorization read cannot retarget an already selected endpoint/session.
    for selected in targets:
        actual = resources.get(selected['id'])
        if actual is None or resource_identity(actual, entries, epoch) != resource_identity(selected, entries, epoch):
            raise VqroError('selected agent/session changed before Stop; nothing sent', 'stale')
    if principal == owner_entry['value']:
        return  # D15: no grant parser or optional coordinator can remove owner recovery.
    # A lagging cache must not make the former owner Policy.has()'s implicit owner.
    if entries.get(OWNER) != owner_entry:
        refuse(targets[0])
    policy = None
    for resource in targets:
        rid = resource['id']
        if own_endpoint(principal, rid, resources, providers):
            continue
        try:
            if policy is None:
                policy = Policy(entries, resources, time.time_ns() // 1_000_000)
            if policy.has(principal, 'stop', rid):
                continue
        except PolicyError:
            pass  # malformed ordinary config never creates a grant
        try:
            expected_pin = pin(resources, binding(resources, rid), epoch)
            proof = ext.invoke('coordination.notice.restart.check', {'source': rid})
        except Exception:
            proof = None  # read-only uncertainty is not authority; no effect to replay
        if (isinstance(proof, dict) and proof.get('kind') == 'launching_principal'
                and proof.get('principal') == principal and isinstance(proof.get('receipt'), str)
                and proof['receipt'] and proof.get('child_pin') == expected_pin):
            continue
        refuse(resource)
