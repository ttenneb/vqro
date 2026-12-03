"""Consent-bound install journal and selective removal for identity-only integrations.

Only explicit install/remove commands call this module. No discovery, background repair,
credential access, runtime launch, or retry of a possibly completed write.
"""
import base64
import json
import os
from pathlib import Path
import re
import unicodedata
import uuid
from contextlib import contextmanager

from agent_integrations_files import Files, absolute, digest, MAX_BYTES
from agent_integrations_json import Document, merge_hooks, remove_hooks

REGISTRY = 'doc/settings/agent-integrations'
MAX_PROFILES = 32


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()


class UnsupportedConfigDirectory(ValueError):
    pass


def config_directory(value, family):
    # Claude2.1.329 selects the raw override with ??, then NFC and Node path.join.
    # Match the transcript reader's qualified subset; never guess/normalize another root.
    claude = family == 'claude-code'
    if claude and (not isinstance(value, str) or not value or not value.isascii()
                   or unicodedata.normalize('NFC', value) != value or '//' in value
                   or any(part in ('.', '..') for part in value.split('/'))):
        raise UnsupportedConfigDirectory('unsupported config directory: exact Claude mapping requires a nonempty ASCII, non-dot absolute path')
    try:
        absolute(value)
    except (TypeError, ValueError):
        if claude:
            raise UnsupportedConfigDirectory('unsupported config directory: exact Claude mapping is unqualified') from None
        raise
    return value


def profile(value):
    if isinstance(value, dict) and type(value.get('v')) is int and value['v'] == 2:
        from vqro_plugin import parse_registry
        parsed = next(iter(parse_registry({'v': 2, 'profiles': [value]})['profiles'].values()))
        config_directory(parsed['config_dir'], parsed['family'])
        return dict(parsed['descriptor'], lifecycle_qualified=value.get('lifecycle_qualified', False), native_mode=parsed['native_mode'])
    if not isinstance(value, dict) or value.get('v') != 1 or value.get('integration') != 'identity-only':
        raise ValueError('only version 1 identity-only profiles are supported')
    if not isinstance(value.get('id'), str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', value['id']):
        raise ValueError('profile id must be a safe literal identifier')
    if type(value.get('revision')) is not int or not 1 <= value['revision'] <= 2**53 - 1:
        raise ValueError('profile revision must be a positive bounded integer')
    if value.get('family') not in ('claude-code', 'pi', 'codex'):
        raise ValueError('runtime family not supported yet')
    if (not isinstance(value.get('runtime'), str) or not 1 <= len(value['runtime'].encode()) <= 128
            or any(ord(char) < 32 or 127 <= ord(char) < 160 for char in value['runtime'])):
        raise ValueError('explicit bounded runtime name required')
    argv = value.get('executable_argv')
    if not isinstance(argv, list) or not 1 <= len(argv) <= 2 or any(not isinstance(word, str) or not word
            or word.startswith('-') or len(word.encode()) > 4096 or any(ord(c) < 32 or 127 <= ord(c) < 160 for c in word) for word in argv):
        raise ValueError('approve one executable or a catalogue-qualified loader + script, never prompt/auth/session/subcommand flags')
    if len(argv) == 2:
        absolute(argv[0])
        absolute(argv[1])  # exact absolute loader + script; no eval/command string/subcommand suffix
    config_directory(value.get('config_dir', ''), value['family'])
    if not isinstance(value.get('installed_asset_revision'), str) or len(value['installed_asset_revision'].encode()) > 256:
        raise ValueError('bounded asset revision required')
    if type(value.get('enabled')) is not bool:
        raise ValueError('explicit enabled boolean required')
    if value['enabled'] and not value['installed_asset_revision']:
        raise ValueError('an enabled profile requires a qualified asset revision')
    if type(value.get('lifecycle_qualified', False)) is not bool:
        raise ValueError('lifecycle qualification is an explicit boolean, default false')
    mode = value.get('native_mode', 'unqualified')
    if not isinstance(mode, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', mode):
        raise ValueError('native qualification mode must be explicit, missing means unqualified')
    return dict(value, lifecycle_qualified=value.get('lifecycle_qualified', False), native_mode=mode)


def activation(value, enabled):
    result = {key: value[key] for key in ('v', 'id', 'revision', 'family', 'integration', 'installed_asset_revision')} | {'enabled': enabled}
    if value['v'] == 2:
        from vqro_plugin import parse_registry
        parsed = next(iter(parse_registry({'v': 2, 'profiles': [value]})['profiles'].values()))
        result.update(package=parsed['package'], features=parsed['features'])
    return canonical(result)


def byte_diff(before, after):
    """Only creation of owned content. Existing private data REQUIRES ownership edit spans."""
    before, after = before or b'', after or b''
    if before == after: return []
    if before:
        raise ValueError('existing private content requires ownership-recorded edit spans, never generic alignment')
    if len(after) > 256 * 1024:
        raise ValueError('exact integration text diff exceeds 256 KiB; configuration left unchanged')
    return [{'before_offset': 0, 'before_end': 0, 'after_offset': 0, 'after_end': len(after),
             'removed': '', 'added': after.decode('utf-8', 'strict')}]


def marker_diff(before, after):
    """Whole replacement is safe only for this exact nonsecret declaration-owned schema."""
    keys = {'v', 'id', 'revision', 'family', 'integration', 'enabled', 'installed_asset_revision'}
    for data in (before, after):
        if data is None: continue
        value = Document(data).value
        v2 = type(value.get('v')) is int and value['v'] == 2
        if v2:
            from vqro_plugin import FEATURES, PACKAGES
            package, features = value.get('package'), value.get('features')
            if (not isinstance(package, dict) or set(package) != {'id', 'version'}
                    or (value.get('family'), package.get('id')) not in set(PACKAGES.values())
                    or not isinstance(package.get('version'), str) or not 1 <= len(package['version'].encode()) <= 128
                    or not isinstance(features, dict) or set(features) != set(FEATURES)
                    or any(type(flag) is not bool for flag in features.values())):
                raise ValueError('activation marker was modified; inspect privately')
        if (set(value) != keys | ({'package', 'features'} if v2 else set())
                or value.get('v') != (2 if v2 else 1)
                or value.get('integration') != ('vqro-plugin' if v2 else 'identity-only')
                or not isinstance(value.get('id'), str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', value['id'])
                or type(value.get('revision')) is not int or value['revision'] < 1
                or value.get('family') not in ('claude-code', 'pi', 'codex') or type(value.get('enabled')) is not bool
                or not isinstance(value.get('installed_asset_revision'), str) or not 1 <= len(value['installed_asset_revision'].encode()) <= 256):
            raise ValueError('activation marker was modified; inspect privately before a new consent decision')
    return [{'before_offset': 0, 'before_end': len(before or b''), 'after_offset': 0, 'after_end': len(after),
             'removed': (before or b'').decode(), 'added': after.decode()}]


class Store:
    def __init__(self, state_root, files=None, fault=None):
        self.files = files or Files()
        self.root = absolute(state_root) / 'integrations'
        self.fault = fault or (lambda stage: None)

    def directory(self, value):
        return self.root / 'profiles' / value['id']

    def marker(self, value):
        return self.directory(value) / 'activation.json'

    def receipt(self, value):
        return self.directory(value) / 'receipt.json'

    def _json(self, path, *, with_snapshot=False):
        snapshot = self.files.read(path)
        data = self.files.bytes(snapshot)
        if snapshot['exists'] and snapshot['mode'] != 0o600:
            raise ValueError('private integration metadata permissions changed; inspect without rewriting')
        value = Document(data, max_bytes=MAX_BYTES).value if data is not None else None
        return (snapshot, value) if with_snapshot else value

    def status(self, value):
        record = self._json(self.receipt(value))
        if not record:
            return 'off'
        state = record.get('state', 'partial/conflict')
        if state not in ('off', 'partial/conflict', 'revoked-loaded', 'installed-unobserved', 'installed; awaiting native trust'):
            return 'partial/conflict'
        if (not value['enabled'] and state in ('installed-unobserved', 'installed; awaiting native trust')
                or state == 'revoked-loaded' and record.get('cleanup_complete') is not True):
            return 'partial/conflict'
        return state

    def _target(self, value, path, role):
        """Finite native footprint, shared by admission and removal before target reads."""
        path = absolute(path)
        if role == 'config':
            name = {'claude-code': 'settings.json', 'codex': 'hooks.json'}.get(value['family'])
            if not name or path != Path(value['config_dir']) / name:
                raise ValueError('only selected native hook settings may be edited')
            return False
        if role != 'asset':
            raise ValueError('unsupported integration write role')
        if value['v'] == 1:
            shared = path == self.root / 'bin/vqro-session-report'
            if not shared and path != Path(value['config_dir']) / 'extensions/vqro-session.ts':
                raise ValueError('asset target outside approved locations')
            return shared
        if value['family'] == 'pi' and path == Path(value['config_dir']) / 'extensions/vqro/index.ts':
            return False
        from vqro_plugin_plan import ALLOWED_ASSETS
        root = self.root / 'packages' / value['package']['id']
        try: relative = path.relative_to(root)
        except ValueError: raise ValueError('asset target outside approved package locations') from None
        if (len(relative.parts) < 2 or not re.fullmatch(r'[a-f0-9]{64}', relative.parts[0])
                or relative.as_posix().split('/', 1)[1] not in ALLOWED_ASSETS[value['runtime']]):
            raise ValueError('asset target outside finite authenticated package footprint')
        return True  # immutable code stays for cached native loaders; never automatically GC

    def _receipt_files_match(self, value, entries):
        if not isinstance(entries, list): return False
        for row in entries:
            if not isinstance(row, dict) or bool(row.get('shared')) != self._target(value, row.get('path'), row.get('role')):
                raise ValueError('private receipt target/classification changed')
            now = self.files.read(row['path'], content=False)
            if now.get('sha256') != row.get('after_sha256') or now.get('mode') != row.get('mode'):
                return False
        return True

    def preview(self, value, writes, *, fragments=None, owner_command=None, update=False):
        value = profile(value)
        if type(update) is not bool:
            raise ValueError('explicit update boolean required')
        if value['v'] == 2:
            from vqro_plugin import parse_registry, installed_facts
            parsed = next(iter(parse_registry({'v': 2, 'profiles': [value]})['profiles'].values()))
            installed_facts(parsed)  # provenance shape only; caller owns capture/qualification/source CAS
        receipt_before, existing = self._json(self.receipt(value), with_snapshot=True)
        replaces, retained, retained_sources, old_files = None, {}, [], {}
        selective = False
        if update:
            if (value['v'] != 2 or not existing or existing.get('state') not in
                    ('installed-unobserved', 'installed; awaiting native trust')):
                raise ValueError('update requires a verified installed v2 receipt')
            old = profile(existing['profile'])
            fixed = ('v', 'id', 'family', 'runtime', 'integration', 'executable_argv', 'config_dir', 'native_mode')
            if old['v'] != 2 or any(old.get(key) != value.get(key) for key in fixed) or value['revision'] <= old['revision']:
                raise ValueError('feature update requires the same native profile and a newer revision')
            if (not isinstance(existing.get('nonce'), str) or not re.fullmatch(r'[0-9a-f]{32}', existing['nonce'])
                    or existing.get('backup') != str(self.directory(value) / ('originals-' + existing['nonce'] + '.json'))
                    or digest(canonical(existing.get('fragments'))) != existing.get('fragments_sha256')):
                raise ValueError('retained update receipt/originals changed')
            snapshot = self.files.read(existing['backup'])
            if not snapshot['exists'] or snapshot['mode'] != 0o600 or snapshot['sha256'] != existing.get('backup_sha256'):
                raise ValueError('retained update originals changed')
            retained = Document(self.files.bytes(snapshot), max_bytes=MAX_BYTES).value
            retained_sources = [{'path': existing['backup'], 'snapshot': snapshot}]
            for row in existing['files']:
                if bool(row.get('shared')) != self._target(old, row['path'], row['role']) or row['path'] in old_files:
                    raise ValueError('retained update target changed')
                old_files[row['path']] = row
            replaces, selective = old, existing.get('selective_config_cleanup') is True
        if existing is not None and not update:
            if (existing.get('state') in ('installed-unobserved', 'installed; awaiting native trust')
                    and existing.get('profile', {}).get('revision') == value['revision']
                    and {key: item for key, item in profile(existing['profile']).items() if key != 'enabled'}
                    == {key: item for key, item in value.items() if key != 'enabled'}
                    and self._receipt_files_match(value, existing['files'])
                    and self._json(self.marker(value)) == json.loads(activation(value, True))):
                return {'already_installed': existing, 'profile': value, 'changes': []}
            removed = existing.get('state') == 'off' or existing.get('state') == 'revoked-loaded' and existing.get('cleanup_complete') is True
            if not removed or value['revision'] <= existing.get('profile', {}).get('revision', 0):
                raise ValueError('existing receipt: inspect/remove, then use a newer profile revision before reinstalling')
        nonce = uuid.uuid4().hex
        changes = []
        seen = set()
        for entry in writes:
            path = absolute(entry['path'])
            shared = self._target(value, path, entry['role'])
            if bool(entry.get('shared')) != shared:
                raise ValueError('shared asset classification mismatch')
            if str(path) in seen:
                raise ValueError('duplicate integration target')
            seen.add(str(path))
            data = entry.get('data')
            mode = entry.get('mode', 0o600)
            if value['v'] == 2 and entry['role'] == 'asset':
                from vqro_plugin_plan import REPORTER
                reporter = path.as_posix().endswith('/' + REPORTER)
                if type(mode) is not int or mode != (0o700 if reporter else 0o600) or bool(entry.get('binary')) != reporter:
                    raise ValueError('package asset permissions/binary classification changed')
            before = self.files.read(path, content=not entry.get('binary', False))
            previous = old_files.get(str(path))
            owned_replace = bool(update and previous and not previous.get('shared') and previous['role'] == 'asset')
            if owned_replace and (not before['exists'] or before['sha256'] != previous['after_sha256'] or before['mode'] != previous['mode']):
                raise ValueError('owned entry drift; update cannot adopt human bytes')
            if entry['role'] == 'asset' and before['exists']:
                if not owned_replace and (not entry.get('shared') or before['sha256'] != digest(data) or before['mode'] != mode):
                    raise ValueError('foreign/changed asset collision; no overwrite')
                elif not owned_replace:
                    entry = dict(entry, reuse=True)
            if entry['role'] not in ('asset', 'config'):
                raise ValueError('unsupported integration write role')
            if entry['role'] == 'config':
                allowed = ({'SessionStart', 'SessionEnd'} if value['v'] == 1 else
                           {'SessionStart', 'SessionEnd', 'UserPromptSubmit', 'PermissionRequest', 'Stop', 'Interrupt'}
                           if value['family'] == 'codex' else
                           {'SessionStart', 'SessionEnd', 'UserPromptSubmit', 'PreToolUse', 'PermissionRequest',
                            'PostToolBatch', 'Stop', 'StopFailure', 'Notification'})
                if (not isinstance(fragments, dict) or not fragments and not update or set(fragments) - allowed
                        or value['v'] == 1 and set(fragments) != allowed):
                    raise ValueError('owned native event definitions are outside the reviewed runtime footprint')
                base, removals = self.files.bytes(before), []
                if update and previous:
                    if not before['exists']:
                        raise ValueError('owned native config is missing; inspect before updating')
                    base, removals = remove_hooks(base, existing['fragments'], with_edits=True)
                    selective |= before['sha256'] != previous['after_sha256'] or before['mode'] != previous['mode']
                derived, additions = merge_hooks(base, fragments, with_edits=True)
                edits = [dict(edit, stage=index + 1) for index, edit in enumerate(removals + additions)]
                if entry.get('derive_config') is True and value['v'] == 2:
                    data = derived; entry = dict(entry, data=data)
                if data != derived:
                    raise ValueError('native config bytes differ from the ownership-recorded edits')
            else:
                if owned_replace:
                    old_data = self.files.bytes(before) or b''
                    edits = [] if old_data == data else [{'before_offset': 0, 'before_end': len(old_data),
                        'after_offset': 0, 'after_end': len(data), 'removed': old_data.decode(), 'added': data.decode()}]
                else:
                    edits = byte_diff(self.files.bytes(before), data) if not entry.get('binary') else None
            changes.append({**entry, 'path': str(path), 'mode': mode, 'before': before,
                            'after_sha256': digest(data), 'diff': edits})
        if update and any(not row.get('shared') and path not in seen for path, row in old_files.items()):
            raise ValueError('update must account for every previous native target')
        activation_before = self.files.read(self.marker(value))
        if activation_before['exists'] and existing is None:
            raise ValueError('activation marker exists without an ownership receipt; inspect privately')
        marker_values = ([json.loads(activation(existing['profile'], enabled)) for enabled in (False, True)] if update else
                         [json.loads(activation(existing['profile'], False))] if existing else [])
        if activation_before['exists'] and (activation_before['mode'] != 0o600
                or Document(self.files.bytes(activation_before)).value not in marker_values):
            raise ValueError('owned activation marker changed; inspect privately instead of overwriting')
        activation_edits = marker_diff(self.files.bytes(activation_before), activation(value, True))
        backup = str(self.directory(value) / ('originals-' + nonce + '.json'))
        backup_before = self.files.read(backup)
        if backup_before['exists']:
            raise ValueError('private backup name already exists; no overwrite')
        return {'v': 1, 'nonce': nonce, 'profile': value, 'changes': changes,
                'lock': str(self.directory(value) / 'lock'),
                'activation': str(self.marker(value)), 'activation_before': activation_before, 'activation_diff': activation_edits,
                'receipt': str(self.receipt(value)), 'receipt_before': receipt_before,
                'backup': backup, 'backup_before': backup_before,
                'journal': str(self.directory(value) / ('journal-' + nonce + '.json')),
                'fragments': fragments or {}, 'owner_command': owner_command,
                'replaces_profile': replaces, 'retained_originals': retained, 'retained_sources': retained_sources,
                'selective_config_cleanup': selective}

    @contextmanager
    def _lock(self, plan):
        with self.files.lock(self.directory(plan['profile']) / 'lock'):
            for source in plan.get('retained_sources', []):
                if not self._unchanged(source['snapshot'], self.files.read(source['path'], content=False)):
                    raise ValueError('retained originals changed while waiting for update lock')
            for change in plan['changes']:
                if not self._unchanged(change['before'], self.files.read(change['path'], content=False)):
                    raise ValueError('preview drift while waiting for integration lock')
            admitted = {}
            for key in ('receipt', 'activation'):
                admitted[key] = self.files.read(plan[key])
                if not self._unchanged(plan[key + '_before'], admitted[key]):
                    raise ValueError('profile state changed while waiting for integration lock')
            path = Path(plan['journal'])
            absent = self.files.read(path)
            if absent['exists']:
                raise ValueError('journal already exists; inspect partial state, never replay install')
            self.files.replace(path, absent, canonical({'state': 'reserved', 'nonce': plan['nonce']}))
            yield admitted

    @staticmethod
    def _unchanged(before, now):
        return (all(before.get(key) == now.get(key) for key in ('exists', 'sha256', 'identity', 'mode'))
                and now.get('parents', [])[:len(before.get('parents', []))] == before.get('parents', []))

    def install(self, plan, publish):
        value = profile(plan['profile'])
        if 'already_installed' in plan:
            current = self.preview(value, [])
            if 'already_installed' not in current:
                raise ValueError('installed profile drift; inspect before proceeding')
            return current['already_installed']
        if plan.get('replaces_profile'):
            publish(dict(plan['replaces_profile'], enabled=False))  # confirmed withdrawal BEFORE Store file/lock access
        for source in plan.get('retained_sources', []):
            if self.files.read(source['path']) != source['snapshot']:
                raise ValueError('retained originals changed after update preview')
        # All original snapshots are rechecked before taking ANY config/asset action.
        for change in plan['changes']:
            if self.files.read(change['path'], content=not change.get('binary', False)) != change['before']:
                raise ValueError('preview drift: review a fresh diff before installation')
        if (self.files.read(plan['receipt']) != plan['receipt_before'] or self.files.read(plan['activation']) != plan['activation_before']
                or self.files.read(plan['backup']) != plan['backup_before']):
            raise ValueError('profile state changed after preview')
        with self._lock(plan) as admitted:
            record = {'v': 1, 'profile': value, 'state': 'partial/conflict', 'nonce': plan['nonce'],
                      'backup': plan['backup'], 'journal': plan['journal'],
                      'fragments': plan['fragments'], 'fragments_sha256': digest(canonical(plan['fragments'])),
                      'owner_command': plan['owner_command'],
                      'files': [{key: change[key] for key in ('path', 'role', 'mode', 'after_sha256')}
                                | {'shared': bool(change.get('shared'))} for change in plan['changes']], 'steps': []}
            if value['v'] == 2:
                record['installed_native_tuple'] = value['installed_native_tuple']
            # The original bytes/existence/mode are durable BEFORE the first asset/config write.
            originals = dict(plan.get('retained_originals', {}))
            for change in plan['changes']: originals.setdefault(change['path'], change['before'])
            if plan.get('replaces_profile'):
                record['replaces_revision'] = plan['replaces_profile']['revision']
                record['selective_config_cleanup'] = plan['selective_config_cleanup']
            originals[plan['activation']] = plan['activation_before']
            originals[plan['receipt']] = plan['receipt_before']
            original_bytes = canonical(originals)
            record['backup_sha256'] = digest(original_bytes)
            self.files.replace(plan['backup'], plan['backup_before'], original_bytes)
            receipt_expected = self.files.replace(plan['receipt'], admitted['receipt'], canonical(record))
            marker_expected = admitted['activation']
            try:
                self.fault('backed-up')
                for change in sorted(plan['changes'], key=lambda row: row['role'] != 'asset'):
                    if not change.get('reuse'):
                        self.files.replace(change['path'], change['before'], change['data'], change['mode'])
                    record['steps'].append(change['path'])
                    receipt_expected = self.files.replace(plan['receipt'], receipt_expected, canonical(record))
                    self.fault('wrote:' + change['role'])
                marker_expected = self.files.replace(plan['activation'], marker_expected, activation(value, True))
                record['state'] = 'installed; awaiting native trust' if value['family'] == 'codex' else 'installed-unobserved'
                receipt_expected = self.files.replace(plan['receipt'], receipt_expected, canonical(record))
                self.fault('activated')
            except BaseException:
                # A NEW safety withdrawal must be authoritative before any failure-cleanup FS effects.
                # Unknown/refused withdrawal stops cleanup; no fresh marker read can consent to human drift.
                try:
                    publish(dict(value, enabled=False))
                except Exception:
                    raise  # originals/partial intent remain; do not touch files under unknown admission
                record['state'] = 'partial/conflict'
                for path, expected, data in ((plan['receipt'], receipt_expected, canonical(record)),
                                             (plan['activation'], marker_expected, activation(value, False))):
                    try:
                        self.files.replace(path, expected, data)
                    except Exception:
                        pass  # changed/uncertain owned bytes are preserved for explicit inspection
                raise
            # Public admission is the LAST effect, only after all filesystem verification/receipts.
            # A lost enable acknowledgement is not permission to alter files or replay the install.
            publish(dict(value, enabled=True))
            self.fault('published')
            return record

    def remove(self, value, publish):
        value = profile(value)
        publish(dict(value, enabled=False))  # confirmed public withdrawal BEFORE even lock creation
        with self.files.lock(self.directory(value) / 'lock'):
            return self._remove(value)

    def _remove(self, value):
        receipt_expected, record = self._json(self.receipt(value), with_snapshot=True)
        if not record:
            if value['enabled']:
                raise ValueError('profile revoked but ownership receipt missing; no native cleanup is safe')
            return {'state': 'off'}
        if record.get('state') == 'off' or record.get('state') == 'revoked-loaded' and record.get('cleanup_complete') is True:
            return record
        if (record.get('profile', {}).get('id') != value['id'] or record['profile'].get('revision') != value['revision']
                or {key: item for key, item in profile(record['profile']).items() if key != 'enabled'}
                != {key: item for key, item in value.items() if key != 'enabled'}):
            raise ValueError('profile/receipt descriptor conflict; inspect before removal')
        # The public consumer gate is already authoritatively disabled; late callbacks cannot
        # retain eligibility even when the following private marker has changed.
        marker = self.files.read(self.marker(value))
        if marker['exists'] and (marker['mode'] != 0o600 or Document(self.files.bytes(marker)).value not in
                (json.loads(activation(value, True)), json.loads(activation(value, False)))):
            raise ValueError('owned activation marker changed; profile disabled, preserve marker for private inspection')
        self.files.replace(self.marker(value), marker, activation(value, False))
        record['state'] = 'revoked-loaded'
        receipt_expected = self.files.replace(self.receipt(value), receipt_expected, canonical(record))
        if not isinstance(record.get('nonce'), str) or not re.fullmatch(r'[0-9a-f]{32}', record['nonce']):
            raise ValueError('invalid private receipt nonce; revoked, inspect state')
        if record['backup'] != str(self.directory(value) / ('originals-' + record['nonce'] + '.json')):
            raise ValueError('private backup path changed; revoked, inspect state')
        backup = self.files.read(record['backup'])
        if (not backup['exists'] or backup['mode'] != 0o600 or backup['sha256'] != record.get('backup_sha256')
                or digest(canonical(record['fragments'])) != record.get('fragments_sha256')):
            raise ValueError('private originals/owned-fragment receipt changed; revoked, inspect without restoring')
        originals = Document(self.files.bytes(backup), max_bytes=MAX_BYTES).value
        if not isinstance(originals, dict):
            raise ValueError('missing private originals; revoked, but cleanup is partial')
        try:
            for entry in sorted(record['files'], key=lambda row: row['role'] == 'asset'):
                try:
                    shared = self._target(value, entry['path'], entry['role'])
                except (ValueError, TypeError, KeyError):
                    raise ValueError('private receipt target changed; revoked, inspect state') from None
                if bool(entry.get('shared')) != shared:
                    raise ValueError('private receipt target changed; revoked, inspect state')
                if entry.get('shared'):
                    continue  # cached commands stay executable; the registry rejects eligibility, not wire emission
                now = self.files.read(entry['path'])
                before = originals[entry['path']]
                if not now['exists']:
                    continue
                if (now['sha256'] == entry['after_sha256'] and now['mode'] == entry['mode']
                        and not (entry['role'] == 'config' and record.get('selective_config_cleanup'))):
                    data, mode = self.files.bytes(before), before.get('mode', 0o600)
                elif entry['role'] == 'config':
                    data = remove_hooks(self.files.bytes(now), record['fragments'], record['owner_command'])
                    mode = now['mode']
                else:
                    raise ValueError('owned asset changed; revoked but retained for a fresh removal decision')
                self.files.replace(entry['path'], now, data, mode)
                self.fault('removed:' + entry['role'])
            # Native caches are not forcibly unloaded; public admission stays off even if cached code sends metadata.
            record['state'] = 'revoked-loaded'
            record['cleanup_complete'] = True
            self.files.replace(self.receipt(value), receipt_expected, canonical(record))
            return record
        except Exception:
            record['state'] = 'partial/conflict'
            record['cleanup_complete'] = False
            self.files.replace(self.receipt(value), receipt_expected, canonical(record))
            raise
