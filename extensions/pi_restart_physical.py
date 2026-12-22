"""One Pi-owned physical-source CAS for every restart producer; no policy or replay."""
import copy
import hashlib
import json
from vqro_ext import VqroError


class PhysicalRestarts:
    def __init__(self, ext):
        self.ext, self.registered = ext, False

    @staticmethod
    def key(source):
        return 'operational/pi-restart/attempts/' + hashlib.sha256(json.dumps(
            [source[name] for name in ('id', 'provider', 'instance', 'incarnation')], sort_keys=True).encode()).hexdigest()

    def read(self, source):
        if not self.registered:
            self.ext.vqro.call('operational.register', {'name': 'pi-restart'})
            self.registered = True
        key = self.key(source)
        answer = self.ext.vqro.call('operational.get', {'domain': 'pi-restart', 'key': key})
        if not isinstance(answer, dict) or answer.get('epoch') != self.ext.epoch or 'entry' not in answer:
            raise VqroError('Physical restart journal is unavailable in this core epoch.', 'unavailable')
        return key, answer['entry']

    def write(self, key, version, value, note):
        epoch = value.get('core_epoch')
        if not isinstance(epoch, str) or not epoch or epoch != self.ext.epoch:
            raise VqroError('Physical restart belongs to another core epoch; nothing dispatched.', 'conflict')
        answer = self.ext.vqro.call('operational.apply', {'domain': 'pi-restart', 'ops': [
            {'op': 'set', 'key': key, 'expect': version, 'value': value}], 'note': note})
        next_version = next((row.get('version') for row in answer.get('changes', []) if row.get('key') == key), None)
        if type(next_version) is not int or next_version <= version or self.ext.epoch != epoch:
            raise VqroError('Physical restart CAS acknowledgement is unconfirmed; nothing dispatched.', 'indeterminate')
        return {'key': key, 'version': next_version, 'value': copy.deepcopy(value)}

    def claim(self, value):
        key, entry = self.read(value['source'])
        if entry is not None and (entry.get('value') or {}).get('state') != 'rejected':
            raise VqroError('This physical Pi source is already claimed; inspect it, never replay.', 'conflict')
        return self.write(key, entry['version'] if entry else 0, dict(value, state='claimed', core_epoch=self.ext.epoch),
                          'pi: claim physical restart source before authorization')

    def prepare_dispatch(self, acknowledged):
        key, entry = self.read(acknowledged['value']['source'])
        if (entry is None or entry['version'] != acknowledged['version'] or entry['value'] != acknowledged['value']
                or entry['value'].get('state') != 'claimed'):
            raise VqroError('Physical dispatch preparation was consumed or changed; keep its fence.', 'conflict')
        return self.write(key, entry['version'], dict(entry['value'], state='claimed_for_dispatch'),
                          'pi: begin one public account dispatch handoff; no rejection release')

    def dispatch(self, acknowledged, **updates):
        key, entry = self.read(acknowledged['value']['source'])
        if (key != acknowledged['key'] or entry is None or entry['version'] != acknowledged['version']
                or entry['value'] != acknowledged['value'] or entry['value'].get('state') not in ('claimed', 'claimed_for_dispatch')):
            raise VqroError('Physical restart dispatch was consumed or changed; never replay.', 'conflict')
        return self.write(key, entry['version'], dict(entry['value'], **updates, state='attempted'),
                          'pi: consume acknowledged physical restart dispatch')

    def cancel(self, acknowledged):
        key, entry = self.read(acknowledged['value']['source'])
        if entry is None or entry['version'] != acknowledged['version'] or entry['value'] != acknowledged['value']:
            raise VqroError('Physical restart may already be dispatched; cancellation cannot release it.', 'indeterminate')
        if entry['value'].get('state') != 'claimed':
            raise VqroError('Only an undispatched physical claim can be cancelled.', 'conflict')
        return self.write(key, entry['version'], dict(entry['value'], state='rejected'),
                          'pi: acknowledged cancellation before physical dispatch')

    def reject_account_dispatch(self, acknowledged):
        """Only the managed stop producer may attest no native call was made."""
        key, entry = self.read(acknowledged['value']['source'])
        if (entry is None or entry['version'] != acknowledged['version'] or entry['value'] != acknowledged['value']
                or entry['value'].get('purpose') != 'error_account'
                or entry['value'].get('state') != 'claimed'):
            raise VqroError('Account dispatch is uncertain or changed; its physical fence stays held.', 'indeterminate')
        return self.write(key, entry['version'], dict(entry['value'], state='rejected'),
                          'pi: managed account producer confirms refusal before any native stop')

    def consume_account_launch(self, source, token, *, bindings=None):
        """Keep the existing positive-exit/unused account-slot recovery, never stop again."""
        key, entry = self.read(source)
        if entry is None or entry['value'].get('state') == 'rejected':
            # Pre-upgrade account recovery has no physical journal yet. Caller
            # already proved successful old exit and validated its UNUSED slot.
            acknowledged = self.claim({'purpose': 'error_account', 'ticket': 'account:' + token,
                                       'source': source, 'account_claim': token, 'launch_only': True})
            acknowledged = self.dispatch(acknowledged)
            entry = {'version': acknowledged['version'], 'value': acknowledged['value']}
        value = entry['value']
        if (value.get('purpose') != 'error_account' or value.get('account_claim') != token
                or value.get('ticket') != 'account:' + token or value.get('state') != 'attempted'
                or value.get('source') != source or value.get('launch_claimed')):
            raise VqroError('Physical source belongs to another or uncertain restart; no account launch.', 'conflict')
        pinned = value.get('bindings', bindings)
        return self.write(key, entry['version'], dict(value, launch_claimed=True, bindings=pinned),
                          'pi: consume one account replacement launch after positive old exit')
