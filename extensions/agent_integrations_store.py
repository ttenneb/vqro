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
    return canonical({key: value[key] for key in ('v', 'id', 'revision', 'family', 'integration', 'installed_asset_revision')} | {'enabled': enabled})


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
        if (set(value) != keys or value.get('v') != 1 or value.get('integration') != 'identity-only'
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

    def preview(self, value, writes, *, fragments=None, owner_command=None):
        value = profile(value)
        existing = self._json(self.receipt(value))
        if existing is not None:
            if (existing.get('state') in ('installed-unobserved', 'installed; awaiting native trust')
                    and existing.get('profile', {}).get('revision') == value['revision']
                    and {key: item for key, item in profile(existing['profile']).items() if key != 'enabled'}
                    == {key: item for key, item in value.items() if key != 'enabled'}
                    and all(self.files.read(row['path'], content=False).get('sha256') == row['after_sha256']
                            and self.files.read(row['path'], content=False).get('mode') == row['mode'] for row in existing['files'])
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
            config_name = {'claude-code': 'settings.json', 'codex': 'hooks.json'}.get(value['family'])
            allowed_config = Path(value['config_dir']) / config_name if config_name else None
            allowed_plugin = Path(value['config_dir']) / 'extensions/vqro-session.ts'
            shared_reporter = self.root / 'bin/vqro-session-report'
            if entry['role'] == 'config' and path != allowed_config:
                raise ValueError('only selected native hook settings may be edited; never auth/model/session files')
            if entry['role'] == 'asset' and path not in (allowed_plugin, shared_reporter):
                raise ValueError('asset target outside the approved plugin/reporter locations')
            if bool(entry.get('shared')) != (path == shared_reporter):
                raise ValueError('shared asset classification mismatch')
            if str(path) in seen:
                raise ValueError('duplicate integration target')
            seen.add(str(path))
            before = self.files.read(path, content=not entry.get('binary', False))
            data = entry['data']
            mode = entry.get('mode', 0o600)
            if entry['role'] == 'asset' and before['exists']:
                if not entry.get('shared') or before['sha256'] != digest(data) or before['mode'] != mode:
                    raise ValueError('foreign/changed asset collision; no overwrite')
                # Identical shared entry points are reused without rewriting or claiming removal ownership.
                entry = dict(entry, reuse=True)
            if entry['role'] not in ('asset', 'config'):
                raise ValueError('unsupported integration write role')
            if entry['role'] == 'config':
                if set(fragments or {}) != {'SessionStart', 'SessionEnd'}:
                    raise ValueError('both owned lifecycle definitions are required')
                derived, edits = merge_hooks(self.files.bytes(before), fragments, with_edits=True)
                if data != derived:
                    raise ValueError('native config bytes differ from the ownership-recorded insertions')
            else:
                edits = byte_diff(self.files.bytes(before), data) if not entry.get('binary') else None
            changes.append({**entry, 'path': str(path), 'mode': mode, 'before': before,
                            'after_sha256': digest(data), 'diff': edits})
        activation_before = self.files.read(self.marker(value))
        if activation_before['exists'] and existing is None:
            raise ValueError('activation marker exists without an ownership receipt; inspect privately')
        if activation_before['exists'] and (activation_before['mode'] != 0o600
                or Document(self.files.bytes(activation_before)).value != json.loads(activation(existing['profile'], False))):
            raise ValueError('owned activation marker changed; inspect privately instead of overwriting')
        activation_edits = marker_diff(self.files.bytes(activation_before), activation(value, True))
        backup = str(self.directory(value) / ('originals-' + nonce + '.json'))
        backup_before = self.files.read(backup)
        if backup_before['exists']:
            raise ValueError('private backup name already exists; no overwrite')
        return {'v': 1, 'nonce': nonce, 'profile': value, 'changes': changes,
                'lock': str(self.directory(value) / 'lock'),
                'activation': str(self.marker(value)), 'activation_before': activation_before, 'activation_diff': activation_edits,
                'receipt': str(self.receipt(value)), 'receipt_before': self.files.read(self.receipt(value)),
                'backup': backup, 'backup_before': backup_before,
                'journal': str(self.directory(value) / ('journal-' + nonce + '.json')),
                'fragments': fragments or {}, 'owner_command': owner_command}

    @contextmanager
    def _lock(self, plan):
        with self.files.lock(self.directory(plan['profile']) / 'lock'):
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
            # The original bytes/existence/mode are durable BEFORE the first asset/config write.
            originals = {change['path']: change['before'] for change in plan['changes']}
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
                config_name = {'claude-code': 'settings.json', 'codex': 'hooks.json'}.get(value['family'])
                config = Path(value['config_dir']) / config_name if config_name else None
                plugin = Path(value['config_dir']) / 'extensions/vqro-session.ts'
                reporter = self.root / 'bin/vqro-session-report'
                target = absolute(entry['path'])
                if (entry['role'] == 'config' and target != config or entry['role'] == 'asset' and target not in (plugin, reporter)
                        or entry['role'] not in ('config', 'asset') or bool(entry.get('shared')) != (target == reporter)):
                    raise ValueError('private receipt target changed; revoked, inspect state')
                if entry.get('shared'):
                    continue  # cached commands stay executable; the registry rejects eligibility, not wire emission
                now = self.files.read(entry['path'])
                before = originals[entry['path']]
                if not now['exists']:
                    continue
                if now['sha256'] == entry['after_sha256'] and now['mode'] == entry['mode']:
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
            self.files.replace(self.receipt(value), receipt_expected, canonical(record))
            raise
