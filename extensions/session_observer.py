#!/usr/bin/env python3
"""Consume core-proven identity observations, never agent input or coordination authority."""
import copy
from urllib.parse import quote

from vqro_ext import Extension, VqroError
from session_observer_plugin import identity_profiles, state_fact, packet_for, STATE_STREAM, profiles as plugin_profiles, projection
from session_observer_policy import (STREAM, apply_observation, mark_gap, reconcile_profiles,
                                     text, valid_state, valid_profile, native_session, integer, ORIGIN)

REGISTRY = 'doc/settings/agent-integrations'
PREFIX = 'doc/agent-integrations/observations/'
VIEW = 'agent-integrations-status'


class Observer:
    def __init__(self, ext, catalogue=None):
        self.ext = ext
        self.catalogue = catalogue
        self.state_facts = {}  # volatile last-received metadata; never workspace/restore authority
        self.state_overflow = False
        self.state_errors = {}
        # Replay fences are NOT the live rows: replacement/rejection/revocation cannot erase them.
        self.state_core = {}  # bounded resource/epoch high-water + retired binding tombstones
        self.state_writers = {}  # (epoch, core binding, producer scope), never a native session key
        self.failed = set()
        self.confirmed = {}
        self.native_events = {}  # volatile, actual verified packets only; never restore coverage from documents
        self.failure_overflow = False
        ext.contribute({'view/agent-integrations-status': {'kind': 'panel',
                        'title': 'Agent integration observations',
                        'items': [{'text': 'No confirmed native observations. Status is published as observations arrive.'}]}})
        ext.on_event(self.on_event)
        ext.command('agent-integrations.observation.inspect', 'Inspect native session observation')(self.inspect)
        # A restarted consumer cannot claim it saw events while it was absent. No scan or guessed root.
        self.invalidate('consumer_restart')
        self.publish()

    @staticmethod
    def key(resource):
        return PREFIX + quote(resource, safe='')

    def profiles(self, payload=None):
        return identity_profiles(self.ext.value(REGISTRY, {}), self.catalogue, payload)

    def records(self):
        return {key: entry.get('value') for key, entry in list(self.ext.entries.items())
                if key.startswith(PREFIX) and valid_state(entry.get('value'))
                and key == self.key(entry['value']['binding']['resource'])}

    def fail(self, resource):
        if len(self.failed) < 1024:
            self.failed.add(resource)
        else:
            self.failure_overflow = True

    def update(self, resource, transform):
        key = self.key(resource)
        for _ in range(2):
            try:
                entry = self.ext.vqro.call('workspace.get', {'key': key})
                previous = entry.get('value') if entry else None
                sealed = self.confirmed.get(resource)
                trusted = valid_state(sealed) and previous == sealed
                changed = resource in self.confirmed and not trusted
                unconfirmed = entry is not None and not trusted
                # Raw/restored/tampered rows are evidence only: never seed candidates, tombstones,
                # artifacts or coverage from them, even on the first same-binding update/restart.
                result = transform(copy.deepcopy(sealed) if trusted else None)
                if (changed or unconfirmed) and result is not None:
                    result = mark_gap(result, self.profiles(), 'history_changed' if changed else 'history_unconfirmed')
                if result is None:
                    return
                if result != previous:
                    self.ext.apply([{'op': 'set', 'key': key, 'expect': entry['version'] if entry else 0,
                                     'value': result}], 'agent integrations: native identity observation')
                if len(self.confirmed) < 1024 or resource in self.confirmed:
                    self.confirmed[resource] = copy.deepcopy(result)
                else:
                    self.fail(resource)
                return result
            except VqroError as error:
                if error.kind != 'conflict':
                    break
        self.fail(resource)  # no stale durable unique record is sufficient through inspect after failure

    def invalidate(self, code):
        profiles = self.profiles()
        for record in self.records().values():
            resource = record['binding']['resource']
            self.update(resource, lambda old: mark_gap(old, profiles, code))

    def on_event(self, kind, data):
        if kind == 'terminal.observation':
            resource = data.get('resource') if isinstance(data, dict) else None
            current = self.ext.resources.get(resource) if text(resource, 256) else None
            # Core's event supplies provenance at publication. The cache proves this ID is a terminal,
            # not current native-process liveness; accepted historical end facts still matter.
            if (not current or current.get('kind') != 'terminal' or current.get('provider') != data.get('provider')
                    or data.get('stream') not in (STREAM, STATE_STREAM) or getattr(self.ext, 'degraded', False)):
                return
            if data['stream'] == STATE_STREAM:
                self.accept_state(data)
                self.publish()
                return
            payload = data.get('payload')
            profiles = self.profiles(payload)
            result = self.update(resource, lambda old: apply_observation(old, data, profiles, self.ext.epoch))
            if (valid_state(result) and result['binding'] == {field: data.get(field) for field in ORIGIN} and result['core_seq'] == data.get('seq')
                    and result['epoch'] == self.ext.epoch and isinstance(payload, dict)
                    and type(payload.get('v')) is int and payload['v'] == 1
                    and payload.get('root') == 'native-root' and payload.get('event') in ('start', 'end')
                    and native_session(payload.get('session'), start=payload['event'] == 'start') is not None
                    and text(payload.get('profile'), 64)
                    and valid_profile(profiles.get(payload['profile']), payload.get('family'), payload.get('profile_revision'))):
                key = (payload['profile'], payload['profile_revision'])
                if key in self.native_events or len(self.native_events) < 128:
                    self.native_events.setdefault(key, set()).add(payload['event'])
        elif kind == 'missed':
            self.state_facts.clear()
            self.state_errors.clear()
            self.invalidate('observation_gap')
        elif kind == 'entries' and any(row.get('key') == REGISTRY for row in data.get('changes', [])):
            profiles = self.profiles()
            for record in self.records().values():
                self.update(record['binding']['resource'], lambda old: reconcile_profiles(old, profiles))
        self.publish()

    def inspect(self, args):
        if not isinstance(args, dict) or set(args) != {'resource'} or not text(args['resource'], 256):
            raise VqroError('observation inspect needs a resource', 'invalid')
        resource = args['resource']
        entry = self.ext.vqro.call('workspace.get', {'key': self.key(resource)})
        registry = self.ext.vqro.call('workspace.get', {'key': REGISTRY})
        profiles = identity_profiles(registry.get('value') if registry else None, self.catalogue)
        state = reconcile_profiles(entry.get('value') if entry else None, profiles)
        if (state is None or state['binding']['resource'] != resource):
            return {'v': 1, 'resource': resource, 'status': 'unknown', 'selection': None}
        if (resource in self.failed or self.failure_overflow or getattr(self.ext, 'degraded', False)
                or entry['value'] != self.confirmed.get(resource)):
            state = mark_gap(state, profiles, 'consumer_unconfirmed')
        return {'v': 1, 'resource': resource, 'status': state['status'], 'selection': state['selection'],
                'binding': state['binding'], 'cursor': {'epoch': state['epoch'], 'seq': state['core_seq']},
                'issues': state['issues'], 'record_version': entry['version'],
                'profile_registry_version': registry['version'] if registry else 0}

    def clear_state_resource(self, resource):
        for key, fact in list(self.state_facts.items()):
            if fact['resource'] == resource:
                self.state_facts.pop(key)

    def state_cursor(self, data):
        """Admit receipt order FIRST, then producer order; retain fences even on policy refusal."""
        if (data.get('epoch') != self.ext.epoch or not integer(data.get('seq'))
                or not all(text(data.get(key), 256) for key in ORIGIN)):
            return None
        resource, sequence = data['resource'], data['seq']
        binding = tuple(data[key] for key in ORIGIN)
        cursor = self.state_core.get(resource)
        if cursor is None or cursor['epoch'] != self.ext.epoch:
            if cursor is None and len(self.state_core) >= 1024:
                self.state_overflow = True
                self.clear_state_resource(resource)
                return None
            cursor = {'epoch': self.ext.epoch, 'seq': 0, 'binding': binding, 'retired': set(), 'blocked': False}
            self.state_core[resource] = cursor
            self.clear_state_resource(resource)
        if sequence <= cursor['seq'] or cursor['blocked']:
            return None
        cursor['seq'] = sequence  # rejection still fences every older core receipt
        if binding != cursor['binding']:
            if binding in cursor['retired']:
                return None  # a retired binding can never clear a newer binding's rows
            if len(cursor['retired']) >= 16:
                cursor['blocked'], self.state_overflow = True, True
                self.clear_state_resource(resource)
                return None
            cursor['retired'].add(cursor['binding'])
            cursor['binding'] = binding
            self.clear_state_resource(resource)
        payload = data.get('payload')
        writer = payload.get('writer') if isinstance(payload, dict) else None
        if (not isinstance(writer, dict) or not text(writer.get('id'), 128) or not integer(writer.get('seq'))
                or writer.get('ordering') not in ('unreported', 'callback')):
            self.clear_state_resource(resource)
            return None
        key = (self.ext.epoch, binding, writer['id'])
        previous = self.state_writers.get(key)
        if previous is not None and writer['seq'] <= previous['seq']:
            return None
        if previous is None and len(self.state_writers) >= 4096:
            self.state_overflow = True
            self.clear_state_resource(resource)
            return None
        gap = (writer['seq'] != (previous['seq'] + 1 if previous else 1)
               or bool(previous and previous['gap']))
        self.state_writers[key] = {'seq': writer['seq'], 'gap': gap}
        if gap:
            for fact in self.state_facts.values():
                if fact['binding'] == {field: data[field] for field in ORIGIN} and fact['writer']['id'] == writer['id']:
                    fact['state'], fact['issues'] = 'unknown', ['producer_sequence_gap']
        return gap

    def accept_state(self, data):
        gap = self.state_cursor(data)
        if gap is None:
            return
        fact = state_fact(self.ext.value(REGISTRY, {}), self.catalogue, data, self.ext.epoch)
        if fact is None:
            payload = data.get('payload')
            if isinstance(payload, dict) and isinstance(payload.get('profile'), str):
                profile = plugin_profiles(self.ext.value(REGISTRY, {})).get(payload['profile'])
                if profile and not profile['legacy'] and payload.get('profile_revision') == profile['revision']:
                    policy = projection(profile, self.catalogue, 'state', payload)
                    if not policy['admitted']:
                        key = (data['resource'], profile['id'], profile['revision'])
                        if key in self.state_errors or len(self.state_errors) < 128:
                            self.state_errors[key] = policy['reasons'][:16]
                        for old_key in list(self.state_facts):
                            if old_key[:2] == key[:2]:
                                self.state_facts.pop(old_key)
            self.clear_state_resource(data['resource'])
            return
        self.state_errors.pop((fact['resource'], fact['profile'], fact['profile_revision']), None)
        session = fact['session'] or {}
        key = (fact['resource'], fact['profile'], session.get('id'))
        if gap:
            fact['state'], fact['issues'] = 'unknown', ['producer_sequence_gap']
        if key in self.state_facts or len(self.state_facts) < 128:
            self.state_facts[key] = fact
        else:
            self.state_overflow = True

    def publish(self):
        profiles = self.profiles()
        rows = {ident: {'revision': profile.get('revision'), 'observation': 'unobserved',
                        'unique_panes': 0, 'ambiguous_panes': 0, 'events_observed': [], 'reasons': []}
                for ident, profile in profiles.items()}
        for ident, row in rows.items():
            revision = profiles[ident].get('revision')
            if integer(revision):
                row['events_observed'] = sorted(self.native_events.get((ident, revision), set()))
        for record in self.records().values():
            confirmed = self.confirmed.get(record['binding']['resource'])
            changed = record != confirmed
            if changed and valid_state(confirmed):
                record = confirmed  # workspace edits cannot manufacture observed event/trust evidence
            resource = self.ext.resources.get(record['binding']['resource']) or {}
            live_terminal = resource.get('state') == 'live' and resource.get('available') is True
            if not valid_state(confirmed):
                # Raw history may explain an unverified warning, never observed/ended/loaded facts.
                identifiers = set(record['seen_profiles']) | {c['profile'] for c in record['candidates'].values()}
                for ident in identifiers & rows.keys():
                    row = rows[ident]
                    row['observation'] = 'ambiguous'
                    row['ambiguous_panes'] += int(live_terminal)
                    row['reasons'] = sorted(set(row['reasons']) | {'history_unconfirmed'})[:16]
                continue
            state = reconcile_profiles(record, profiles)
            if record['binding']['resource'] in self.failed or self.failure_overflow or changed:
                state = mark_gap(state, profiles, 'consumer_unconfirmed')
            for ident in (set(record['seen_profiles']) | {candidate['profile'] for candidate in record['candidates'].values()}) & rows.keys():
                row, profile = rows[ident], profiles[ident]
                candidates = [candidate for candidate in record['candidates'].values() if candidate['profile'] == ident]
                if profile.get('enabled') is not True:
                    if live_terminal and any(c['lifecycle'] == 'live' for c in candidates):
                        row['observation'] = 'revoked-loaded'
                    continue
                current = [c for c in candidates if c['profile_revision'] == profile.get('revision')]
                if not current:
                    if record['seen_profiles'].get(ident) == profile.get('revision') and state['status'] == 'ambiguous':
                        row['ambiguous_panes'] += int(live_terminal)
                        row['observation'] = 'ambiguous'
                        row['reasons'] = sorted(set(row['reasons']) | set(state['issues']))[:16]
                    elif candidates:
                        row['reasons'] = sorted(set(row['reasons']) | {'older_revision_seen'})
                    continue
                if live_terminal and state['status'] == 'ambiguous':
                    row['ambiguous_panes'] += 1
                elif live_terminal and state['status'] == 'unique' and state['selection']['profile'] == ident:
                    row['unique_panes'] += 1
                row['reasons'] = sorted(set(row['reasons']) | set(state['issues']))[:16]
                if row['ambiguous_panes']:
                    row['observation'] = 'ambiguous'
                elif row['unique_panes']:
                    row['observation'] = 'observed'
                elif all(c['lifecycle'] == 'ended' for c in current):
                    row['observation'] = 'ended'
        for row in rows.values():
            row['state_facts'], row['state_reasons'] = [], []
        for key, reasons in list(self.state_errors.items()):
            _, ident, revision = key
            if ident not in rows or rows[ident]['revision'] != revision:
                self.state_errors.pop(key)
            else:
                rows[ident]['state_reasons'] = sorted(set(rows[ident]['state_reasons']) | set(reasons))
        for key, previous in list(self.state_facts.items()):
            resource = self.ext.resources.get(previous['resource']) or {}
            fact = state_fact(self.ext.value(REGISTRY, {}), self.catalogue, packet_for(previous), self.ext.epoch)
            if (fact is None or fact['profile'] not in rows or resource.get('kind') != 'terminal'
                    or resource.get('provider') != fact['binding']['provider'] or getattr(self.ext, 'degraded', False)):
                self.state_facts.pop(key)
                continue
            if previous.get('issues'):
                fact['state'], fact['issues'] = 'unknown', previous['issues']
            rows[fact['profile']]['state_facts'].append(fact)
        self.ext.publish(VIEW, {'v': 1, 'profiles': rows, 'state_overflow': self.state_overflow})


def main():
    ext = Extension('session-observer', event_types=['terminal.observation', 'entries', 'resource', 'resource.removed'])
    from pathlib import Path
    from session_observer_plugin import load_catalogue
    Observer(ext, load_catalogue(Path(__file__).resolve().parent / 'agent-integrations-assets.json'))
    ext.run()


if __name__ == '__main__':
    main()
