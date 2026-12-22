"""Presentation of saved-session observations, not writer/exclusivity authority."""
from vqro_ext import VqroError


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
        prefix = ('Saved session check unconfirmed' if value.get('source') == 'adapter.saved_session_guard'
                  else 'Saved session changed')
        raise VqroError(prefix + '; new input is fenced until guarded Restart. '
                        'Earlier native work is not stopped, cleared or replayed.', 'conflict')


def rows(resource):
    value = fact(resource)
    if not value:
        return []
    unavailable = value.get('source') == 'adapter.saved_session_guard' or value.get('reason') in ('native_identity_unavailable', 'saved_observation_unavailable',
                                        'native_observation_unavailable', 'observation_budget')
    text = ('Native input remains fenced from an earlier saved-session observation' if value.get('reason') == 'prior_binding_fence' else
            'Saved session check unavailable; writer unconfirmed' if unavailable else
            'Saved session changed; this Pi has not loaded saved records' if value['state'] == 'stale' else
            'Saved session changed; writer unconfirmed')
    pending = value.get('pending_at_observation')
    observed = ('Pi reported no queued messages at observation. ' if pending is False else
                'Pi reported queued messages at observation. ' if pending is True else '')
    count = observed + 'The number of messages already queued in Pi before the change is unknown.'
    args = {'resource': resource['id']}
    return [{'id': 'saved-session-change', 'text': text, 'style': 'dim', 'expanded': False,
             'actions': [{'text': 'Restart agent…', 'command': 'agents.restart', 'args': args}],
             'children': [
                 {'type': 'text', 'style': 'dim', 'text': 'New input is fenced until guarded Restart. '
                  'A bounded file/cache observation does not identify a writer or prove exclusive use.'},
                 {'type': 'text', 'style': 'dim', 'text': count + ' Pi already owns any earlier admitted or '
                  'started work; it was not stopped, cleared or replayed.'},
                 {'type': 'text', 'style': 'dim', 'text': 'Reload changes the saved-history view only, not '
                  'the running Pi native context, and never clears the input fence.'},
                 {'text': 'Reload saved history (view only)', 'command': 'agents.reload_saved_history', 'args': args},
                 {'type': 'text', 'style': 'dim', 'text': 'Quit every other Pi using this saved session before '
                  'Restart. vqro cannot verify outside copies. Stop kills this copy; it does not save or flush it.'}]}]
