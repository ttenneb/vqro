"""Best-effort launch stage observations over the existing bounded logs emitter."""
from contextlib import contextmanager
import time

from vqro_logs import ABILITY, Emitter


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
