"""Read-only session presentation from published adapter facts; never opens a native file."""
import re

from vqro_display import label, plain
from vqro_ext import VqroError
from vqro_command_args import context_fields

# Keep exact values (including the copy payload) within a bounded derived panel.
FIELD_BYTES = 64 * 1024
UUID = r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'


def mapping(value):
    return value if isinstance(value, dict) else {}


def text(value):
    return value if isinstance(value, str) and value and len(value.encode('utf-8')) <= FIELD_BYTES else None


def facts(resource):
    session = mapping(mapping(mapping(resource.get('data')).get('agent')).get('session'))
    fields = {'id': session.get('id'), 'title': session.get('title'),
              'file': mapping(session.get('native')).get('file')}
    return {**{key: text(value) for key, value in fields.items()},
            'omitted': any(isinstance(value, str) and len(value.encode('utf-8')) > FIELD_BYTES
                           for value in fields.values())}


def reported(resource):
    return any(facts(resource).values())


def mismatch(session):
    """Only recognize the Pi UUID filename convention; names are not session identity."""
    ident, file = session['id'], session['file']
    if not ident or not file or not re.fullmatch(UUID, ident):
        return False
    basename = re.split(r'[/\\]', file)[-1]  # display-only, independent of this client's OS
    match = re.search(r'(?:^|_)(' + UUID + r')\.jsonl$', basename)
    return bool(match and match[1].lower() != ident.lower())


def settings_row(resource):
    session = facts(resource)
    return {'text': 'Session: ' + label(session['title'] or session['id'] or 'not reported', 160),
            'command': 'agents.session', 'args': {'resource': resource['id']}}


class AgentSessions:
    def __init__(self, agents):
        self.agents, self.ext, self.opened = agents, agents.ext, set()
        self.ext.command('agents.session', 'Show reported session id and native file separately (read-only)')(
            agents.guarded(self.show))

    def is_pi(self, resource):
        if mapping(resource.get('status')).get('app') == 'pi':
            return True
        provider = mapping(self.ext.providers.get(resource.get('provider')))
        if mapping(provider.get('software')).get('name') == 'vqro-bridge-pi':
            return True
        startup = self.agents.invocation_inventory(resource)[2]
        return mapping(startup.get('runtime')).get('name') == 'Pi'

    def saved_resource(self, rid):
        records = [mapping(row.get('value')) for key, row in sorted(self.ext.entries.items())
                   if key.startswith('doc/agent-restore/views/') and mapping(row.get('value')).get('resource') == rid]
        if not records:
            return None
        sessions = [facts({'data': {'agent': {'session': record.get('session')}}}) for record in records]
        if not any(sessions[0].values()) or any((s['id'], s['file']) != (sessions[0]['id'], sessions[0]['file']) for s in sessions):
            return None
        record = records[0]
        # Display-only saved facts: no lifecycle inference, launch or execution authority.
        return {'id': rid, 'kind': 'agent', 'state': 'unknown', 'available': False, '_saved_session': True,
                'name': record.get('title'), 'status': {'app': 'pi'} if record.get('runtime') == 'pi' else {},
                'data': {'agent': {'session': record.get('session')}}}

    def resource(self, args):
        try:
            return self.agents.agent(args, inspect=True)
        except VqroError as error:
            if error.kind not in ('conflict', 'unavailable'):
                raise
            context = context_fields(args)
            rid = args.get('resource') or context.get('resource')
            target = context.get('view')
            if isinstance(target, str):
                current = mapping(self.ext.vqro.call('workspace.get', {'key': 'view/' + target})).get('value')
                if isinstance(current, dict) and current.get('owner') == 'agents' and current.get('resource') and current.get('publication_paused') is not True:
                    rid = current['resource']
                elif context.get('resource_kind') == 'agent' or target.startswith('agents-r'):
                    raise error
            saved = self.saved_resource(rid)
            if saved is None:
                raise error
            return saved

    def gone_rows(self, rid):
        saved = self.saved_resource(rid)
        return [settings_row(saved)] if saved else []

    def panel(self, resource):
        session = facts(resource)
        items = [{'type': 'text', 'text': 'Session: ' + label(session['title'] or session['id'] or 'not reported', 160)}]
        if mismatch(session):
            items.append({'type': 'text', 'style': 'dim',
                          'text': "File name doesn't match the session id (forked or continued session)"})
        if self.is_pi(resource):
            items.append({'type': 'text', 'style': 'dim',
                          'text': 'Open in Pi is not offered: safe single-writer opening is not available yet.'})
        if resource.get('_saved_session'):
            items.append({'type': 'text', 'style': 'dim', 'text': 'Saved reported details; the live endpoint is gone.'})
        elif not resource.get('available'):
            items.append({'type': 'text', 'style': 'dim', 'text': 'Agent unavailable; reported details may be stale.'})
        details = [{'type': 'text', 'wrap': True, 'text': 'Session id: ' + plain(session['id'] or 'not reported')},
                   {'type': 'text', 'wrap': True, 'text': 'File: ' + plain(session['file'] or 'not reported')}]
        if session['file']:
            details.append({'text': 'Copy path', 'command': 'client.copy', 'args': {'text': session['file']}})
        if session['omitted']:
            details.append({'type': 'text', 'style': 'dim', 'text': 'A reported field exceeds the session panel limit; not displayed or copied.'})
        items.append({'id': 'session-details-' + resource['id'], 'text': 'Details', 'expanded': False, 'children': details})
        return {'title': 'Session', 'requires': ['menu', 'wrap'], 'items': items}

    def show(self, args):
        self.ext.fresh()
        resource = self.resource(args)
        self.opened.add(resource['id'])
        target = 'agents-session-' + resource['id']
        self.agents.publish(target, self.panel(resource))
        return {'client': {'popup': {'view': target, 'width': 76}}}

    def local(self, args):
        value = args.get('text')
        if not isinstance(value, str) or not (value == '/session' or value.startswith('/session ')):
            return None
        self.ext.fresh()
        resource = self.resource(args)
        if not self.is_pi(resource):
            return None
        if value[len('/session'):].strip():
            raise VqroError('/session takes no arguments here; nothing sent.', 'invalid')
        return self.show(args)

    def event(self, kind, event):
        if kind not in ('entries', 'resource', 'resource.removed', 'provider', 'missed'):
            return
        changed = event.get('id') if kind in ('resource', 'resource.removed') else None
        for rid in tuple(self.opened):
            if changed and rid != changed:
                continue
            resource = self.ext.resources.get(rid) or self.saved_resource(rid)
            content = self.panel(resource) if resource else {'items': [{'type': 'text', 'text': 'Agent is gone; session no longer reported.'}]}
            self.agents.publish('agents-session-' + rid, content)
            if resource is None:
                self.opened.discard(rid)
