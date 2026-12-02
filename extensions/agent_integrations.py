#!/usr/bin/env python3
"""Settings -> Agent integrations: explicit per-profile identity-only consent.

No writes/native probes on startup. Preview reads only the selected profile; Install
consumes a private one-shot plan after digest/identity CAS. Never auto-repair/replay.
"""
import json
import os
from pathlib import Path
import sys
import threading
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vqro_ext import Extension, VqroError, command_payload
from vqro_display import label
from agent_integrations_assets import Assets, Unsupported, collisions, defaults
from agent_integrations_store import Store, REGISTRY, MAX_PROFILES, profile, UnsupportedConfigDirectory

PAGE = 'settings.page.agent-integrations'
STATUS = 'agent-integrations-status'


class Integrations:
    def __init__(self, ext, *, home=None, environment=None, store=None, assets=None):
        self.ext = ext
        self.home = Path(home or Path.home())
        self.environment = dict(os.environ if environment is None else environment)
        self.store = store or Store(ext.info['state_dir'])
        self.assets = assets or Assets(Path(__file__).resolve().parent)
        self.plans = {}
        self.unsupported_defaults = {}
        self.lock = threading.RLock()
        ext.contribute({'view/agent-integrations.preview': {'kind': 'panel',
                        'title': 'Agent integration preview',
                        'items': [{'text': 'No preview requested. Choose a profile and Preview in Agent integrations.'}]}})
        for name, method, title in [('show', self.show, 'Agent integrations: explicit per-profile Preview, Install and Remove'),
                ('configure', self.configure, 'Configure an identity-only integration profile'),
                ('add', self.add, 'Add an explicit runtime integration profile'),
                ('prefer', self.prefer, 'Choose preferred resume profile for shared native config'),
                ('preview', self.preview, 'Preview exact integration changes without installing'),
                ('install', self.install, 'Install only a current consent-bound integration preview'),
                ('remove', self.remove, 'Revoke and selectively remove an integration')]:
            ext.command('agent-integrations.' + name, title)(method)
        ext.on_event(self.event)

    def authorize(self):
        self.ext.fresh()  # command delivery is not an authoritative cache cut
        if getattr(self.ext, 'degraded', None):
            raise VqroError('workspace state is degraded; no native configuration access is admitted', 'unavailable')
        caller = self.ext.caller()
        if not self.ext.owner() or caller.get('actor') != self.ext.owner():
            raise VqroError('native configuration consent requires the workspace owner', 'forbidden')

    def values(self):
        value = self.ext.value(REGISTRY)
        self.unsupported_defaults.clear()
        if value is None:
            return defaults(self.home, self.environment, on_unsupported=lambda identifier, raw, reason:
                            self.unsupported_defaults.update({identifier: (raw, reason)}))
        if not isinstance(value, dict) or value.get('v') != 1 or not isinstance(value.get('profiles'), list) or len(value['profiles']) > MAX_PROFILES:
            raise ValueError('integration registry is invalid; no native configuration read')
        rows = [profile(row) for row in value['profiles']]
        if len({row['id'] for row in rows}) != len(rows):
            raise ValueError('duplicate integration profile ids')
        return rows

    def selected(self, identifier):
        rows = self.values()
        matches = [row for row in rows if row['id'] == identifier]
        if len(matches) != 1:
            if identifier in self.unsupported_defaults:
                raise UnsupportedConfigDirectory(self.unsupported_defaults[identifier][1])
            raise ValueError('select an explicit integration profile')
        return matches[0], rows

    def save(self, values, expected):
        self.ext.apply([{'op': 'set', 'key': REGISTRY, 'expect': expected,
                         'value': {'v': 1, 'profiles': values}}], 'agent integrations: explicit profile consent')

    def replace_profile(self, value):
        old, values = self.selected(value['id'])
        values = [value if row['id'] == old['id'] else row for row in values]
        self.save(values, self.ext.version(REGISTRY))

    def publish_profile(self, original, expected_version):
        intended, first = original, True
        def publish(value):
            nonlocal intended, first
            # Re-read after an uncertain acknowledgement before a NEW safety revocation; never
            # replay an install or overwrite a human-edited descriptor/another profile.
            self.authorize()
            current, values = self.selected(original['id'])
            version = self.ext.version(REGISTRY)
            if current not in (original, intended) or first and version != expected_version:
                first = False
                raise ValueError('integration descriptor changed during filesystem work')
            intended, first = value, False
            if current != value:
                self.save([value if row['id'] == original['id'] else row for row in values], version)
        return publish

    def observation(self, value):
        live = self.ext.live.get(STATUS)
        if not isinstance(live, dict) or live.get('v') != 1 or not isinstance(live.get('profiles'), dict):
            return None
        row = live['profiles'].get(value['id'])
        if (not isinstance(row, dict) or row.get('revision') != value['revision']
                or row.get('observation') not in ('unobserved', 'observed', 'ambiguous', 'ended', 'revoked-loaded')):
            return None
        if any(type(row.get(key)) is not int or not 0 <= row[key] <= 4096 for key in ('unique_panes', 'ambiguous_panes')):
            return None
        events = row.get('events_observed')
        if not isinstance(events, list) or any(event not in ('start', 'end') for event in events):
            return None
        return row

    def refresh(self, *_):
        items = [{'type': 'text', 'text': 'Identity-only session observation. Off until Preview -> Install. '
                  'No input, inbox, grants, auth/model/session stores or shell-startup edits. Never put credentials in argv. Existing shells are not reopened.'}]
        try:
            values = self.values()
            for identifier, (raw, reason) in self.unsupported_defaults.items():
                items += [{'type': 'text', 'style': 'warn', 'text': identifier + ' · ' + reason},
                          {'type': 'text', 'text': 'Raw override (not substituted): ' + json.dumps(str(raw), ensure_ascii=True)},
                          {'type': 'text', 'text': 'No native file was read. Add an explicit supported profile to select another directory.'}]
            groups = collisions(values)
            for value in values:
                status = self.store.status(value)
                observed = self.observation(value)
                if value['enabled'] and status != 'partial/conflict' and observed:
                    if observed['observation'] == 'ambiguous':
                        status += ' · ambiguous panes'
                    elif observed['observation'] == 'observed' and value['lifecycle_qualified'] and (value['family'] != 'codex' or set(observed['events_observed']) == {'start', 'end'}):
                        status = 'observed'
                    elif observed['observation'] in ('ended', 'revoked-loaded'):
                        status += ' · ' + observed['observation']
                items += [{'type': 'separator'}, {'type': 'text', 'style': 'heading',
                          'text': label(value['id']) + ' · ' + status},
                          {'type': 'text', 'text': 'Runtime: ' + label(value.get('runtime', value['family'])) + ' · qualification mode: ' + value['native_mode'] + ' · approved argv: ' + json.dumps(value['executable_argv'])},
                          {'type': 'text', 'text': 'Resolved config: ' + label(value['config_dir'], 4096)},
                          {'type': 'text', 'text': 'Activation: ' + str(self.store.marker(value))},
                          {'type': 'text', 'text': 'Receipt: ' + str(self.store.receipt(value))}]
                if value['enabled'] and not value['lifecycle_qualified']:
                    items.append({'type': 'text', 'style': 'warn', 'text': 'End/liveness is not qualified; start-only identity is not automatic-restore eligibility.'})
                if observed:
                    items.append({'type': 'text', 'text': f"Observed: {observed['unique_panes']} unique panes, {observed['ambiguous_panes']} ambiguous panes; native events: "
                                  + ', '.join(observed['events_observed']) + '. Missing end evidence is not end-hook coverage.'})
                if any(value in group for group in groups):
                    items.append({'type': 'text', 'style': 'warn', 'text': 'Shared config directory: an explicit preferred resume profile is required.'})
                    items.append({'text': 'Use this profile for resume', 'command': 'agent-integrations.prefer', 'args': {'id': value['id']}})
                if not value['enabled']:
                    items += [{'text': 'Config directory...', 'input': 'Exact absolute native config directory',
                               'command': 'agent-integrations.configure', 'args': {'id': value['id'], 'field': 'config_dir'}},
                              {'text': 'Approved executable argv...', 'input': 'JSON array: one executable, or catalogue-qualified loader + absolute script; no flags or credentials',
                               'command': 'agent-integrations.configure', 'args': {'id': value['id'], 'field': 'executable_argv'}},
                              {'text': 'Preview', 'command': 'agent-integrations.preview', 'args': {'id': value['id']}}]
                if status != 'off':
                    items.append({'text': 'Remove (revoke first; preserve human edits)', 'command': 'agent-integrations.remove', 'args': {'id': value['id']}})
            items.append({'text': 'Add explicit profile...', 'input': 'JSON {id,family,runtime,executable_argv,config_dir}; hand-typed TUI mode only',
                          'command': 'agent-integrations.add'})
            items += [{'type': 'separator'}, {'type': 'text', 'style': 'dim', 'text': 'Codex native /hooks approval is separate; installed is not observed/restorable. '
                       'Cached producers may still send local metadata until your next native reload/restart; revocation disables consumer eligibility, not wire emission. '
                       'Windows and unqualified native versions are not supported yet.'}]
        except (ValueError, OSError, NotImplementedError) as error:
            items.append({'type': 'text', 'style': 'warn', 'text': label(str(error), 1024)})
        self.ext.publish(PAGE, {'title': 'Agent integrations', 'items': items})

    def event(self, kind, data):
        if (kind == 'missed' or kind == 'entries' and any(change['key'] == REGISTRY for change in data.get('changes', []))
                or kind == 'view.content' and data.get('view') == STATUS):
            self.refresh()

    def show(self, args):
        self.refresh()
        return {'client': {'popup': {'view': PAGE, 'width': 120}}}

    def add(self, args):
        with self.lock:
            self.authorize()
            return self._add(args)

    def _add(self, args):
        value = json.loads(args.get('value', ''))
        if not isinstance(value, dict) or set(value) != {'id', 'family', 'runtime', 'executable_argv', 'config_dir'}:
            raise ValueError('explicit id, runtime family/name, argv and config directory required; only TUI profiles are readied')
        value = profile(dict(value, v=1, revision=1, integration='identity-only', enabled=False, installed_asset_revision='', native_mode='tui'))
        values = self.values()
        if len(values) >= MAX_PROFILES or any(row['id'] == value['id'] for row in values):
            raise ValueError('duplicate id or integration profile limit')
        self.save(values + [value], self.ext.version(REGISTRY))
        self.refresh()
        return {'profile': value['id'], 'state': 'off'}

    def configure(self, args):
        with self.lock:
            self.authorize()
            return self._configure(args)

    def _configure(self, args):
        args = command_payload(args)
        old, values = self.selected(args.get('id'))
        field = args.get('field')
        if field not in ('config_dir', 'executable_argv'):
            raise ValueError('only explicit config directory and literal argv can be configured; native-mode proof is not a user toggle')
        value = args.get('value')
        if field == 'executable_argv': value = json.loads(value)
        new = profile(dict(old, **{field: value}, revision=old['revision'] + 1))
        if old['enabled'] or self.store.status(old) not in ('off', 'revoked-loaded'):
            raise ValueError('remove/resolve the existing installation before reconfiguring')
        self.save([new if row['id'] == old['id'] else row for row in values], self.ext.version(REGISTRY))
        self.plans.clear()
        self.refresh()
        return {'profile': new['id'], 'state': 'off'}

    def prefer(self, args):
        with self.lock:
            self.authorize()
            return self._prefer(args)

    def _prefer(self, args):
        chosen, values = self.selected(args.get('id'))
        group = next((group for group in collisions(values) if chosen in group), [chosen])
        if any(row['enabled'] for row in group):
            raise ValueError('remove the installed shared-directory profile before changing resume preference')
        ids = {row['id'] for row in group}
        self.save([dict(row, preferred_resume=row['id'] == chosen['id']) if row['id'] in ids else row for row in values], self.ext.version(REGISTRY))
        self.plans.clear()
        self.refresh()
        return {'preferred_resume': chosen['id']}

    def preview(self, args):
        with self.lock:
            self.authorize()
            value, values = self.selected(args.get('id'))
            for group in collisions(values):
                if value in group and (sum(row.get('preferred_resume') is True for row in group) != 1 or value.get('preferred_resume') is not True):
                    raise Unsupported('choose this profile explicitly as the shared-directory resume profile before preview')
            receipt = self.store._json(self.store.receipt(value))
            candidate = dict(value)
            if receipt and (receipt.get('state') == 'off' or receipt.get('state') == 'revoked-loaded' and receipt.get('cleanup_complete') is True):
                candidate['revision'] = max(candidate['revision'], receipt['profile']['revision'] + 1)
            try:
                plan = self.assets.build(candidate, self.store, self.home)
            except (Unsupported, NotImplementedError) as error:
                self.ext.publish('agent-integrations.preview', {'title': 'Not supported yet', 'items': [
                    {'type': 'text', 'style': 'warn', 'text': label(str(error), 2048)},
                    {'type': 'text', 'text': 'No files changed. No hook trust or feature policy bypassed.'}]})
                return {'state': 'unsupported', 'client': {'popup': {'view': 'agent-integrations.preview', 'width': 120}}}
            token = uuid.uuid4().hex
            plan['registry_version'] = self.ext.version(REGISTRY)
            plan['original_profile'] = value
            self.plans.clear()  # One bounded consent plan, not retained binary/original copies per open profile.
            self.plans[token] = plan
            rows = [{'type': 'text', 'text': 'Exact selected profile: ' + value['id'] + '; revision ' + str(plan['profile']['revision'])},
                    {'type': 'text', 'text': 'Resolved config: ' + value['config_dir']},
                    {'type': 'text', 'text': 'Qualification (not native trust or future restore): ' + json.dumps(plan.get('qualification'))},
                    {'type': 'text', 'text': 'End/liveness qualified: ' + str(plan['profile']['lifecycle_qualified']) + ' (independent of installation qualification)'},
                    {'type': 'text', 'text': 'Approved resume command: ' + json.dumps(plan.get('resume'))}]
            for change in plan['changes']:
                rows += [{'type': 'text', 'style': 'heading', 'text': change['path']},
                         {'type': 'text', 'text': f"Mode {change['before'].get('mode', 0):04o} -> {change['mode']:04o}; SHA-256 {change['after_sha256']}"}]
                diff = ('Reusing identical shared executable; not rewritten or removed.' if change.get('reuse') else
                        json.dumps(change['diff'], ensure_ascii=False) if change['diff'] is not None
                        else 'Exact binary bytes identified by SHA-256; no runtime or model launch.')
                rows.extend({'type': 'text', 'text': diff[start:start + 8000]} for start in range(0, len(diff), 8000))
            if 'activation_diff' in plan:
                rows.append({'type': 'text', 'text': 'Activation exact byte diff: ' + json.dumps(plan['activation_diff'], ensure_ascii=False)})
            directories = set()
            targets = [(change['path'], change['before']) for change in plan['changes']]
            if 'activation' in plan:
                targets.append((plan['activation'], plan['activation_before']))
            for path, before in targets:
                parts = Path(path).parent.parts
                directories.update(str(Path(*parts[:index + 1])) for index in range(len(before.get('parents', [])) + 1, len(parts)))
            for directory in sorted(directories):
                rows.append({'type': 'text', 'text': 'Create directory: ' + directory + ' · mode 0700'})
            for field in ('activation', 'backup', 'journal', 'receipt', 'lock'):
                if field in plan: rows.append({'type': 'text', 'text': field + ': ' + plan[field] + ' · mode 0600'})
            rows.append({'type': 'text', 'style': 'warn', 'text': 'Start AND end hooks are included. Files are individually atomic, not one multi-file transaction; partial/uncertain state requires inspection. '
                         'Codex: approve exact definitions using native /hooks separately; no trust hashes or config.toml writes.'})
            if 'already_installed' in plan:
                rows.append({'type': 'text', 'text': 'Already installed unchanged; no write required.'})
            else:
                rows.append({'text': 'Install this exact preview', 'command': 'agent-integrations.install', 'args': {'preview': token}})
            self.ext.publish('agent-integrations.preview', {'title': 'Preview identity-only integration', 'items': rows})
            return {'state': 'preview', 'client': {'popup': {'view': 'agent-integrations.preview', 'width': 140}}}

    def install(self, args):
        with self.lock:
            self.authorize()
            plan = self.plans.pop(args.get('preview'), None)
            if plan is None: raise ValueError('preview is missing/consumed; create a fresh preview, never replay install')
            current, _ = self.selected(plan['original_profile']['id'])
            if current != plan['original_profile'] or self.ext.version(REGISTRY) != plan['registry_version']:
                raise ValueError('integration descriptor changed after preview; no files written')
            for source in plan.get('sources', []):
                if self.store.files.read(source['path'], content=source.get('content', True)) != source['snapshot']:
                    raise ValueError('packaged asset changed after preview; fresh consent required')
            result = self.store.install(plan, self.publish_profile(plan['original_profile'], plan['registry_version']))
            self.refresh()
            return {'state': result['state']}

    def remove(self, args):
        with self.lock:
            self.authorize()
            value, _ = self.selected(args.get('id'))
            result = self.store.remove(value, self.publish_profile(value, self.ext.version(REGISTRY)))
            self.plans.clear()
            self.refresh()
            return {'state': result['state']}


def main():
    ext = Extension('agent-integrations', event_types=['entries', 'view.content'], view_content={'names': [STATUS]})
    if sys.platform not in ('linux', 'darwin'):
        ext.run(on_ready=lambda: ext.publish(PAGE, {'title': 'Agent integrations', 'items': [
            {'type': 'text', 'text': 'Unsupported on this platform; no native configuration read or changed.'}]}))
    else:
        try:
            app = Integrations(ext)
        except NotImplementedError as error:
            ext.run(on_ready=lambda: ext.publish(PAGE, {'title': 'Agent integrations', 'items': [
                {'type': 'text', 'text': 'Unsupported filesystem capabilities: ' + str(error)}]}))
        else:
            ext.run(on_ready=app.refresh)


if __name__ == '__main__': main()
