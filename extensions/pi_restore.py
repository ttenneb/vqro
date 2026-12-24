"""Reboot-only native resume; deliberately separate from protected account cutover."""
import uuid
import threading

_launch_lock = threading.Lock()
_attempted = set()

from account_credentials import snapshot, selection_problem, environment, runtime_environment, provider_argv, require_fresh
from agent_launch import launch
from vqro_ext import VqroError


def resume_account(ext, record):
    """Validate public binding references only; no credential read or launch setup."""
    binding = record.get('account')
    if binding is None:
        return None
    accounts, revision = snapshot(ext)
    account = next((r for r in accounts if r['id'] == binding.get('account')), None)
    if revision != binding.get('revision') or account is None or account['runtime'] != 'pi' or selection_problem(account):
        raise VqroError('recorded account binding unavailable or changed', 'stale')
    ref = {k: account[k] for k in ('native_provider', 'login_ref', 'secret_ref', 'host') if k in account}
    if ref != binding.get('ref'):
        raise VqroError('recorded credential reference changed', 'stale')
    return account


def native_resume_argv(argv, model, provider):
    """Replace known native intent as bounded literal argv, not public shorthand."""
    from agent_launch import valid_argv
    if not valid_argv(argv):
        raise VqroError('recorded Pi runtime argv is not bounded literal argv', 'invalid')
    replace = {flag for flag, key in (('model', 'id'), ('thinking', 'effort')) if key in model}
    replace_provider = provider is not None and any(arg == '--provider' or arg.startswith('--provider=') for arg in argv[1:])
    if replace_provider:
        if not isinstance(provider, str) or not provider or not provider.isprintable() or len(provider.encode('utf-8')) > 128:
            raise VqroError('observed native provider is not a bounded literal', 'invalid')
        replace.add('provider')
    if replace and '--' in argv:
        raise VqroError('recorded Pi argv ends option parsing; cannot apply native intent safely', 'invalid')
    result, index = [argv[0]], 1
    while index < len(argv):
        arg = argv[index]
        flag = next((name for name in replace if arg == '--'+name or arg.startswith('--'+name+'=')), None)
        if flag is None:
            result.append(arg)
        elif arg == '--'+flag:
            if index+1 >= len(argv) or argv[index+1].startswith('-'):
                raise VqroError('recorded Pi --'+flag+' has no literal value', 'invalid')
            index += 1
        index += 1
    if replace_provider:
        result += ['--provider', provider]
    if not valid_argv(result):
        raise VqroError('native Pi intent exceeds literal argv bounds', 'invalid')
    return result


def resume_parameters(ext, record, *, observed_model=None, settings_version=None, testing_observation=None):
    """Read-only native resume construction, shared by reboot restore and confirmed restart."""
    from pi import SETTINGS, DEFAULTS, EXTENSIONS, runtimes, default_bridge
    from pi_testing import rpc_testing_launch, testing_enabled, without_testing
    entry = ext.vqro.call('workspace.get', {'key': SETTINGS})
    if settings_version is not None and (type(settings_version) is not int or settings_version <= 0
            or not entry or entry.get('version') != settings_version):
        raise VqroError('confirmed Pi settings changed; nothing launched', 'stale')
    options = runtimes(entry['value'] if entry else DEFAULTS)
    runtime = next((r for r in options if r['name'] == record.get('configuration')), None)
    if runtime is None:
        raise VqroError('recorded Pi configuration unavailable', 'unavailable')
    require_fresh('pi', runtime['argv'])
    account = resume_account(ext, record)
    with ext.cache_lock:
        backend = dict(ext.providers.get(record['provider']) or {})
    spawn = (backend.get('capabilities') or {}).get('terminal.spawn')
    if backend.get('connected') is not True or not isinstance(spawn, dict) or spawn.get('env') is False:
        raise VqroError('recorded backend cannot spawn required bridge environment', 'unavailable')
    session = record['session']
    from agent_restore import model_observation
    model = model_observation(observed_model if observed_model is not None else
                              record.get('model') or session.get('model'))
    # Each positively known native field is saved intent, not authentication or
    # a public model shorthand. Missing effort never disables a known provider.
    # The selected account/reference above still controls account-bound routing.
    current_provider = account.get('provider') if account else (model.get('native') or {}).get('provider')
    native_argv = native_resume_argv(runtime['argv'], model, current_provider)
    routed_argv = provider_argv(native_argv, account)
    argv = [*routed_argv, '--session', session['native']['file']]
    if isinstance(model.get('id'), str):
        selector = model['id']
        native_provider = (model.get('native') or {}).get('provider')
        explicit_provider = any(arg == '--provider' or arg.startswith('--provider=') for arg in routed_argv[1:])
        if account is None and not explicit_provider and isinstance(native_provider, str) and native_provider:
            selector = native_provider + '/' + selector
        argv += ['--model', selector]
    if isinstance(model.get('effort'), str):
        argv += ['--thinking', model['effort']]
    env = environment(account, runtime_environment('pi', runtime))
    env['VQRO_PRINCIPAL'] = record['principal']
    launcher = runtime.get('bridge_argv', default_bridge())
    testing = []
    # Global OFF wins without rewriting the saved selection. While ON, only
    # this exact agent's recorded selection can enable optional hooks.
    enabled = testing_enabled(ext)
    if testing_observation is not None:
        testing_observation['enabled'] = enabled  # call-local report evidence, never native/persisted state
    if enabled and record.get('testing_enabled') is True:
        testing, env = rpc_testing_launch(ext, EXTENSIONS, launcher, default_bridge(), env)
    else:
        env = without_testing(env)
    return {'bridge': True, 'provider': record['provider'], 'name': 'pi-restore-' + uuid.uuid4().hex[:12],
            'cwd': record['cwd'], 'env': env,
            'argv': [*launcher, *testing, '--', *argv]}


def restore(pi, args):
    ext = pi.ext
    try:
        if not isinstance(args, dict) or set(args) not in ({'view', 'record'}, {'view', 'record', 'settings_version'}):
            raise VqroError('restore requires view, durable record and optional settings version', 'invalid')
        if 'settings_version' in args and (type(args['settings_version']) is not int or args['settings_version'] <= 0):
            raise VqroError('confirmed Pi settings version must be a positive integer', 'invalid')
        view, record = args['view'], args['record']
        if not isinstance(view, str) or not view or '/' in view:
            raise VqroError('invalid restore view', 'invalid')
        saved = ext.vqro.call('workspace.get', {'key': 'doc/agent-restore/views/' + view})
        if not saved or saved['value'] != record or record.get('runtime') != 'pi':
            raise VqroError('durable Pi restore record changed', 'stale')
        if record.get('account_unknown'):
            raise VqroError('cannot resume: account binding unknown after a switch', 'unavailable')
        session = record.get('session') or {}
        native_file = (session.get('native') or {}).get('file')
        if not all(isinstance(value, str) and value and '\0' not in value for value in
                   (session.get('id'), native_file, record.get('principal'), record.get('cwd'), record.get('provider'))):
            raise VqroError('native session file, identity, backend and cwd are required', 'invalid')
        rows = ext.vqro.call('resource.list', {}).get('resources', [])
        from agent_restore import elsewhere_refusal
        refusal = elsewhere_refusal(record, rows)
        if refusal:
            with _launch_lock:
                if session['id'] in _attempted:
                    raise VqroError('native session restore already attempted; inspect outcome, never replay', 'conflict')
            return {'outcome': 'could_not_resume', 'reason': 'Native session is running elsewhere; restore refused.',
                    'refusal': refusal}
        original_ids = {record.get('resource'), record.get('host')} - {None}
        for row in rows:
            facts = row.get('data', {}).get('agent', {})
            # Availability means fresh facts, including freshly observed exit facts.
            # Proven end wins; unknown/disconnected execution still blocks restore.
            may_be_live = row.get('state') != 'finished' and facts.get('lifecycle') != 'ended'
            same_session = (facts.get('session') or {}).get('id') == session['id']
            if may_be_live and (same_session or row.get('id') in original_ids):
                raise VqroError('native session may still be running elsewhere; restore refused', 'conflict')
        testing_observation = {}
        params = resume_parameters(ext, record, testing_observation=testing_observation,
                                   **({'settings_version': args['settings_version']}
                                                  if 'settings_version' in args else {}))
        if 'settings_version' in args:
            current = ext.vqro.call('workspace.get', {'key': 'doc/settings/pi'})
            if not current or current.get('version') != args['settings_version']:
                raise VqroError('confirmed Pi settings changed before launch; nothing launched', 'stale')
        # Parameters are already frozen from the confirmed version; no later
        # runtime-name lookup can replace its argv/bridge/profile/environment.
        # Fence concurrent commands and uncertain spawn replies for this extension life.
        # The generic pass also keeps the durable runtime:session reservation.
        with _launch_lock:
            if session['id'] in _attempted:
                raise VqroError('native session restore already attempted; inspect outcome, never replay', 'conflict')
            _attempted.add(session['id'])
        # New endpoint has no coordination permit. Never resume its scope or admit input.
        from pi_testing import final_testing_check
        answer = launch(ext, params, brand='Pi restore', initialize_route=pi.initialize_request_route,
                        show_agent=lambda _: {}, show_terminal=lambda _: {}, expected_agents=1,
                        before_spawn=lambda: final_testing_check(ext, '--testing-plugin' in params['argv']))
        host, agent = answer.get('host'), answer.get('agent')
        if not agent:
            return {'outcome': 'could_not_resume', 'host': host, 'reason': 'native endpoint startup unconfirmed; do not retry'}
        observed = ext.vqro.call('resource.list', {'id': agent}).get('resources', [])
        actual = next((r for r in observed if r.get('id') == agent), {})
        actual_session = actual.get('data', {}).get('agent', {}).get('session') or {}
        # Pi may canonicalize/relocate its file; identity is the native session id.
        # After binding, the shared observer follows the published session.native.file.
        actual_facts = actual.get('data', {}).get('agent', {})
        if (actual_session.get('id') != session['id'] or
                not isinstance((actual_session.get('native') or {}).get('file'), str) or
                not (actual_session.get('native') or {}).get('file') or
                not actual.get('available') or actual_facts.get('state') != 'idle'):
            return {'outcome': 'could_not_resume', 'resource': agent, 'host': host,
                    'reason': 'native session identity/idle state did not confirm exact resume; no input sent'}
        from agent_restore import model_observation
        expected_model = model_observation(record.get('model') or session.get('model'))
        actual_model = model_observation(actual_session.get('model'))
        mismatch = any(actual_model.get(key) != expected_model[key] for key in ('id', 'effort') if key in expected_model)
        mismatch = mismatch or any((actual_model.get('native') or {}).get(key) != value
            for key, value in (expected_model.get('native') or {}).items())
        if mismatch:
            return {'outcome': 'could_not_resume', 'resource': agent, 'host': host,
                    'reason': 'native model/thinking did not confirm the known last recorded values; no input sent, do not retry'}
        result = {'outcome': 'resumed', 'resource': agent, 'host': host}
        from pi_testing import restore_notice
        notice = restore_notice(ext, record, params, prepared_testing=testing_observation.get('enabled'))
        if notice:
            result['notice'] = notice
        elif record.get('testing_enabled') is True:
            result['testing_plugin'] = actual_facts.get('testing_plugin') or {'state': 'unverified'}
        return result
    except VqroError as error:
        return {'outcome': 'could_not_resume', 'reason': str(error)}
