#!/usr/bin/env python3
"""Settings -> The vqro plugin: explicit per-profile feature consent, legacy-safe.

No writes/native probes on startup. Preview reads only the selected profile; Install
consumes a private one-shot plan after digest/identity CAS. Never auto-repair/replay.
"""
import json
import os
from pathlib import Path
import sys
import threading
import uuid
import shutil

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vqro_ext import Extension, VqroError, command_payload
from vqro_display import label
from agent_integrations_assets import Assets, LegacyUpdateAvailable, Unsupported, collisions, defaults
from agent_integrations_store import Store, REGISTRY, MAX_PROFILES, profile, UnsupportedConfigDirectory
from vqro_plugin import FEATURES, PACKAGES, parse_registry, feature_projection, installed_facts, migrate_registry, binding_for

DEFAULT_FEATURES = {feature: feature in ('identity_restore', 'state', 'inbox') for feature in FEATURES}
FEATURE_CONTEXT = {
    'identity_restore': 'pane-bound observation; restore has separate qualified native context',
    'state': 'pane-bound observation; identity/lifecycle are not prerequisites',
    'inbox': 'installed-selected launch, matching launch nonce/principal and current receive grant',
    'testing': 'installed-selected launch and explicit testing context',
    'accounts': 'installed-selected launch and account context; Pi1 1.5.2 only',
    'shared_tasks': 'locked OFF',
}


def plugin_profile(value):
    return profile(dict(value, v=2, integration='vqro-plugin', enabled=False, installed_asset_revision='',
                        package={'id': PACKAGES[value['runtime']][1], 'version': ''}, features=dict(DEFAULT_FEATURES),
                        lifecycle_qualified=False))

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
        ext.contribute({'view/' + PAGE: {'kind': 'panel', 'title': 'The vqro plugin', 'items': []},
                        'view/agent-integrations.preview': {'kind': 'panel',
                        'title': 'vqro plugin preview',
                        'items': [{'text': 'No preview requested. Choose a profile and Preview in The vqro plugin.'}]}})
        for name, method, title in [('show', self.show, 'Agent integrations: explicit per-profile Preview, Install and Remove'),
                ('configure', self.configure, 'Configure an identity-only integration profile'),
                ('add', self.add, 'Add an explicit runtime plugin profile'),
                ('features', self.features, 'Preview a vqro plugin feature change'),
                ('upgrade', self.upgrade, 'Revoke/remove a legacy observer and prepare an identity-only plugin upgrade'),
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
            return [plugin_profile(row) for row in defaults(self.home, self.environment,
                    on_unsupported=lambda identifier, raw, reason: self.unsupported_defaults.update({identifier: (raw, reason)}))]
        parsed = parse_registry(value)
        return [profile(row['descriptor']) for row in parsed['profiles'].values()]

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
                         'value': {'v': 2 if any(row['v'] == 2 for row in values) or (self.ext.value(REGISTRY) or {}).get('v') == 2 else 1,
                                   'profiles': values}}], 'vqro plugin: explicit profile consent')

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

    def plugin_items(self, value, observed):
        parsed = parse_registry({'v': 2, 'profiles': [value]})['profiles'][value['id']]
        try: catalogue = self.assets._catalogue()
        except (ValueError, OSError): catalogue = {}
        try: facts = installed_facts(parsed)
        except ValueError: facts = {'runtime': parsed['runtime'], 'native_mode': parsed['native_mode'], 'activation_source': 'installed'}
        installed = value.get('installed_native_tuple')
        version = installed.get('version_stdout') if isinstance(installed, dict) else None
        if not isinstance(version, str): version = 'not verified'
        items = [{'type': 'text', 'text': 'Package version (configured; receipt status above): ' + label(value['package']['version'] or 'not installed')},
                 {'type': 'text', 'text': 'Runtime version as installed: ' + label(version) + '; not current-process attestation.'}]
        for feature in FEATURES:
            projection = feature_projection(parsed, feature, catalogue, facts)
            reason = ', '.join(projection['reasons']) or 'policy only; native activation is separate'
            items.append({'type': 'text', 'text': feature + ' · requested ' + ('ON' if parsed['features'][feature] else 'OFF')
                          + ' · qualified ' + ('yes' if projection['qualified'] else 'not verified')
                          + ' · policy eligible ' + ('yes' if projection['admitted'] else 'no') + ' · ' + reason})
            items.append({'type': 'text', 'style': 'dim', 'text': 'Context prerequisites: ' + FEATURE_CONTEXT[feature]
                          + ' · current per-launch context: unknown/not assessed here; checked at launch/effect, never inferred from policy eligibility.'})
            if feature == 'identity_restore':
                claims = projection['qualification']
                items.append({'type': 'text', 'text': 'Identity reporting qualified: ' + str(projection['qualified'])
                              + ' · lifecycle qualified: ' + str(claims['lifecycle_qualified'])
                              + ' · exact-session resume qualified: ' + str(claims['resume_qualified'])
                              + ' · native loaded: not verified by these labels.'})
            locked = feature == 'shared_tasks' or feature == 'accounts' and parsed['runtime'] != 'pi1' or feature == 'inbox' and parsed['family'] == 'codex'
            if locked:
                items.append({'type': 'text', 'style': 'dim', 'text': feature + ': unavailable/locked OFF for this runtime.'})
            else:
                items.append({'text': 'Preview ' + feature + (' OFF' if parsed['features'][feature] else ' ON'),
                              'command': 'agent-integrations.features', 'args': {'id': value['id'], 'feature': feature, 'enabled': not parsed['features'][feature]}})
        if observed:
            facts = observed.get('state_facts')
            for fact in (facts if isinstance(facts, list) else [])[:128]:
                if isinstance(fact, dict):
                    items.append({'type': 'text', 'text': 'Partial last-received state (not foreground): '
                                  + label(str(fact.get('resource', 'unknown'))) + ' · ' + label(str(fact.get('state', 'unknown')))
                                  + ' · ' + label(str(fact.get('event', 'unreported')))})
            reasons = observed.get('state_reasons')
            if not isinstance(reasons, list): reasons = []
            if reasons: items.append({'type': 'text', 'style': 'warn', 'text': 'State not verified: ' + label(', '.join(str(reason) for reason in reasons[:32]))})
        items.append({'type': 'text', 'style': 'dim', 'text': 'Accounts: Pi1 1.5.2 only; no Pi 0.87 shim. Testing does not configure require_unit or veto prose. '
                      'Testing/accounts changes apply when the agent restarts; a running agent keeps its loaded set. No stop promise.'})
        return items

    def refresh(self, *_):
        items = [{'type': 'text', 'text': 'One vqro plugin per explicit runtime/profile. Desired, installed, qualified, policy eligible and observed are independent. '
                  'Preview -> Apply only; no startup migration/probe, grants or auth/model/session edits. Never put credentials in argv.'}]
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
                    elif value['v'] == 1 and observed['observation'] == 'observed' and value['lifecycle_qualified'] and (value['family'] != 'codex' or set(observed['events_observed']) == {'start', 'end'}):
                        status = 'observed'
                    elif observed['observation'] in ('ended', 'revoked-loaded'):
                        status += ' · ' + observed['observation']
                items += [{'type': 'separator'}, {'type': 'text', 'style': 'heading',
                          'text': label(value['id']) + ' · ' + status},
                          {'type': 'text', 'text': 'Runtime: ' + label(value.get('runtime', value['family'])) + ' · qualification mode: ' + value['native_mode'] + ' · approved argv: ' + json.dumps(value['executable_argv'])},
                          {'type': 'text', 'text': 'Resolved config: ' + label(value['config_dir'], 4096)},
                          {'type': 'text', 'text': 'Activation: ' + str(self.store.marker(value))},
                          {'type': 'text', 'text': 'Receipt: ' + str(self.store.receipt(value))}]
                recommendation = shutil.which(value['executable_argv'][0], path=self.environment.get('PATH', os.environ.get('PATH', '')))
                items.append({'type': 'text', 'style': 'dim', 'text': 'PATH recommendation only: ' + label(recommendation or 'not found') + ' · not qualification or automatic installation.'})
                if value['v'] == 2:
                    items += self.plugin_items(value, observed)
                else:
                    items.append({'type': 'text', 'text': 'Legacy observer: identity only; no plugin features implied.'})
                    items.append({'text': 'Revoke/remove legacy observer and prepare identity-only upgrade',
                                  'command': 'agent-integrations.upgrade', 'args': {'id': value['id']}})
                    if value['enabled']:
                        items.append({'text': 'Preview installed observer / check for upgrade',
                                      'command': 'agent-integrations.preview', 'args': {'id': value['id']}})
                if value['v'] == 1 and value['enabled'] and not value['lifecycle_qualified']:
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
        self.ext.publish(PAGE, {'title': 'The vqro plugin', 'items': items})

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
        if value['runtime'] not in PACKAGES:
            raise ValueError('select an explicitly supported runtime, never an alias')
        value = plugin_profile(dict(value, revision=1, native_mode='tui'))
        values = self.values()
        if len(values) >= MAX_PROFILES or any(row['id'] == value['id'] for row in values):
            raise ValueError('duplicate id or integration profile limit')
        self.save(values + [value], self.ext.version(REGISTRY))
        self.refresh()
        return {'profile': value['id'], 'state': 'off'}

    def features(self, args):
        feature, enabled = args.get('feature'), args.get('enabled')
        if feature not in FEATURES or type(enabled) is not bool or feature == 'shared_tasks':
            raise ValueError('explicit supported feature boolean required; shared tasks locked OFF')
        return self.preview({'id': args.get('id'), 'features': {feature: enabled}})

    def upgrade(self, args):
        with self.lock:
            self.authorize()
            old, _ = self.selected(args.get('id'))
            if old['v'] != 1: raise ValueError('select a legacy observer for explicit upgrade')
            if old['runtime'] not in PACKAGES: raise ValueError('legacy runtime requires explicit supported profile selection')
            catalogue = self.assets._catalogue()
            row = catalogue.get('runtimes', {}).get(old['runtime']) if catalogue.get('v') == 2 else None
            if not isinstance(row, dict) or not isinstance(row.get('package'), dict):
                raise ValueError('measured plugin package must be available before removing the legacy observer')
            package = row['package']
            candidate = migrate_registry({'v': 1, 'profiles': [old]}, old['id'], package)['profiles'][0]
            # The labelled command explicitly consents to revoke/selectively remove the old observer.
            removed = self.store.remove(old, self.publish_profile(old, self.ext.version(REGISTRY)))
            if removed.get('state') != 'off' and removed.get('cleanup_complete') is not True:
                raise ValueError('legacy cleanup is incomplete; upgrade remains unprepared')
            self.authorize()
            current, values = self.selected(old['id'])
            if current != dict(old, enabled=False):
                raise ValueError('legacy descriptor changed during removal; upgrade not published')
            candidate = profile(candidate)
            self.save([candidate if row['id'] == old['id'] else row for row in values], self.ext.version(REGISTRY))
            self.plans.clear(); self.refresh()
            return {'profile': candidate['id'], 'state': 'upgrade-prepared-off', 'features': candidate['features']}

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
        changed = dict(old, **{field: value}, revision=old['revision'] + 1)
        if old['v'] == 2:
            changed.update(installed_asset_revision='', package=dict(old['package'], version=''), lifecycle_qualified=False)
            changed.pop('installed_native_tuple', None)
        new = profile(changed)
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
            requests = args.get('features')
            if requests is not None:
                if (value['v'] != 2 or not isinstance(requests, dict) or not requests or set(requests) - set(FEATURES)
                        or any(type(flag) is not bool for flag in requests.values())
                        or requests.get('shared_tasks') is True
                        or requests.get('accounts') is True and value['runtime'] != 'pi1'
                        or requests.get('inbox') is True and value['family'] == 'codex'):
                    raise ValueError('feature selection is unavailable or malformed')
                candidate['features'] = dict(value['features'], **requests)
                if candidate['features'] != value['features']: candidate['revision'] += 1
            if receipt and (receipt.get('state') == 'off' or receipt.get('state') == 'revoked-loaded' and receipt.get('cleanup_complete') is True):
                candidate['revision'] = max(candidate['revision'], receipt['profile']['revision'] + 1)
            try:
                plan = self.assets.build(candidate, self.store, self.home)
            except (Unsupported, NotImplementedError) as error:
                updating_legacy = value['v'] == 1 and isinstance(error, LegacyUpdateAvailable)
                rows = [{'type': 'text', 'style': 'warn', 'text': label(str(error), 2048)},
                        {'type': 'text', 'text': 'No files changed. No hook trust or feature policy bypassed.'}]
                if updating_legacy:
                    rows.append({'text': 'Update available: upgrade to the vqro plugin',
                                 'command': 'agent-integrations.upgrade', 'args': {'id': value['id']}})
                self.ext.publish('agent-integrations.preview', {'title': 'Update available' if updating_legacy else 'Not supported yet', 'items': rows})
                return {'state': 'update-available' if updating_legacy else 'unsupported',
                        'client': {'popup': {'view': 'agent-integrations.preview', 'width': 120}}}
            token = uuid.uuid4().hex
            plan['registry_version'] = self.ext.version(REGISTRY)
            plan['original_profile'] = value
            self.plans.clear()  # One bounded consent plan, not retained binary/original copies per open profile.
            self.plans[token] = plan
            rows = [{'type': 'text', 'text': 'Exact selected profile: ' + value['id'] + '; revision ' + str(plan['profile']['revision'])},
                    {'type': 'text', 'text': 'Resolved config: ' + value['config_dir']},
                    {'type': 'text', 'text': 'Write-layout evidence ONLY (not feature/native-loaded/restore qualification): ' + json.dumps(plan.get('qualification'))},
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
            if plan['profile']['v'] == 2:
                for feature, projection in plan.get('features', {}).items():
                    rows.append({'type': 'text', 'text': feature + ': requested=' + str(projection.get('requested'))
                                 + ', qualified=' + str(projection.get('qualified')) + ', policy eligible=' + str(projection.get('admitted'))})
                rows.append({'type': 'text', 'style': 'warn', 'text': 'Testing/accounts applies when the agent restarts; the running loaded set is not stopped.'})
            rows.append({'type': 'text', 'style': 'warn', 'text': 'Only selected owned registrations are changed. Files are individually atomic, not one multi-file transaction; partial/uncertain state requires inspection. '
                         'Codex native /hooks approval is separate; no trust hashes or config.toml writes.'})
            if 'already_installed' in plan:
                rows.append({'type': 'text', 'text': 'Already installed unchanged; no write required.'})
            else:
                rows.append({'text': 'Install this exact preview', 'command': 'agent-integrations.install', 'args': {'preview': token}})
            self.ext.publish('agent-integrations.preview', {'title': 'Preview the vqro plugin' if value['v'] == 2 else 'Preview legacy identity-only observer', 'items': rows})
            return {'state': 'preview', 'client': {'popup': {'view': 'agent-integrations.preview', 'width': 140}}}

    def install(self, args):
        with self.lock:
            self.authorize()
            plan = self.plans.pop(args.get('preview'), None)
            if plan is None: raise ValueError('preview is missing/consumed; create a fresh preview, never replay install')
            current, _ = self.selected(plan['original_profile']['id'])
            if current != plan['original_profile'] or self.ext.version(REGISTRY) != plan['registry_version']:
                raise ValueError('integration descriptor changed after preview; no files written')
            planned = profile(plan['profile'])
            if planned['v'] != current['v']:
                raise ValueError('Preview schema changed; no legacy downgrade or implicit upgrade')
            verify_package = planned['v'] == 2  # mandatory from schema, NEVER an optional plan marker
            for source in plan.get('sources', []):
                if self.store.files.read(source['path'], content=source.get('content', True)) != source['snapshot']:
                    raise ValueError('packaged asset changed after preview; fresh consent required')
            identity = plan.get('executable_identity')
            if verify_package:
                if not isinstance(identity, dict): raise ValueError('Preview image verification context missing')
                from native_executable_identity import verify
                verify(identity['prefix'], identity['expected'], env=identity['env'])  # no process/version query
            publish = self.publish_profile(plan['original_profile'], plan['registry_version'])
            def verified_publish(value):
                if value['enabled'] and verify_package:
                    self.authorize()
                    from native_executable_identity import verify
                    verify(identity['prefix'], identity['expected'], env=identity['env'])
                    snapshot = self.assets.installed(value, self.store)
                    parsed = parse_registry({'v': 2, 'profiles': [value]})['profiles'][value['id']]
                    if (snapshot.get('bytes_verified') is not True or snapshot.get('kind') != 'installed-package'
                            or snapshot.get('binding') != binding_for(parsed, 'installed')):
                        raise ValueError('complete installed package verification refused')
                publish(value)
            result = self.store.install(plan, verified_publish)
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
