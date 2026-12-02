"""Consent-bound install journal and selective removal for identity-only integrations.

Only explicit install/remove commands call this module. No discovery, background repair,
credential access, runtime launch, or retry of a possibly completed write.
"""
import base64
import difflib
import json
import os
from pathlib import Path
import re
import uuid
from contextlib import contextmanager

from agent_integrations_files import Files, absolute, digest, MAX_BYTES
from agent_integrations_json import Document, remove_hooks

REGISTRY = 'doc/settings/agent-integrations'
MAX_PROFILES = 32


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()


def profile(value):
    if not isinstance(value, dict) or value.get('v') != 1 or value.get('integration') != 'identity-only':
        raise ValueError('only version 1 identity-only profiles are supported')
    if not isinstance(value.get('id'), str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', value['id']):
        raise ValueError('profile id must be a safe literal identifier')
    if type(value.get('revision')) is not int or not 1 <= value['revision'] <= 2**53 - 1:
        raise ValueError('profile revision must be a positive bounded integer')
    if value.get('family') not in ('claude-code', 'pi', 'codex'):
        raise ValueError('runtime family not supported yet')
    argv = value.get('executable_argv')
    if not isinstance(argv, list) or not 1 <= len(argv) <= 16 or any(not isinstance(word, str) or not word
            or len(word.encode()) > 4096 or any(ord(c) < 32 for c in word) for word in argv):
        raise ValueError('approve literal executable argv, not a shell command or alias expansion')
    absolute(value.get('config_dir', ''))
    if not isinstance(value.get('installed_asset_revision'), str) or len(value['installed_asset_revision'].encode()) > 256:
        raise ValueError('bounded asset revision required')
    if type(value.get('enabled')) is not bool:
        raise ValueError('explicit enabled boolean required')
    if value['enabled'] and not value['installed_asset_revision']:
        raise ValueError('an enabled profile requires a qualified asset revision')
    return dict(value)


def activation(value, enabled):
    return canonical({key: value[key] for key in ('v', 'id', 'revision', 'family', 'integration', 'installed_asset_revision')} | {'enabled': enabled})


def byte_diff(before, after):
    """Exact changed byte ranges only: do not leak unchanged settings/secrets as diff context."""
    before, after = before or b'', after or b''
    if len(before) + len(after) > 256 * 1024:
        raise ValueError('exact integration text diff exceeds 256 KiB; configuration left unchanged')
    return [{'before_offset': i, 'before_end': j, 'after_offset': a, 'after_end': b,
             'removed': before[i:j].decode('utf-8', 'backslashreplace'),
             'added': after[a:b].decode('utf-8', 'backslashreplace')}
            for tag, i, j, a, b in difflib.SequenceMatcher(None, before, after, autojunk=True).get_opcodes() if tag != 'equal']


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

    def _json(self, path):
        snapshot = self.files.read(path)
        data = self.files.bytes(snapshot)
        return Document(data, max_bytes=MAX_BYTES).value if data is not None else None

    def status(self, value):
        record = self._json(self.receipt(value))
        if not record:
            return 'off'
        state = record.get('state', 'partial/conflict')
        if not value['enabled'] and state in ('installed-unobserved', 'installed; awaiting native trust'):
            return 'partial/conflict'
        return state

    def preview(self, value, writes, *, fragments=None, owner_command=None):
        value = profile(value)
        existing = self._json(self.receipt(value))
        if existing is not None:
            if (existing.get('state') in ('installed-unobserved', 'installed; awaiting native trust')
                    and existing.get('profile', {}).get('revision') == value['revision']
                    and existing['profile'].get('installed_asset_revision') == value['installed_asset_revision']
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
                Document(data)
            changes.append({**entry, 'path': str(path), 'mode': mode, 'before': before,
                            'after_sha256': digest(data), 'diff': byte_diff(self.files.bytes(before), data)
                            if entry['role'] == 'config' or not entry.get('binary') else None})
        backup = str(self.directory(value) / ('originals-' + nonce + '.json'))
        backup_before = self.files.read(backup)
        if backup_before['exists']:
            raise ValueError('private backup name already exists; no overwrite')
        return {'v': 1, 'nonce': nonce, 'profile': value, 'changes': changes,
                'lock': str(self.directory(value) / 'lock'),
                'activation': str(self.marker(value)), 'activation_before': self.files.read(self.marker(value)),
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
            for key in ('receipt', 'activation'):
                if not self._unchanged(plan[key + '_before'], self.files.read(plan[key])):
                    raise ValueError('profile state changed while waiting for integration lock')
            path = Path(plan['journal'])
            absent = self.files.read(path)
            if absent['exists']:
                raise ValueError('journal already exists; inspect partial state, never replay install')
            self.files.replace(path, absent, canonical({'state': 'reserved', 'nonce': plan['nonce']}))
            yield

    @staticmethod
    def _unchanged(before, now):
        return (all(before.get(key) == now.get(key) for key in ('exists', 'sha256', 'identity', 'mode'))
                and now.get('parents', [])[:len(before.get('parents', []))] == before.get('parents', []))

    def _write_json(self, path, value):
        self.files.replace(path, self.files.read(path), canonical(value))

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
        with self._lock(plan):
            record = {'v': 1, 'profile': value, 'state': 'partial/conflict', 'nonce': plan['nonce'],
                      'backup': plan['backup'], 'journal': plan['journal'],
                      'fragments': plan['fragments'], 'owner_command': plan['owner_command'],
                      'files': [{key: change[key] for key in ('path', 'role', 'mode', 'after_sha256')}
                                | {'shared': bool(change.get('shared'))} for change in plan['changes']], 'steps': []}
            # The original bytes/existence/mode are durable BEFORE the first asset/config write.
            originals = {change['path']: change['before'] for change in plan['changes']}
            self.files.replace(plan['backup'], plan['backup_before'], canonical(originals))
            self.files.replace(plan['receipt'], plan['receipt_before'], canonical(record))
            self.fault('backed-up')
            try:
                for change in sorted(plan['changes'], key=lambda row: row['role'] != 'asset'):
                    if not change.get('reuse'):
                        self.files.replace(change['path'], change['before'], change['data'], change['mode'])
                    record['steps'].append(change['path'])
                    self._write_json(plan['receipt'], record)
                    self.fault('wrote:' + change['role'])
                public = dict(value, enabled=True)
                publish(public)  # consumer gate: only metadata, never originals or native config
                self.fault('published')
                self.files.replace(plan['activation'], plan['activation_before'], activation(value, True))
                record['state'] = 'installed; awaiting native trust' if value['family'] == 'codex' else 'installed-unobserved'
                self._write_json(plan['receipt'], record)
                self.fault('activated')
                return record
            except BaseException:
                # No rollback/replay of uncertain replacements. Revoke as a bounded safety action.
                record['state'] = 'partial/conflict'
                for action in (lambda: self._write_json(plan['receipt'], record),
                               lambda: publish(dict(value, enabled=False)),
                               lambda: self._write_json(plan['activation'], json.loads(activation(value, False)))):
                    try:
                        action()
                    except Exception:
                        pass
                raise

    def remove(self, value, publish):
        value = profile(value)
        with self.files.lock(self.directory(value) / 'lock'):
            return self._remove(value, publish)

    def _remove(self, value, publish):
        record = self._json(self.receipt(value))
        if not record:
            return {'state': 'off'}
        if record.get('state') == 'off' or record.get('state') == 'revoked-loaded' and record.get('cleanup_complete') is True:
            return record
        if (record.get('profile', {}).get('id') != value['id'] or record['profile'].get('revision') != value['revision']
                or {key: item for key, item in record['profile'].items() if key != 'enabled'}
                != {key: item for key, item in value.items() if key != 'enabled'}):
            raise ValueError('profile/receipt descriptor conflict; inspect before removal')
        # Revoke first, even if a human-edited fragment prevents subsequent cleanup.
        # Disable the consumer gate before marker/filesystem work: late in-flight callbacks
        # cannot retain restore eligibility if marker replacement then becomes uncertain.
        publish(dict(value, enabled=False))
        self._write_json(self.marker(value), json.loads(activation(value, False)))
        record['state'] = 'revoked-loaded'
        self._write_json(self.receipt(value), record)
        if not isinstance(record.get('nonce'), str) or not re.fullmatch(r'[0-9a-f]{32}', record['nonce']):
            raise ValueError('invalid private receipt nonce; revoked, inspect state')
        if record['backup'] != str(self.directory(value) / ('originals-' + record['nonce'] + '.json')):
            raise ValueError('private backup path changed; revoked, inspect state')
        originals = self._json(record['backup'])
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
                    continue  # cached native hook commands remain an inert executable, not ENOENT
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
            # Native caches are not forcibly unloaded. Revoked callbacks are inert until user reload/restart.
            record['state'] = 'revoked-loaded'
            record['cleanup_complete'] = True
            self._write_json(self.receipt(value), record)
            return record
        except Exception:
            record['state'] = 'partial/conflict'
            self._write_json(self.receipt(value), record)
            raise
