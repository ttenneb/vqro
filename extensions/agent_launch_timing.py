"""Typed setup diagnostics and best-effort observations over the bounded logs emitter."""
from contextlib import contextmanager
import time

from vqro_logs import ABILITY, Emitter

SETUP_STEPS = frozenset(('route', 'show', 'restart_metadata', 'launch_notice_setup',
                         'record_confirm', 'notify', 'unknown'))
SETUP_CATEGORIES = frozenset(('cancelled', 'record_unconfirmed', 'conflict_rejected',
                              'rpc_unavailable', 'timeout', 'unknown'))


def typed_problem(step, category):
    """Closed constants only: never project exception prose or arbitrary metadata."""
    return {'step': step if isinstance(step, str) and step in SETUP_STEPS else 'unknown',
            'category': category if isinstance(category, str) and category in SETUP_CATEGORIES else 'unknown'}


def setup_step(record, step):
    record['setup_step'] = typed_problem(step, 'unknown')['step']


def error_category(error):
    kind = getattr(error, 'kind', None)
    data = getattr(error, 'data', None)
    if kind == 'conflict' and isinstance(data, dict) and data.get('outcome') not in (None, 'rejected'):
        return 'unknown'  # contradictory/uncertain evidence is not a clean rejection
    return ({'conflict':'conflict_rejected', 'unavailable':'rpc_unavailable', 'timeout':'timeout'}
            .get(kind, 'unknown') if isinstance(kind, str) else 'unknown')


def setup_problem(record, category):
    problem = typed_problem(record.get('setup_step'), category)
    record['progress']['setup_diagnostic'] = problem
    return problem


def install(ext):
    info = getattr(ext, 'info', {})
    endpoint = info.get('socket')
    if ABILITY in info.get('provides', []) and isinstance(endpoint, str) and endpoint:
        ext._launch_timing = Emitter(endpoint, source='extension')


def emit(ext, stage, elapsed, host=None, request=None):
    emitter = getattr(ext, '_launch_timing', None)
    if elapsed < 1 or emitter is None:
        return
    try:
        event = {'kind': 'slow.step', 'operation': 'agent.launch.rpc' if request is not None else 'agent.launch',
                 'stage': stage, 'duration_ms': min(2**32 - 1, int(elapsed * 1000))}
        if host:
            event['resource'] = host
        diagnostic = ext.command_diagnostic() if hasattr(ext, 'command_diagnostic') else None
        if request is not None:
            connection = getattr(ext, 'info', {}).get('diagnostic', {}).get('connection')
            diagnostic = {'connection': connection, 'request': str(request)} if type(connection) is int else None
        epoch = getattr(ext, 'epoch', None)
        if diagnostic and isinstance(epoch, str) and 0 < len(epoch) <= 256:
            event['parent'] = {'kind': 'request', 'id': str(diagnostic['connection']) + ':' + diagnostic['request'],
                               'epoch': epoch, 'endpoint': 'core', 'provenance': 'adapter'}
        emitter.try_emit(event)  # existing four-record queue; worker owns transport
    except Exception:
        pass  # diagnostics cannot replace a launch/RPC result or cause replay


def failed(ext, problem, host):
    """One unthresholded offer per failed attempt; precise pair stays in the result.

    Existing log enums only. Absence, loss or logger failure changes no launch outcome.
    """
    try:
        emitter = getattr(ext, '_launch_timing', None)
        if emitter is None:
            return
        category = typed_problem(problem.get('step'), problem.get('category'))['category']
        error = {'cancelled':'unavailable', 'record_unconfirmed':'unavailable',
                 'conflict_rejected':'conflict', 'rpc_unavailable':'unavailable',
                 'timeout':'timeout', 'unknown':'unknown'}[category]
        event = {'kind':'launch.result', 'operation':'agent.launch', 'stage':'setup',
                 'outcome':'unconfirmed', 'error_kind':error, 'resource':host}
        diagnostic = ext.command_diagnostic() if hasattr(ext, 'command_diagnostic') else None
        epoch = getattr(ext, 'epoch', None)
        if diagnostic and isinstance(epoch, str) and 0 < len(epoch) <= 256:
            event['parent'] = {'kind':'request', 'id':str(diagnostic['connection']) + ':' + diagnostic['request'],
                               'epoch':epoch, 'endpoint':'core', 'provenance':'adapter'}
        emitter.try_emit(event)
    except Exception:
        pass


@contextmanager
def phase(ext, stage, host=None):
    started = time.monotonic()
    context = getattr(getattr(ext, 'vqro', None), '_command_context', None)
    previous = getattr(context, 'rpc_timing', None)
    if context is not None:
        context.rpc_timing = lambda request, elapsed: emit(ext, stage, elapsed, host, request)
    try:
        yield
    finally:
        if context is not None:
            context.rpc_timing = previous
        emit(ext, stage, time.monotonic() - started, host)
