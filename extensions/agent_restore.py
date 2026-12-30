#!/usr/bin/env python3
"""Native-session restart policy. Delivery remains closed; nothing is replayed."""
import copy
import json
import hashlib
from pathlib import Path
import threading
import time
import sys
import uuid

from vqro_ext import Extension, VqroError, layout_occurrences, views_in, spawn_shell, command_payload, first_tabs, is_stack, replace_at
from vqro_command_args import node_at
from vqro_display import label
from agent_wording import status_icon
from vqro_views import resource_identity, close_targets

PREFIX = 'doc/agent-restore/views/'
MAX_RECORDS = 1024
MAX_BYTES = 16384
RESTART_REASONS = {'stopped_by_restart', 'holder_lost', 'server_stop', 'host_shutdown'}
COMMANDS = {'pi': 'pi.restore', 'codex': 'codex.restore', 'claude-code': 'claude-code.restore'}
SETTINGS = {'pi': 'doc/settings/pi', 'codex': 'doc/settings/codex', 'claude-code': 'doc/settings/claude-code'}
ATTEMPTS = 'operational/agent-restore/'
MEMBERS = 'doc/agents/members/'
RESTORE_PRINCIPAL = 'extension:agent-restore'
PASS_VIEW = 'restore.pass'
MENU_PREFIX = 'menu/agent-restore.unpause.'
HANDBACK_PREFIX = 'handback/'
SUPERSEDED = 'this pane now shows another agent; restore skipped'


class ViewSuperseded(Exception):
    pass


class ElsewherePreDispatch(VqroError):
    """In-process helper evidence; a backend wire error kind cannot manufacture this type."""
    def __init__(self, refusal):
        super().__init__('Native session is running elsewhere; restore refused.',
                         'restore_running_elsewhere', data={'refusal': refusal})


def agent_restore_views(ext):
    return {key[len(PREFIX):] for key in ext.entries if key.startswith(PREFIX)}


def mapping(value):
    return value if isinstance(value, dict) else {}


def facts(resource):
    return mapping(mapping(resource.get('data')).get('agent'))


def session(resource):
    value = facts(resource).get('session')
    return value if isinstance(value, dict) else {}


def model_observation(value):
    """Only the existing bounded native DTO, never config/catalogue/title facts."""
    value = mapping(value)
    def text(item, bound):
        return isinstance(item, str) and bool(item) and item.isprintable() and len(item.encode('utf-8')) <= bound
    model = {key: value[key] for key, bound in (('id', 256), ('label', 512), ('effort', 64))
             if text(value.get(key), bound)}
    native = {key: mapping(value.get('native'))[key] for key in ('provider', 'api')
              if text(mapping(value.get('native')).get(key), 128)}
    if native:
        model['native'] = native
    return model


def recorded_model_labels(record):
    """Saved observations, not a claim about a closed/current native session."""
    model = model_observation(record.get('model') or mapping(record.get('session')).get('model'))
    name = model.get('id') or 'not observed'
    provider = mapping(model.get('native')).get('provider')
    if model.get('label') and model['label'] != model.get('id'):
        name += ' (' + label(model['label'], 64) + ')'
    if provider and model.get('id'):
        name += ' · ' + provider
    return ['Last recorded model: ' + label(name, 1024),
            'Last recorded thinking: ' + label(model.get('effort') or 'not observed', 64),
            'Launch profile: ' + label(record.get('configuration') or 'not observed', 128)]


def session_observation_changes(record, resource, freeze_identity):
    """Project one observation identically at the trigger and fresh-CAS writer."""
    native, old = session(resource), mapping(record.get('session'))
    if not native or freeze_identity:
        return {}
    if (native.get('id'), native.get('native')) != (old.get('id'), old.get('native')):
        return {'session': copy.deepcopy(native), 'model': copy.deepcopy(native.get('model')),
                'cwd': native.get('cwd') or resource.get('cwd')}
    availability = mapping(facts(resource).get('availability'))
    if (record.get('runtime') != 'pi' or resource.get('available') is not True
            or resource.get('state') != 'live' or facts(resource).get('lifecycle', 'live') != 'live'
            or (availability and availability.get('state') != 'available')):
        return {}
    model = model_observation(native.get('model'))
    if not model.get('id') or (model == record.get('model') and model == old.get('model')):
        return {}  # omitted/truncated readback retains the last recorded observation
    updated = copy.deepcopy(old)
    updated['model'] = copy.deepcopy(model)
    return {'session': updated, 'model': model, 'resume_current_model': 'effort' in model}


def elsewhere_refusal(record, resources, entries=None):
    """Typed evidence from a restore driver's PRE-dispatch branch, never from an error string.

    A target list is only presentation evidence. Actions must freshly resolve each target;
    unknown/unavailable writers still block existing drivers but do not gain Stop actions.
    """
    def ident(value):
        return isinstance(value, str) and bool(value) and len(value.encode('utf-8')) <= 128 and value.isprintable()
    source, runtime, native = record.get('resource'), record.get('runtime'), mapping(record.get('session')).get('id')
    if not all(ident(value) for value in (source, runtime, native)) or not isinstance(resources, list):
        return None
    matches = set()
    for row in resources:
        if not isinstance(row, dict) or row.get('available') is not True or row.get('state') != 'live':
            continue
        if row.get('kind') == 'terminal':
            declaration = mapping(mapping(mapping(entries).get('doc/agents/terminals/' + str(row.get('id')))).get('value'))
            observed = mapping(declaration.get('session'))
        elif row.get('kind') == 'agent' and facts(row).get('lifecycle', 'live') == 'live':
            observed = session(row)
        else:
            continue
        if observed.get('id') != native or row.get('id') == source:
            continue
        if not ident(row.get('id')):
            return None
        matches.add(row['id'])
        if len(matches) > 32:
            return None  # do not truncate the set whose eventual end must be proved
    if not matches:
        return None
    return {'v': 1, 'kind': 'running_elsewhere', 'phase': 'pre_dispatch', 'source': source,
            'runtime': runtime, 'session': native, 'resources': sorted(matches)}


def writer_session(resource, entries):
    if resource.get('kind') == 'terminal':
        value = mapping(mapping(entries.get('doc/agents/terminals/' + str(resource.get('id')))).get('value'))
        return mapping(value.get('session'))
    return session(resource)


def capture_conflict_target(resource, cut):
    """A declared owning host is useful only when its complete incarnation is bound."""
    declaration = mapping(facts(resource).get('host'))
    host_id = declaration.get('resource')
    host = next((row for row in cut['resources'] if isinstance(row, dict) and row.get('id') == host_id), {})
    keys = {'id': 'backend_ref', 'provider': 'provider', 'instance': 'instance',
            'incarnation': 'incarnation', 'kind': 'kind'}
    qualified = (resource.get('kind') == 'agent' and declaration.get('owns_lifecycle') is True
                 and isinstance(host_id, str) and bool(host_id) and bool(host)
                 and all(isinstance(declaration.get(key), str) and declaration[key] == host.get(field)
                         for key, field in keys.items())
                 and all(declaration.get(key) for key in ('id', 'provider', 'kind')))
    return {'identity': resource_identity(resource, cut['entries'], cut['epoch']),
            'owns_lifecycle': bool(qualified), 'host': host_id if qualified else None,
            'host_identity': {field: host.get(field) for field in ('id', 'provider', 'instance', 'incarnation', 'backend_ref', 'kind')}
                             if qualified else None}


def terminal_end(resource):
    return resource.get('state') == 'finished' and isinstance(resource.get('exit'), dict) and bool(resource['exit'])


def record_fingerprint(record):
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()).hexdigest()


def reopen_key(view, version):
    return 'reopen/' + hashlib.sha256(view.encode()).hexdigest() + '/' + str(version)


def refusal_matches(refusal, record):
    if not isinstance(refusal, dict) or set(refusal) != {'v', 'kind', 'phase', 'source', 'runtime', 'session', 'resources'}:
        return False
    ids = refusal.get('resources')
    return (type(refusal.get('v')) is int and refusal['v'] == 1 and refusal.get('kind') == 'running_elsewhere'
            and refusal.get('phase') == 'pre_dispatch' and refusal.get('source') == record.get('resource')
            and refusal.get('runtime') == record.get('runtime')
            and refusal.get('session') == mapping(record.get('session')).get('id')
            and isinstance(ids, list) and 1 <= len(ids) <= 32
            and all(isinstance(rid, str) and rid and len(rid.encode()) <= 128 and rid.isprintable()
                    and rid != record.get('resource') for rid in ids) and ids == sorted(set(ids)))


def elsewhere_locations(entries, resource, *, include_paused=False):
    views = {key[5:] for key, entry in entries.items() if key.startswith('view/')
             and mapping(entry.get('value')).get('resource') == resource
             and (include_paused or mapping(entry.get('value')).get('publication_paused') is not True)}
    result = []
    for key, entry in sorted(entries.items()):
        if key.startswith('layout/') and isinstance(entry.get('value'), dict):
            for context in layout_occurrences(entry['value']):
                if context['view'] in views:
                    result.append({'view': context['view'], 'tab': context.get('title', ''), 'pane': context['view'],
                                   'context': dict(context, layout=key[7:], layout_version=entry.get('version'))})
    return result


def pane_close_supported(location):
    context = location.get('context') or {}
    # Direct Stack membership needs the Stack's explicitly labelled removal/stop flow, not panes.close.
    return not ('stack_path' in context and len(context.get('path', [])) == len(context['stack_path']) + 1)


def put_record(ext, view, record, *, create=False, expected=None, preconditions=None):
    record = copy.deepcopy(record)
    if len(json.dumps(record).encode()) > MAX_BYTES:
        raise VqroError('Agent restore record exceeds 16 KiB', 'too_large')
    key = PREFIX + view
    if not ext.version(key) and len(agent_restore_views(ext)) >= MAX_RECORDS:
        raise VqroError('Agent restore record limit reached', 'too_large')
    if not create and expected is None and preconditions is None and ext.value(key) == record:
        return
    version = 0 if create else ext.version(key) if expected is None else expected
    ops = [{'op': 'set', 'key': key, 'value': record, 'expect': version}]
    from collections_state import observe_membership_ops
    previous = ext.value(key)
    if isinstance(previous, dict):
        ops.extend(observe_membership_ops(ext, view, previous, record))
    fences = {'preconditions': preconditions} if preconditions is not None else {}
    result = ext.apply(ops, 'agent-restore: launch/session changed', **fences)
    values = {op['key']: op['value'] for op in ops}
    for change in result.get('changes', []):
        if change['key'] in values and ext.version(change['key']) <= change['version']:
            ext.entries[change['key']] = {'value': values[change['key']], 'version': change['version']}


def launch_metadata(ext, runtime, account):
    """Nonsecret launch selection; account references, never credentials or argv."""
    binding = None
    if account is not None:
        entry = ext.vqro.call('workspace.get', {'key': 'doc/settings/accounts'})
        binding = {'account': account['id'],
                   'ref': {key: account[key] for key in ('native_provider', 'login_ref', 'secret_ref', 'host') if key in account},
                   'revision': (entry or {}).get('version', 0)}
    return {'configuration': runtime['name'], 'account': binding}


def account_observation(resource):
    """Only public binding identity; labels, usage and process epochs are churn."""
    native = facts(resource)
    account = native.get('account') if isinstance(native.get('account'), dict) else {}
    credential = mapping(mapping(native.get('_claude')).get('credential_binding'))
    return {'account': {key: copy.deepcopy(account[key]) for key in ('id', 'provider', 'rev', 'native_provider') if key in account},
            'login_ref': copy.deepcopy(mapping(account.get('native')).get('login_ref')),
            'credential': {key: copy.deepcopy(credential[key]) for key in ('account', 'host', 'ref') if key in credential}}


def binding_conflicts(binding, observed):
    """Positive native evidence must agree even on the initial launch record."""
    published, credential = observed['account'], observed['credential']
    if binding is None:
        return bool(published or credential or observed.get('login_ref'))
    binding = mapping(binding)
    reference = mapping(binding.get('ref'))
    ident = binding.get('account')
    if not isinstance(ident, str) or not ident or not isinstance(binding.get('ref'), dict):
        return True
    return bool((published.get('id') is not None and published['id'] != ident) or
                (credential.get('account') is not None and credential['account'] != ident) or
                (observed.get('login_ref') is not None and observed['login_ref'] != reference.get('login_ref')) or
                (credential.get('host') is not None and credential['host'] != reference.get('host')) or
                (credential.get('ref') is not None and (credential['ref'] != reference.get('secret_ref') or
                                                       credential.get('host') != reference.get('host'))) or
                (published.get('native_provider') is not None and published['native_provider'] != reference.get('native_provider')))


def switched_binding(ext, record, observed):
    """Require positive native reference readback after a switch, never infer shared login."""
    published = observed['account']
    credential = observed['credential']
    ident = published.get('id') or credential.get('account')
    if not isinstance(ident, str) or not ident:
        shared = not published and not credential and record.get('account') is None and not record.get('account_unknown')
        return {'account_unknown': not shared, 'account_observation': observed}
    unknown = {'account_unknown': True, 'account_observation': observed}
    previous = record.get('account_observation') or {}
    saved = mapping(record.get('account'))
    # A delayed first account fact can confirm already validated launcher
    # metadata. This is not a change from one observed binding to another.
    prior_id = (previous.get('account') or {}).get('id') or (previous.get('credential') or {}).get('account')
    if not prior_id and not record.get('account_unknown') and ident == saved.get('account') \
            and not binding_conflicts(saved, observed):
        return {'account_unknown': False, 'account_observation': observed}
    if credential.get('account') and credential['account'] != ident:
        return unknown
    entry = ext.vqro.call('workspace.get', {'key': 'doc/settings/accounts'})
    rows = mapping((entry or {}).get('value')).get('accounts') or []
    rows = rows if isinstance(rows, list) else []
    runtime = {'claude-code': 'claude'}.get(record.get('runtime'), record.get('runtime'))
    selected = next((row for row in rows if isinstance(row, dict) and row.get('id') == ident and row.get('runtime') == runtime), None)
    if not selected or not isinstance(record.get('configuration'), str) or not record['configuration']:
        return unknown
    reference = {key: copy.deepcopy(selected[key]) for key in ('native_provider', 'login_ref', 'secret_ref', 'host') if key in selected}
    confirmed = (runtime == 'codex' and observed.get('login_ref') is not None
                 and observed['login_ref'] == selected.get('login_ref')) or \
                (runtime == 'claude' and credential.get('ref') is not None
                 and credential['ref'] == selected.get('secret_ref') and credential.get('host') == selected.get('host')) or \
                (runtime == 'pi' and published.get('native_provider') is not None
                 and published['native_provider'] == selected.get('native_provider'))
    if not confirmed:
        return unknown
    return {'account': {'account': ident, 'ref': reference, 'revision': entry['version']},
            'configuration': record['configuration'], 'account_unknown': False, 'account_observation': observed}


def launch_record(ext, resource, runtime, metadata=None):
    """Build from observed facts; never derive identity from a title or view name."""
    metadata = metadata or {}
    observed_account = account_observation(resource)
    binding_unknown = binding_conflicts(metadata.get('account'), observed_account)
    native = session(resource)
    host = ext.resources.get(resource.get('host'), {})
    from collections_state import endpoint_principal
    record = {'resource': resource['id'], 'host': resource.get('host'),
              'runtime': {'Pi': 'pi', 'Pi resume': 'pi', 'Codex': 'codex', 'Claude': 'claude-code'}.get(runtime, runtime),
              'session': native, 'cwd': native.get('cwd') or resource.get('cwd'),
              'provider': host.get('provider') or resource.get('provider'),
              'account': metadata.get('account'), 'configuration': metadata.get('configuration'),
              'account_observation': observed_account,
              'account_unknown': binding_unknown,
              'model': native.get('model'),
              'principal': resource.get('principal') or facts(resource).get('principal') or facts(resource).get('tool_principal')
                           or endpoint_principal(resource, ext.resources),
              'title': resource.get('title') or native.get('title') or resource.get('name') or runtime}
    if record['runtime'] == 'pi' and type(metadata.get('testing_enabled')) is bool:
        record['testing_enabled'] = metadata['testing_enabled']
    # The launch callback supplies a proven launcher; this records no membership or grant.
    from agent_notices_setup import recorded_parent
    try:
        record['notice_parent'] = recorded_parent(ext, resource)
    except VqroError as error:
        record['notice_parent_error'] = error.kind  # persist the agent even when optional parent lookup fails
    return copy.deepcopy(record)


def record_launch(ext, resource, view, runtime, metadata=None, *, create=False):
    """Called inside the authenticated launcher command, never from supplied args."""
    put_record(ext, view, launch_record(ext, resource, runtime, metadata), create=create)


def identity_record(value):
    return isinstance(value, dict) and value.get('integration') == 'identity-only'


def is_tier1(record):
    return record.get('runtime') in ('tier1-claude', 'tier1-pi', 'tier1-pi1', 'tier1-codex')


def restore_key(record):
    # Runtime/configuration are observations, not identity: conflicting metadata on
    # two views must never split one original agent into two launch reservations.
    return record.get('resource'), mapping(record.get('session')).get('id')


def session_reserved(key, reserved):
    # Distinct sources naming the same native session are competing writers, not aliases.
    return key in reserved or bool(key[1] and any(other[1] == key[1] for other in reserved))


def conflicting_account(left, right):
    if ('account' not in left or 'account' not in right
            or left.get('account_unknown') is True or right.get('account_unknown') is True):
        return False
    a, b = left['account'], right['account']
    if a is None or b is None:
        return a is not b  # explicit shared login conflicts with an explicit named binding
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    pairs = [(a, b, 'account')] + [(mapping(a.get('ref')), mapping(b.get('ref')), field)
            for field in ('native_provider', 'login_ref', 'secret_ref', 'host')]
    return any(field in x and field in y and x[field] is not None and y[field] is not None
               and x[field] != y[field] for x, y, field in pairs)


def terminal_session(ext, resource, *, fresh=False):
    key = 'doc/agents/terminals/' + str(resource.get('id'))
    row = ext.vqro.call('workspace.get', {'key': key}) if fresh else None
    declaration = (row or {}).get('value') if fresh else ext.value(key)
    return mapping(mapping(declaration).get('session'))


def require_tier1_restore_platform():
    if sys.platform == 'win32':
        raise VqroError('tier-1 restore is not supported on Windows yet', 'restore_pre_spawn_refused')


def tier1_record_launch(ext, resource, view, runtime, argv, cwd, account=None):
    """Durable terminal reservation, including launches not yet reporting a native session."""
    if sys.platform == 'win32':
        return  # no native restart reservation or promise on an unqualified platform
    declaration = ext.vqro.call('workspace.get', {'key': 'doc/agents/terminals/' + resource['id']})
    declared = mapping((declaration or {}).get('value'))
    native = mapping(declared.get('session'))
    record = {'resource': resource['id'], 'host': resource['id'], 'runtime': 'tier1-' + runtime,
              'argv': copy.deepcopy(argv), 'cwd': native.get('cwd') or cwd or resource.get('cwd'),
              'session': copy.deepcopy(native), 'provider': resource.get('provider'),
              'principal': resource.get('principal'), 'title': resource.get('name') or runtime,
              'account': ({key: copy.deepcopy(account[key]) for key in ('id', 'provider', 'native_provider', 'kind', 'revision')
                           if key in account} if isinstance(account, dict) else None)}
    launcher = mapping(declared.get('launcher'))
    if any(key in declared or key in launcher for key in ('plugin_contract', 'plugin_binding', 'plugin_native_tuple')):
        # Retain package origin before the first authoritative native observation.
        record.update(integration='identity-only', principal=None)
        for key in ('plugin_contract', 'plugin_binding', 'plugin_native_tuple', 'profile'):
            if key in declared or key in launcher:
                record[key] = copy.deepcopy(declared.get(key, launcher.get(key)))
        selected = record.get('profile') or {}
        if isinstance(selected, dict) and selected.get('runtime') in ('pi', 'pi1', 'claude'):
            record['runtime'] = 'tier1-' + selected['runtime']
    put_record(ext, view, record, create=True)


def adopt_tier1_views(ext, failures):
    """Adopt only declared live terminal agents; launcher metadata is not session evidence."""
    if sys.platform == 'win32':
        return
    for key, entry in list(ext.entries.items()):
        value = mapping(entry.get('value'))
        if not key.startswith('view/') or value.get('kind') != 'terminal':
            continue
        view = key[len('view/'):]
        resource = ext.resources.get(value.get('resource'), {})
        declaration = mapping(ext.value('doc/agents/terminals/' + str(resource.get('id'))))
        runtime = declaration.get('app')
        native = mapping(declaration.get('session'))
        if PREFIX + view in ext.entries or resource.get('kind') != 'terminal' or resource.get('state') != 'live' \
                or runtime not in ('claude', 'pi') or not declaration.get('pull'):
            continue
        try:
            existing = ext.vqro.call('workspace.get', {'key': PREFIX + view})
            if existing is not None:
                ext.entries[PREFIX + view] = existing
                continue
            launcher = mapping(declaration.get('launcher'))
            argv = launcher.get('argv')
            # Old launches did not record launcher metadata. Use the same exact-argv
            # rule as structured adoption, never a basename/title or single-setting guess.
            if not argv:
                configured = mapping(ext.value('doc/settings/tier1')).get(runtime) or [runtime]
                observed = resource.get('argv')
                wrapper = ['python3', str(Path(__file__).resolve().parent / 'tier1_run.py'), '--']
                suffix = observed[len(wrapper) + len(configured):] if isinstance(observed, list) else []
                if (isinstance(configured, list) and isinstance(observed, list)
                        and observed[:len(wrapper) + len(configured)] == wrapper + configured
                        and len(suffix) == 2 and suffix[0] == ('--settings' if runtime == 'claude' else '-e')):
                    argv = configured
            tier1_record_launch(ext, resource, view, runtime, argv, native.get('cwd') or resource.get('cwd'),
                                account=launcher.get('account') or declaration.get('account'))
        except VqroError as error:
            if view not in failures and len(failures) < MAX_RECORDS:
                failures.add(view)
                ext.notify('Terminal agent restart-record adoption unconfirmed (' + error.kind + ').', 'warn')


def observed_configuration(ext, resource, runtime):
    """Compare literal native argv after the bridge's -- with configured argv.

    Unknown argv, wrappers without --, or multiple matches never select settings.
    No executable basename, title, environment or lone-entry inference is used.
    """
    argv = mapping(ext.resources.get(resource.get('host'))).get('argv')
    if not isinstance(argv, list) or '--' not in argv:
        return None
    native_argv = argv[argv.index('--') + 1:]
    rows = mapping(ext.value(SETTINGS[runtime])).get('runtimes')
    matches = [row.get('name') for row in rows if isinstance(row, dict)
               and row.get('argv') == native_argv and isinstance(row.get('name'), str) and row['name']] if isinstance(rows, list) else []
    return matches[0] if len(matches) == 1 else None


def adopt_live_views(ext, failures):
    """Only bridge-backed, live agent panels with an observed native session."""
    software_runtimes = {'vqro-bridge-pi': 'pi', 'pi-rpc': 'pi',
                         'vqro-bridge-codex': 'codex', 'vqro-bridge-claude': 'claude-code'}
    placed = {view for key, row in ext.entries.items() if key.startswith('layout/')
              for view in views_in(row['value'])}
    for key, entry in list(ext.entries.items()):
        if not key.startswith('view/agents-'):
            continue
        view = key[len('view/'):]
        value = mapping(entry.get('value'))
        if PREFIX + view in ext.entries or value.get('owner') != 'agents' or value.get('kind') != 'panel':
            continue
        resource = ext.resources.get(value.get('resource'), {})
        native_id = session(resource).get('id')
        provider = mapping(getattr(ext, 'providers', {}).get(resource.get('provider')))
        runtime = software_runtimes.get(mapping(provider.get('software')).get('name'))
        if resource.get('kind') != 'agent' or resource.get('state') != 'live' or not resource.get('host') \
                or provider.get('role') != 'runtime' or not runtime \
                or not isinstance(native_id, str) or not native_id:
            continue
        if view == 'agents-' + str(resource.get('id')) and view not in placed:
            # In-place restore already owns this exact live endpoint elsewhere.
            # Do not re-adopt the launcher's unused canonical view as a phantom.
            if any(rec.get('resource') == resource['id'] and rec.get('runtime') == runtime
                   and mapping(rec.get('session')).get('id') == native_id
                   and mapping(mapping(rec.get('session')).get('native')).get('file') == mapping(session(resource).get('native')).get('file')
                   and mapping(ext.value('view/' + name[len(PREFIX):])).get('owner') == 'agents'
                   and mapping(ext.value('view/' + name[len(PREFIX):])).get('resource') == resource['id']
                   for name, row in ext.entries.items() if name.startswith(PREFIX) and name != PREFIX + view
                   for rec in [mapping(row.get('value'))]):
                continue
        # Re-read the exact key before create: a restarted observer must not
        # overwrite a launch record absent from its older event cache.
        try:
            existing = ext.vqro.call('workspace.get', {'key': PREFIX + view})
            if existing is not None:
                ext.entries[PREFIX + view] = existing
                continue
            record = dict(launch_record(ext, resource, runtime,
                          {'configuration': observed_configuration(ext, resource, runtime)}), adopted=True)
            if record['account_unknown']:
                record.update(switched_binding(ext, record, record['account_observation']))
            put_record(ext, view, record, create=True)  # never adopt over a concurrent launch
        except VqroError as error:
            # A bad/oversized view must not prevent startup or healthy restores.
            # Retry only record observation/CAS on later facts, never native effects.
            if view not in failures and len(failures) < MAX_RECORDS:
                failures.add(view)
                ext.notify('Agent restart-record adoption unconfirmed for ' + label(view, 128)
                           + ' (' + error.kind + '); existing restores remain available.', 'warn')


def restart_candidate(record, resources):
    """Planning hint only; SDK absence is not managed-native end permission."""
    if not isinstance(record, dict) or not record.get('resource'):
        return False
    resource = resources.get(record.get('resource'))
    return resource is None or (resource.get('state') == 'finished'
            and (resource.get('exit') or {}).get('reason') in RESTART_REASONS)


def managed_restart_state(record, inventory):
    """Same-epoch fresh inventory only: missing registration is not host exit."""
    resources = mapping(inventory.get('resources'))
    source = resources.get(record.get('resource'))
    if source and source.get('kind') != 'agent':
        return 'deferred'
    if not restart_candidate(record, resources):
        if source and source.get('state') == 'finished':
            return 'ended'
        if source and source.get('state') == 'live' and source.get('available') is True and not source.get('stale'):
            return 'observed'
        return 'deferred'
    provider = mapping(mapping(inventory.get('providers')).get(record.get('provider')))
    if (not isinstance(record.get('host'), str) or not record['host']
            or provider.get('role') != 'backend' or provider.get('connected') is not True
            or provider.get('synced') is not True or type(provider.get('generation')) is not int
            or mapping(provider.get('identity_persistence')).get('state') != 'ok'):
        return 'deferred'
    host = resources.get(record['host'])
    if host is None:
        return 'eligible'  # This backend's completed authoritative inventory, not resource.list == [].
    if (host.get('kind') != 'terminal' or host.get('provider') != record.get('provider')
            or host.get('available') is not True or host.get('stale')
            or host.get('provider_generation') != provider['generation']):
        return 'deferred'
    if host.get('state') == 'finished':
        return 'eligible' if mapping(host.get('exit')).get('reason') in RESTART_REASONS else 'ended'
    return 'deferred'  # A live/unknown original host vetoes automatic native resume indefinitely.


class Attempts:
    """Durable claim before each launch; an uncertain effect is never replayed."""
    def __init__(self, ext):
        self.ext = ext
        ext.vqro.call('operational.register', {'name': 'agent-restore', 'bytes': 4 * 1024 * 1024})
        self.rows = ext.vqro.call('operational.snapshot', {'domain': 'agent-restore'})['entries']

    def get(self, key):
        return copy.deepcopy(self.rows.get(ATTEMPTS + key, {}).get('value'))

    def refresh(self, key):
        """Fresh protected read, including version recovery after a committed/lost ACK."""
        wire_key = ATTEMPTS + key
        result = self.ext.vqro.call('operational.get', {'domain': 'agent-restore', 'key': wire_key})
        if not isinstance(result, dict) or result.get('epoch') != self.ext.epoch:
            raise VqroError('Operational read epoch changed', 'conflict')
        entry = result.get('entry')
        if entry is None:
            self.rows.pop(wire_key, None)
        elif isinstance(entry, dict) and type(entry.get('version')) is int:
            self.rows[wire_key] = copy.deepcopy(entry)
        else:
            raise VqroError('Operational read entry is unknown', 'invalid')
        return self.get(key)

    def put(self, key, value):
        self.put_many({key: value})

    def put_many(self, values):
        values = {ATTEMPTS + key: value for key, value in values.items()}
        result = self.ext.vqro.call('operational.apply', {'domain': 'agent-restore',
            'ops': [{'op': 'set', 'key': key, 'value': value, 'expect': self.rows.get(key, {}).get('version', 0)}
                    for key, value in values.items()], 'note': 'agent-restore: no-replay claim'})
        for change in result['changes']:
            key = change.get('key') or (next(iter(values)) if len(values) == 1 else None)
            if key in values:
                self.rows[key] = {'version': change['version'], 'value': copy.deepcopy(values[key])}


class Restore:
    def __init__(self, ext, attempts, asynchronous=True, retry_delay=0.5, retry_max=5.0):
        import identity_restore  # only the restore policy path loads integration-dependent code
        self.handtyped = identity_restore
        self.native_restore_runtimes = identity_restore.runtime_registry()
        self.ext, self.attempts = ext, attempts
        self.asynchronous = asynchronous
        self.epoch = None
        self.running = False
        self.dirty = False
        self.retry_delay, self.retry_max = retry_delay, retry_max
        self.retry_next, self.retry_epoch, self.retry_timer = retry_delay, ext.epoch, None
        self.lock = threading.RLock()
        self.cards = set()
        self.pending_results = {}
        self.handbacks = {}  # fail closed locally even when the protected presentation journal fails
        self.elsewhere_rendered = {}
        self.elsewhere_seen = {}  # pending monotonic custody survives an uncertain journal acknowledgement
        self.adoption_failures = set()
        self.reopen_previews = {}  # unconfirmed UI only; never recovers a native effect
        self.reopen_clock = time.monotonic

    def reopen_owner(self):
        owner = self.ext.owner()
        saved = self.ext.vqro.call('workspace.get', {'key': 'doc/principals/owner'})
        if (not owner or mapping(saved).get('value') != owner
                or (self.ext.caller() or {}).get('principal') != owner):
            raise VqroError('Only the human workspace owner can reopen a saved Pi session.', 'not_authorized')
        return owner

    def pre_dispatch_reopen(self, view, saved, pane, proof, epoch):
        record = mapping(saved.get('value'))
        value = mapping(mapping(pane).get('value'))
        return (proof.get('state') == 'superseded' and proof.get('dispatch_phase') == 'not_started'
                and proof.get('epoch') == epoch and proof.get('source') == record.get('resource')
                and proof.get('record_version') == saved.get('version')
                and proof.get('record_fingerprint') == record_fingerprint(record)
                and proof.get('binding_identity') == self.binding_identity(value)
                and not any(key in proof for key in ('resource', 'pending', 'native_attempted'))
                and not any(proof.get(key) for key in ('prior_native_uncertain', 'reopen_token', 'retry_token'))
                and value.get('kind') == 'panel' and value.get('owner') == 'agents'
                and value.get('resource') == record.get('resource') and value.get('agent_binding') is True
                and value.get('publication_paused') is True)

    def reopen_cut(self, view, claimed=None):
        if not isinstance(view, str) or not view or '/' in view or len(view.encode()) > 128:
            raise VqroError('Choose an existing saved Pi session.', 'invalid')
        cut = self.elsewhere_snapshot()
        if mapping(cut['entries'].get('doc/principals/owner')).get('value') != self.reopen_owner():
            raise VqroError('Workspace owner changed; nothing reopened.', 'not_authorized')
        saved = mapping(cut['entries'].get(PREFIX + view))
        rec = mapping(saved.get('value'))
        native = mapping(rec.get('session'))
        if (rec.get('runtime') != 'pi' or identity_record(rec) or rec.get('account_unknown')
                or type(saved.get('version')) is not int or saved['version'] <= 0
                or len(json.dumps(rec).encode()) > MAX_BYTES
                or not all(isinstance(value, str) and value and '\0' not in value for value in
                           (rec.get('resource'), rec.get('configuration'), rec.get('provider'), rec.get('cwd'),
                            rec.get('principal'), native.get('id'), mapping(native.get('native')).get('file')))):
            raise VqroError('A known saved Pi configuration, account binding and native session reference are required.', 'unavailable')
        prior = mapping(self.attempts.refresh(view))
        proof = mapping(claimed.get('previous_attempt')) if claimed is not None else prior
        existing = cut['entries'].get('view/' + view)
        pre_dispatch = existing is not None and self.pre_dispatch_reopen(view, saved, existing, proof, cut['epoch'])
        if existing is not None and not pre_dispatch:
            raise VqroError('The saved pane already exists; use its current controls.', 'conflict')
        backend = mapping(mapping(cut.get('providers')).get(rec['provider']))
        spawn = mapping(mapping(backend.get('capabilities')).get('terminal.spawn'))
        if backend.get('connected') is not True or backend.get('synced') is not True or spawn.get('env') is not True:
            raise VqroError('The recorded backend inventory or bridge environment is unavailable.', 'unavailable')
        settings = mapping(cut['entries'].get(SETTINGS['pi']))
        options = mapping(settings.get('value')).get('runtimes')
        matches = [row for row in options if isinstance(row, dict) and row.get('name') == rec['configuration']] if isinstance(options, list) else []
        if len(matches) != 1:
            raise VqroError('The recorded Pi configuration is unavailable.', 'unavailable')
        from account_credentials import require_fresh
        require_fresh('pi', matches[0].get('argv'))
        self.reopen_holders(rec, cut)
        key = reopen_key(view, saved['version'])
        once, previous = self.attempts.refresh(key), self.attempts.refresh(view)
        if claimed is None:
            if once is not None or (previous is not None and not pre_dispatch):
                raise VqroError('Restore was already attempted; inspect its outcome, never replay.', 'conflict')
        elif once != claimed or previous != claimed:
            raise VqroError('Protected reopen claim changed; nothing dispatched.', 'stale')
        return cut, saved, settings, key

    def reopen_holders(self, rec, cut):
        native = rec['session']
        for row in cut['resources']:
            observed = writer_session(row, cut['entries'])
            # Unavailable/retained holders also refuse; this is not a global file lease.
            if (observed.get('id') == native['id']
                    or mapping(observed.get('native')).get('file') == native['native']['file']
                    or row.get('id') in (rec['resource'], rec.get('host'))):
                raise VqroError('A managed resource still holds this saved session; nothing reopened.', 'conflict')

    def reopen_popup(self, name, items):
        self.ext.contribute({'view/' + name: {'kind': 'panel', 'title': 'Reopen saved Pi session', 'items': []}}, exclusive=False)
        self.ext.publish(name, {'items': items})
        return {'client': {'popup': {'view': name, 'width': 88}}}

    def reopen(self, args):
        owner = self.reopen_owner()
        if set(command_payload(args)) - {'view'}:
            raise VqroError('Reopen accepts only a saved view reference.', 'invalid')
        with self.lock:
            if self.running:
                raise VqroError('A restore pass is running; nothing reopened.', 'unavailable')
            # Esc/q is client-local. A new selection supersedes every older UI
            # confirmation; no discarded token or protected native attempt is revived.
            previous, self.reopen_previews = self.reopen_previews, {}
            for old in previous.values():
                self.reopen_close_preview(old)
            if not args.get('view'):
                cut = self.elsewhere_snapshot()
                items = [{'type': 'text', 'wrap': True, 'text': 'Last recorded models (may be stale). Choose a closed Pi pane or a proven pre-launch superseded pane.'}]
                shown = 0
                for key, saved in sorted(cut['entries'].items()):
                    if (key.startswith(PREFIX) and mapping(saved.get('value')).get('runtime') == 'pi'
                            and ('view/' + key[len(PREFIX):] not in cut['entries'] or
                                 self.pre_dispatch_reopen(key[len(PREFIX):], saved,
                                     cut['entries'].get('view/' + key[len(PREFIX):]),
                                     mapping(self.attempts.get(key[len(PREFIX):])), cut['epoch']))):
                        recorded = mapping(saved.get('value'))
                        details = recorded_model_labels(recorded)
                        model = model_observation(recorded.get('model') or mapping(recorded.get('session')).get('model'))
                        items.append({'text': label(model.get('id') or 'model not observed', 256) + ' · '
                                      + label(recorded.get('title') or 'Pi', 80) + ' · ' + key[len(PREFIX):],
                                      'wrap': True, 'expanded': True,
                                      'command': 'agent-restore.reopen', 'args': {'view': key[len(PREFIX):]},
                                      'children': [{'type': 'text', 'wrap': True, 'text': value} for value in details]})
                        shown += 1
                        if shown >= MAX_RECORDS:
                            break
                if len(items) == 1:
                    items.append({'type': 'text', 'wrap': True, 'text': 'No closed saved Pi panes are available.'})
                return self.reopen_popup('agent-restore.reopen.picker', items)
            cut, saved, settings, _ = self.reopen_cut(args['view'])
            from vqro_placement import prepare
            existing = copy.deepcopy(cut['entries'].get('view/' + args['view']))
            placement = None if existing else prepare(self.ext, {
                'context': copy.deepcopy(mapping(args.get('context'))), 'placement': {'where': 'tab'}})
            token = uuid.uuid4().hex
            popup = 'agent-restore.reopen.' + token
            rec = saved['value']
            self.reopen_previews[token] = {'owner': owner, 'epoch': cut['epoch'], 'view': args['view'],
                'saved': copy.deepcopy(saved), 'settings': copy.deepcopy(settings), 'popup': popup,
                'owner_entry': copy.deepcopy(cut['entries']['doc/principals/owner']),
                'expires_at': self.reopen_clock() + 300,
                'placement': placement, 'existing_binding': existing}
            # Unique popup identity and first selectable Cancel also work on clients
            # without reveal; selection from an earlier confirmation cannot carry over.
            return self.reopen_popup(popup, [
                {'type': 'text', 'wrap': True, 'text': ('Reopen the saved conversation in this existing paused pane. No earlier input is replayed.'
                    if existing else 'Reopen the saved conversation in a new tab, paused. No earlier input is replayed.') },
                {'type': 'text', 'wrap': True, 'style': 'warn', 'text': 'Quit any other Pi using this session first'},
                {'type': 'text', 'wrap': True, 'text': 'No other copy may start during recovery. Managed inventory cannot detect every outside Pi.'},
                {'type': 'text', 'wrap': True, 'text': 'Reopen requests the known last recorded model/thinking below, not a guessed file model. Recorded values may be stale.'},
                *[{'type': 'text', 'wrap': True, 'text': value} for value in recorded_model_labels(rec)],
                {'text': 'Cancel', 'command': 'agent-restore.reopen.cancel', 'args': {'token': token}},
                {'text': 'Reopen in vqro', 'command': 'agent-restore.reopen.confirm', 'args': {'token': token}},
                {'text': 'Details', 'expanded': False, 'children': [
                    *[{'type': 'text', 'wrap': True, 'text': value} for value in recorded_model_labels(rec)],
                    {'type': 'text', 'wrap': True, 'text': 'Session: ' + label(rec['session']['id'], 256)},
                    {'type': 'text', 'wrap': True, 'text': 'File: ' + label(rec['session']['native']['file'], 1024)}]}])

    def reopen_close_preview(self, preview):
        try:
            self.ext.publish(preview['popup'], None)
            saved = self.ext.vqro.call('workspace.get', {'key': 'view/' + preview['popup']})
            if saved and mapping(saved.get('value')).get('owner') == 'agent-restore':
                self.ext.apply([{'op': 'delete', 'key': 'view/' + preview['popup'], 'expect': saved['version']}],
                               'agent-restore: close reopen confirmation')
        except VqroError:
            pass  # presentation cleanup cannot authorize or retry a native effect

    def reopen_cancel(self, args):
        owner = self.reopen_owner()
        if set(command_payload(args)) != {'token'}:
            raise VqroError('Reopen cancel requires only its confirmation token.', 'invalid')
        with self.lock:
            preview = self.reopen_previews.get(args.get('token'))
            if preview is None or preview['owner'] != owner:
                raise VqroError('Reopen confirmation is no longer available.', 'stale')
            self.reopen_previews.pop(args['token'])
            self.reopen_close_preview(preview)
            return {'state': 'cancelled', 'client': {'close': True}}

    def reopen_confirm(self, args):
        owner = self.reopen_owner()
        if set(command_payload(args)) != {'token'}:
            raise VqroError('Reopen confirmation requires only its token.', 'invalid')
        with self.lock:
            preview = self.reopen_previews.get(args.get('token'))
            if preview is None or preview['owner'] != owner:
                raise VqroError('Reopen confirmation is no longer available.', 'stale')
            self.reopen_previews.pop(args['token'])  # never retain a usable confirmation after dispatch begins
            view = preview['view']
            try:
                if self.reopen_clock() >= preview['expires_at']:
                    raise VqroError('Unconfirmed reopen preview expired; select it again.', 'stale')
                if self.running or preview['epoch'] != self.ext.epoch or not self.coordination_ready():
                    raise VqroError('Restore epoch or coordination readiness changed.', 'stale')
                cut, saved, settings, key = self.reopen_cut(view)
                if (saved != preview['saved'] or settings != preview['settings']
                        or cut['entries']['doc/principals/owner'] != preview['owner_entry']):
                    raise VqroError('Saved record or Pi configuration changed; confirm again.', 'stale')
                existing = cut['entries'].get('view/' + view)
                expected_binding = preview.get('existing_binding')
                if bool(existing) != bool(expected_binding) or (existing and (
                        existing['version'] < expected_binding['version'] or
                        self.binding_identity(existing['value']) != self.binding_identity(expected_binding['value']))):
                    raise VqroError('Saved pane binding changed; nothing reopened.', 'stale')
                from vqro_placement import prepare, place
                placement = prepare(self.ext, preview['placement']) if preview['placement'] is not None else None
                rec = saved['value']
                claim = {'state': 'reopen_prepared', 'epoch': cut['epoch'], 'view': view, 'source': rec['resource'],
                         'session': rec['session']['id'], 'record_version': saved['version'],
                         'record_fingerprint': record_fingerprint(rec), 'reopen_token': args['token'],
                         'owner': owner, 'owner_revision': preview['owner_entry']['version'],
                         'settings_version': settings['version']}
                if existing:
                    claim['previous_attempt'] = copy.deepcopy(self.attempts.refresh(view))
                # Acknowledgements, not later matching readback, admit the next step.
                # Both survive restart; neither an unknown ACK nor a new epoch releases them.
                self.attempts.put(key, claim)
                self.attempts.put(view, claim)
                fresh, current, current_settings, _ = self.reopen_cut(view, claimed=claim)
                if (fresh['epoch'] != cut['epoch'] or current != saved or current_settings != settings
                        or fresh['entries']['doc/principals/owner'] != preview['owner_entry']):
                    raise VqroError('Reopen proof cut changed; nothing dispatched.', 'stale')
                self.running = True
                handed = False
                try:
                    self.menu(view, True)
                    # Match Agents' persisted paused fallback from the outset. Its
                    # declaration publisher must not rewrite our just-created CAS
                    # binding before the normal restore driver takes ownership.
                    panel = {'kind': 'panel', 'owner': 'agents', 'title': rec.get('title') or 'Pi',
                             'resource': rec['resource'], 'agent_binding': True, 'publication_paused': True,
                             'items': [{'type': 'text', 'text': 'This agent pane is paused.'},
                                       {'text': 'Unpause', 'command': 'agent-restore.unpause', 'args': {'view': view}}]}
                    # Agents correctly prunes unplaced missing-resource panels.
                    # Create this view AND its tab in the same guarded transaction,
                    # before any native dispatch; never race a later tabs.show.
                    fences = [{'key': PREFIX + view, 'expect': saved['version']},
                              {'key': SETTINGS['pi'], 'expect': settings['version']},
                              {'key': 'doc/principals/owner', 'expect': preview['owner_entry']['version']}]
                    if existing:
                        # Reuse the proven pre-dispatch pane; retain its layout and
                        # keep the superseded claim inside the new protected intent.
                        current_binding = fresh['entries']['view/' + view]
                        panel = dict(current_binding['value'], **panel)
                        placed = self.ext.apply([{'op': 'set', 'key': 'view/' + view, 'value': panel,
                                                  'expect': current_binding['version']}],
                                                'agent-restore: reopen pre-dispatch paused pane', preconditions=fences)
                    else:
                        placed = place(self.ext, view, panel['title'], panel, placement, preconditions=[
                            {'key': 'view/' + view, 'expect': 0}, *fences])
                    version = next(row['version'] for row in placed['changes'] if row['key'] == 'view/' + view)
                    self.ext.entries['view/' + view] = {'value': panel, 'version': version}
                    self.ext.entries[PREFIX + view] = copy.deepcopy(saved)
                    binding = {'value': panel, 'version': version}
                    if self.asynchronous:
                        # Thread-local SDK invocation/owner context is NOT copied.
                        # Only acknowledged protected intent data crosses this boundary.
                        worker = threading.Thread(target=self.reopen_worker, args=(preview, claim, binding),
                                                  daemon=True, name='reopen-saved-pi')
                        worker.start()
                        handed = True
                        answer = {'state': 'starting', 'view': view}
                    else:  # deterministic offline policy tests, not a public execution mode
                        answer = self.reopen_worker(preview, claim, binding)
                    return dict(answer, client=dict(placed.get('client') or {}, close=True))
                finally:
                    if not handed:
                        self.running = False
                        self.pending_results.pop(view, None)
            finally:
                self.reopen_close_preview(preview)

    def reopen_worker(self, preview, claim, binding):
        """Managed restore authority; no caller invocation or owner callback is borrowed."""
        view, rec = preview['view'], preview['saved']['value']
        with self.lock:
            try:
                if self.asynchronous and self.ext.caller() is not None:
                    raise VqroError('Managed reopen unexpectedly retained a caller context.', 'not_authorized')
                cut = self.elsewhere_snapshot()
                if (cut['epoch'] != claim['epoch']
                        or cut['entries'].get('doc/principals/owner') != preview['owner_entry']
                        or cut['entries'].get(PREFIX + view) != preview['saved']
                        or cut['entries'].get(SETTINGS['pi']) != preview['settings']
                        or self.attempts.refresh(reopen_key(view, claim['record_version'])) != claim
                        or self.attempts.refresh(view) != claim):
                    raise VqroError('Acknowledged reopen intent changed before dispatch.', 'stale')
                backend = mapping(mapping(cut.get('providers')).get(rec['provider']))
                if backend.get('connected') is not True or backend.get('synced') is not True:
                    raise VqroError('Recorded backend inventory is not current.', 'unavailable')
                self.reopen_holders(rec, cut)
                self.binding_snapshot(view, rec, binding)
                self.restore_view(view, rec, claim['record_version'], binding,
                                  {'epoch': claim['epoch']}, set(), selected=True, reopen_token=claim['reopen_token'])
                result = mapping(self.attempts.refresh(view))
                if result.get('state') == 'resumed':
                    self.rekey_memberships()
                elif result.get('confirmed_restore') is True:
                    # Existing default-denied fallback: a missing revocable pause
                    # grant is not a failed native resume and never lends owner authority.
                    current = mapping((self.ext.vqro.call('workspace.get', {'key': PREFIX + view}) or {}).get('value'))
                    self.binding_snapshot(view, current, result.get('binding_version'))
                    if current.get('resource') != result.get('resource'):
                        raise ViewSuperseded()
                    self.ext.publish(view, self.card(view, current,
                        'Saved session resumed; input is default-denied until Unpause (managed pause grant unavailable).'))
                return {'state': result.get('state', 'unconfirmed'), 'view': view, 'resource': result.get('resource')}
            except ViewSuperseded:
                self.superseded(view, rec, claim['epoch'], self.pending_results.get(view))
                return {'state': 'superseded', 'view': view, 'reason': SUPERSEDED}
            except VqroError as error:
                self.ext.notify('Reopen unconfirmed (' + error.kind + '); inspect the paused pane, never replay.', 'warn')
                return {'state': 'unconfirmed', 'view': view}
            finally:
                self.running = False
                self.pending_results.pop(view, None)

    def elsewhere_snapshot(self):
        cut = self.ext.vqro.call('workspace.snapshot', {})
        if (not isinstance(cut, dict) or cut.get('epoch') != self.ext.epoch
                or not isinstance(cut.get('entries'), dict) or not isinstance(cut.get('resources'), list)):
            raise VqroError('Fresh conflict inventory unavailable; nothing sent', 'unavailable')
        return cut

    def record_elsewhere(self, view, rec, version, expected_claim, refusal, session_claim=None):
        if not refusal_matches(refusal, rec):
            return False
        cut = self.elsewhere_snapshot()
        saved = mapping(cut['entries'].get(PREFIX + view))
        if saved.get('value') != rec or saved.get('version') != version:
            return False
        if self.attempts.refresh(view) != expected_claim or self.ext.epoch != cut['epoch']:
            return False
        binding = self.binding_snapshot(view, rec)
        if self.attempts.refresh(view) != expected_claim or self.ext.epoch != cut['epoch']:
            return False
        rows = {row['id']: row for row in cut['resources'] if isinstance(row, dict) and isinstance(row.get('id'), str)}
        previous = mapping(expected_claim.get('refusal'))
        same_scope = all(previous.get(key) == refusal.get(key) for key in ('source', 'runtime', 'session'))
        targets = copy.deepcopy(mapping(expected_claim.get('targets'))) if same_scope else {}
        for rid in refusal['resources']:
            if rid not in targets:
                targets[rid] = capture_conflict_target(rows.get(rid, {'id': rid}), cut)
        marker = dict(expected_claim, state='blocked_elsewhere', refusal=copy.deepcopy(refusal),
                      record_version=version, record_fingerprint=record_fingerprint(rec), targets=targets,
                      refusal_token=uuid.uuid4().hex, binding_version=binding['version'])
        marker = self.merge_writers(view, rec, marker, cut)
        if is_tier1(rec):
            template = binding['value'] if binding['value'].get('kind') == 'terminal' else expected_claim.get('terminal_view')
            if not isinstance(template, dict) or template.get('kind') != 'terminal':
                return False
            marker['terminal_view'] = copy.deepcopy(template)
        if session_claim:
            current = mapping(self.attempts.refresh(session_claim))
            if (current.get('epoch') != cut['epoch'] or current.get('view') != view
                    or current.get('source') != rec.get('resource') or current.get('state') != 'claimed'):
                return False
            marker['session_claim'] = session_claim
            if self.attempts.refresh(view) != expected_claim or self.ext.epoch != cut['epoch']:
                return False
            self.attempts.put_many({view: marker, session_claim: dict(current, state='blocked_elsewhere',
                                   refusal_token=marker['refusal_token'])})
        else:
            self.attempts.put(view, marker)
        if is_tier1(rec):
            panel = {'kind': 'panel', 'owner': 'agent-restore', 'resource': None,
                     'restore_token': marker['refusal_token']}
            result = self.ext.apply([{'op': 'set', 'key': 'view/' + view, 'expect': binding['version'], 'value': panel}],
                                    'agent-restore: terminal conflict card')
            for change in result.get('changes', []):
                if change['key'] == 'view/' + view:
                    self.ext.entries[change['key']] = {'version': change['version'], 'value': panel}
        self.cards.add(view)
        self.render_elsewhere(view, rec)
        self.menu(view, True)
        return True

    def merge_writers(self, view, rec, marker, cut):
        scope = tuple(marker['refusal'].get(key) for key in ('source', 'runtime', 'session'))
        local = self.elsewhere_seen.get(view, {})
        targets = copy.deepcopy(mapping(marker.get('targets')))
        rows = {row.get('id'): row for row in cut['resources'] if isinstance(row, dict) and isinstance(row.get('id'), str)}
        for rid in marker['refusal']['resources']:
            targets.setdefault(rid, capture_conflict_target(rows.get(rid, {'id': rid}), cut))
        overflow = bool(marker.get('conflict_overflow'))
        if local.get('scope') == scope:
            for rid, target in local.get('targets', {}).items():
                targets.setdefault(rid, copy.deepcopy(target))
                if target.get('owns_lifecycle') is not True:
                    targets[rid]['owns_lifecycle'] = False
            overflow = overflow or local.get('overflow', False)
        for row in cut['resources']:
            if not isinstance(row, dict):
                continue
            rid = row.get('id')
            matches = writer_session(row, cut['entries']).get('id') == scope[2]
            known = isinstance(rid, str) and rid in targets
            if known:
                identity = mapping(targets[rid].get('identity'))
                if (not matches or any(key in identity and row.get(key) != identity[key]
                        for key in ('kind', 'provider', 'instance', 'incarnation', 'backend_ref'))):
                    targets[rid]['owns_lifecycle'] = False
            elif not matches:
                continue  # unknown-session unrelated resources are not invented writers
            if not isinstance(rid, str) or not rid or len(rid.encode()) > 128:
                overflow = True
            elif rid not in targets:
                if len(targets) >= 32:
                    overflow = True
                else:
                    targets[rid] = capture_conflict_target(row, cut)
            elif targets[rid].get('owns_lifecycle') is True:
                declaration = mapping(facts(row).get('host'))
                bound = mapping(targets[rid].get('host_identity'))
                expected = {key: bound.get(field) for key, field in {'resource': 'id', 'id': 'backend_ref',
                    'provider': 'provider', 'instance': 'instance', 'incarnation': 'incarnation', 'kind': 'kind'}.items()}
                if (declaration.get('owns_lifecycle') is not True
                        or any(declaration.get(key) != value for key, value in expected.items())):
                    targets[rid]['owns_lifecycle'] = False  # changed/unknown scope cannot inherit an older host's authority
        self.elsewhere_seen[view] = {'scope': scope, 'targets': copy.deepcopy(targets), 'overflow': overflow}
        updated = dict(marker, targets=targets)
        updated['refusal'] = dict(marker['refusal'], resources=sorted(set(marker['refusal']['resources']) |
                                     {rid for rid in targets if rid != rec.get('resource')}))
        if overflow:
            updated['conflict_overflow'] = True
        return updated

    def remember_writers(self, view, rec, marker, cut):
        updated = self.merge_writers(view, rec, marker, cut)
        if updated == marker:
            return
        if self.attempts.refresh(view) != marker or self.ext.epoch != cut['epoch']:
            raise VqroError('Writer custody claim changed; no retry allowed', 'stale')
        self.attempts.put(view, updated)
        marker.clear()
        marker.update(updated)

    def original_bound(self, view, rec, marker, cut):
        value = mapping(mapping(cut['entries'].get('view/' + view)).get('value'))
        row = next((r for r in cut['resources'] if isinstance(r, dict) and r.get('id') == rec.get('resource')), {})
        held = mapping(marker.get('refusal'))
        scope = dict(rec, session=dict(mapping(rec.get('session')), id=held.get('session')))
        return (not is_tier1(rec) and not identity_record(rec) and refusal_matches(held, scope)
                and isinstance(mapping(rec.get('session')).get('id'), str) and bool(rec['session']['id'])
                and rec.get('resource') == held.get('source')
                and rec.get('runtime') == mapping(marker.get('refusal')).get('runtime')
                and value.get('kind') == 'panel' and value.get('owner') == 'agents'
                and value.get('resource') == rec.get('resource') and value.get('publication_paused') is not True
                and row.get('kind') == 'agent' and row.get('state') == 'live' and row.get('available') is True
                and facts(row).get('lifecycle', 'live') == 'live' and session(row).get('id') == mapping(rec.get('session')).get('id'))

    def original_conflict_notice(self, view, rec, marker):
        marker = mapping(marker)
        refusal = mapping(marker.get('refusal'))
        row = self.ext.resources.get(rec.get('resource'), {})
        if (marker.get('state') not in ('blocked_elsewhere', 'retry_ready')
                or mapping(rec.get('session')).get('id') != refusal.get('session')
                or (row and session(row).get('id') not in (None, refusal.get('session')))):
            return []
        where = ', '.join(label(str(self.ext.resources.get(rid, {}).get('name') or rid), 80)
                          for rid in refusal.get('resources', []))
        ended = not marker.get('conflict_overflow') and all(self.conflict_ended(rid, marker,
                {'resources': list(self.ext.resources.values())}) for rid in marker.get('targets', {}) if rid != rec.get('resource'))
        text = ('Other writer ends are proven; Unpause can continue here.' if ended else
                'this conversation is also open in ' + where + '; stop one to continue')
        return [{'type': 'text', 'pin': 'bottom', 'style': 'warn', 'text': label(text, 1800)},
                {'type': 'button', 'label': 'Switch / Stop conflicting writers', 'command': 'agent-restore.elsewhere',
                 'args': {'view': view, 'action': 'show'}},
                {'type': 'button', 'label': 'Unpause', 'command': 'agent-restore.unpause', 'args': {'view': view}}]

    def existing_original(self, view, marker, args=None):
        """Existing live admission only: never a native restore RPC."""
        cut = self.elsewhere_snapshot()
        saved = mapping(cut['entries'].get(PREFIX + view)); rec = mapping(saved.get('value'))
        if not self.original_bound(view, rec, marker, cut):
            return None
        changed = mapping(rec.get('session')).get('id') != mapping(marker.get('refusal')).get('session')
        if args is None and not changed:
            return None
        if not changed:
            self.remember_writers(view, rec, marker, cut)
            if marker.get('conflict_overflow') or not all(self.conflict_ended(rid, marker, cut)
                    for rid in marker['targets'] if rid != rec['resource']):
                raise VqroError('Another writer end is not proven; original remains live but paused', 'unavailable')
        if (self.ext.epoch != cut['epoch'] or self.attempts.refresh(view) != marker
                or self.ext.vqro.call('workspace.get', {'key': PREFIX + view}) != saved
                or self.ext.vqro.call('workspace.get', {'key': 'view/' + view}) != cut['entries'].get('view/' + view)
                or self.ext.epoch != cut['epoch']):
            raise VqroError('Existing original proof changed; nothing admitted', 'stale')
        if changed:
            prepared = {'epoch': cut['epoch'], 'state': 'resumed', 'resource': rec['resource'],
                        'source': rec['resource'], 'session': rec['session']['id'], 'confirmed_existing': True}
        else:
            prepared = dict(marker, epoch=cut['epoch'], resource=rec['resource'], session=rec['session']['id'], confirmed_existing=True)
        self.attempts.put(view, prepared)
        fresh = self.elsewhere_snapshot()
        current = mapping(mapping(fresh['entries'].get(PREFIX + view)).get('value'))
        if (fresh['epoch'] != cut['epoch'] or current != rec or self.attempts.refresh(view) != prepared
                or not self.original_bound(view, rec, marker, fresh)):
            raise VqroError('Existing original changed after observation; no admission', 'stale')
        if not changed:
            self.remember_writers(view, rec, prepared, fresh)
            if prepared.get('conflict_overflow') or not all(self.conflict_ended(rid, prepared, fresh)
                    for rid in prepared['targets'] if rid != rec['resource']):
                raise VqroError('Another writer appeared; original remains paused', 'unavailable')
        if args is None:
            return {'state': 'observed', 'native_dispatch': False}
        result = self.unpause_restored(args)
        accepted = result.get('state') == 'unpaused' or any(row.get('agent') == rec['resource'] and row.get('state') == 'unpaused'
                                                              for row in result.get('members', []))
        actual = mapping(self.attempts.refresh(view))
        if accepted and actual in (prepared, dict(prepared, state='unpaused')) and self.ext.epoch == fresh['epoch']:
            self.attempts.put(view, dict(prepared, state='unpaused'))
            self.menu(view, False)
            self.render_elsewhere(view, rec)
        return result

    def render_elsewhere(self, view, rec):
        marker = mapping(self.attempts.get(view))
        bound = mapping(mapping(self.ext.entries.get('view/' + view)).get('value'))
        if bound.get('resource') == rec.get('resource') and bound.get('publication_paused') is not True:
            existing = bound.get('agent_notice', [])
            hold_note = any(isinstance(item, dict) and item.get('args', {}).get('action') == 'show' for item in existing)
            active = (marker.get('state') in ('blocked_elsewhere', 'retry_ready')
                      and session(self.ext.resources.get(rec.get('resource'), {})).get('id') == mapping(marker.get('refusal')).get('session'))
            notices = existing if active and hold_note else self.original_conflict_notice(view, rec, marker)
            if existing != notices:
                self.ext.apply([{'op': 'set', 'key': 'view/' + view, 'expect': self.ext.version('view/' + view),
                                 'value': dict(bound, agent_notice=notices)}], 'agent-restore: original writer hold')
            return
        content = self.card(view, rec, 'Native session conflict; Stop never resumes automatically.')
        fingerprint = (self.ext.epoch, record_fingerprint(content))
        if self.elsewhere_rendered.get(view) != fingerprint:
            self.ext.publish(view, content)
            self.elsewhere_rendered[view] = fingerprint

    def elsewhere_items(self, view, rec):
        marker = mapping(self.attempts.get(view))
        if marker.get('state') not in ('blocked_elsewhere', 'retry_ready') or not refusal_matches(marker.get('refusal'), rec):
            return []
        items = []
        for rid in marker['refusal']['resources']:
            row = self.ext.resources.get(rid, {})
            locations = elsewhere_locations(self.ext.entries, rid)
            host = self.ext.resources.get(row.get('host'), {})
            where = [label(str(row.get('name') or rid), 128) + ' (' + label(rid, 128) + ')']
            if locations:
                where += ['tab ' + label(str(locations[0]['tab']), 128) + ', pane ' + label(locations[0]['pane'], 128)]
            else:
                where += ['not shown in any pane']
            if row.get('host'):
                where += ['host ' + label(str(host.get('name') or row['host']), 128)]
            if row.get('provider'):
                where += ['provider ' + label(str(row['provider']), 128)]
            positive = elsewhere_refusal(rec, [row], self.ext.entries)
            ended = self.conflict_ended(rid, marker, {'resources': list(self.ext.resources.values())})
            status = 'Running elsewhere: ' if positive else 'Ended conflict: ' if ended else 'Recorded conflict (end not yet verified here): '
            items.append({'type': 'text', 'style': 'warn', 'text': status + '; '.join(where)})
            if positive and rid in positive['resources']:
                if locations or row.get('kind') in ('agent', 'terminal'):
                    items.append({'text': 'Switch to it', 'command': 'agent-restore.elsewhere',
                                  'args': {'view': view, 'resource': rid, 'action': 'switch'}})
                if row.get('kind') == 'terminal' and locations and not pane_close_supported(locations[0]):
                    items.append({'type': 'text', 'style': 'dim',
                                  'text': 'Stop-and-close is unavailable here: use the labelled Stack stop/remove action; removing alone does not stop it.'})
                if row.get('kind') == 'agent' or (locations and pane_close_supported(locations[0])):
                    title = 'Stop it (closes that pane) and resume here' if row.get('kind') == 'terminal' else 'Stop it and resume here'
                    items.append({'text': title, 'style': 'warn', 'command': 'agent-restore.elsewhere',
                                  'args': {'view': view, 'resource': rid, 'action': 'stop'}})
        if rec.get('resource') in marker.get('targets', {}):
            proved = self.conflict_ended(rec['resource'], marker, {'resources': list(self.ext.resources.values())})
            items.append({'type': 'text', 'style': 'dim', 'text': 'Original writer ' + label(str(rec['resource']), 128)
                          + (': end proven.' if proved else ': native end is not proven.')})
        items.append({'type': 'text', 'style': 'dim', 'text': 'Stop asks for confirmation. Only after end is proven may you click Unpause; nothing resumes automatically.'})
        return items

    def elsewhere_action(self, args):
        if not self.ext.owner() or mapping(self.ext.caller()).get('principal') != self.ext.owner():
            raise VqroError('Only the human workspace owner can act on a restore conflict', 'not_authorized')
        view, rid = args.get('view'), args.get('resource')
        marker = mapping(self.attempts.refresh(str(view)))
        cut = self.elsewhere_snapshot()
        saved = mapping(cut['entries'].get(PREFIX + str(view)))
        rec = mapping(saved.get('value'))
        original = self.original_bound(str(view), rec, marker, cut)
        if (marker.get('state') not in ('blocked_elsewhere', 'retry_ready') or not refusal_matches(marker.get('refusal'), rec)
                or (not original and (marker.get('record_version') != saved.get('version')
                    or marker.get('record_fingerprint') != record_fingerprint(rec)))
                or (args.get('action') != 'show' and rid not in marker['refusal']['resources'])):
            raise VqroError('Restore conflict changed; nothing sent', 'stale')
        self.remember_writers(view, rec, marker, cut)
        if args.get('action') == 'show':
            popup = 'agent-restore-conflicts-' + str(view)
            self.ext.contribute({'view/' + popup: {'kind': 'panel', 'title': 'Conflicting writers', 'items': []}}, exclusive=False)
            self.ext.publish(popup, {'title': 'Conflicting writers', 'items': self.elsewhere_items(str(view), rec)})
            return {'client': {'popup': {'view': popup}}}
        row = next((r for r in cut['resources'] if isinstance(r, dict) and r.get('id') == rid), {})
        positive = elsewhere_refusal(rec, [row], cut['entries'])
        if not positive:
            raise VqroError('Conflicting writer is no longer positively live with that session; nothing sent', 'stale')
        self.binding_snapshot(view, rec)
        if self.attempts.refresh(str(view)) != marker or self.ext.epoch != cut['epoch']:
            raise VqroError('Conflict proof changed; nothing sent', 'stale')
        locations = elsewhere_locations(cut['entries'], rid)
        if args.get('action') == 'switch':
            if locations:
                return self.ext.invoke('tabs.show', {'view': locations[0]['view'], 'title': row.get('name') or rid,
                                                    'context': locations[0]['context']})
            if row.get('kind') == 'agent':
                return self.ext.invoke('agents.show', {'resource': rid, 'selected_resource': rid})
            if row.get('kind') == 'terminal':
                return self.ext.invoke('tabs.show', {'resource': rid})
            raise VqroError('This resource is not shown in any pane', 'unavailable')
        if args.get('action') != 'stop':
            raise VqroError('Unknown conflict action; nothing sent', 'invalid')
        if row.get('kind') == 'agent':
            return self.ext.invoke('agents.stop', {'resource': rid, 'selected_resource': rid,
                'expect_identity': resource_identity(row, cut['entries'], cut['epoch'])})
        if not locations:
            raise VqroError('This terminal is not shown in any pane; no close action available', 'unavailable')
        if not pane_close_supported(locations[0]):
            raise VqroError('Direct Stack child: use its labelled stop/remove action; no ordinary pane close is available', 'unavailable')
        # Existing close confirmation, never panes.kill or a direct resource effect.
        context = dict(locations[0]['context'], resource=rid, kind='terminal')
        from types import SimpleNamespace
        projection = SimpleNamespace(resources={r['id']: r for r in cut['resources']}, entries=cut['entries'],
            epoch=cut['epoch'], value=lambda key: mapping(cut['entries'].get(key)).get('value'))
        targets = close_targets(projection, [locations[0]['view']], {'_close_identity': True})
        return self.ext.invoke('panes.close', {'context': context, '_close_targets': targets, 'ask': True})

    def paused_restart_target(self, rec):
        """Presentation hint only: one held, saved Pi with this exact native session.
        The existing restart command still owns every admission/stop/resume proof.
        """
        native = mapping(rec.get('session'))
        file = mapping(native.get('native')).get('file')
        if rec.get('runtime') != 'pi' or not native.get('id') or not file:
            return None
        targets = []
        for view in sorted(agent_restore_views(self.ext)):
            saved = mapping(self.ext.value(PREFIX + view))
            binding = mapping(self.ext.value('view/' + view))
            rid = saved.get('resource')
            resource = mapping(self.ext.resources.get(rid))
            observed = session(resource)
            attempt = mapping(self.attempts.get(view))
            if (binding.get('kind') != 'panel' or binding.get('owner') != 'agents'
                    or binding.get('publication_paused') is not True or binding.get('agent_binding') is not True
                    or binding.get('resource') != rid or saved.get('pause_reason') != 'restart'
                    or attempt.get('state') != 'resumed' or attempt.get('resource') != rid
                    or attempt.get('session') != native['id']
                    or resource.get('kind') != 'agent' or resource.get('available') is not True
                    or resource.get('state') != 'live' or facts(resource).get('lifecycle', 'live') != 'live'
                    or not self.same_native_descriptor(saved, rec, rid)
                    or observed.get('id') != native['id'] or mapping(observed.get('native')).get('file') != file
                    or saved.get('cwd') != rec.get('cwd')
                    or (observed.get('cwd') or resource.get('cwd')) != rec.get('cwd')):
                continue
            targets.append({'view': view, 'resource': rid})
        return targets[0] if len(targets) == 1 else None

    def recovery_refusal(self, rec, reason):
        target = self.paused_restart_target(rec)
        step = ('Restart this paused saved Pi as owner… on ' + target['view'] + ' (' + target['resource'] + ')'
                if target else 'Close this card')
        # Stored/driver explanations may predate this UI; never repeat an old
        # suggested action or promote a multiline diagnostic into the notice.
        reason = str(reason).split('— next:', 1)[0].split('; use Start fresh', 1)[0].strip().rstrip('.')
        return label(reason, 200) + ' — next: ' + step

    def restart_paused(self, args):
        # Cards are shared workspace content, not per-viewer authority. Freshly
        # authenticate BEFORE even the navigation effect; never borrow a caller.
        self.ext.fresh()
        owner = self.ext.owner()
        caller = mapping(self.ext.caller())
        current_owner = mapping(self.ext.vqro.call('workspace.get', {'key': 'doc/principals/owner'})).get('value')
        if (not owner or owner != current_owner or caller.get('principal') != owner or caller.get('initiator') != owner):
            raise VqroError('Only the human workspace owner can recover this Pi — next: Ask the workspace owner', 'not_authorized')
        view = args.get('view')
        rec = mapping(self.ext.value(PREFIX + str(view)))
        target = self.paused_restart_target(rec)
        if not target or target != {'view': args.get('target_view'), 'resource': args.get('resource')}:
            raise VqroError('Saved Pi recovery target changed — next: Reopen this paused card', 'stale')
        if self.ext.script_mode():
            raise VqroError('Human preview is required; nothing restarted — next: Open this paused card interactively', 'unsupported')
        if not any(target['view'] in views_in(mapping(row.get('value'))) for key, row in self.ext.entries.items()
                   if key.startswith('layout/')):
            context = mapping(args.get('context'))
            self.ext.invoke('tabs.show_unplaced', {'view': target['view'], 'title': rec.get('title') or 'Saved Pi',
                **({'context': {'layout': context['layout']}} if context.get('layout') else {})})
        # Native recovery remains the existing owner-only, Cancel-first preview.
        return self.ext.invoke('agents.restart_paused', target)

    def _diagnostic_card(self, view, rec, reason):
        """Existing recovery facts/actions, kept intact behind the concise card's Details popup."""
        native = rec.get('session') or {}
        account = rec.get('account')
        items = [{'type': 'text', 'wrap': True, 'text': label(rec.get('title') or 'Agent', 512), 'style': 'bold'},
                 {'type': 'text', 'wrap': True, 'text': 'paused (restart)', 'style': 'warn'},
                 {'type': 'text', 'wrap': True, 'text': 'Showing saved details; recovery is paused.'},
                 {'type': 'text', 'wrap': True, 'text': 'Unpause opens messaging for this agent and any linked reports.', 'style': 'warn'}]
        items += [{'type': 'text', 'wrap': True, 'text': value} for value in recorded_model_labels(rec)]
        items.append({'type': 'text', 'wrap': True, 'text': 'Recorded observations may be stale; missing fields were not observed.', 'style': 'dim'})
        for title, value in [('Runtime', rec.get('runtime')), ('Folder', rec.get('cwd')),
                             ('Account', account if account is not None else 'shared login'),
                             ('Last session', native.get('id') or 'not observed')]:
            items.append({'type': 'text', 'wrap': True, 'text': title + ': ' + label(str(value), 4096)})
        items.append({'text': 'Recovery details', 'expanded': False, 'children': [
            {'type': 'text', 'wrap': True, 'text': self.recovery_refusal(rec, reason)},
            {'type': 'text', 'wrap': True, 'text': 'Unpause opens available restored reports when reporting membership is linked; otherwise this agent only.'}]})
        items += self.elsewhere_items(view, rec)
        marker = mapping(self.attempts.get(view))
        blocked = marker.get('state') in ('blocked_elsewhere', 'retry_ready') and refusal_matches(marker.get('refusal'), rec)
        ended = (blocked and not marker.get('conflict_overflow') and all(self.conflict_ended(rid, marker, {'resources': list(self.ext.resources.values())})
                                for rid in marker['targets']))
        target = self.paused_restart_target(rec)
        if target:
            items.append({'text': 'Restart this paused saved Pi as owner…', 'command': 'agent-restore.restart_paused',
                          'args': {'view': view, 'target_view': target['view'], 'resource': target['resource']}})
        for title, command in [('Unpause', 'agent-restore.unpause'), ('Close', 'agent-restore.close')]:
            if title == 'Unpause' and blocked and (not ended or identity_record(rec)):
                items.append({'type': 'text', 'wrap': True, 'style': 'dim', 'text': 'Unpause unavailable: native end not proved or observer has no inbox authority.'})
            else:
                items.append({'text': title, 'command': command, 'args': {'view': view}})
        if rec.get('adopted') and (not rec.get('configuration') or 'restart settings unknown' in reason):
            rows = mapping(self.ext.value(SETTINGS.get(rec.get('runtime')))).get('runtimes')
            for row in rows if isinstance(rows, list) else []:
                if isinstance(row, dict) and isinstance(row.get('name'), str) and row['name']:
                    items.append({'text': 'Resume with ' + label(row['name'], 64),
                                  'command': 'agent-restore.configure',
                                  'args': {'view': view, 'configuration': row['name']}})
        return {'kind': 'panel', 'title': label(rec.get('title') or 'Agent', 512), 'items': items,
                'data': {'paused': True, 'reason': 'restart'}}

    def card(self, view, rec, reason):
        diagnostic = self._diagnostic_card(view, rec, reason)
        controls = [dict(row, label=row['text']) for row in diagnostic['items'] if row.get('command')]
        primary = [dict(row) for row in controls if row['command'] in
                   ('agent-restore.unpause', 'agent-restore.restart_paused', 'agent-restore.close')]
        for row in primary:
            if row['command'] == 'agent-restore.restart_paused':
                row['text'] = row['label'] = 'Restart…'
        model = model_observation(rec.get('model') or mapping(rec.get('session')).get('model'))
        saved = model.get('label') or model.get('id') or 'model unknown'
        prefix = 'Saved · ' + {'pi': 'Pi', 'codex': 'Codex', 'claude-code': 'Claude'}.get(rec.get('runtime'), label(rec.get('runtime') or 'Agent', 64))
        account = rec.get('account')
        tail = ' · '.join(part for part in (model.get('effort'), label(account, 128) if isinstance(account, str) else
                                           'shared login' if account is None else None) if part)
        text = ' · '.join(part for part in (prefix, saved + '?', tail) if part)
        fallback = {'type': 'text', 'text': text, 'wrap': False}
        saved_row = {'type': 'item', 'text': text, 'wrap': False, 'columns': [prefix, saved, tail],
                     'column_styles': ['dim', None, 'dim'],
                     'column_hints': [None, 'Model not observed; may be stale.', None],
                     'requires': ['column_hints'], 'fallback': fallback}
        details = {'text': 'Details', 'command': 'agent-restore.details', 'args': {'view': view}}
        return {'kind': 'panel', 'title': diagnostic['title'], 'title_right': 'paused', 'title_right_style': 'warn',
                'columns': [{}, {'width': 'fill', 'min_width': 12}, {}],
                'items': [{'type': 'item', 'text': 'After vqro restarted', 'icon': status_icon('paused'), 'icon_style': 'warn',
                           'actions': primary, 'menu': controls, 'requires': ['actions'],
                           'fallback': {'type': 'chips', 'text': 'After vqro restarted', 'chips': primary, 'menu': controls}}, saved_row,
                          {'type': 'item', 'text': '', 'actions': [details], 'menu': [dict(details, label='Details')],
                           'requires': ['actions'], 'fallback': {'type': 'chips', 'chips': [dict(details)],
                                                              'menu': [dict(details, label='Details')]}}],
                'data': {'paused': True, 'reason': 'restart', 'recovery_reason': reason}}

    def details(self, args):
        """Read current saved diagnostics only; this command cannot unpause, restart or restore."""
        view = args.get('view')
        if not isinstance(view, str) or not view:
            raise VqroError('A saved agent view is required', 'invalid')
        rec = mapping(self.ext.value(PREFIX + view))
        if not rec:
            raise VqroError('Saved agent details are not available', 'unavailable')
        current = mapping(self.ext.live.get(view))
        reason = mapping(current.get('data')).get('recovery_reason') or rec.get('pause_reason') or 'restart'
        panel = self._diagnostic_card(view, rec, str(reason))
        def flattened(rows):
            result = []
            for row in rows:
                row = dict(row)
                children = row.pop('children', [])
                row.pop('expanded', None)
                result.append(row)
                result.extend(flattened(children))
            return result
        self.ext.publish('agent-restore.details', {'title': 'Recovery details', 'items': flattened(panel['items'])})
        return {'client': {'popup': {'view': 'agent-restore.details'}}}

    def notice_items(self, view, claim=None):
        if claim is None:
            rid = mapping(self.ext.value(PREFIX + view)).get('resource')
            claim = self.restored_claims().get(rid) or {}
        details = {'label': 'Details', 'command': 'agent-restore.details', 'args': {'view': view}}
        legacy = {'type': 'chips', 'id': 'restart-unpause', 'pin': 'bottom', 'style': 'warn',
                  'text': 'Restored after restart',
                  'hint': 'Available reports unpause together.' if claim.get('linked') else 'Subagents unpause separately.',
                  'menu': [details],
                  'chips': [{'text': 'Unpause', 'command': 'agent-restore.unpause', 'args': {'view': view}}]}
        return [{**legacy, 'type': 'item', 'actions': copy.deepcopy(legacy['chips']),
                 'requires': ['actions'], 'fallback': copy.deepcopy(legacy)}]

    def menu(self, view, present):
        key = MENU_PREFIX + view
        if present:
            self.ext.contribute({key: {'where': 'pane', 'label': 'Unpause', 'command': 'agent-restore.unpause',
                'args': {'view': view}, 'when': {'view': view}, 'group': 'agent', 'order': 90}}, exclusive=False)
        elif self.ext.value(key) is not None:
            self.ext.apply([{'op': 'delete', 'key': key, 'expect': self.ext.version(key)}], 'agent-restore: unpaused menu')

    @staticmethod
    def binding_identity(value):
        """Binding/hold authority only; Agents' derived text and notices are not a retarget."""
        return {key: copy.deepcopy(value[key]) for key in
                ('kind', 'owner', 'resource', 'agent_binding', 'publication_paused',
                 'restore_token', 'collections_binding') if key in value}

    def binding_snapshot(self, view, record, expected=None):
        row = self.ext.vqro.call('workspace.get', {'key': 'view/' + view})
        value = mapping((row or {}).get('value'))
        if row and self.ext.version('view/' + view) <= row['version']:
            self.ext.entries['view/' + view] = copy.deepcopy(row)
        marker = mapping(self.attempts.get(view))
        terminal_card = (value.get('kind') == 'panel' and value.get('owner') == 'agent-restore'
                         and value.get('restore_token') == marker.get('refusal_token')
                         and marker.get('state') in ('blocked_elsewhere', 'retry_ready', 'retry_dispatched', 'observed')
                         and marker.get('record_fingerprint') == record_fingerprint(record))
        presentation_ok = (value.get('kind') == 'terminal' or terminal_card) if is_tier1(record) else \
                          value.get('kind') == 'panel' and value.get('owner') == 'agents'
        if not row or not presentation_ok \
                or value.get('resource') not in (None, record.get('resource')) \
                or (expected is not None and not isinstance(expected, dict) and row['version'] != expected):
            raise ViewSuperseded()
        if isinstance(expected, dict):
            if (row['version'] < expected['version'] or
                    self.binding_identity(value) != self.binding_identity(expected['value'])):
                raise ViewSuperseded()
        return row

    def bind_presentation(self, view, record, binding, resource, notices=None):
        """Retry definite UI CAS conflicts only, with the same binding; never dispatch a runtime."""
        for _ in range(8):
            current = self.binding_snapshot(view, record, binding)
            desired = copy.deepcopy(current['value'])
            desired['publication_paused'] = resource is None
            if resource is not None:
                desired.update(resource=resource, agent_binding=True, agent_notice=notices or [])
            try:
                reply = self.ext.invoke('agents.bind', {'view': view, 'resource': resource,
                    'expect': current['version'], **({'notice_items': notices} if notices is not None else {})})
            except VqroError as error:
                if error.kind != 'conflict':
                    raise
                # The next fresh snapshot must still match the PRE-effect binding.
                # An unacknowledged changed binding never admits a native effect.
                continue
            if type(mapping(reply).get('version')) is not int:
                raise VqroError('View binding acknowledgement unavailable', 'unavailable')
            updated = dict(record, resource=resource) if resource is not None else record
            return self.binding_snapshot(view, updated, {'version': reply['version'], 'value': desired})
        raise VqroError('View presentation remained busy; no native retry', 'conflict')

    def follow_binding(self, view, record, row):
        value = mapping((row or {}).get('value'))
        rid = value.get('resource')
        if not rid or rid == record.get('resource') or not value.get('agent_binding'):
            return record
        # A command ACK may advance our cache ahead of delayed entry events.
        # A cached mismatch is not evidence of a fresh human retarget: never let
        # it downgrade a just-committed configured/testing restore descriptor.
        actual_binding = self.ext.vqro.call('workspace.get', {'key': 'view/' + view})
        saved = self.ext.vqro.call('workspace.get', {'key': PREFIX + view})
        if (actual_binding != row or not saved or saved.get('value') != record
                or saved.get('version') != self.ext.version(PREFIX + view)):
            return record  # later ordered observations can reconcile; no write/authority promotion
        source = next((copy.deepcopy(self.ext.value(PREFIX + other)) for other in agent_restore_views(self.ext)
                       if other != view and mapping(self.ext.value(PREFIX + other)).get('resource') == rid), None)
        if source is None:
            rows = self.ext.vqro.call('resource.list', {'id': rid}).get('resources', [])
            resource = next((item for item in rows if item.get('id') == rid), {})
            source = {'resource': rid, 'host': resource.get('host'), 'runtime': None, 'configuration': None,
                      'provider': resource.get('provider'), 'cwd': resource.get('cwd'), 'session': session(resource),
                      'account': None, 'account_unknown': True, 'account_observation': account_observation(resource),
                      'title': resource.get('title') or resource.get('name') or 'Agent',
                      'principal': resource.get('principal') or facts(resource).get('principal')}
        put_record(self.ext, view, source, expected=saved['version'],
                   preconditions=[{'key': 'view/' + view, 'expect': row['version']}])
        return source

    def source_placement(self, view):
        for key in sorted(k for k in self.ext.entries if k.startswith('layout/')):
            if not layout_occurrences(mapping(self.ext.value(key)), view):
                continue
            row = self.ext.vqro.call('workspace.get', {'key': key})
            if row:
                contexts = layout_occurrences(row['value'], view)
                if contexts:
                    return {'layout': key[7:], 'context': contexts[0]}
        return None

    def rescue_layout_ops(self, original_view, view, title):
        """Standard layout nodes and one public transaction; never the active-workspace guess."""
        location = self.source_placement(original_view) if original_view else None
        if not location and original_view:
            location = mapping(self.attempts.get(original_view)).get('source_placement')
        keys = sorted(k for k in self.ext.entries if k.startswith('layout/'))
        key = ('layout/' + location['layout']) if location else ('layout/main' if 'layout/main' in keys else (keys[0] if keys else 'layout/main'))
        row = self.ext.vqro.call('workspace.get', {'key': key})
        if not row:
            key = 'layout/main' if 'layout/main' in keys or not keys else keys[0]
            row = self.ext.vqro.call('workspace.get', {'key': key})
        root = copy.deepcopy(row['value']) if row else None
        tab = {'title': title, 'node': {'view': view}}
        contexts = layout_occurrences(root, original_view) if root and original_view else []
        if contexts:
            context = contexts[0]
            paths = [(context['tab_path'], context['tab_index'])] if 'tab_path' in context else []
            if 'stack_path' in context:
                path = context['stack_path']
                paths.append((path, context['path'][len(path)]))
            if paths:
                path, index = max(paths, key=lambda item: len(item[0]))
                group = node_at(root, path)
                if is_stack(group):
                    from tab_stacks import stack_entry
                    tab = stack_entry(tab, group['tabs'])
                group['tabs'].insert(index + 1, tab)
                if not is_stack(group):
                    group['active'] = index + 1
            else:
                leaf = node_at(root, context['path'])
                root = replace_at(root, context['path'], {'tabs': [
                    {'title': 'Original', 'node': leaf}, tab], 'active': 1})
        elif root:
            group = first_tabs(root)
            if group is not None:
                if is_stack(group):
                    from tab_stacks import stack_entry
                    tab = stack_entry(tab, group['tabs'])
                group['tabs'].append(tab)
                if not is_stack(group):
                    group['active'] = len(group['tabs']) - 1
            else:
                root = {'tabs': [{'title': 'Original', 'node': root}, tab], 'active': 1}
        else:
            root = {'tabs': [tab], 'active': 0}
        ops = [{'op': 'set', 'key': key, 'value': root, 'expect': row['version'] if row else 0}]
        if not self.ext.version('workspace/active'):
            ops.append({'op': 'set', 'key': 'workspace/active', 'expect': 0, 'value': {'layout': key[7:]}})
        return ops

    def rescue_restored(self, record, result, epoch, *, original_view=None):
        rid = result['resource']
        view = 'restored-' + uuid.uuid4().hex
        updated = dict(record, resource=rid, host=result.get('host'), pause_reason='restart')
        notices = [{'type': 'text', 'pin': 'bottom', 'style': 'warn',
                    'text': 'restored here: the original pane now shows another agent'}, *self.notice_items(view)]
        presentation = {'kind': 'panel', 'owner': 'agents', 'title': updated.get('title') or 'Restored agent',
                        'resource': rid, 'agent_binding': True, 'publication_paused': True, 'agent_notice': notices}
        if len(agent_restore_views(self.ext)) >= MAX_RECORDS or len(json.dumps(updated).encode()) > MAX_BYTES:
            raise VqroError('Restore record limit reached; resumed agent ' + rid + ' remains paused', 'too_large')
        for _ in range(8):
            if self.ext.epoch != epoch:
                raise VqroError('Restore epoch changed before rescue placement', 'stale')
            ops = [{'op': 'set', 'key': PREFIX + view, 'value': updated, 'expect': 0},
                   {'op': 'set', 'key': 'view/' + view, 'value': presentation, 'expect': 0},
                   *self.rescue_layout_ops(original_view, view, presentation['title'])]
            try:
                receipt = self.ext.apply(ops, 'agent-restore: preserve superseded restored runtime')
                break
            except VqroError as error:
                if error.kind != 'conflict':
                    raise
        else:
            raise VqroError('Rescue placement remained busy; native agent stays paused', 'conflict')
        versions = {item['key']: item.get('version') for item in receipt.get('changes', [])}
        for op in ops:
            version = versions.get(op['key']) or self.ext.version(op['key'])
            if self.ext.version(op['key']) <= version:
                self.ext.entries[op['key']] = {'value': op['value'], 'version': version}
        pause = None
        try:
            pause = self.pause_resource(rid)
        except VqroError:
            self.ext.notify('Restored agent remains default-denied; explicit pause could not be recorded.', 'warn')
        self.attempts.put(view, {'epoch': epoch, 'resource': rid, 'source': record['resource'],
                                 'pause_receipt': (pause or {}).get('receipt'), 'session': (updated.get('session') or {}).get('id'),
                                 'state': 'resumed', 'reason': 'restart'})
        bound = self.bind_presentation(view, updated, {'value': presentation,
            'version': versions.get('view/' + view) or self.ext.version('view/' + view)}, rid, notices)
        attempt = self.attempts.get(view)
        self.attempts.put(view, dict(attempt, binding_version=bound['version']))
        self.menu(view, True)
        self.remember_restore(view, record, updated, pause)
        self.cleanup(record)

    def superseded(self, view, record, epoch, restored=None, *, pre_dispatch=False, record_version=None):
        try:
            self.ext.publish(view, None)  # release only our own live card
        except VqroError:
            pass
        self.cards.discard(view)
        previous = mapping(self.attempts.get(view))
        safe_prior = (not previous or (previous.get('dispatch_phase') == 'not_started'
                      and not previous.get('prior_native_uncertain') and not previous.get('resource')
                      and not previous.get('reopen_token') and not previous.get('retry_token')))
        no_dispatch = not restored and safe_prior and (pre_dispatch or previous.get('dispatch_phase') == 'not_started')
        value = {'epoch': epoch, 'source': record.get('resource'), 'state': 'superseded', 'reason': SUPERSEDED,
                 'dispatch_phase': 'not_started' if no_dispatch else previous.get('dispatch_phase', 'unknown')}
        if no_dispatch:
            value.update(record_fingerprint=record_fingerprint(record),
                         record_version=record_version if record_version is not None else previous.get('record_version'),
                         binding_identity=copy.deepcopy(previous.get('binding_identity')))
        else:
            value['resource'] = record.get('resource')
        if previous.get('source_placement'):
            value['source_placement'] = previous['source_placement']
        if previous.get('retry_token'):
            value.update(retry_token=previous['retry_token'], source=previous.get('source'),
                         refusal=previous.get('refusal'))
        if previous.get('reopen_token'):
            value.update(reopen_token=previous['reopen_token'], source=previous.get('source'),
                         record_version=previous.get('record_version'), session=previous.get('session'))
        self.attempts.put(view, value)
        row = self.ext.vqro.call('workspace.get', {'key': 'view/' + view})
        self.follow_binding(view, record, row)
        try:
            self.menu(view, False)
            value = mapping((row or {}).get('value'))
            if value.get('resource') and value.get('publication_paused') is not True:
                self.ext.invoke('agents.bind', {'view': view, 'resource': value['resource'], 'expect': row['version'],
                                               'notice_items': value.get('agent_notice') or []})
        except VqroError:
            pass  # a newer human bind wins; never retry over it
        self.ext.notify(SUPERSEDED, 'warn')
        if restored:
            try:
                self.rescue_restored(record, restored, epoch, original_view=view)
            except (VqroError, ViewSuperseded) as error:
                kind = error.kind if isinstance(error, VqroError) else 'conflict'
                self.ext.notify('Resumed agent ' + restored['resource'] + ' remains paused; new-tab recovery unconfirmed (' + kind + ').', 'warn')

    def notice(self, view, rec, reason, expected=None):
        before = self.binding_snapshot(view, rec, expected)
        try:
            claimed = self.bind_presentation(view, rec, before, None)
        except VqroError as error:
            if error.kind == 'conflict':
                raise ViewSuperseded() from error
            raise
        self.ext.publish(view, self.card(view, rec, reason))
        self.cards.add(view)
        self.menu(view, True)
        prior = self.attempts.get(view)
        if prior and prior.get('epoch') == self.ext.epoch:
            self.attempts.put(view, dict(prior, binding_version=claimed['version'], reason=label(str(reason), 256)))
        return claimed

    @staticmethod
    def same_native_descriptor(candidate, record, resource):
        left, right = mapping(candidate.get('session')), mapping(record.get('session'))
        return (candidate.get('resource') == resource and candidate.get('runtime') == record.get('runtime')
                and left.get('id') == right.get('id') and bool(right.get('id'))
                and mapping(left.get('native')).get('file') == mapping(right.get('native')).get('file')
                and not conflicting_account(candidate, record))

    def canonical_metadata(self, view, record, resource, witnesses=None):
        result = copy.deepcopy(record)
        name = 'agents-' + resource
        if name != view:
            key = PREFIX + name
            row = self.ext.vqro.call('workspace.get', {'key': key})
            candidate = mapping(mapping(row).get('value'))
            compatible = not any(record.get(field) is not None and candidate.get(field) is not None
                                 and record[field] != candidate[field]
                                 for field in ('configuration', 'testing_enabled', 'principal', 'provider', 'cwd'))
            if compatible and self.same_native_descriptor(candidate, record, resource):
                if witnesses is not None:
                    witnesses.append({'key': key, 'expect': row['version']})
                for field in ('configuration', 'testing_enabled'):
                    known = (isinstance(candidate.get(field), str) and bool(candidate[field])) if field == 'configuration' else type(candidate.get(field)) is bool
                    if result.get(field) is None and known:
                        result[field] = copy.deepcopy(candidate[field])
        return result

    def retain_canonical_records(self, view, record, source):
        """Retain alias metadata; observed layout absence cannot authorize deletion.

        restore_via is only a preferred-source hint. A later placed alias keeps
        every saved launch field and ignores the hint when planning its own view.
        """
        layouts = {key: row for key, row in self.ext.entries.items() if key.startswith('layout/')}
        placed = {item for row in layouts.values() for item in views_in(row['value'])}
        for resource in {source, record['resource']}:
            name = 'agents-' + str(resource)
            if name == view or name in placed or self.attempts.get(name):
                continue
            key = PREFIX + name
            row = self.ext.vqro.call('workspace.get', {'key': key})
            candidate = mapping(mapping(row).get('value'))
            if not row or not self.same_native_descriptor(candidate, record, resource) or candidate.get('restore_via') == view:
                continue
            fences = [{'key': layout_key, 'expect': value['version']} for layout_key, value in layouts.items()]
            retained = dict(candidate, restore_via=view)
            try:
                receipt = self.ext.apply([{'op': 'set', 'key': key, 'value': retained, 'expect': row['version']}],
                                         'agent-restore: retain canonical restart metadata', preconditions=fences)
            except VqroError as error:
                if error.kind != 'conflict':
                    self.ext.notify('Canonical preferred-source hint unconfirmed (' + error.kind
                                    + '); native handoff is unchanged; no native retry.', 'warn')
                continue  # retention is advisory; never unwind the completed native handoff
            version = next((change.get('version') for change in mapping(receipt).get('changes', [])
                            if change.get('key') == key), None)
            if type(version) is int:
                self.ext.entries[key] = {'value': retained, 'version': version}
            else:
                self.ext.notify('Canonical preferred-source hint acknowledgement unavailable; native handoff is unchanged.', 'warn')

    def commit_binding(self, view, record, record_version, claim, result, *, canonical=None):
        canonical = self.canonical_metadata(view, record, result['resource']) if canonical is None else canonical
        updated = dict(canonical,
                       resource=result['resource'], host=result.get('host'), pause_reason='restart')
        from collections_state import new_view_binding
        binding = new_view_binding(result['resource'])
        annotations = self.collection_binding_ops(view, record, updated, view_binding=binding)
        # Keep the saved-record and annotation cut fixed. Only a proven cosmetic
        # view publication can advance the UI version; no runtime call is retried.
        for _ in range(8):
            current = self.binding_snapshot(view, record, claim)
            presentation = dict(current['value'], resource=result['resource'], agent_binding=True, publication_paused=True)
            if annotations or 'collections_binding' in presentation:
                presentation['collections_binding'] = binding
            ops = [{'op': 'set', 'key': PREFIX + view, 'value': updated, 'expect': record_version},
                   {'op': 'set', 'key': 'view/' + view, 'value': presentation, 'expect': current['version']}, *annotations]
            try:
                receipt = self.ext.apply(ops, 'agent-restore: commit observed runtime and view binding')
            except VqroError as error:
                if error.kind == 'conflict':
                    continue
                raise
            versions = {item['key']: item.get('version') for item in receipt.get('changes', [])}
            for op in ops:
                version = versions.get(op['key']) or self.ext.version(op['key'])
                if self.ext.version(op['key']) <= version:
                    self.ext.entries[op['key']] = {'value': op['value'], 'version': version}
            expected = {'version': versions.get('view/' + view) or self.ext.version('view/' + view), 'value': presentation}
            return updated, self.binding_snapshot(view, updated, expected)
        raise ViewSuperseded()

    def collection_binding_ops(self, view, original, restored, *, view_binding=None):
        """Exact annotations join native restore's existing CAS; never rediscover by name."""
        from collections_state import restore_membership_ops
        # No extra read when no collection annotation can be affected.
        from collections_state import MEMBERS, COLLECTIONS
        if not any(key.startswith((MEMBERS, COLLECTIONS)) for key in self.ext.entries):
            return []
        target = self.ext.resources.get(restored.get('resource'))
        if target is None:
            current = self.ext.vqro.call('resource.list', {'id': restored['resource']})
            target = next((row for row in current.get('resources', []) if row.get('id') == restored['resource']), None)
        return restore_membership_ops(self.ext, view, original, restored, resource=target, view_binding=view_binding)

    def remember_restore(self, view, original, restored, pause=None):
        """Protected identity receipts only: membership remains ordinary coordination data."""
        state = self.attempts.get('membership') or {}
        if state.get('epoch') != self.ext.epoch:
            state = {'epoch': self.ext.epoch, 'entries': {}}
        previous = copy.deepcopy(state['entries'])
        rid = restored['resource']
        state['entries'][rid] = {'source': original['resource'], 'view': view,
                                 'session': (restored.get('session') or {}).get('id'),
                                 'pause_receipt': (pause or {}).get('receipt'), 'linked': False}
        self.attempts.put('membership', state)
        self.rekey_memberships()
        for target, claim in self.restored_claims().items():
            old = previous.get(target) or {}
            if (claim.get('linked'), claim.get('reason')) == (old.get('linked'), old.get('reason')):
                continue
            target_view = claim['view']
            record = mapping(self.ext.value(PREFIX + target_view))
            if record.get('resource') != target or (self.attempts.get(target_view) or {}).get('state') == 'unpaused':
                continue
            if is_tier1(record):
                continue  # terminal panes use the same public Unpause menu, not agents.bind panels
            try:
                binding = self.binding_snapshot(target_view, record)
                if binding['value'].get('resource') != target or binding['value'].get('publication_paused'):
                    continue
                existing = binding['value'].get('agent_notice') or []
                notices = [item for item in existing if item.get('id') != 'restart-unpause'] + self.notice_items(target_view, claim)
                if existing != notices:
                    self.ext.invoke('agents.bind', {'view': target_view, 'resource': target,
                        'expect': binding['version'], 'notice_items': notices})
            except (VqroError, ViewSuperseded):
                pass  # a newer explicit binding or publication suspension owns the pane

    def rekey_memberships(self):
        state = self.attempts.get('membership') or {}
        if state.get('epoch') != self.ext.epoch:
            return
        moves, references = [], []
        for rid, claim in state.get('entries', {}).items():
            current = self.ext.vqro.call('workspace.get', {'key': MEMBERS + rid})
            value = mapping((current or {}).get('value'))
            marker = mapping(value.get('rekey'))
            if marker.get('source') == claim['source'] and marker.get('by') == RESTORE_PRINCIPAL:
                claim.update(linked=True, reason=None, rekey_state='accepted')
                resource = self.ext.resources.get(rid, {})
                endpoint = resource.get('kind') == 'agent' or (resource.get('kind') == 'terminal'
                    and terminal_session(self.ext, resource).get('id') == claim.get('session'))
                if endpoint and resource.get('state') == 'live' and resource.get('available') is True:
                    references.append(rid)
                continue
            if claim.get('linked') or current:
                claim.update(linked=False, rekey_state='superseded', reason='membership was changed publicly; not replaced')
                continue
            claim['linked'] = False
            if claim.get('rekey_state') in ('claimed', 'unknown', 'rejected', 'superseded'):
                continue  # each pair is fenced independently, even when the surrounding batch grows
            old = self.ext.vqro.call('workspace.get', {'key': MEMBERS + claim['source']})
            if not old:
                claim['reason'] = 'no previous reporting membership'
                continue
            moves.append({'from': claim['source'], 'to': rid})
        if not moves:
            self.attempts.put('membership', state)
            return
        fingerprint = json.dumps(sorted((move['from'], move['to']) for move in moves))
        try:
            status = self.ext.invoke('coord.status', {})
            revision = (status.get('configuration') or {}).get('membership_revision')
            if not revision:
                raise VqroError('Coordination membership re-key is unavailable', 'unavailable')
            op = self.scope_operation('membership-rekey')
            state['last'] = {'fingerprint': fingerprint, 'op': op, 'state': 'claimed'}
            for move in moves:
                state['entries'][move['to']].update(rekey_state='claimed', rekey_op=op,
                                                   reason='membership re-key unconfirmed')
            self.attempts.put('membership', state)
            result = self.ext.invoke('coord.membership.set', {'action': 'rekey', 'op': op,
                'moves': moves, 'references': references, 'membership_revision': revision})
            outcome = result.get('state') if result.get('state') in ('accepted', 'rejected') else 'unknown'
            state['last'].update(state=outcome, reason='membership re-key ' + outcome)
            for move in moves:
                claim = state['entries'][move['to']]
                claim.update(linked=outcome == 'accepted', rekey_state=outcome,
                             reason=None if outcome == 'accepted' else 'membership re-key ' + outcome)
        except VqroError as error:
            state['last'] = {'fingerprint': fingerprint,
                             'state': 'unknown' if error.kind in ('timeout', 'io', 'unknown') else 'rejected',
                             'reason': 'membership re-key unavailable (' + error.kind + ')'}
            for move in moves:
                state['entries'][move['to']].update(rekey_state=state['last']['state'], reason=state['last']['reason'])
        self.attempts.put('membership', state)

    def restored_claims(self):
        state = self.attempts.get('membership') or {}
        return state.get('entries', {}) if state.get('epoch') == self.ext.epoch else {}

    def scope_operation(self, action):
        window = self.ext.invoke('coord.inbox.window', {})
        epoch = window.get('epoch') if isinstance(window, dict) else None
        if not isinstance(epoch, str) or not epoch:
            raise VqroError('Coordination operation window unavailable', 'unavailable')
        return epoch + ':agent-restore-' + action + ':' + uuid.uuid4().hex

    def pause_resource(self, rid):
        scope = 'agent:' + rid
        preview = self.ext.invoke('coord.scope', {'action': 'inspect', 'scope': scope})
        current = mapping(preview.get('gates')).get(rid) or {}
        if current.get('receipt') and (current.get('reason') != 'restart' or current.get('principal') != RESTORE_PRINCIPAL):
            return {'state': 'preserved', 'reason': current.get('reason'), 'receipt': None}
        result = self.ext.invoke('coord.scope', {'action': 'pause', 'scope': scope, 'reason': 'restart',
            'expect': preview['expect'], 'op': self.scope_operation('pause')})
        if result.get('state') != 'accepted':
            raise VqroError('Pause was not confirmed', 'unavailable')
        return result

    def coordination_ready(self):
        status = self.ext.invoke('coord.status', {})
        if status.get('state') != 'ready':
            return False
        preview = self.ext.invoke('coord.scope', {'action': 'inspect', 'scope': 'workspace'})
        epoch = (preview.get('expect') or {}).get('control_epoch')
        return isinstance(epoch, str) and epoch.startswith(self.ext.epoch + ':')

    def owns_restart_card(self, view, row):
        value = mapping(mapping(row).get('value'))
        menu = mapping(self.ext.value(MENU_PREFIX + view))
        return (value.get('kind') == 'panel' and value.get('owner') == 'agents'
                and (view in self.cards or menu.get('owner') == 'agent-restore'))

    @staticmethod
    def presentation_only_attempt(prior, rec=None):
        # notice/reservation/settings cards are not launch evidence. Unknown fields/states,
        # protected source/receipt/completion markers and old uncertain launches stay fenced.
        if (isinstance(prior, dict) and prior.get('state') in ('blocked_elsewhere', 'retry_ready')
                and isinstance(rec, dict) and refusal_matches(prior.get('refusal'), rec)
                and prior.get('record_fingerprint') == record_fingerprint(rec)):
            return True
        return prior is None or (isinstance(prior, dict)
            and not (set(prior) - {'epoch', 'binding_version', 'reason', 'state'})
            and prior.get('state') in (None, 'settings_unknown'))

    def handback_fenced(self, view, rec):
        # Dispatch safety follows the original endpoint even when an active pane tracks /new.
        resource = rec.get('resource')
        local = self.handbacks.get(view)
        prior = mapping(self.attempts.get(HANDBACK_PREFIX + view))
        return bool(resource and ((local and local[0] == resource) or
                    (prior.get('state') == 'pending' and prior.get('resource') == resource)))

    def clear_handback(self, view, rec, saved, epoch, claim, receipt):
        """One clear write at most; direct ACK and readback use the SAME fresh proof cuts."""
        key = HANDBACK_PREFIX + view
        for readback in range(2):
            try:
                if self.ext.epoch != epoch:
                    return False
                inventory = self.ext.vqro.call('resource.list', {'id': rec.get('resource')})
                rows = inventory.get('resources') if isinstance(inventory, dict) else None
                if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                    return False
                resource = next((row for row in rows if row.get('id') == rec.get('resource')), {})
                ended = resource.get('state') == 'finished' or (facts(resource).get('lifecycle') == 'ended'
                    and session(resource).get('id') == mapping(rec.get('session')).get('id'))
                if resource and not ended:
                    return False
                if not resource and self.managed_source_state(rec, epoch) not in ('eligible', 'ended'):
                    return False  # SDK registration absence is not authoritative backend end evidence.
                current = self.ext.vqro.call('workspace.get', {'key': PREFIX + view})
                actual = self.attempts.refresh(key)
                current_claim = self.attempts.refresh(view)
                if (self.ext.epoch != epoch or current != saved or current_claim != claim
                        or not saved or saved.get('value') != rec):
                    return False
                if actual is None or actual == {}:
                    self.handbacks.pop(view, None)
                    return True
                if actual != receipt or readback:
                    return False
                # If the write/ACK crosses any proof cut, the local dispatch fence survives.
                self.handbacks[view] = (rec['resource'], mapping(rec.get('session')).get('id'))
                try:
                    self.attempts.put(key, {})
                except VqroError:
                    pass  # re-prove ALL cuts and read back; never repeat this uncertain write
            except VqroError:
                return False
        return False

    def hand_back_original(self, view, rec, cached_binding):
        """Return (defer all restore, fresh resource). Fresh-live evidence is sticky.

        A separate protected presentation receipt never replaces launch/confirmed receipts.
        Unknown handoff ACKs are resolved by reading the binding, never blind rebind.
        """
        ext, epoch = self.ext, self.ext.epoch
        fenced, observed = self.handback_fenced(view, rec), None
        native_id = mapping(rec.get('session')).get('id')
        owned = self.owns_restart_card(view, cached_binding)
        prior = self.attempts.get(view)
        if (is_tier1(rec) or rec.get('pause_reason') or not (owned or fenced)
                or not isinstance(native_id, str) or not native_id
                or (not fenced and not self.presentation_only_attempt(prior, rec))):
            return fenced, observed
        key = HANDBACK_PREFIX + view
        receipt = self.attempts.get(key)
        try:
            receipt = self.attempts.refresh(key)
            prior = self.attempts.refresh(view)
            if ext.epoch != epoch or not self.presentation_only_attempt(prior, rec):
                return self.handback_fenced(view, rec), observed
            if (mapping(receipt).get('state') == 'done' and mapping(receipt).get('resource') == rec.get('resource')
                    and mapping(receipt).get('session') == native_id):
                self.handbacks.pop(view, None)
            fenced = self.handback_fenced(view, rec)
            saved = ext.vqro.call('workspace.get', {'key': PREFIX + view})
            if not saved or saved.get('value') != rec or saved.get('version') != ext.version(PREFIX + view):
                return fenced, observed
            binding = ext.vqro.call('workspace.get', {'key': 'view/' + view})
            value = mapping(mapping(binding).get('value'))
            if (binding != cached_binding or value.get('kind') != 'panel' or value.get('owner') != 'agents'
                    or value.get('resource') not in (None, rec.get('resource'))):
                return fenced, observed
            if (mapping(receipt).get('state') == 'done' and value.get('resource') == rec.get('resource')
                    and value.get('publication_paused') is not True):
                self.attempts.refresh(key)
                self.attempts.refresh(view)
                if (ext.epoch != epoch or self.attempts.get(view) != prior
                        or self.attempts.get(key) != receipt):
                    return True, observed
                self.handbacks.pop(view, None)
                self.cards.discard(view)
                self.menu(view, False)
                return False, None  # completed active panes resume ordinary native-session tracking
            inventory = ext.vqro.call('resource.list', {'id': rec.get('resource')})
            rows = inventory.get('resources') if isinstance(inventory, dict) else None
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                return fenced, observed
            observed = next((row for row in rows if row.get('id') == rec.get('resource')), {})
            ended = (observed.get('state') == 'finished' or
                     (facts(observed).get('lifecycle') == 'ended' and session(observed).get('id') == native_id))
            live = (observed.get('kind') == 'agent' and observed.get('available') is True
                    and observed.get('state') == 'live' and facts(observed).get('lifecycle', 'live') == 'live'
                    and session(observed).get('id') == native_id)
            if not live:
                # Unavailable, changed-session and failed reads do NOT prove the original gone.
                if fenced and (not observed or ended):
                    return not self.clear_handback(view, rec, saved, epoch, prior, receipt), observed
                return fenced, observed
            # Set before any later RPC/hand-off can fail: NEVER fall through to cached restore.
            self.handbacks[view] = (rec['resource'], native_id)
            if not fenced:
                receipt = {'epoch': epoch, 'resource': rec['resource'], 'session': native_id, 'state': 'pending'}
                self.attempts.put(key, receipt)
            fresh_record = ext.vqro.call('workspace.get', {'key': PREFIX + view})
            fresh_binding = ext.vqro.call('workspace.get', {'key': 'view/' + view})
            self.attempts.refresh(key)
            self.attempts.refresh(view)
            # These guards must be AFTER the final RPC, including epoch/launch receipt changes.
            if (fresh_record != saved or fresh_binding != binding or ext.epoch != epoch
                    or self.attempts.get(view) != prior or not self.presentation_only_attempt(prior, rec)
                    or self.attempts.get(key) != receipt):
                return True, observed
            note = label(observed.get('name') or rec.get('title') or rec['resource'], 128) + ' reconnected; nothing to restore'
            if value.get('publication_paused') is True:
                if fenced:
                    return True, observed  # unknown/conflicted earlier bind is never resubmitted
                ext.publish(view, None)  # release our author BEFORE agents.bind republishes
                result = ext.invoke('agents.bind', {'view': view, 'resource': rec['resource'], 'expect': binding['version'],
                                                   'notice_items': self.original_conflict_notice(view, rec, prior) or
                                                   [{'type': 'text', 'pin': 'bottom', 'style': 'dim', 'text': note}]})
                if not isinstance(result, dict) or result.get('bound') is not True:
                    return True, observed
            # An ACK can race a newer launch claim/epoch too. Read through the protected
            # store, not just Attempts.rows, before declaring presentation completion.
            self.attempts.refresh(key)
            self.attempts.refresh(view)
            if (ext.epoch != epoch or self.attempts.get(view) != prior
                    or self.attempts.get(key) != receipt):
                return True, observed
            completed = {'epoch': epoch, 'resource': rec['resource'], 'session': native_id, 'state': 'done'}
            if self.attempts.get(key) != completed:
                self.attempts.put(key, completed)
            self.handbacks.pop(view, None)
            self.cards.discard(view)
            self.menu(view, False)
            return False, observed
        except VqroError:
            try:
                # An uncertain/conflicting journal write may already be committed. Adopt the
                # actual protected value/version; never repeat agents.bind to recover its ACK.
                actual = mapping(self.attempts.refresh(key))
                current_claim = self.attempts.refresh(view)
                if ext.epoch != epoch or current_claim != prior:
                    return self.handback_fenced(view, rec), observed
                if (actual.get('resource'), actual.get('session')) == (rec.get('resource'), native_id):
                    if actual.get('state') == 'done':
                        self.handbacks.pop(view, None)
                    elif actual.get('state') == 'pending':
                        self.handbacks[view] = (rec['resource'], native_id)
            except VqroError:
                pass  # retain the known-live local fence when the read itself is unknown
            return self.handback_fenced(view, rec), observed

    def defer_original_restore(self, view, rec):
        if self.handback_fenced(view, rec):
            return True
        key = HANDBACK_PREFIX + view
        completed = mapping(self.attempts.get(key))
        if completed.get('state') != 'done' or completed.get('resource') != rec.get('resource'):
            return False
        # Completion retires the session freeze, NOT the fresh proof required before dispatch.
        epoch = self.ext.epoch
        try:
            completed = mapping(self.attempts.refresh(key))
            prior = self.attempts.refresh(view)
            if completed.get('state') != 'done' or completed.get('resource') != rec.get('resource'):
                return self.handback_fenced(view, rec)
            saved = self.ext.vqro.call('workspace.get', {'key': PREFIX + view})
            return not self.clear_handback(view, rec, saved, epoch, prior, completed)
        except VqroError:
            return True

    def observe_agent_record(self, view, resource, freeze_identity, epoch):
        """Derive from a fresh body and CAS exactly that read; never write an old cached body."""
        if resource.get('kind') != 'agent' or resource.get('state') != 'live':
            return
        for retry in range(2):
            try:
                if retry:
                    result = self.ext.vqro.call('resource.list', {'id': resource.get('id')})
                    rows = result.get('resources') if isinstance(result, dict) else None
                    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                        return
                    resource = next((row for row in rows if row.get('id') == resource.get('id')), {})
                    if resource.get('kind') != 'agent' or resource.get('state') != 'live':
                        return
                saved = self.ext.vqro.call('workspace.get', {'key': PREFIX + view})
                current = mapping((saved or {}).get('value'))
                version = (saved or {}).get('version')
                if (current.get('resource') != resource.get('id') or is_tier1(current)
                        or type(version) is not int or self.ext.epoch != epoch):
                    return
                changed = session_observation_changes(current, resource, freeze_identity)
                observed = account_observation(resource)
                if observed != current.get('account_observation'):
                    changed.update(switched_binding(self.ext, current, observed))
                if not changed or self.ext.epoch != epoch:
                    return
                put_record(self.ext, view, dict(current, **changed), expected=version)
                return
            except VqroError as error:
                if error.kind != 'conflict' or retry:
                    return  # no blind old-body write; a later fresh observation can try again

    def reconcile(self, *_):
        with self.lock:
            if self.running:
                self.dirty = True
                # Observation custody is conservative even while the restore RPC is in flight.
                # No private claim or no-effect proof is fabricated by this cache-only sample.
                cut = {'epoch': self.ext.epoch, 'entries': self.ext.entries, 'resources': list(self.ext.resources.values())}
                for view in tuple(self.cards):
                    rec = mapping(self.ext.value(PREFIX + view))
                    if isinstance(rec.get('resource'), str) and isinstance(mapping(rec.get('session')).get('id'), str):
                        self.merge_writers(view, rec, {'refusal': {'source': rec['resource'], 'runtime': rec.get('runtime'),
                            'session': rec['session']['id'], 'resources': []}, 'targets': {}}, cut)
                return
            ext = self.ext
            self.elsewhere_rendered = {view: value for view, value in self.elsewhere_rendered.items()
                                       if PREFIX + view in ext.entries and 'view/' + view in ext.entries}
            if self.retry_epoch != ext.epoch:
                self.cancel_terminal_retry()
                self.retry_epoch, self.retry_next = ext.epoch, self.retry_delay
            adopt_live_views(ext, self.adoption_failures)
            adopt_tier1_views(ext, self.adoption_failures)
            self.handtyped.adopt_views(ext)
            for view in sorted(agent_restore_views(ext))[:MAX_RECORDS]:
                rec = ext.value(PREFIX + view)
                if not isinstance(rec, dict):
                    continue
                if is_tier1(rec) and sys.platform == 'win32':
                    self.menu(view, False)
                view_row = ext.entries.get('view/' + view)
                followed = self.follow_binding(view, rec, view_row)
                if followed != rec:
                    rec = followed
                    self.ext.notify(SUPERSEDED, 'warn')
                    self.menu(view, False)
                attempt = mapping(self.attempts.get(view))
                if attempt.get('source') and not attempt.get('resource') and (view in self.cards or
                        mapping(mapping(view_row).get('value')).get('restore_token')):
                    try:
                        attempt = mapping(self.attempts.refresh(view))
                    except VqroError:
                        pass
                blocked_card = (attempt.get('state') in ('blocked_elsewhere', 'retry_ready', 'retry_dispatched')
                                and attempt.get('record_fingerprint') == record_fingerprint(rec))
                if attempt.get('state') in ('blocked_elsewhere', 'retry_ready') and blocked_card:
                    try:
                        self.remember_writers(view, rec, attempt, {'epoch': ext.epoch, 'entries': ext.entries,
                                               'resources': list(ext.resources.values())})
                    except VqroError:
                        pass  # pending custody remains local; no positive authorization comes from this cache
                    self.render_elsewhere(view, rec)
                paused_card = self.owns_restart_card(view, view_row) and mapping(mapping(view_row).get('value')).get('publication_paused') is True
                observation_epoch = ext.epoch
                deferred, observed_resource = self.hand_back_original(view, rec, view_row)
                pending_card = (deferred and (self.owns_restart_card(view, view_row)
                                or mapping(self.attempts.get(HANDBACK_PREFIX + view)).get('state') == 'pending'))
                active_original = (mapping(mapping(view_row).get('value')).get('resource') == rec.get('resource')
                                   and mapping(mapping(view_row).get('value')).get('publication_paused') is not True)
                freeze_identity = paused_card or pending_card or (blocked_card and not active_original)
                if active_original and attempt.get('state') in ('blocked_elsewhere', 'retry_ready'):
                    try:
                        if self.existing_original(view, attempt) is not None:
                            self.render_elsewhere(view, rec)
                    except VqroError:
                        pass
                resource = observed_resource if observed_resource is not None else ext.resources.get(rec.get('resource'), {})
                if identity_record(rec):
                    try:
                        if resource.get('id') != rec.get('resource'):
                            raise VqroError('original observed terminal is unavailable', 'unavailable')
                        cut = self.handtyped.decision(ext, rec.get('resource'))
                        refreshed = self.handtyped.launch_record(resource, cut)
                        if refreshed != rec:
                            put_record(ext, view, refreshed)
                            rec = refreshed
                        native = cut['selection']['session']
                    except VqroError:
                        native = {}  # raw saved identity never restores without a later fresh decision
                else:
                    native = terminal_session(ext, {'id': rec.get('resource')}) if is_tier1(rec) else session(resource)
                if resource.get('state') == 'live' or (is_tier1(rec) and native):
                    changed = {}
                    old = rec.get('session') or {}
                    if is_tier1(rec):
                        if native and not freeze_identity and native != old:
                            changed.update(session=native, model=native.get('model'),
                                           cwd=native.get('cwd') or resource.get('cwd'))
                    else:
                        changed = session_observation_changes(rec, resource, freeze_identity)
                    if not is_tier1(rec):
                        if changed or account_observation(resource) != rec.get('account_observation'):
                            self.observe_agent_record(view, resource, freeze_identity, observation_epoch)
                            if active_original and attempt.get('state') in ('blocked_elsewhere', 'retry_ready'):
                                try:
                                    if self.existing_original(view, attempt) is not None:
                                        self.render_elsewhere(view, mapping(ext.value(PREFIX + view)))
                                except VqroError:
                                    pass
                    elif changed:
                        put_record(ext, view, dict(rec, **changed))
            state = ((ext.live.get(PASS_VIEW) or {}).get('data') or {})
            if state.get('epoch') != ext.epoch or not (state.get('done') is True or state.get('enabled') is False):
                return
            repeat = self.epoch == ext.epoch
            try:
                if not self.coordination_ready():
                    return
            except VqroError:
                return  # coordination is unavailable: do not start any runtime
            plan = self.attempts.get('pass')
            if not plan or plan.get('epoch') != ext.epoch:
                visible = set()
                active = (ext.value('workspace/active') or {}).get('layout')
                if active:
                    visible = set(views_in(ext.value('layout/' + active) or {}))
                candidates = [view for view in agent_restore_views(ext)
                              if 'view/' + view in ext.entries and
                              (is_tier1(mapping(ext.value(PREFIX + view))) or restart_candidate(ext.value(PREFIX + view), ext.resources))]
                placed = {view for key, row in ext.entries.items() if key.startswith('layout/')
                          for view in views_in(row['value'])}
                candidates.sort(key=lambda view: (view not in visible, view not in placed, view))
                plan = {'epoch': ext.epoch, 'views': candidates[:MAX_RECORDS],
                        'sources': {view: ext.value(PREFIX + view)['resource'] for view in candidates[:MAX_RECORDS]}}
                self.attempts.put('pass', plan)
            # A prior observer may have frozen a plan before delayed terminal facts
            # arrived. Add only unclaimed tier-1 views; completed/unknown effects stay fenced.
            additions = [view for view in sorted(agent_restore_views(ext))
                         if view not in plan['views'] and 'view/' + view in ext.entries
                         and (is_tier1(mapping(ext.value(PREFIX + view)))
                              or restart_candidate(ext.value(PREFIX + view), ext.resources))
                         and self.terminal_pending(view, ext.epoch)]
            additions = additions[:max(0, MAX_RECORDS - len(plan['views']))]
            if additions:
                plan = dict(plan, views=plan['views'] + additions,
                            sources={**plan.get('sources', {}), **{view: ext.value(PREFIX + view)['resource'] for view in additions}})
                self.attempts.put('pass', plan)
            # Observation-only plans have no native receipt/mapping to recover.
            # A same-epoch extension replacement must not turn them into pause
            # cards or run a launch worker. Preserve all other current-epoch
            # protected attempts, including rescue receipts outside the plan.
            observation_states = ('source_observed', 'source_ended')
            other_attempts = any(prior.get('epoch') == ext.epoch and prior.get('state') not in observation_states
                for prior in (mapping(self.attempts.get(view)) for view in agent_restore_views(ext)))
            if not other_attempts and all(mapping(self.attempts.get(view)).get('epoch') == ext.epoch
                   and mapping(self.attempts.get(view)).get('state') in observation_states
                   for view in plan['views']):
                self.epoch = ext.epoch
                self.cancel_terminal_retry()
                return
            if repeat:
                pending = [view for view in plan['views'] if self.terminal_pending(view, ext.epoch)]
                if not pending:
                    return
                plan = dict(plan, views=pending)
            self.epoch = ext.epoch
            self.cancel_terminal_retry()
            self.running = True
            # One worker gives bounded concurrency=1 even for 200+ panes. Never
            # run this queue on the SDK event thread or make one thread per pane.
            if self.asynchronous:
                threading.Thread(target=self.run_pass, args=(copy.deepcopy(plan),), daemon=True).start()
            else:
                self.run_pass(plan)

    def terminal_pending(self, view, epoch):
        prior = self.attempts.get(view) or {}
        if prior.get('state') in ('claimed', 'shell_claimed', 'shell_observed', 'observed', 'unknown',
                                  'blocked_elsewhere', 'retry_ready', 'retry_dispatched'):
            return False
        return prior.get('epoch') != epoch or prior.get('state') == 'deferred'

    def terminal_inventory(self):
        snapshot = self.ext.vqro.call('workspace.snapshot', {})
        if not isinstance(snapshot, dict) or snapshot.get('epoch') != self.ext.epoch:
            raise VqroError('Core epoch changed during terminal inventory read.', 'stale_generation')
        rows, providers = snapshot.get('resources'), snapshot.get('providers')
        if (not isinstance(rows, list) or not isinstance(providers, dict)
                or any(not isinstance(row, dict) or not isinstance(row.get('id'), str) for row in rows)):
            raise VqroError('Authoritative backend inventory is unconfirmed.', 'unavailable')
        return {'providers': providers, 'resources': {row['id']: row for row in rows}}

    @staticmethod
    def terminal_provider_ready(record, inventory):
        provider = mapping(mapping(inventory).get('providers')).get(record.get('provider')) or {}
        return provider.get('connected') is True and provider.get('synced') is True

    def managed_source_state(self, record, epoch):
        if getattr(self.ext, 'degraded', False):
            return 'deferred'
        try:
            inventory = self.terminal_inventory()
        except VqroError:
            return 'deferred'
        if self.ext.epoch != epoch:
            return 'deferred'
        return managed_restart_state(record, inventory)

    def defer_agent(self, view, record, epoch, attempt=None, *, prepared=False):
        if self.ext.epoch != epoch:
            return  # A previous epoch's observation cannot write into its successor.
        current = self.attempts.refresh(view)
        if self.ext.epoch != epoch or current != attempt:
            raise VqroError('The restore claim changed during the readiness observation.', 'conflict')
        if prepared:
            uncertain = not attempt or attempt.get('dispatch_phase') != 'not_started'
        else:
            uncertain = attempt and (attempt.get('state') in ('unknown', 'claimed', 'retry_dispatched', 'reopen_dispatched')
                or (attempt.get('dispatch_phase') == 'dispatched' and attempt.get('state') not in ('resumed', 'unpaused')
                    and attempt.get('confirmed_restore') is not True))
        if uncertain:
            raise VqroError('An unknown native attempt cannot become a readiness retry.', 'conflict')
        value = dict(attempt or {}, epoch=epoch, source=record['resource'], state='deferred',
                     reason='Waiting for the original agent or authoritative backend end evidence.')
        if self.attempts.get(view) != value:
            self.attempts.put(view, value)

    def settle_agent_observation(self, view, record, record_version, binding, epoch, attempt, state):
        """Negative-only settlement; no claim, presentation or native effect."""
        if self.ext.epoch != epoch or state not in ('observed', 'ended'):
            return False
        if attempt and attempt.get('state') != 'deferred':
            return False  # UNKNOWN/completed/rescue custody is never an observation marker.
        saved = self.ext.vqro.call('workspace.get', {'key': PREFIX + view})
        try:
            self.binding_snapshot(view, record, binding)
        except ViewSuperseded:
            return False  # a neutral observation must not supersede a human's binding
        # This must be the LAST proof RPC: a claim can change during either
        # workspace read. Never use a refreshed CAS version to overwrite it.
        current = self.attempts.refresh(view)
        if (self.ext.epoch != epoch or current != attempt or self.attempts.get(view) != attempt
                or not saved or saved.get('version') != record_version or saved.get('value') != record):
            return False
        # refresh supplied the protected CAS version; a later claim wins/rejects.
        self.attempts.put(view, {'epoch': epoch, 'source': record['resource'], 'state': 'source_' + state})
        return True

    def defer_terminal(self, view, record, epoch, claim_key=None):
        if claim_key:
            claim = self.attempts.get(claim_key) or {}
            if (claim.get('epoch') == epoch and claim.get('view') == view
                    and claim.get('source') == record['resource'] and claim.get('state') == 'claimed'):
                self.attempts.put(claim_key, dict(claim, state='deferred'))
        value = {'epoch': epoch, 'source': record['resource'], 'state': 'deferred',
                 'reason': 'waiting for authoritative backend inventory'}
        if self.attempts.get(view) != value:
            self.attempts.put(view, value)

    def cancel_terminal_retry(self):
        with self.lock:
            timer, self.retry_timer = self.retry_timer, None
            if timer:
                timer.cancel()

    def schedule_terminal_retry(self):
        """One capped-backoff readiness wake, never a retry of a dispatched effect."""
        with self.lock:
            if self.running:
                return
            plan = self.attempts.get('pass') or {}
            pending = plan.get('epoch') == self.ext.epoch and any(
                'view/' + view in self.ext.entries and self.terminal_pending(view, self.ext.epoch)
                for view in plan.get('views', []))
            if not pending:
                self.cancel_terminal_retry()
                self.retry_next = self.retry_delay
                return
            if self.retry_timer:
                return
            epoch = self.ext.epoch

            def wake():
                with self.lock:
                    if self.retry_timer is not timer:
                        return
                    self.retry_timer = None
                    if self.ext.epoch != epoch:
                        return
                self.reconcile()
                self.schedule_terminal_retry()

            timer = threading.Timer(self.retry_next, wake)
            timer.daemon = True
            self.retry_timer = timer
            self.retry_next = min(self.retry_max, self.retry_next * 2)
            timer.start()

    def run_pass(self, plan):
        try:
            self._run_pass(plan)
        finally:
            with self.lock:
                self.running = False
                dirty, self.dirty = self.dirty, False
            if dirty:
                self.reconcile()  # consume facts that arrived while the single worker was active
            self.schedule_terminal_retry()

    def _run_pass(self, plan):
        terminal_records = [mapping(self.ext.value(PREFIX + view)) for view in agent_restore_views(self.ext)]
        inventory = None
        if any(is_tier1(rec) for rec in terminal_records):
            try:
                inventory = self.terminal_inventory()
            except VqroError:
                pass  # no fresh inventory means no terminal dispatch or claim; later facts can re-plan
        reserved = set()
        for rec in terminal_records:
            resource = (mapping(inventory).get('resources') or {}).get(rec.get('resource'), {}) if is_tier1(rec) else \
                       self.ext.resources.get(rec.get('resource'), {})
            if resource.get('state') == 'live' and (not is_tier1(rec) or
                    (resource.get('available') is True and self.terminal_provider_ready(rec, inventory))):
                reserved.add(restore_key(rec))
        views = list(plan['views'])
        planned = set(views)
        for view in sorted(agent_restore_views(self.ext))[:MAX_RECORDS]:
            prior = self.attempts.get(view) or {}
            if view not in planned and prior.get('epoch') == plan['epoch'] \
                    and (prior.get('state') in ('resumed', 'unpaused') or prior.get('confirmed_restore') is True):
                views.append(view)  # rescue views have protected receipts but are outside the original frozen plan
        # A partial adopted alias must not reserve the source before its actual launch record.
        # Keep source groups in the frozen order, preferring explicit launcher metadata only
        # within one source/session group; all other views then follow its confirmed instance.
        placed = {view for key, row in self.ext.entries.items() if key.startswith('layout/')
                  for view in views_in(row['value'])}
        groups, ranked = {}, []
        for index, view in enumerate(views):
            rec = mapping(self.ext.value(PREFIX + view))
            group = groups.setdefault(restore_key(rec), index)
            ranked.append(((group, view not in placed, not bool(rec.get('configuration')),
                            type(rec.get('testing_enabled')) is not bool, bool(rec.get('adopted')), index), view))
        views = [view for _, view in sorted(ranked)]
        for view in views:
            if self.ext.epoch != plan['epoch']:
                return
            row = self.ext.vqro.call('workspace.get', {'key': PREFIX + view})
            rec = copy.deepcopy((row or {}).get('value'))
            if not isinstance(rec, dict) or not rec:
                continue
            if view not in placed:
                preferred = rec.get('restore_via')
                target = mapping(self.ext.value(PREFIX + str(preferred))) if isinstance(preferred, str) else {}
                if (isinstance(preferred, str) and preferred in placed and target.get('runtime') == rec.get('runtime')
                        and mapping(target.get('session')) == mapping(rec.get('session'))
                        and not conflicting_account(target, rec)):
                    continue  # retained alias metadata is not an independent launch source
                if view == 'agents-' + str(rec.get('resource')) and any(
                        other != view and other in placed and
                        restore_key(mapping(self.ext.value(PREFIX + other))) == restore_key(rec)
                        for other in agent_restore_views(self.ext)):
                    continue  # no claim, reservation, alias or native dispatch for an unused canonical phantom
            entered_restore = False
            try:
                if view in placed and not is_tier1(rec):
                    witnesses = []
                    enriched = self.canonical_metadata(view, rec, rec['resource'], witnesses)
                    if enriched != rec:
                        receipt = self.ext.apply([{'op': 'set', 'key': PREFIX + view, 'value': enriched,
                                                  'expect': row['version']}],
                                                'agent-restore: preserve compatible launcher metadata',
                                                preconditions=witnesses)
                        version = next(change['version'] for change in receipt['changes'] if change['key'] == PREFIX + view)
                        row = {'value': enriched, 'version': version}
                        self.ext.entries[PREFIX + view] = row
                        rec = copy.deepcopy(enriched)
                binding = self.binding_snapshot(view, rec)
                entered_restore = True
                if is_tier1(rec):
                    self.restore_terminal(view, rec, row['version'], binding, plan, reserved, inventory)
                else:
                    self.restore_view(view, rec, row['version'], binding, plan, reserved)
            except ViewSuperseded:
                if is_tier1(rec):
                    self.attempts.put(view, {'epoch': plan['epoch'], 'state': 'superseded'})
                else:
                    self.superseded(view, rec, plan['epoch'], self.pending_results.get(view),
                                    pre_dispatch=not entered_restore, record_version=row['version'])
            except VqroError as error:
                self.ext.notify('Restore unconfirmed (' + error.kind + '); no automatic replay.', 'warn')
            finally:
                self.pending_results.pop(view, None)
        if self.ext.epoch == plan['epoch']:
            self.rekey_memberships()  # extension restart can inspect a committed re-key without resending it

    def terminal_bind(self, view, rec, version, binding, result):
        self.binding_snapshot(view, rec, binding['version'])
        updated = dict(rec, resource=result['resource'], host=result['resource'], principal=result.get('principal'))
        if not identity_record(rec):
            updated['pause_reason'] = 'restart'
        template = binding['value']
        if template.get('kind') == 'panel' and template.get('owner') == 'agent-restore':
            template = mapping(self.attempts.get(view)).get('terminal_view')
            if not isinstance(template, dict) or template.get('kind') != 'terminal':
                raise VqroError('Original terminal presentation is unavailable; native outcome retained', 'stale')
        from collections_state import new_view_binding
        value = dict(template, resource=result['resource'])
        view_binding = new_view_binding(result['resource'])
        annotations = (self.collection_binding_ops(view, rec, updated, view_binding=view_binding)
                       if result.get('outcome') == 'resumed' else [])
        if annotations or 'collections_binding' in value:
            value['collections_binding'] = view_binding
        ops = [{'op': 'set', 'key': PREFIX + view, 'expect': version, 'value': updated},
               {'op': 'set', 'key': 'view/' + view, 'expect': binding['version'], 'value': value}, *annotations]
        receipt = self.ext.apply(ops, 'agent-restore: terminal session in original pane')
        versions = {change['key']: change['version'] for change in receipt.get('changes', [])}
        for op in ops:
            if op['key'] in versions:
                self.ext.entries[op['key']] = {'version': versions[op['key']], 'value': op['value']}
        return updated

    def terminal_shell(self, view, rec, record_version, binding, epoch):
        """A reserved pane belongs to us even when no native resume can apply."""
        self.binding_snapshot(view, rec, binding['version'])
        try:
            inventory = self.terminal_inventory()
        except VqroError:
            inventory = None
        if not self.terminal_provider_ready(rec, inventory):
            self.defer_terminal(view, rec, epoch)
            return
        if self.observe_terminal_source(view, rec, epoch, inventory):
            return
        self.attempts.put(view, {'epoch': epoch, 'state': 'shell_claimed', 'source': rec['resource']})
        params = {}
        if rec.get('provider'):
            params['provider'] = rec['provider']
        if rec.get('cwd'):
            params['cwd'] = rec['cwd']
        result = spawn_shell(self.ext.vqro, params)
        rid = result['resource']['id']
        # Persist observed identity before the separate CAS. Losing either reply never repeats spawn.
        self.attempts.put(view, {'epoch': epoch, 'state': 'shell_observed', 'resource': rid})
        self.binding_snapshot(view, rec, binding['version'])
        value = dict(binding['value'], resource=rid)
        receipt = self.ext.apply([
            {'op': 'set', 'key': 'view/' + view, 'expect': binding['version'], 'value': value},
            {'op': 'delete', 'key': PREFIX + view, 'expect': record_version}],
            'agent-restore: plain shell in original terminal pane')
        for change in receipt.get('changes', []):
            if change['key'] == PREFIX + view:
                self.ext.entries.pop(PREFIX + view, None)
            elif change['key'] == 'view/' + view:
                self.ext.entries[change['key']] = {'version': change['version'], 'value': value}
        self.menu(view, False)
        self.ext.publish(view, None)  # no fallback note

    def observe_terminal_source(self, view, record, epoch, inventory):
        source = inventory['resources'].get(record['resource'])
        if source and source.get('state') != 'finished' and not (
                source.get('state') == 'live' and source.get('available') is True):
            self.defer_terminal(view, record, epoch)
            return True
        if not restart_candidate(record, inventory['resources']):
            self.attempts.put(view, {'epoch': epoch, 'source': record['resource'], 'state': 'source_observed'})
            return True
        return False

    def restore_terminal(self, view, rec, record_version, binding, plan, reserved, inventory, selected=False, retry_token=None):
        epoch = plan['epoch']
        prior = self.attempts.get(view) or {}
        retrying = bool(selected and retry_token and prior.get('state') == 'retry_ready' and prior.get('retry_token') == retry_token)
        if prior.get('retry_token') and prior.get('state') not in ('blocked_elsewhere', 'retry_ready', 'resumed', 'unpaused'):
            return  # consumed manual retry remains non-replayable across epochs and partial binding commits
        if prior.get('state') in ('blocked_elsewhere', 'retry_ready', 'retry_dispatched') and not retrying:
            reserved.add(restore_key(rec))
            if prior.get('state') != 'retry_dispatched':
                self.render_elsewhere(view, rec)
            return  # never turn a Stop, reconnect, new epoch or readiness event into resume
        if prior.get('epoch') == epoch and prior.get('state') != 'deferred' and not retrying:
            if (not identity_record(rec) and prior.get('state') in ('resumed', 'unpaused') and prior.get('resource') == rec.get('resource')
                    and prior.get('source') and prior['resource'] not in self.restored_claims()
                    and terminal_session(self.ext, {'id': prior['resource']}, fresh=True).get('id') == prior.get('session')):
                self.remember_restore(view, {'resource': prior['source']}, rec,
                                      {'receipt': prior.get('pause_receipt')})
            return
        if prior.get('state') in ('claimed', 'shell_claimed', 'shell_observed', 'observed', 'unknown'):
            return  # an uncertain effect remains fenced across core epochs too
        if not self.terminal_provider_ready(rec, inventory):
            if retrying:
                raise VqroError('Backend is not ready; no native retry dispatched', 'unavailable')
            self.defer_terminal(view, rec, epoch)
            return
        if self.observe_terminal_source(view, rec, epoch, inventory):
            return
        try:
            require_tier1_restore_platform()
        except VqroError as error:
            if retrying:
                raise
            self.ext.notify(str(error), 'warn')
            self.menu(view, False)
            self.terminal_shell(view, rec, record_version, binding, epoch)
            return
        native = mapping(rec.get('session'))
        key = restore_key(rec)
        claim_key = 'session-' + hashlib.sha256(json.dumps(key).encode()).hexdigest()
        claim = self.attempts.get(claim_key) or {}
        known = isinstance(native.get('id'), str) and bool(native['id'])
        resumable = known and rec.get('argv') and (rec['runtime'] not in ('tier1-pi', 'tier1-pi1') or native.get('file'))
        retry_claim = retrying and claim.get('state') == 'retry_ready' and claim.get('retry_token') == retry_token
        if not resumable or session_reserved(key, reserved) or (claim.get('epoch') == epoch and claim.get('state') != 'deferred' and not retry_claim) \
                or claim.get('state') in ('claimed', 'unknown'):
            if retrying:
                raise VqroError('Native target or session reservation is unavailable; no fresh shell started', 'unavailable')
            self.terminal_shell(view, rec, record_version, binding, epoch)
            return
        commands = self.ext.vqro.call('command.list', {}).get('commands', [])
        if not any(command.get('name') == 'tier1.restore' for command in commands):
            if retrying:
                raise VqroError('Native restore command is unavailable; no fresh shell started', 'unavailable')
            self.terminal_shell(view, rec, record_version, binding, epoch)
            return
        identity = None
        if identity_record(rec):
            try:
                identity = self.handtyped.decision(self.ext, rec['resource'], require_resume=True)
                if identity['profile'] != rec.get('profile') or identity['selection']['session'] != native:
                    raise VqroError('native identity/profile changed before claim', 'restore_pre_spawn_refused')
            except VqroError:
                self.terminal_shell(view, rec, record_version, binding, epoch)
                return
        reserved.add(key)
        self.binding_snapshot(view, rec, binding['version'])
        if retrying:
            self.attempts.put_many({claim_key: {'epoch': epoch, 'view': view, 'source': rec['resource'],
                                              'state': 'claimed', 'retry_token': retry_token},
                view: dict(prior, epoch=epoch, source=rec['resource'], state='retry_dispatched')})
        else:
            self.attempts.put(claim_key, {'epoch': epoch, 'view': view, 'source': rec['resource'], 'state': 'claimed'})
            self.attempts.put(view, {'epoch': epoch, 'source': rec['resource'], 'state': 'claimed'})
        expected_attempt = self.attempts.get(view)
        try:
            result = self.ext.invoke('tier1.restore', {'view': view, 'record': rec,
                                    **({'identity': identity} if identity is not None else {})})
        except VqroError as error:
            # Wire error kinds/data are not helper-origin pre-dispatch evidence.
            # Explicit retry never changes into a fresh-shell fallback or readiness auto-retry.
            if retrying:
                raise
            # Only helper-origin pre-dispatch evidence can release these claims.
            if error.kind == 'restore_provider_not_ready':
                self.defer_terminal(view, rec, epoch, claim_key)
                reserved.discard(key)
                return
            if error.kind == 'restore_pre_spawn_refused':
                self.ext.notify('Terminal resume unavailable: ' + label(str(error), 256) + '; trying the plain-shell fallback.', 'warn')
                self.attempts.put(claim_key, {'epoch': epoch, 'view': view, 'state': 'failed'})
                self.terminal_shell(view, rec, record_version, binding, epoch)
                return
            raise
        if (not result.get('resource') and not result.get('host') and
                self.record_elsewhere(view, rec, record_version, expected_attempt, result.get('refusal'), session_claim=claim_key)):
            return
        if result.get('outcome') == 'failed':
            if retrying:
                return  # retain consumed retry; no fresh-shell spawn under a resume action
            self.attempts.put(claim_key, {'epoch': epoch, 'view': view, 'state': 'failed'})
            self.terminal_shell(view, rec, record_version, binding, epoch)
            return
        if not result.get('resource'):
            return  # uncertain spawn: retain the durable claim, never replay or guess failure
        observed_attempt = {'epoch': epoch, 'source': rec['resource'], 'resource': result['resource'],
                            'state': 'observed', 'session': native['id']}
        self.attempts.put(view, dict(prior, **observed_attempt) if retrying else observed_attempt)
        updated = self.terminal_bind(view, rec, record_version, binding, result)
        if identity_record(rec):
            state = 'resumed' if result.get('outcome') == 'resumed' else 'unknown'
            self.attempts.put(view, {'epoch': epoch, 'source': rec['resource'], 'resource': result['resource'],
                                    'session': native['id'], 'state': state})
            self.attempts.put(claim_key, {'epoch': epoch, 'view': view, 'state': state, 'resource': result['resource']})
            self.menu(view, False)
            if state != 'resumed':
                self.ext.notify('Identity-only native resume unconfirmed; terminal preserved without replay.', 'warn')
            return  # no pause scope, receive grant, memberships or Unpause authority
        self.menu(view, True)
        try:
            pause = self.pause_resource(result['resource'])
        except VqroError:
            pause = {}
            self.ext.notify('Restored terminal stays default-denied; restart pause grant unavailable.', 'warn')
        state = 'resumed' if result.get('outcome') == 'resumed' else 'unknown'
        self.attempts.put(view, {'epoch': epoch, 'source': rec['resource'], 'resource': result['resource'],
                                 'session': native['id'], 'state': state, 'pause_receipt': pause.get('receipt'),
                                 'reason': 'restart' if pause.get('receipt') else 'default (restart pause not recorded)'})
        self.attempts.put(claim_key, {'epoch': epoch, 'view': view, 'state': state, 'resource': result['resource']})
        self.menu(view, True)
        if state == 'resumed':
            self.remember_restore(view, rec, updated, pause)
        else:
            self.ext.notify('Terminal resume unconfirmed; observed terminal preserved, no automatic replay.', 'warn')

    def finish_agent_binding(self, view, rec, claim, source, epoch, pause=None):
        """Adopt one presentation only; no runtime launch or gate admission."""
        claim = self.binding_snapshot(view, rec, claim)
        self.ext.publish(view, None)  # release BEFORE agents.bind synchronously publishes
        try:
            bound = self.bind_presentation(view, rec, claim, rec['resource'], self.notice_items(view))
        except VqroError as error:
            if error.kind == 'conflict':
                raise ViewSuperseded() from error
            raise
        if self.ext.epoch != epoch:
            raise VqroError('Restore epoch changed after presentation handoff; outcome unconfirmed', 'stale')
        self.cards.discard(view)
        self.menu(view, True)
        self.attempts.put(view, {'epoch': epoch, 'resource': rec['resource'],
            'source': source, 'pause_receipt': (pause or {}).get('receipt'),
            'binding_version': bound['version'],
            'session': (rec.get('session') or {}).get('id'), 'reason': 'restart', 'state': 'resumed'})

    def alias_refusal(self, view, rid, field, plan):
        reason = ('Restore alias ' + label(view, 128) + ' left unchanged: conflicting ' + field
                  + ' evidence; restored agent is ' + rid + '.')
        prior = mapping(self.attempts.get(view))
        if prior.get('epoch') != plan['epoch'] or prior.get('reason') != reason:
            self.attempts.put(view, {'epoch': plan['epoch'], 'state': 'alias_conflict', 'reason': reason})
            self.ext.notify(reason, 'warn')
        return True  # conflict is a refusal, NEVER permission to launch another runtime

    def restore_alias(self, view, rec, record_version, binding, plan):
        """Reuse this exact original agent's protected restore receipt, never just a shared session id."""
        if not restart_candidate(rec, self.ext.resources):
            return False
        self.attempts.refresh('membership')
        matches = [(rid, claim) for rid, claim in self.restored_claims().items()
                   if claim.get('source') == rec.get('resource')
                   and claim.get('session') == mapping(rec.get('session')).get('id')]
        if len(matches) != 1:
            return False  # the ordinary reserved-session card explains why this view stays put
        rid, identity = matches[0]
        canonical = self.ext.vqro.call('workspace.get', {'key': PREFIX + identity['view']})
        current = mapping((canonical or {}).get('value'))
        if self.ext.epoch != plan['epoch']:
            return True
        if current.get('resource') != rid:
            return False
        if (rec.get('runtime') and current.get('runtime') and rec['runtime'] != current['runtime']):
            return self.alias_refusal(view, rid, 'runtime', plan)
        if conflicting_account(rec, current):
            return self.alias_refusal(view, rid, 'account', plan)
        rows = self.ext.vqro.call('resource.list', {}).get('resources', [])
        resources = {row['id']: row for row in rows}
        target = resources.get(rid, {})
        if (self.ext.epoch != plan['epoch'] or not restart_candidate(rec, resources)
                or target.get('kind') != 'agent' or target.get('available') is not True
                or target.get('state') != 'live' or session(target).get('id') != identity['session']):
            return False
        prior = mapping(self.attempts.get(view))
        own_hold = self.owns_restart_card(view, binding) and prior.get('binding_version') == binding['version']
        if binding['value'].get('publication_paused') is True and not own_hold:
            reason = 'Restore alias ' + label(view, 128) + ' left unchanged: explicit publication hold; restored agent is ' + rid + '.'
            if prior.get('epoch') != plan['epoch'] or prior.get('reason') != reason:
                self.attempts.put(view, {'epoch': plan['epoch'], 'state': 'alias_held', 'reason': reason})
                self.ext.notify(reason, 'warn')
            return True
        # The alias shares the existing pause/identity receipt. It neither re-pauses nor
        # rekeys membership and cannot reserve or launch another native instance.
        claim = self.notice(view, rec, 'Binding recorded alias to restored agent ' + rid + '; no new native resume.', binding)
        attempt = {'epoch': plan['epoch'], 'source': rec['resource'], 'resource': rid,
            'session': identity['session'], 'state': 'alias_binding',
            'reason': 'Alias binding unconfirmed; no automatic replay.', 'binding_version': claim['version']}
        self.attempts.put(view, attempt)
        original = rec
        try:
            rec, claim = self.commit_binding(view, rec, record_version, claim,
                                             {'resource': rid, 'host': current.get('host')}, canonical=current)
            self.attempts.put(view, dict(attempt, binding_version=claim['version']))
            self.finish_agent_binding(view, rec, claim, original['resource'], plan['epoch'],
                                      {'receipt': identity.get('pause_receipt')})
        except ViewSuperseded:
            raise
        except VqroError as error:
            self.ext.notify('Restore alias ' + label(view, 128) + ' to ' + rid + ' unconfirmed (' + error.kind
                            + '); inspect this view; no automatic replay.', 'warn')
        return True

    def restore_view(self, view, rec, record_version, binding, plan, reserved, selected=False, retry_token=None, reopen_token=None):
            prior = self.attempts.get(view)
            reopen_claim = self.attempts.get(reopen_key(view, record_version))
            reopening = bool(selected and reopen_token and prior and prior == reopen_claim
                             and prior.get('state') == 'reopen_prepared' and prior.get('reopen_token') == reopen_token
                             and prior.get('epoch') == plan['epoch'] == self.ext.epoch
                             and prior.get('record_fingerprint') == record_fingerprint(rec))
            if (reopen_claim or mapping(prior).get('reopen_token')) and not reopening:
                return  # a changed epoch, recreated view or matching readback never replays an owner reopen
            if self.defer_original_restore(view, rec):
                reserved.add(restore_key(rec))
                return  # fresh-live original overrides a stale/missing event cache, across epochs
            prior = self.attempts.get(view)
            key = restore_key(rec)
            if mapping(prior).get('state') == 'alias_binding' and prior.get('epoch') == plan['epoch']:
                return  # uncertain presentation handoff is not replayed, including after extension restart
            if self.restore_alias(view, rec, record_version, binding, plan):
                reserved.add(key)
                return
            retrying = bool(selected and retry_token and mapping(prior).get('state') == 'retry_ready'
                            and prior.get('retry_token') == retry_token)
            if prior and prior.get('retry_token') and prior.get('state') not in ('blocked_elsewhere', 'retry_ready', 'resumed', 'unpaused'):
                return  # unknown/partial manual retry is never dispatched again, even after a new epoch
            if prior and prior.get('state') in ('blocked_elsewhere', 'retry_ready', 'retry_dispatched') and not retrying:
                reserved.add(restore_key(rec))
                if prior.get('state') != 'retry_dispatched':
                    self.render_elsewhere(view, rec)
                return
            if prior and prior.get('epoch') == plan['epoch'] and prior.get('state') != 'deferred' and not (selected and (prior.get('state') == 'settings_unknown' or retrying or reopening)):
                reserved.add(key)
                # Completion is durable before the separate identity-map write. Recover only
                # those protected facts after a crash; never dispatch another native resume.
                completed = prior.get('state') in ('resumed', 'unpaused') or prior.get('confirmed_restore') is True
                if (completed and prior.get('resource') == rec.get('resource') and prior.get('source')
                        and prior.get('session') == (rec.get('session') or {}).get('id')
                        and prior['resource'] not in self.restored_claims()):
                    rows = self.ext.vqro.call('resource.list', {'id': prior['resource']}).get('resources', [])
                    current = next((row for row in rows if row.get('id') == prior['resource']), {})
                    if current.get('kind') == 'agent' and session(current).get('id') == prior['session']:
                        self.remember_restore(view, {'resource': prior['source']}, rec,
                                              {'receipt': prior.get('pause_receipt')})
                if prior.get('state') not in ('resumed', 'unpaused', 'superseded', 'source_observed', 'source_ended'):
                    self.notice(view, rec, prior.get('reason') or 'Restore previously attempted; no automatic replay.',
                                prior.get('binding_version'))
                return
            lifecycle = self.managed_source_state(rec, plan['epoch'])
            if lifecycle != 'eligible':
                reserved.add(key)
                if lifecycle == 'deferred':
                    self.defer_agent(view, rec, plan['epoch'], prior)
                else:
                    self.settle_agent_observation(view, rec, record_version, binding, plan['epoch'], prior, lifecycle)
                return
            if session_reserved(key, reserved) and key[1]:
                claim = self.notice(view, rec, 'Session already reserved by another pane — next: Close this card', binding)
                self.attempts.put(view, {'epoch': plan['epoch'], 'binding_version': claim['version'],
                                         'reason': 'Session already reserved — next: Close this card'})
                return
            reserved.add(key)
            native = rec.get('session') or {}
            if rec.get('adopted') and not rec.get('configuration'):
                reason = 'restart settings unknown for this adopted agent'
                claim = self.notice(view, rec, reason, binding)
                self.attempts.put(view, {'epoch': plan['epoch'], 'state': 'settings_unknown',
                                         'binding_version': claim['version'], 'reason': reason})
                return
            if rec.get('account_unknown'):
                claim = self.notice(view, rec, 'Account binding unknown after a switch — next: Close this card', binding)
                self.attempts.put(view, {'epoch': plan['epoch'], 'binding_version': claim['version'],
                                         'reason': 'cannot resume: account binding unknown after a switch'})
                return
            if not native.get('id') or (rec.get('runtime') == 'pi' and not (native.get('native') or {}).get('file')):
                claim = self.notice(view, rec, 'Native session reference was not observed — next: Close this card', binding)
                self.attempts.put(view, {'epoch': plan['epoch'], 'binding_version': claim['version'],
                                         'reason': 'Native session reference missing — next: Close this card'})
                return
            command = COMMANDS.get(rec.get('runtime'))
            reason = 'restore for ' + str(rec.get('runtime')) + ' not available yet'
            claim = self.notice(view, rec, reason, binding)
            original = rec
            # The durable claim precedes even an unsupported command. Never retry
            # an uncertain native launch after extension/core disconnection.
            attempt = {'epoch': plan['epoch'], 'binding_version': claim['version'],
                       'source': rec['resource'], 'source_placement': self.source_placement(view),
                       'dispatch_phase': 'not_started', 'record_fingerprint': record_fingerprint(rec),
                       'binding_identity': self.binding_identity(claim['value']), 'record_version': record_version,
                       'prior_native_uncertain': bool(prior and prior.get('dispatch_phase') != 'not_started'
                           and prior.get('state') not in ('resumed', 'unpaused', 'deferred')),
                       'reason': 'Restore attempted; no automatic replay.'}
            if retrying:
                attempt = dict(prior, **attempt, state='retry_dispatched')
            if reopening:
                attempt = dict(prior, **attempt, state='reopen_dispatched')
            self.attempts.put(view, attempt)
            expected_attempt = self.attempts.get(view)
            try:
                self.binding_snapshot(view, rec, claim)
                if not command:
                    raise VqroError(reason, 'unsupported')
                payload = {'view': view, 'record': rec}
                if reopening:
                    payload['settings_version'] = prior['settings_version']
                # Earlier planning/claims are not end permission. A provider may
                # reconnect or withdraw readiness while presentation is prepared.
                if self.managed_source_state(rec, plan['epoch']) != 'eligible':
                    self.defer_agent(view, rec, plan['epoch'], expected_attempt, prepared=True)
                    return  # known not submitted; never reset a native UNKNOWN
                if self.ext.epoch != plan['epoch'] or self.attempts.refresh(view) != expected_attempt:
                    raise VqroError('Restore claim changed at the native submission cut.', 'stale')
                # Durable before the native call: superseded/unknown results can
                # never be reclassified as no-dispatch merely from missing fields.
                self.attempts.put(view, dict(self.attempts.get(view), dispatch_phase='dispatched'))
                expected_attempt = self.attempts.get(view)
                result = self.ext.invoke(command, payload)
                if result.get('outcome') == 'resumed' and result.get('resource'):
                    self.pending_results[view] = copy.deepcopy(result)
                self.binding_snapshot(view, rec, claim)
                if result.get('outcome') != 'resumed' or not result.get('resource'):
                    if (not reopening and not result.get('resource') and not result.get('host') and
                            self.record_elsewhere(view, rec, record_version, expected_attempt, result.get('refusal'))):
                        return
                    self.notice(view, rec, result.get('reason') or 'Native resume was not confirmed — next: Close this card', claim)
                    return
                # A new endpoint is default-denied already. Record the explicit
                # pause through the normal, revocable pause-only grant; failure
                # cannot grant admission or cause another native launch.
                rec, claim = self.commit_binding(view, rec, record_version, claim, result)
                pause = None
                try:
                    pause = self.pause_resource(result['resource'])
                except VqroError:
                    claim = self.notice(view, rec, 'paused for restart; pause could not be recorded', claim)
                    self.attempts.put(view, {'epoch': plan['epoch'], 'resource': result['resource'],
                        'source': original['resource'], 'binding_version': claim['version'],
                        'session': (rec.get('session') or {}).get('id'), 'confirmed_restore': True,
                        'reason': 'paused for restart; pause could not be recorded'})
                    self.remember_restore(view, original, rec)
                    return
                self.finish_agent_binding(view, rec, claim, original['resource'], plan['epoch'], pause)
                self.remember_restore(view, original, rec, pause)
                self.retain_canonical_records(view, rec, original['resource'])
                self.cleanup(original)
            except ViewSuperseded:
                raise
            except VqroError as error:
                message = reason if error.kind in ('not_found', 'unavailable', 'unsupported') else \
                          'Restore unconfirmed (' + error.kind + '); no automatic replay.'
                try:
                    self.notice(view, rec, message, claim)
                except VqroError:
                    # Bind may have adopted its publication before an uncertain
                    # reply. Never steal it back or replay the runtime launch.
                    self.ext.notify(message, 'warn')
            except Exception:
                # Keep the no-replay claim; don't abandon the rest of the bounded queue.
                self.notice(view, rec, 'Restore unconfirmed; no automatic replay.', claim)

    def configure(self, args):
        """Explicit owner selection only before any native restore was attempted."""
        if not self.ext.owner() or (self.ext.caller() or {}).get('principal') != self.ext.owner():
            raise VqroError('Only the human workspace owner can choose restart settings.', 'not_authorized')
        with self.lock:
            view = args.get('view')
            saved = self.ext.vqro.call('workspace.get', {'key': PREFIX + str(view)})
            rec = copy.deepcopy((saved or {}).get('value'))
            prior = self.attempts.get(view) or {}
            if not isinstance(rec, dict) or not rec.get('adopted') \
                    or prior.get('epoch') != self.ext.epoch or prior.get('state') != 'settings_unknown':
                raise VqroError('No unattempted adopted agent needs restart settings.', 'unavailable')
            binding = self.binding_snapshot(view, rec, prior.get('binding_version'))
            settings = self.ext.vqro.call('workspace.get', {'key': SETTINGS.get(rec.get('runtime'))})
            rows = mapping((settings or {}).get('value')).get('runtimes')
            matches = [row for row in rows if isinstance(row, dict) and row.get('name') == args.get('configuration')] if isinstance(rows, list) else []
            if len(matches) != 1 or not isinstance(args.get('configuration'), str):
                raise VqroError('Choose an available runtime configuration.', 'invalid')
            rec['configuration'] = args['configuration']
            self.ext.entries[PREFIX + view] = saved
            put_record(self.ext, view, rec)
            reserved = {restore_key(row)
                        for other in agent_restore_views(self.ext) if other != view
                        and isinstance((row := self.ext.value(PREFIX + other)), dict)
                        and ((self.ext.resources.get(row.get('resource')) or {}).get('state') == 'live'
                             or (self.attempts.get(other) or {}).get('epoch') == self.ext.epoch)}
            plan = {'epoch': self.ext.epoch}
            try:
                self.restore_view(view, rec, self.ext.version(PREFIX + view), binding, plan, reserved, selected=True)
            except ViewSuperseded:
                self.superseded(view, rec, self.ext.epoch, self.pending_results.get(view))
            finally:
                self.pending_results.pop(view, None)
            self.rekey_memberships()
            return {'state': (self.attempts.get(view) or {}).get('state', 'unconfirmed')}

    def cleanup(self, rec):
        host = self.ext.resources.get(rec.get('host'), {})
        if host.get('kind') == 'terminal' and host.get('state') == 'finished' \
                and (host.get('exit') or {}).get('reason') in RESTART_REASONS:
            self.ext.vqro.call('resource.forget', {'resource': host['id']})

    def conflict_ended(self, rid, marker, cut):
        rows = {row['id']: row for row in cut['resources'] if isinstance(row, dict) and isinstance(row.get('id'), str)}
        captured = mapping(mapping(marker.get('targets')).get(rid))
        identity = mapping(captured.get('identity'))
        row = rows.get(rid)
        if identity.get('kind') not in ('agent', 'terminal'):
            return False
        if row is not None:
            if (row.get('kind') != identity.get('kind') or row.get('provider') != identity.get('provider')
                    or any(key in identity and row.get(key) != identity[key] for key in ('instance', 'incarnation', 'backend_ref'))):
                return False
            epoch = identity.get('epoch')
            if epoch is not None and facts(row).get('epoch') not in (None, epoch):
                return False
            native_ended = (row.get('kind') == 'agent' and facts(row).get('lifecycle') == 'ended'
                            and session(row).get('id') == marker['refusal']['session'])
            if native_ended:
                return True
            if row.get('kind') == 'terminal':
                return terminal_end(row)
        # A finished/missing endpoint or bridge is not native end. Only an explicitly
        # owning, qualified host incarnation may substitute its own positive end.
        host = rows.get(captured.get('host'), {})
        bound = mapping(captured.get('host_identity'))
        return (identity.get('kind') == 'agent' and captured.get('owns_lifecycle') is True and bool(bound)
                and all(host.get(key) == value for key, value in bound.items()) and terminal_end(host))

    def retry_cut(self, view, marker):
        cut = self.elsewhere_snapshot()
        saved = mapping(cut['entries'].get(PREFIX + view))
        rec = mapping(saved.get('value'))
        if identity_record(rec):
            raise VqroError('identity-only observers have no inbox/Unpause authority', 'unsupported')
        if (marker.get('state') not in ('blocked_elsewhere', 'retry_ready')
                or not refusal_matches(marker.get('refusal'), rec)
                or saved.get('version') != marker.get('record_version')
                or record_fingerprint(rec) != marker.get('record_fingerprint') or identity_record(rec)):
            raise VqroError('Known pre-dispatch refusal or restore record changed; no retry', 'stale')
        # Custody grows BEFORE any end-check failure, including finished/unknown writers.
        self.remember_writers(view, rec, marker, cut)
        if marker.get('conflict_overflow'):
            raise VqroError('Conflict inventory overflowed; no end proof or retry can be inferred', 'unavailable')
        if not all(self.conflict_ended(rid, marker, cut) for rid in marker['targets']):
            raise VqroError('Every observed writer needs positive native end proof; accepted Stop, missing and unavailable are not enough', 'unavailable')
        binding = self.binding_snapshot(view, rec)
        current = self.ext.vqro.call('workspace.get', {'key': PREFIX + view})
        actual = self.attempts.refresh(view)
        if (self.ext.epoch != cut['epoch'] or current != saved or actual != marker
                or self.attempts.get(view) != marker or self.ext.version(PREFIX + view) > saved.get('version', 0)):
            raise VqroError('Retry proof cut changed; nothing dispatched', 'stale')
        return cut, saved, rec, binding

    def retry_elsewhere(self, args, view):
        with self.lock:
            if self.running:
                raise VqroError('A restore pass is still running; nothing retried', 'unavailable')
            if not self.coordination_ready():
                raise VqroError('Coordination is not ready; no native retry dispatched', 'unavailable')
            marker = mapping(self.attempts.refresh(view))
            cut, saved, rec, binding = self.retry_cut(view, marker)
            session_claim = marker.get('session_claim')
            child = None
            if session_claim:
                child = mapping(self.attempts.refresh(session_claim))
                if (child.get('state') not in ('blocked_elsewhere', 'retry_ready')
                        or child.get('refusal_token') != marker.get('refusal_token')):
                    raise VqroError('Protected native session claim changed; no retry', 'stale')
            if self.attempts.refresh(view) != marker or self.ext.epoch != cut['epoch']:
                raise VqroError('Retry preparation claim changed; nothing dispatched', 'stale')
            epoch = cut['epoch']
            token = uuid.uuid4().hex
            ready = dict(marker, epoch=epoch, state='retry_ready', retry_token=token)
            values = {view: ready}
            if session_claim:
                values[session_claim] = dict(child, epoch=cut['epoch'], state='retry_ready', retry_token=token)
            self.attempts.put_many(values)  # metadata only; an unknown ACK stops BEFORE native dispatch
            if self.ext.epoch != epoch:
                raise VqroError('Core epoch changed during retry preparation; nothing dispatched', 'stale')
            # A second fresh cut validates the metadata ACK window too. No blind resume.
            cut, saved, rec, binding = self.retry_cut(view, ready)
            if cut['epoch'] != epoch:
                raise VqroError('Retry proof crossed a core epoch; nothing dispatched', 'stale')
            if session_claim and self.attempts.refresh(session_claim) != values[session_claim]:
                raise VqroError('Session reservation changed before retry; nothing dispatched', 'stale')
            if self.attempts.refresh(view) != ready or self.ext.epoch != cut['epoch']:
                raise VqroError('Retry claim/epoch changed; nothing dispatched', 'stale')
            plan = {'epoch': cut['epoch'], 'views': [view], 'sources': {view: rec['resource']}}
            if is_tier1(rec):
                require_tier1_restore_platform()
                self.restore_terminal(view, rec, saved['version'], binding, plan, set(), self.terminal_inventory(),
                                      selected=True, retry_token=token)
            else:
                self.restore_view(view, rec, saved['version'], binding, plan, set(), selected=True, retry_token=token)
            actual = mapping(self.attempts.refresh(view))
            if (self.ext.epoch != cut['epoch'] or actual.get('state') != 'resumed' or not actual.get('resource')):
                return {'state': actual.get('state', 'unknown'), 'reason': 'Native resume not confirmed; nothing unpaused, no automatic retry'}
            self.rekey_memberships()
            return self.unpause_restored(args)  # the SAME explicit human action, existing admission fences

    def pane_gate_open(self, rid, epoch):
        """A fresh single-truth observation, not a lease or an atomic UI guard."""
        preview = mapping(self.ext.invoke('coord.scope', {'action': 'inspect', 'scope': 'agent:' + rid}))
        control = mapping(preview.get('expect')).get('control_epoch')
        return (self.ext.epoch == epoch and isinstance(epoch, str) and isinstance(control, str)
                and control.startswith(epoch + ':owner:') and len(control) > len(epoch + ':owner:')
                and preview.get('targets') == [rid]
                and mapping(mapping(preview.get('gates')).get(rid)).get('open') is True)

    def pane_hold_cut(self, view, rid, custody):
        """The original request, not a refreshed owner cache, owns any recovery."""
        cut = self.elsewhere_snapshot()
        row = mapping(cut['entries'].get('view/' + view))
        value = mapping(row.get('value'))
        saved = mapping(cut['entries'].get(PREFIX + view))
        owner = mapping(cut['entries'].get('doc/principals/owner'))
        caller = mapping(self.ext.caller())
        epoch, principal, version, initiator = custody
        if (cut['epoch'] != epoch or owner.get('value') != principal or owner.get('version') != version
                or caller.get('principal') != principal or caller.get('initiator') != initiator or initiator != principal
                or value.get('owner') != 'agents' or value.get('kind') != 'panel'
                or value.get('resource') != rid or mapping(saved.get('value')).get('resource') != rid):
            raise VqroError('Pane binding or original owner changed; paused refresh unconfirmed; inspect, do not replay', 'conflict')
        return cut, row, value, saved, owner

    def rehold_pane(self, view, rid, marker, custody):
        """Compensate once and recover the publisher, even if the binding stayed paused."""
        cut, row, value, saved, owner = self.pane_hold_cut(view, rid, custody)
        if value.get('publication_paused') is not True:
            result = self.ext.invoke('agents.bind', {'view': view, 'resource': None, 'expect': row['version'],
                'preconditions': [{'key': PREFIX + view, 'expect': saved['version']},
                                  {'key': 'doc/principals/owner', 'expect': owner['version']}]})
            # UI provenance only. Never re-epoch/reclassify a historical native receipt.
            if self.attempts.refresh(view) == marker:
                retained = dict(marker, presentation_hold={'binding_version': result.get('version'),
                    'resource': rid, 'core_epoch': cut['epoch'], 'reason': 'pane handback did not complete'})
                try:
                    self.attempts.put(view, retained)
                except VqroError:
                    self.ext.notify('Pane is paused; retained UI-version evidence unconfirmed. Do not replay.', 'warn')
        # A true persisted flag does not mean our relinquished live card survived.
        _, _, current, _, _ = self.pane_hold_cut(view, rid, custody)
        if current.get('publication_paused') is not True:
            raise VqroError('Pane is live again; paused refresh unconfirmed; inspect, do not replay', 'conflict')
        self.ext.publish(view, {'kind': 'panel', 'title': current.get('title') or 'Agent',
            'items': [{'type': 'text', 'text': 'Paused', 'style': 'warn'},
                      *copy.deepcopy(current.get('agent_notice') or []),
                      {'text': 'Unpause', 'command': 'agent-restore.unpause', 'args': {'view': view}}],
            'data': {'paused': True, 'reason': 'pane handback did not complete'}})
        self.cards.add(view)
        return {'state': 'paused', 'view': view, 'resource': rid, 'native_dispatch': False, 'gate_changed': False}

    def release_live_pane_hold(self, view, marker):
        """Owner UI handback with a post-check/compensation, deliberately not atomic."""
        if marker.get('confirmed_restore') is not True:
            return None
        cut = self.elsewhere_snapshot()
        saved = mapping(cut['entries'].get(PREFIX + view))
        record = mapping(saved.get('value'))
        row = mapping(cut['entries'].get('view/' + view))
        value = mapping(row.get('value'))
        if is_tier1(record) or value.get('publication_paused') is not True:
            return None  # Existing managed-terminal/ordinary Unpause behavior is separate.
        rid = record.get('resource')
        historical_hold = marker.get('epoch') != cut['epoch']
        try:
            opened = isinstance(rid, str) and bool(rid) and self.pane_gate_open(rid, cut['epoch'])
        except VqroError:
            if not historical_hold:
                return None
            raise
        if not opened and not historical_hold:
            return None  # Confirmed current-pass restart Unpause keeps its existing admission policy.
        owner = mapping(cut['entries'].get('doc/principals/owner'))
        caller = mapping(self.ext.caller())
        native_resource = next((resource for resource in cut['resources'] if resource.get('id') == rid), {})
        observed = session(native_resource)
        recorded = mapping(record.get('session'))
        native_file = mapping(observed.get('native')).get('file')
        native_epoch = facts(native_resource).get('epoch')
        ui_hold = mapping(marker.get('presentation_hold'))
        captured = (ui_hold.get('binding_version') if ui_hold.get('resource') == rid else marker.get('binding_version'))
        if (not opened or owner.get('value') != self.ext.owner()
                or caller.get('principal') != owner.get('value') or caller.get('initiator') != owner.get('value')
                or identity_record(record) or record.get('pause_reason') != 'restart' or record.get('account_unknown')
                or marker.get('state') not in (None, 'resumed', 'unpaused')
                or marker.get('resource') != rid or marker.get('session') != recorded.get('id')
                or value.get('kind') != 'panel' or value.get('owner') != 'agents' or value.get('resource') != rid
                or type(captured) is not int or captured != row.get('version')
                or native_resource.get('kind') != 'agent' or native_resource.get('state') != 'live'
                or native_resource.get('available') is not True or native_resource.get('stale') is not False
                or facts(native_resource).get('lifecycle') != 'live'
                or not isinstance(native_epoch, str) or not native_epoch
                or not isinstance(observed.get('id'), str) or not observed['id'] or observed['id'] != recorded.get('id')
                or not isinstance(native_file, str) or not native_file
                or native_file != mapping(recorded.get('native')).get('file')
                or self.ext.epoch != cut['epoch'] or self.attempts.refresh(view) != marker):
            raise VqroError('Current live identity, owner, pane hold or OPEN gate is not proven; nothing released', 'unavailable')
        custody = (cut['epoch'], caller['principal'], owner['version'], caller['initiator'])
        if view in self.cards:
            self.ext.publish(view, None)  # Relinquish our card before the agent publisher can acquire it.
        release_error = None
        try:
            self.ext.invoke('agents.bind', {'view': view, 'resource': rid, 'expect': row['version'],
                'notice_items': copy.deepcopy(value.get('agent_notice') or []),
                'preconditions': [{'key': PREFIX + view, 'expect': saved['version']},
                                  {'key': 'doc/principals/owner', 'expect': owner['version']}]})
        except VqroError as error:
            release_error = error
        try:
            still_open = self.pane_gate_open(rid, cut['epoch'])
        except VqroError:
            still_open = False
        if not still_open or release_error is not None:
            try:
                recovered = self.rehold_pane(view, rid, marker, custody)
            except VqroError as error:
                raise VqroError('Pane release may have applied; paused refresh unconfirmed. Inspect the pane; do not replay.',
                    error.kind, data={'view': view, 'resource': rid, 'pane_release': 'possibly_applied',
                                 'paused_refresh': 'unconfirmed', 'native_dispatch': False, 'gate_changed': False}) from error
            if release_error is not None and still_open:
                raise release_error  # Preserve a refused handback after recovering its card; never replay release.
            if release_error is not None:
                recovered['release_error'] = release_error.kind
            return recovered
        self.cards.discard(view)
        self.menu(view, False)
        return {'state': 'pane_hold_released', 'view': view, 'resource': rid,
                'native_dispatch': False, 'gate_changed': False}

    def unpause(self, args):
        if not self.ext.owner() or mapping(self.ext.caller()).get('principal') != self.ext.owner():
            raise VqroError('Only the human workspace owner can unpause a restored agent — next: Ask the workspace owner', 'not_authorized')
        view = args.get('view') or mapping(args.get('context')).get('view')
        marker = mapping(self.attempts.refresh(str(view)))
        with self.lock:
            handback = self.release_live_pane_hold(str(view), marker)
            if handback is not None:
                return handback
        if marker.get('state') in ('blocked_elsewhere', 'retry_ready'):
            with self.lock:
                if self.running or not self.coordination_ready():
                    raise VqroError('Restore/coordination is not ready; nothing admitted — next: Close this card', 'unavailable')
                result = self.existing_original(str(view), marker, args)
                if result is not None:
                    return result
            return self.retry_elsewhere(args, str(view))
        if marker.get('state') == 'retry_dispatched':
            raise VqroError('Native retry outcome is unconfirmed; nothing replayed — next: Close this card', 'unavailable')
        return self.unpause_restored(args)

    def unpause_restored(self, args):
        owner = self.ext.owner()
        if not owner or (self.ext.caller() or {}).get('principal') != owner:
            raise VqroError('Only the human workspace owner can unpause a restored agent — next: Ask the workspace owner', 'not_authorized')
        view = args.get('view') or (args.get('context') or {}).get('view')
        saved = self.ext.vqro.call('workspace.get', {'key': PREFIX + str(view)})
        record = (saved or {}).get('value')
        if identity_record(record):
            raise VqroError('identity-only observers have no inbox/Unpause authority — next: Close this card', 'unsupported')
        attempt = self.attempts.get(str(view)) or {}
        if not isinstance(record, dict) or attempt.get('epoch') != self.ext.epoch \
                or attempt.get('state') == 'superseded' or attempt.get('resource') != record.get('resource'):
            raise VqroError(self.recovery_refusal(mapping(record), 'No confirmed restored runtime is available'), 'unavailable')
        if is_tier1(record):
            require_tier1_restore_platform()
        if is_tier1(record) and attempt.get('state') not in ('resumed', 'unpaused'):
            raise VqroError(self.recovery_refusal(record, 'Native terminal resume was not confirmed'), 'unavailable')
        if record.get('account_unknown'):
            raise VqroError(self.recovery_refusal(record, 'Cannot unpause: account binding unknown after a switch'), 'unavailable')
        rid = record['resource']
        try:
            binding = self.binding_snapshot(view, record)
            if binding['value'].get('resource') != rid:
                raise ViewSuperseded()
        except ViewSuperseded as error:
            raise VqroError(self.recovery_refusal(record, 'Restored view binding changed; nothing unpaused'), 'conflict') from error
        rows = self.ext.vqro.call('resource.list', {'id': rid}).get('resources', [])
        resource = next((row for row in rows if row.get('id') == rid), {})
        observed = terminal_session(self.ext, resource, fresh=True) if is_tier1(record) else session(resource)
        if resource.get('kind') != ('terminal' if is_tier1(record) else 'agent') or resource.get('state') != 'live' or not resource.get('available') \
                or observed.get('id') != (record.get('session') or {}).get('id'):
            raise VqroError(self.recovery_refusal(record, 'Restored agent is unavailable or its session changed'), 'unavailable')
        claims = self.restored_claims()
        root = claims.get(rid) or {'view': view, 'source': attempt.get('source'),
                                  'pause_receipt': attempt.get('pause_receipt'), 'session': attempt.get('session')}
        current = self.ext.vqro.call('workspace.get', {'key': MEMBERS + rid})
        marker = mapping(mapping((current or {}).get('value')).get('rekey'))
        linked = root.get('linked') and marker.get('source') == root.get('source') and marker.get('by') == RESTORE_PRINCIPAL
        scope = ('team:' if linked else 'agent:') + rid
        try:
            preview = self.ext.invoke('coord.scope', {'action': 'inspect', 'scope': scope})
        except VqroError:
            if not linked:
                raise
            scope = 'agent:' + rid
            preview = self.ext.invoke('coord.scope', {'action': 'inspect', 'scope': scope})
        if not isinstance(preview.get('gates'), dict):
            raise VqroError(self.recovery_refusal(record, 'Coordination pause provenance unavailable; nothing unpaused'), 'unavailable')
        selected, skipped, captures = [], [], {}
        for target in preview.get('targets', [rid]):
            claim = root if target == rid else claims.get(target)
            gate = preview['gates'].get(target) or {}
            why = None
            if not claim:
                why = 'not confirmed restored by this pass'
            elif gate.get('open'):
                why = 'already open'
            elif gate.get('receipt'):
                if (gate.get('receipt') != claim.get('pause_receipt') or gate.get('reason') != 'restart'
                        or gate.get('principal') != RESTORE_PRINCIPAL):
                    why = 'later pause: ' + str(gate.get('reason') or 'unspecified')
            elif gate.get('reason') != 'default_closed':
                why = 'pause provenance unknown'
            if not why:
                target_view = claim['view']
                target_record = record if target == rid else mapping((self.ext.vqro.call('workspace.get', {'key': PREFIX + target_view}) or {}).get('value'))
                try:
                    target_binding = binding if target == rid else self.binding_snapshot(target_view, target_record)
                    if target_record.get('resource') != target or target_binding['value'].get('resource') != target:
                        raise ViewSuperseded()
                    prior_binding = (self.attempts.get(target_view) or {}).get('binding_version')
                    if target_binding['value'].get('publication_paused') and prior_binding != target_binding['version']:
                        raise ViewSuperseded()
                    if target_record.get('account_unknown'):
                        why = 'account binding unknown'
                    target_rows = self.ext.vqro.call('resource.list', {'id': target}).get('resources', [])
                    target_resource = next((row for row in target_rows if row.get('id') == target), {})
                    expected_session = claim.get('session')
                    target_session = terminal_session(self.ext, target_resource, fresh=True) if is_tier1(target_record) else session(target_resource)
                    if not expected_session or target_session.get('id') != expected_session \
                            or (target_record.get('session') or {}).get('id') != expected_session:
                        why = 'session changed or unavailable'
                    if not why and is_tier1(target_record):
                        self.grant_terminal_receive(target_record)
                    if not why:
                        captures[target] = (target_view, target_record, target_binding)
                except VqroError as error:
                    why = 'receive grant unconfirmed (' + error.kind + ')'
                except ViewSuperseded:
                    why = 'view binding changed or publication suspended'
            if why:
                skipped.append({'agent': target, 'state': 'skipped', 'reason': label(why, 128)})
            else:
                selected.append(target)
        result = {'state': 'accepted', 'targets': [], 'selected': 0}
        if selected:
            result = self.ext.invoke('coord.scope', {'action': 'resume', 'scope': scope, 'only': selected,
                'available_only': True, 'expect': preview['expect'], 'op': self.scope_operation('unpause')})
            if result.get('state') != 'accepted':
                raise VqroError(self.recovery_refusal(record, 'Unpause was not confirmed; nothing replayed'), 'unavailable')
        accepted = list(result.get('targets') or [])
        cursor = result.get('next')
        while cursor:
            page = self.ext.invoke('coord.scope', {'action': 'result', 'receipt': result['receipt'], 'page': cursor})
            accepted.extend(page.get('targets') or [])
            cursor = page.get('next')
        outcomes = {row['agent']: row for row in skipped}
        for target in selected:
            if target not in accepted:
                outcomes[target] = {'agent': target, 'state': 'skipped', 'reason': 'unavailable at gate mutation'}
                continue
            target_view, target_record, target_binding = captures[target]
            target_attempt = self.attempts.get(target_view) or {}
            self.attempts.put(target_view, dict(target_attempt, state='unpaused'))
            self.finish_unpause(target_view, target_record, target_binding)
            outcomes[target] = {'agent': target, 'state': 'unpaused'}
        # Unlinked/failed reports remain in the old forest; expose their hold reason rather than hiding them.
        if root.get('source'):
            try:
                old = self.ext.invoke('coord.scope', {'action': 'inspect', 'scope': 'team:' + root['source']})
                old_targets = set(old.get('targets') or []) - {root['source']}
            except VqroError:
                old_targets = set()
            known_sources = {claim['source']: (target, claim) for target, claim in claims.items()}
            plan = self.attempts.get('pass') or {}
            for target_view, source in (plan.get('sources') or {}).items():
                if source not in old_targets:
                    continue
                target, claim = known_sources.get(source, (source, {}))
                if target in outcomes:
                    continue
                previous = self.attempts.get(target_view) or {}
                why = claim.get('reason') or ('reporting path not linked to this restored subtree' if claim.get('linked')
                                               else previous.get('reason') or 'not restored yet')
                outcomes[target] = {'agent': target, 'state': 'skipped', 'reason': label(why, 128)}
        result['members'] = list(outcomes.values())[:MAX_RECORDS]
        message = 'Unpaused ' + str(len(accepted)) + ' restored agent(s); ' + str(len(outcomes) - len(accepted)) + ' skipped.'
        reasons = [row['agent'] + ': ' + row['reason'] for row in outcomes.values() if row.get('reason')]
        if reasons:
            message += ' ' + '; '.join(reasons[:4])
        self.ext.notify(label(message, 512), 'ok' if accepted else 'warn')
        return result

    def grant_terminal_receive(self, record):
        """Only the explicit owner Unpause lends this exact endpoint receive, never the observer."""
        rid = record['resource']
        grant_id = 'tier1-' + rid
        value = {'who': record['principal'], 'on': 'agent:' + rid, 'can': ['receive']}
        grant = self.ext.vqro.call('workspace.get', {'key': 'doc/agents/grants/' + grant_id})
        if grant is not None:
            if grant.get('value') != value:
                raise VqroError('Existing receive grant changed; not overwritten.', 'conflict')
            return
        self.ext.invoke('coord.grants', {'id': grant_id, 'expect': 0,
            'op': self.scope_operation('receive'), 'value': value})

    def finish_unpause(self, view, record, binding):
        try:
            self.binding_snapshot(view, record, binding['version'])
            if view in self.cards:
                self.ext.publish(view, None)
            if is_tier1(record):
                self.menu(view, False)
                return
            try:
                self.ext.invoke('agents.bind', {'view': view, 'resource': record['resource'],
                                               'expect': binding['version'], 'notice_items': []})
            except VqroError as error:
                if error.kind == 'conflict':
                    raise ViewSuperseded() from error
                raise
            self.cards.discard(view)
            self.menu(view, False)
        except ViewSuperseded:
            self.superseded(view, record, self.ext.epoch)
            self.ext.notify('Unpause accepted for the previous agent; the current pane was preserved.', 'warn')
        except VqroError:
            self.ext.notify('Unpause accepted; pane refresh unconfirmed. Do not replay the command.', 'warn')

    def close(self, args):
        view = args.get('view')
        if view not in self.cards:
            raise VqroError('Not a paused restart card', 'invalid')
        return self.ext.invoke('panes.close', dict(args, keep=True))


def main():
    ext = Extension('agent-restore', event_types=['entries', 'resource', 'resource.removed', 'provider', 'view.content', 'command'],
                    view_content={'names': [PASS_VIEW, 'agent-restore.details'], 'prefixes': ['agent-restore.reopen.']})
    policy = Restore(ext, Attempts(ext))
    ext.contribute({'view/agent-restore.details': {'kind': 'panel', 'title': 'Recovery details',
                    'items': [{'type': 'text', 'text': 'Recovery details are loading.'}]}}, exclusive=False)
    for name, title, handler in [('reopen', 'Reopen saved Pi session…', policy.reopen),
                                  ('reopen.confirm', 'Confirm reopening saved Pi session', policy.reopen_confirm),
                                  ('reopen.cancel', 'Cancel reopening saved Pi session', policy.reopen_cancel),
                                  ('unpause', 'Unpause agent', policy.unpause),
                                  ('configure', 'Choose adopted agent restart settings', policy.configure),
                                  ('elsewhere', 'Switch to or ask to stop a conflicting writer', policy.elsewhere_action),
                                  ('restart_paused', 'Restart this paused saved Pi as owner…', policy.restart_paused),
                                  ('details', 'Show saved recovery details', policy.details),
                                  ('close', 'Close paused agent', policy.close)]:
        ext.command('agent-restore.' + name, title)(handler)
    ext.on_event(policy.reconcile)
    policy.reconcile()
    ext.run()


if __name__ == '__main__':
    main()
