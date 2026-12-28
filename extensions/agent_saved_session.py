"""Presentation of saved-session observations, not writer/exclusivity authority."""
from vqro_ext import VqroError
from vqro_display import sender_text


def fact(resource):
    data = resource.get('data') if isinstance(resource, dict) else None
    agent = data.get('agent') if isinstance(data, dict) else None
    native = agent.get('native') if isinstance(agent, dict) else None
    value = native.get('saved_session') if isinstance(native, dict) else None
    return value if (isinstance(value, dict) and value.get('v') == 1
                     and value.get('source') in ('native.input_guard', 'adapter.saved_session_guard')
                     and value.get('state') in ('stale', 'unconfirmed')) else None


def guard(resource, op):
    value = fact(resource)
    if value and op in ('agent.send', 'agent.prompt', 'agent.steer', 'agent.follow_up'):
        why = "couldn't be checked" if unavailable(value) else 'changed'
        raise VqroError(f'Not sent: the saved conversation {why} — next: restart safely; '
                        'the conversation is kept', 'conflict')


def unavailable(value):
    return value.get('source') == 'adapter.saved_session_guard' or value.get('reason') in (
        'native_identity_unavailable', 'saved_observation_unavailable',
        'native_observation_unavailable', 'observation_budget')


def rows(resource):
    value = fact(resource)
    if not value:
        return []
    unchecked = unavailable(value)
    detail = ('Native input remains fenced from an earlier saved-session observation' if value.get('reason') == 'prior_binding_fence' else
              'Saved session check unavailable; writer unconfirmed' if unchecked else
              'Saved session changed; this Pi has not loaded saved records' if value['state'] == 'stale' else
              'Saved session changed; writer unconfirmed')
    name = sender_text(str(resource.get('name') or 'the agent')[:80])
    why = "couldn't be checked" if unchecked else 'changed'
    text = f"Can't send to {name}: its saved conversation {why} — next: restart safely; the conversation is kept"
    pending = value.get('pending_at_observation')
    observed = ('Pi reported no queued messages at observation. ' if pending is False else
                'Pi reported queued messages at observation. ' if pending is True else '')
    count = observed + 'The number of messages already queued in Pi before the change is unknown.'
    args = {'resource': resource['id']}
    return [{'id': 'saved-session-change', 'text': text, 'style': 'warn', 'pin': 'bottom', 'wrap': True, 'expanded': False,
             'actions': [{'text': 'Restart safely', 'command': 'agents.restart', 'args': args}],
             'children': [
                 {'type': 'text', 'style': 'dim', 'text': detail},
                 {'type': 'text', 'style': 'dim', 'text': 'New input is fenced until guarded Restart. '
                  'A bounded file/cache observation does not identify a writer or prove exclusive use.'},
                 {'type': 'text', 'style': 'dim', 'text': count + ' Pi already owns any earlier admitted or '
                  'started work; it was not stopped, cleared or replayed.'},
                 {'type': 'text', 'style': 'dim', 'text': 'Reload changes the saved-history view only, not '
                  'the running Pi native context, and never clears the input fence.'},
                 {'text': 'Reload saved history (view only)', 'command': 'agents.reload_saved_history', 'args': args},
                 {'type': 'text', 'style': 'dim', 'text': 'Quit every other Pi using this saved session before '
                  'Restart. vqro cannot verify outside copies. Stop kills this copy; it does not save or flush it.'}]}]
