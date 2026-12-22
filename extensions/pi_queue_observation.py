"""One read-only Pi queue observation; the bridge alone publishes queue facts."""
from agent_restart_watch import facts


def needs_read(source):
    native = facts(source)
    return (source.get('available') is True and source.get('state') == 'live'
            and native.get('lifecycle') == 'live' and native.get('state') == 'idle'
            and native.get('queue') is None and native.get('requests') == []
            and any(isinstance(row, dict) and row.get('name') == 'get_state'
                    for row in native.get('commands') or []))


def read_idle_queue(ext, source):
    """Bounded native command, not a snapshot/empty-queue assignment or retry loop.

    The caller owns once-only admission and revalidates identity/current public
    state afterwards. A positive reply is insufficient without native publication.
    """
    if not needs_read(source):
        return False
    native = facts(source)
    try:
        model = native['session']['model']
        answer = ext.vqro.call('resource.invoke', {'resource': source['id'], 'op': 'agent.command',
            'args': {'v': 0, 'caps_rev': native['caps']['rev'], 'epoch': native['epoch'],
                     'guard': {'session': native['session']['id']}, 'name': 'get_state'}})
        data = answer.get('data') or {}
        return (answer.get('outcome') == 'observed' and data.get('source') == 'native.get_state'
                and data.get('epoch') == native['epoch'] and data.get('session') == native['session']['id']
                and data.get('idle') is True and data.get('queue_empty') is True
                and data.get('model') == {'id': model['id'], 'provider': model['native']['provider'],
                                         'api': model['native'].get('api'), 'thinking': model['effort']})
    except Exception:
        return False
