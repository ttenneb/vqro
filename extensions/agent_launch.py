"""Shared extension launch mechanism: one backend spawn, observed agent, recoverable UI.

Runtime selection, authentication and request-routing defaults remain launcher policy.
"""
import copy
import json
import re
import uuid

from vqro_ext import VqroError
from vqro_display import plain
from vqro_placement import prepare as prepare_placement, failed as placement_failed


def valid_argv(argv):
    return isinstance(argv, list) and 1 <= len(argv) <= 64 and all(
        isinstance(arg, str) and arg and '\0' not in arg and len(arg.encode()) <= 32768 for arg in argv)


def runtimes(value, *, brand='Agent'):
    rows = value.get('runtimes') if isinstance(value, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 32:
        raise VqroError(brand + ' runtimes must be a nonempty list (at most 32)', 'invalid')
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('name'), str) or not row['name'].strip() \
                or len(row['name']) > 64 or row['name'] in seen:
            raise VqroError('runtime names must be unique, nonempty strings (at most 64 characters)', 'invalid')
        if not valid_argv(row.get('argv')):
            raise VqroError('runtime argv must be a nonempty list of literal argument strings', 'invalid')
        if 'bridge_argv' in row and not valid_argv(row['bridge_argv']):
            raise VqroError('bridge_argv must be literal argv for the terminal host', 'invalid')
        env = row.get('bridge_env', {})
        if not isinstance(env, dict) or any(not isinstance(k, str) or not k or '=' in k or '\0' in k
                or not isinstance(v, str) or '\0' in v for k, v in env.items()):
            raise VqroError('bridge_env must map host environment names to strings', 'invalid')
        seen.add(row['name'])
    return rows


def pi_launch_settings(args):
    """Pi's native flags are independent; model shorthand cannot also change thinking."""
    requested = {}
    if 'model' in args:
        model = args['model']
        if not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/\-]{0,255}', model):
            raise VqroError('model must be 1–256 ASCII letters, digits, dot, underscore, slash or hyphen; set thinking separately', 'invalid')
        requested['model'] = model
    if 'thinking' in args:
        level = args['thinking']
        if not isinstance(level, str) or level not in ('off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'):
            raise VqroError('thinking must be off, minimal, low, medium, high, xhigh or max', 'invalid')
        requested['thinking'] = level
    return requested


def unsupported_launch_settings(args, brand):
    if 'model' in args or 'thinking' in args:
        raise VqroError(brand + ' model/thinking launch overrides are not supported yet; nothing launched', 'unsupported')


def pi_launch_argv(argv, requested, *, provider_override=None):
    """Replace only explicitly overridden flags in fixed approved argv, never a shell command."""
    if not valid_argv(argv):
        raise VqroError('Pi runtime argv must be bounded literal argument strings', 'invalid')
    if not requested and provider_override is None:
        return list(argv)
    requested = pi_launch_settings(requested)
    if provider_override is not None:
        if not isinstance(provider_override, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._\-]{0,255}', provider_override):
            raise VqroError('observed Pi provider is not a valid native selector', 'invalid')
        # Internal checked provider binding (observed restart or admitted launch), not a public flag.
        requested = {'provider': provider_override, **requested}
    if '--' in argv:
        raise VqroError('configured Pi argv ends option parsing; cannot apply launch overrides safely', 'invalid')
    result = [argv[0]]
    index = 1
    while index < len(argv):
        arg = argv[index]
        key = next((key for key in requested if arg == '--' + key or arg.startswith('--' + key + '=')), None)
        if key is not None:
            if arg == '--' + key:
                if index + 1 >= len(argv) or argv[index + 1].startswith('-'):
                    raise VqroError('configured Pi --' + key + ' has no literal value', 'invalid')
                index += 1
        else:
            result.append(arg)
        index += 1
    for key, value in requested.items():
        result.extend(['--' + key, value])
    if not valid_argv(result):
        raise VqroError('Pi argv with launch overrides exceeds literal argv bounds', 'invalid')
    return result


def _launch_notice_value(value, maximum=256):
    """Bound one display segment; raw launch observations remain unchanged."""
    text = ''.join(' ' if ord(char) < 32 or 127 <= ord(char) < 160 else char for char in str(value))
    wire = plain(' '.join(text.split())).encode('utf-8', errors='replace')
    return wire.decode('utf-8') if len(wire) <= maximum else wire[:maximum - 3].decode('utf-8', errors='ignore') + '...'


def pi_launch_observation(ext, resource, requested, *, terminal=False):
    """Last runtime-reported session facts, not a claim that passing flags applied them."""
    observed, session, native = {}, {}, {}
    display_name = 'Pi'
    mapping = lambda value: value if isinstance(value, dict) else {}
    try:
        if terminal:
            entry = ext.vqro.call('workspace.get', {'key': 'doc/agents/terminals/' + resource})
            session = mapping(mapping(entry).get('value')).get('session')
        else:
            rows = ext.vqro.call('resource.list', {'id': resource}).get('resources', []) if resource else []
            row = next((row for row in rows if row.get('id') == resource and row.get('available') is True), {})
            display_name = _launch_notice_value(row.get('name') or 'Pi') or 'Pi'
            native = mapping(mapping(row.get('data')).get('agent'))
            session = native.get('session')
        session = mapping(session)
        model = mapping(session.get('model'))
        if isinstance(model.get('id'), str): observed['model'] = model['id']
        provider = mapping(model.get('native')).get('provider')
        if isinstance(provider, str): observed['provider'] = provider
        if isinstance(model.get('effort'), str): observed['thinking'] = model['effort']
    except VqroError:
        pass  # A read failure never changes argv, configures a runtime or replays launch.
    comparison = {}
    for key, value in requested.items():
        actual = observed.get(key) or None
        if key == 'model' and '/' in value:
            actual = observed['provider'] + '/' + actual if observed.get('provider') and actual else None
        comparison[key] = 'unknown' if actual is None else 'matches' if actual == value else 'differs'
    different = [key for key in ('model', 'thinking') if comparison.get(key) == 'differs']
    count = sum(value != 'unknown' for value in comparison.values())
    state = 'differs' if different else 'observed' if count == len(requested) else 'partial' if count else 'unconfirmed'
    result = {'requested': copy.deepcopy(requested), 'observed': observed, 'comparison': comparison,
              'state': state, 'source': 'terminal-session' if terminal else 'runtime-session'}
    if isinstance(session.get('id'), str): result['session'] = session['id']
    if isinstance(native.get('epoch'), str): result['epoch'] = native['epoch']
    if different:
        reported, wanted = [], []
        thinking = lambda value: 'thinking off' if value == 'off' else value + ' thinking'
        for key in different:
            actual, requested_value = observed[key], requested[key]
            if key == 'model':
                if '/' in requested_value:
                    actual = observed['provider'] + '/' + actual
            else:
                actual, requested_value = thinking(actual), thinking(requested_value)
            reported.append(_launch_notice_value(actual))
            wanted.append(_launch_notice_value(requested_value))
        ext.notify(display_name + ' started with ' + ' and '.join(reported) + ', not ' + ' and '.join(wanted), 'warn')
    return result


def launch_cwd(ext, args):
    context = args.get('context') or {}
    source_id = context.get('resource')
    for prefix in ('agents-', 'agent-'):
        if not source_id and str(context.get('view', '')).startswith(prefix):
            source_id = context['view'][len(prefix):]
    cwd = args.get('cwd')
    if not cwd and source_id:
        scoped = ext.vqro.call('resource.list', {'id': source_id})
        source = next((r for r in scoped.get('resources', []) if r.get('id') == source_id), {})
        cwd = source.get('cwd')
    return cwd or ext.layout_folder(args)


def initialize_request_route(ext, agent, *, brand):
    """Actual SDK caller chooses the AS10c default; never a claimed role or launcher type."""
    try:
        window = ext.invoke('coord.inbox.window', {})
        if not isinstance(window, dict) or not isinstance(window.get('epoch'), str) or not window['epoch']:
            raise VqroError('coordination window unavailable', 'unavailable')
        initialized = ext.invoke('coord.request_route', {'op': window['epoch'] + ':' + brand.lower() + '-route:' + uuid.uuid4().hex,
            'action': 'initialize', 'agent': agent, 'expect': 0})
        if not isinstance(initialized, dict) or initialized.get('state') != 'accepted':
            raise VqroError('request route initialization not confirmed', 'unavailable')
        route = ext.invoke('coord.request_route', {'action': 'inspect', 'agent': agent})
        if not isinstance(route, dict) or route.get('configured') not in ('human', 'coordinator', 'both') \
                or route.get('route') not in ('human', 'coordinator', 'both'):
            raise VqroError('request route inspection unavailable', 'unavailable')
        if route.get('fallback_reason'):
            ext.notify(brand + ' agent ' + agent + ': human request fallback (' + route['fallback_reason'] + ').', 'warn')
        return {'configured': route['configured'], 'route': route['route'], 'confirmed': True,
                **({'fallback_reason': route['fallback_reason']} if route.get('fallback_reason') else {})}
    except VqroError as error:
        ext.notify(brand + ' agent ' + agent + ' exists; request route initialization unconfirmed (' + ('coordination command is unavailable' if error.kind == 'not_found' and 'window' not in locals() else error.kind)
                   + '); use human Control and do not replay the launch.', 'warn')
        return {'confirmed': False}


def terminal(ext, host, args=None):
    try:
        return ext.invoke('tabs.show', dict(args or {}, resource=host))
    except VqroError as error:
        if args and 'placement' in args:
            return placement_failed(ext, host, error)
        ext.notify('Terminal ' + host + ' still exists; tabs unavailable. Use the resource picker.', 'warn')


def launch_error(ext, host, launched):
    """Read-only host facts, never terminal attach/output or inferred native status."""
    resource, source = launched, 'launch-result'
    try:
        rows = ext.vqro.call('resource.list', {'id': host}).get('resources', [])
        current = next((row for row in rows if row.get('id') == host), None)
        if current is not None: resource, source = current, 'resource.list'
    except VqroError:
        pass  # A missing status reply never replays the spawn.
    return describe_launch_error(resource, host, source)


def describe_launch_error(resource, host, source='resource-event'):
    """Classify already observed facts; never look up status on an exhausted reply."""
    raw = resource.get('exit')
    exit = ({key: raw[key] for key in ('code', 'success')
             if type(raw.get(key)) is (int if key == 'code' else bool)} if isinstance(raw, dict) else {})
    classification = 'bridge_exit_unavailable'
    if type(exit.get('code')) is int:
        classification = 'bridge_clean' if exit['code'] == 0 else 'bridge_nonzero'
    elif exit.get('success') is False:
        classification = 'bridge_unsuccessful'
    elif resource.get('state') == 'live':
        classification = 'bridge_start_unconfirmed'
    return {'classification': classification, 'bridge_exit': exit or None,
            'native_exit_if_observed': None, 'status_source': source,
            'message': 'open the launch terminal to see its last output',
            'diagnostic_ref': {'resource': host, 'source': 'terminal-history',
                               'retention': 'backend-owned bounded history; may expire'}}


def membership_failed(ext, resource, error, *, terminal_view=False):
    """Presentation recovery for an observed launch; never repeat native effects."""
    from vqro_display import label
    message = label(str(error), 256)
    recovery = {'label': 'Open existing resource', 'command': 'tabs.show' if terminal_view else 'agents.show',
                'args': {'resource': resource}}
    refused = error.kind in ('conflict', 'invalid', 'forbidden', 'no_grant', 'unsupported', 'not_found')
    location = 'not newly placed; use the resource picker' if refused else 'placement unconfirmed; inspect the layout or resource picker'
    result = {'resource': resource, 'membership': {'state': 'failed', 'error': error.kind,
              'message': message, 'location': location, 'recovery': recovery}}
    if ext.script_mode():
        # The spawn was already observed. Return its recovery evidence, never publish a chooser
        # or turn this into a pre-effect rejection (and never ask the caller to spawn again).
        return dict(result, state='indeterminate', next={
            'text': 'inspect the original delivery; do not resend.',
            'argv': ['vqro', 'call', 'resource.list', json.dumps({'id': resource})]})
    try:
        ext.notify('Resource ' + resource + ' exists; Helpers placement failed (' + error.kind + '): ' + location + '. '
                   'Open existing resource; do not replay launch.', 'warn')
    except VqroError:
        pass  # A slow/broken notification path cannot hide the observed resource.
    view = 'launch-membership-recovery-' + resource
    try:
        ext.contribute({'view/' + view: {'kind': 'panel', 'title': 'Worker placement', 'items': []}}, exclusive=False)
        ext.publish(view, {'title': 'Worker exists — placement unavailable', 'items': [
            {'type': 'text', 'text': 'Resource ' + resource + ' already exists. ' + message, 'style': 'warn'},
            {'type': 'text', 'text': 'No launch, prompt or session setup will be replayed.'},
            {'text': recovery['label'], 'command': recovery['command'], 'args': recovery['args']}]})
        result['client'] = {'popup': {'view': view, 'width': 72}}
    except VqroError:
        pass  # Recovery UI failure cannot change the observed launch outcome.
    return result


def launch(ext, params, *, brand, initialize_route, show_terminal=None, expected_agents=None, restore=None,
           show_agent=None, placement_args=None, setup_fields=None, restart_witness=None, before_spawn=None,
           launch_context=None, launch_label=None, notice_request=None):
    import agent_launch_wait as waiting
    deadline = waiting.command_deadline(ext)
    if deadline - waiting.time.monotonic() <= waiting.REPLY_MARGIN:
        raise VqroError('callback budget exhausted before spawn; nothing launched', 'timeout',
                        data={'outcome': 'rejected', 'sent': False})
    with waiting.rpc_budget(ext, deadline):
        return _launch(ext, params, brand=brand, initialize_route=initialize_route, show_terminal=show_terminal,
                       expected_agents=expected_agents, restore=restore, show_agent=show_agent,
                       placement_args=placement_args, setup_fields=setup_fields, deadline=deadline,
                       restart_witness=restart_witness, before_spawn=before_spawn,
                       launch_context=launch_context, launch_label=launch_label, notice_request=notice_request)


def _launch(ext, params, *, brand, initialize_route, deadline, show_terminal=None, expected_agents=None, restore=None,
            show_agent=None, placement_args=None, setup_fields=None, restart_witness=None, before_spawn=None,
            launch_context=None, launch_label=None, notice_request=None):
    if restart_witness is not None and not callable(restart_witness):
        raise VqroError('Restart witness must be a trusted internal callable; nothing spawned.', 'invalid')
    if before_spawn is not None and not callable(before_spawn):
        raise VqroError('Spawn guard must be a trusted internal callable; nothing spawned.', 'invalid')
    if notice_request is not None and not callable(notice_request):
        raise VqroError('Finish consent must be a trusted internal callable; nothing spawned.', 'invalid')
    from collections_state import prepare_launch
    choices = prepare_launch(ext, placement_args or {}) if show_agent is None else placement_args or {}
    prepared = prepare_placement(ext, choices)
    presentation = {k: prepared[k] for k in ('placement', 'context', '_helpers') if k in prepared}
    helpers = '_helpers' in presentation
    helpers_note = prepared.get('_helpers_note') if show_agent is None else None
    from agent_launch_wait import install
    launches = install(ext)
    notice_parent = notice_request() if notice_request is not None else None
    ticket = launches.reserve(notice_parent=notice_parent) if notice_request is not None else launches.reserve()
    try:
        from agent_launch_timing import phase
        with phase(ext, 'spawn'):
            if before_spawn is not None:
                before_spawn()  # after placement/observation handoffs; no effect retry
            result = ext.vqro.call('resource.spawn', params)  # exactly once; never retried
        if not isinstance(result, dict) or not isinstance(result.get('resource'), dict) or not isinstance(result['resource'].get('id'), str):
            raise VqroError('Launch result is unconfirmed; do not blindly retry.', 'indeterminate')
    except Exception:
        launches.cancel_reservation(ticket)
        raise
    host = result['resource']['id']
    restart_notice = None
    if restart_witness is not None:
        # Trusted internal callback, ONLY here with this invocation's local reply.
        # Failure cannot erase the observed host or cause a second spawn.
        try:
            if result.get('outcome') != 'observed' or not result.get('effect'):
                raise VqroError('local spawn observation/effect is unconfirmed', 'indeterminate')
            witnessed = restart_witness(copy.deepcopy(result))
            if not isinstance(witnessed, dict) or witnessed.get('state') != 'witnessed':
                raise VqroError('protected restart witness is unconfirmed', 'indeterminate')
            restart_notice = {'state': 'witnessed', 'reason': 'reserved restart; no new launch receipt'}
        except Exception as error:
            restart_notice = {'state': 'unconfirmed', 'reason': str(error)}
    # A custom restore presenter keeps its original view. Only new launches carry a choice.
    show_terminal = show_terminal or (lambda rid: terminal(ext, rid, presentation))
    if presentation:
        show_terminal = lambda rid: terminal(ext, rid, presentation)
    if helpers:
        show_terminal = lambda rid: membership_failed(ext, rid, VqroError('agent not observed', 'unavailable'), terminal_view=True)
    def checkpoint():
        import agent_launch_wait as waiting
        if record['cancel'].is_set() or record.get('setup_deadline', deadline) - waiting.time.monotonic() <= waiting.REPLY_MARGIN:
            raise VqroError('setup callback budget expired or host became unavailable', 'timeout')

    def complete(resource, *, deferred):
        from agent_launch_timing import setup_step, setup_problem, error_category
        # Only retained-origin launches use B's synchronized proof machinery.
        # Ordinary launch/resume trackers retain their existing minimal contract.
        if record.get('notice_origin') is not None:
            from agent_notice_repair import seal_child,continuous
            with launches.changed:
                seal_child(launches, record, resource)
                origin = record.get('notice_origin')
                if origin and (not continuous(launches,record,origin) or origin.get('invalid') or origin['child'] is None):
                    raise VqroError('Original observed child/launcher continuity changed; finish refused, never relaunch.',
                        'notice_incomplete',data={'outcome':'observed','phase':'notice_origin',
                            'result':{'host':host,'agent':(origin.get('child') or origin.get('first_seen') or {}).get('id'),'ready':False,
                                      'setup_confirmed':False,'notices':{'state':'unknown','reason':'original witness fenced'}}})
        setup_step(record, 'route')
        checkpoint()
        placement_result = {}
        record_confirmed = True
        route = initialize_route(resource['id'])
        if route is not None:
            record['progress']['request_route'] = copy.deepcopy(route)
            if route.get('confirmed') is False:
                setup_problem(record, 'record_unconfirmed')
        if setup_fields is not None:
            record['progress'].update(copy.deepcopy(setup_fields()))
        checkpoint()
        setup_step(record, 'show')
        try:
            shown = (None if helpers else show_agent(resource['id']) if show_agent
                     else ext.invoke('agents.show', dict(presentation, resource=resource['id'])))
        except VqroError as error:
            if 'placement' in presentation:
                placement_result = placement_failed(ext, resource['id'], error)
                shown = None
            else:
                if error.kind not in ('unavailable', 'not_found'):
                    ext.notify(brand + ' agent ' + resource['id'] + ' exists; view unavailable (' + error.kind + ').', 'warn')
                shown = show_terminal(host)
        checkpoint()
        # Persist only observed launches, using THIS authenticated command caller.
        # Recording failure must never replay spawn, routing or native session setup.
        setup_step(record, 'restart_metadata')
        try:
            from agent_restore import record_launch
            if show_agent is None:
                try:
                    current = ext.vqro.call('resource.list', {'id': resource['id']})
                    observed = next((row for row in current.get('resources', []) if row.get('id') == resource['id']), resource)
                except VqroError:
                    observed = resource  # session observer can fill a delayed ref
                observed = copy.deepcopy(observed)
                metadata = copy.deepcopy(restore)
                view = (shown or {}).get('view') or 'agents-' + resource['id']
                for attempt in range(2):
                    try:
                        record_launch(ext, observed, view, brand, metadata, create=attempt > 0)
                        break
                    except VqroError:
                        if attempt:
                            raise
                        # A lost write reply is not a clean failure. Inspect the
                        # exact record before a bounded absent-key CAS-only retry.
                        from agent_restore import PREFIX
                        saved = ext.vqro.call('workspace.get', {'key': PREFIX + view})
                        if saved is not None:
                            # Readback is not proof of crash durability. Never
                            # replay an adopted or newer record.
                            raise
        except VqroError as error:
            record_confirmed = False
            setup_problem(record, error_category(error))
            setup_step(record, 'notify')
            ext.notify(brand + ' agent exists; restart record unconfirmed (' + error.kind + '). Do not replay launch.', 'warn')
            setup_step(record, 'restart_metadata')
        checkpoint()
        setup_step(record, 'launch_notice_setup')
        if restart_notice is not None:
            notice_setup = {'notices': copy.deepcopy(restart_notice)}
        elif deferred:
            # A finish caller did not spawn this host. Never reattest the saved
            # spawn as that caller's launch, or replay a protected launch receipt.
            notice_setup = {'notices': {'state': 'not set up', 'reason': 'original launch callback ended; no launch-receipt replay'}}
        else:
            from agent_notices_setup import finish_launch
            notice_setup = finish_launch(ext, resource, result,
                **({'requested_finish':notice_request()} if notice_request is not None else {}),
                **({'origin':record['notice_origin']} if record.get('notice_origin') else {}))
        record['progress']['notices'] = copy.deepcopy(notice_setup['notices'])
        membership = None
        if helpers:
            setup_step(record, 'show')
            try:
                if not record_confirmed:
                    raise VqroError('exact launch record unconfirmed', 'unavailable')
                shown = ext.invoke('collections.observe', dict(presentation, resource=resource['id'], view=view))
                if not isinstance(shown, dict) or shown.get('state') != 'recorded':
                    raise VqroError('Helpers placement unconfirmed', 'indeterminate')
                membership = {'state': 'recorded', 'stack_id': shown['stack_id'], 'entry_id': shown['entry_id']}
            except VqroError as error:
                shown = membership_failed(ext, resource['id'], error)
                membership = shown['membership']
        checkpoint()
        setup_step(record, 'record_confirm')
        answer = {'outcome': result['outcome'], 'host': host, 'agent': resource['id'], 'ready': True,
                  **notice_setup, 'client': dict((shown or {}).get('client') or {})}
        if not answer['client'].get('popup'):
            answer['client']['close'] = True
        if membership is not None:
            answer['membership'] = membership
        if shown and shown.get('state') == 'indeterminate':
            answer.update(state='indeterminate', ready=False, next=shown['next'])
        if placement_result:
            answer['placement'] = placement_result['placement']
        if shown and 'replaced' in shown:
            answer['replaced'] = shown['replaced']
        if route is not None:
            answer['request_route'] = route
        if setup_fields is not None:
            answer.update(setup_fields())
        answer['setup_confirmed'] = (record_confirmed and answer.get('state') != 'indeterminate'
                                     and answer.get('presentation_confirmed') is not False
                                     and (route or {}).get('confirmed') is not False
                                     and (answer.get('session') or {}).get('confirmed') is not False)
        from agent_notices_setup import describe_notices
        describe_notices(answer, required=record.get('notice_required', False))
        import agent_launch_wait as waiting
        record['progress'].update({key: copy.deepcopy(answer[key]) for key in ('request_route', 'session', 'notices', 'finish_notice') if key in answer})
        if record.get('setup_deadline', deadline) - waiting.time.monotonic() > waiting.REPLY_MARGIN + 1:
            setup_step(record, 'notify')
            # Short plain toast (relay-105/109): no internal evidence words; nothing was sent either way.
            ext.notify(resource['id'] + (' started' if answer['setup_confirmed']
                       else ' started · setup unconfirmed') + (' · ' + launch_label if launch_label else ''),
                       'ok' if answer['setup_confirmed'] else 'warn')
            # Completion and notice permission are independent observations.
            # Keep the plain completion state while retaining D's loud warning.
            if (answer['finish_notice']['state'] != 'armed'
                    or answer['finish_notice']['delivery_gate']['state'] not in ('open','workspace')):
                ext.notify(answer['notice'], 'warn')
        setup_step(record, 'record_confirm')
        return answer

    def known_error(observed_host):
        observed = observed_host or result['resource']
        source = 'resource-event' if observed_host is not None else 'launch-result'
        if not observed.get('exit') and result['resource'].get('exit'):
            observed = dict(observed, exit=result['resource']['exit'])
            source = 'launch-result'
        return describe_launch_error(observed, host, source) if brand == 'Pi' else None

    def failure(state, observed_host=None, *, report=True):
        detail = ('Unexpected number of hosted agents; select the terminal explicitly' if state == 'ambiguous'
                  else 'host ' + state)
        error = known_error(observed_host)
        code = (error.get('bridge_exit') or {}).get('code') if error else None
        diagnostic = (' ' + error['classification'] + '; bridge exit ' + (str(code) if type(code) is int else 'unavailable')
                      + '; ' + error['message'] + '.' if error else '')
        notice = ('Terminal ' + host + ' spawned; ' + brand + ' agent not ready (' + detail + ').'
                  + diagnostic + ' Do not blindly retry.')
        notice_fields = {}
        if brand == 'Pi' and state == 'ended':
            details = notice + ' Status source: ' + error['status_source'] + '.'
            if code == 75:
                details += ' Exit 75 can also come from Pi itself; the exit code alone does not identify the cause.'
            notice = 'Pi could not finish starting. Nothing was sent.'
            notice_fields = {'headline': notice, 'details': details}
        if launch_label:
            notice += ' · ' + launch_label
        shown = None
        if report:
            try:
                ext.notify(notice, 'warn')
                shown = show_terminal(host)
            except VqroError:
                pass  # Known failure is still returned; never block/replay to show it.
        return {'outcome': result['outcome'], 'host': host, 'ready': False, 'state': state, 'notice': notice,
                **notice_fields, **({'launch_error': error} if error else {}),
                **({'placement': shown['placement']} if shown and 'placement' in shown else {}),
                **({'membership': shown['membership']} if shown and 'membership' in shown else {}),
                **({'next': shown['next']} if shown and 'next' in shown else {}),
                'client': (shown or {}).get('client', {})}

    record = launches.add(result['resource'], complete, failure, ticket=ticket, deadline=deadline, outcome=result['outcome'])
    record['expected_agents'] = expected_agents
    # Trusted launcher-authored display facts, not execution or authority inputs.
    record['launch_context'] = copy.deepcopy(launch_context or {})
    record['launch_label'] = launch_label
    record['notice_required'] = (placement_args or {}).get('notify_parent') is True
    if notice_request is not None:
        from agent_notice_repair import capture
        try:
            record['notice_origin'] = capture(launches,record,result,notice_parent)
        except Exception:
            record['notice_origin'] = None  # observed launch remains; missing origin is never reconstructed
    record['starting_fields'] = lambda observed: {'launch_error': known_error(observed)} if brand == 'Pi' else {}
    answer = launches.describe(record, launches.wait(record))
    if helpers_note:
        answer = dict(answer, organization={'state': 'normal placement', 'reason': helpers_note})
        if answer.get('ready') is True:
            try:
                ext.notify('Normal placement: ' + helpers_note + '.', 'warn')
            except VqroError:
                pass  # the structured reply still carries the placement note
        # A starting/budget-expired reply performs no new RPC, preserving the
        # existing wait seam's bounded return path and no-replay behavior.
    return answer
