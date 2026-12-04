"""Explicit profile resolution and reviewed observer-asset qualification.

No runtime alias expansion, default-core discovery, auth/model/session reads or installer
fallback. Missing/unknown qualification is unsupported, not a guessed hooks schema.
"""
import json
import os
import re
from pathlib import Path
import shlex
import signal
import selectors
import subprocess
import sys
import time
import tomllib

from agent_integrations_files import Files, absolute, digest
from agent_integrations_json import Document, merge_hooks
from agent_integrations_store import profile, UnsupportedConfigDirectory
from vqro_process import background_kwargs

SENTINEL = '/* VQRO_SESSION_PROFILE */ null'
CATALOGUE = 'agent-integrations-assets.json'
DEFAULTS = [('claude-default', 'claude-code', 'claude', 'CLAUDE_CONFIG_DIR', '.claude'),
            ('pi-default', 'pi', 'pi', 'PI_CODING_AGENT_DIR', '.pi/agent'),
            ('pi1-default', 'pi', 'pi1', None, '.pi/agent1'),
            ('codex-default', 'codex', 'codex', 'CODEX_HOME', '.codex')]


class Unsupported(ValueError):
    pass


class LegacyUpdateAvailable(Unsupported):
    """A changed used legacy asset needs the explicit Settings upgrade, not reinstall."""


def defaults(home, environment, *, on_unsupported=None):
    home = absolute(home)
    result = []
    for identifier, family, executable, variable, suffix in DEFAULTS:
        # Claude uses raw nullish selection: an explicitly empty override is NOT HOME/.claude.
        raw = environment[variable] if family == 'claude-code' and variable in environment else environment.get(variable) or str(home / suffix)
        try:
            directory = raw if family == 'claude-code' else str(absolute(raw))
            result.append(profile({'v': 1, 'id': identifier, 'revision': 1, 'family': family, 'runtime': executable,
                                   'executable_argv': [executable], 'config_dir': directory, 'integration': 'identity-only',
                                   'enabled': False, 'installed_asset_revision': '', 'native_mode': 'tui'}))
        except UnsupportedConfigDirectory as error:
            if on_unsupported is None: raise
            on_unsupported(identifier, raw, str(error))
    return result


def collisions(values):
    by_directory = {}
    for value in values:
        key = os.path.normpath(value['config_dir'])
        by_directory.setdefault(key, []).append(value)
    return [group for group in by_directory.values() if len(group) > 1]


class Assets:
    def __init__(self, root, files=None, catalogue=None, version_runner=None):
        self.root = absolute(root)
        self.files = files or Files()
        self.catalogue = catalogue
        self.version_runner = version_runner or self._version

    def _catalogue(self):
        self.catalogue_source = None
        if self.catalogue is not None:
            return self.catalogue
        # Only the packaged reviewed declaration. Never a workspace-supplied arbitrary hook command.
        snapshot = self.files.read(self.root / CATALOGUE)
        data = self.files.bytes(snapshot)
        if data is None:
            raise Unsupported('observer assets are not qualified/installed yet')
        self.catalogue_source = {'path': str(self.root / CATALOGUE), 'snapshot': snapshot}
        return Document(data).value

    def _legacy_catalogue(self):
        """Select explicit compatibility data without narrowing the outer CAS witness."""
        catalogue = self._catalogue()
        if isinstance(catalogue, dict) and catalogue.get('v') == 2:
            legacy = catalogue.get('legacy_identity')
            if (type(catalogue.get('v')) is not int or not isinstance(legacy, dict)
                    or type(legacy.get('v')) is not int or legacy['v'] != 1
                    or not isinstance(legacy.get('runtimes'), dict)):
                raise Unsupported('packaged legacy identity projection is unavailable/malformed')
            return legacy
        return catalogue

    @staticmethod
    def _version_environment(value, home):
        return {'HOME': str(home), 'PATH': os.environ.get('PATH', ''),
                {'claude-code': 'CLAUDE_CONFIG_DIR', 'pi': 'PI_CODING_AGENT_DIR', 'codex': 'CODEX_HOME'}[value['family']]: value['config_dir']}

    @staticmethod
    def _version(value, home):
        # Explicit Preview is the only caller; --version is not run in the background or during discovery.
        # A selected literal executable is not a shell alias; no inherited Herdr/session credentials.
        if sys.platform not in ('linux', 'darwin'):
            raise Unsupported('native integration version probing unsupported on this platform')
        value = profile(value)
        env = Assets._version_environment(value, home)
        query = value.get('_version_query_argv')
        if not isinstance(query, list) or query != value['executable_argv'] + ['--version']:
            raise Unsupported('version query requires an explicitly qualified executable prefix')
        child = None
        try:
            child = subprocess.Popen(query, env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, **background_kwargs())
            deadline = time.monotonic() + 2
            output = bytearray()
            with selectors.DefaultSelector() as selector:
                for stream in (child.stdout, child.stderr):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise Unsupported('selected version query exceeded its two-second deadline')
                    for key, _ in selector.select(remaining):
                        chunk = os.read(key.fileobj.fileno(), 4097)
                        if not chunk:
                            selector.unregister(key.fileobj)
                        elif key.fileobj is child.stderr or len(output) + len(chunk) > 4096:
                            raise Unsupported('selected executable did not give bounded clean version evidence')
                        else:
                            output.extend(chunk)
            child.wait(timeout=max(0.001, deadline - time.monotonic()))
            if child.returncode:
                raise Unsupported('selected executable version query failed')
            return bytes(output).decode('utf-8', 'strict').strip()
        except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
            raise Unsupported('selected executable version is unavailable; no native configuration changed') from error
        finally:
            if child is not None:
                if child.returncode is None:
                    # Only this just-created private version-query process group, before reaping its PID.
                    try: os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError: pass
                    child.wait()
                child.stdout.close()
                child.stderr.close()

    def _source(self, declaration, *, reporter=False):
        if not isinstance(declaration, dict):
            raise Unsupported('qualified observer asset declaration missing')
        if not isinstance(declaration.get('sha256'), str) or not re.fullmatch(r'[0-9a-f]{64}', declaration['sha256']):
            raise Unsupported('reviewed observer digest is pending; no version probe or installation')
        name = declaration.get('path')
        expected = 'observer-bin/vqro-session-report' if reporter else 'vqro-session.ts'
        if name != expected:
            raise Unsupported('asset declaration requires the exact confined packaged reporter/plugin path')
        path = self.root / name
        snapshot = self.files.read(path)
        data = self.files.bytes(snapshot)
        bound = 128 * 1024 * 1024 if reporter else 128 * 1024
        if data is None or len(data) > bound or digest(data) != declaration.get('sha256'):
            raise Unsupported('reviewed observer asset is missing, changed or exceeds its bound')
        if reporter:
            snapshot.pop('data', None)  # source CAS hashes streams; do not retain another encoded binary copy
        return data, {'path': str(path), 'snapshot': snapshot, 'content': not reporter}

    @staticmethod
    def _qualified(row, version, platform, native_mode):
        def text(value):
            return isinstance(value, str) and 0 < len(value.encode()) <= 4096 and '\x00' not in value
        if (not isinstance(row, dict) or not text(version) or row.get('version_stdout') != version or row.get('platform') != platform
                or native_mode == 'unqualified' or row.get('native_mode') != native_mode):
            return False
        source, events, trust = row.get('source'), row.get('events'), row.get('native_trust')
        return (isinstance(source, dict) and text(source.get('path'))
                and isinstance(source.get('sha256'), str) and bool(re.fullmatch(r'[0-9a-f]{64}', source['sha256']))
                and isinstance(events, dict) and all(text(events.get(event)) for event in ('start', 'end', 'unknown'))
                and text(row.get('tests')) and text(row.get('gate'))
                and isinstance(row.get('reviews'), list) and bool(row['reviews']) and all(text(item) for item in row['reviews'])
                and isinstance(trust, dict) and trust.get('state') in ('not-applicable', 'awaiting-human', 'observed')
                and isinstance(trust.get('evidence'), list) and all(text(item) for item in trust['evidence'])
                and row.get('native_execution') in ('fixture-only', 'private-native')
                and row.get('resume') in ('unqualified', 'qualified'))

    def installed_autoload(self, value):
        """Presence-refuse, not a second Pi loader. Exact qualified 0.87.0/1.5.2 inputs only.

        Pi package-manager.js:378-438,470-534; Pi1:383-415,551+; settings-manager.js:61.
        Index/package root selection, ignore and extension/package policy can hide the sibling.
        """
        root = Path(value['config_dir'])
        snapshots = []
        for name in ('package.json', 'index.ts', 'index.js', '.gitignore', '.ignore', '.fdignore'):
            path = root / 'extensions' / name
            snapshot = self.files.read(path, content=False)
            snapshots.append({'path': str(path), 'snapshot': snapshot})
            if snapshot['exists']:
                raise Unsupported('native observer autoload is unproven: extension root/ignore policy is present')
        path = root / 'settings.json'
        snapshot = self.files.read(path)
        data = self.files.bytes(snapshot)
        metadata = {key: item for key, item in snapshot.items() if key != 'data'}
        snapshots.append({'path': str(path), 'snapshot': metadata})
        if data is not None:
            settings = Document(data).value
            if not isinstance(settings, dict):
                raise Unsupported('native autoload settings shape is unsupported')
            for field in ('extensions', 'packages'):
                if field in settings and (not isinstance(settings[field], list) or settings[field]):
                    raise Unsupported('native observer autoload is unproven: extension/package settings are present')
        return snapshots

    def installed(self, value, store, *, require_resume=False):
        """Read-only restore verification; NEVER run --version or repair a native profile."""
        if isinstance(value, dict) and value.get('v') == 2:
            from agent_integrations_installed import verify_package
            try:
                return verify_package(self, value, store, require_resume=require_resume)
            except (ValueError, OSError, KeyError, TypeError, AttributeError, ImportError) as error:
                raise Unsupported(getattr(error, 'reason', 'package_snapshot_unavailable')) from None
        value = profile(value)
        if (not value['enabled'] or not value['lifecycle_qualified'] or value['native_mode'] != 'tui'
                or value['runtime'] not in ('pi', 'pi1') or value['family'] != 'pi'):
            raise Unsupported('installed native restore profile is unqualified or disabled')
        catalogue = self._legacy_catalogue()
        declaration = catalogue.get('runtimes', {}).get(value['runtime']) if catalogue.get('v') == 1 else None
        platform = 'macos' if sys.platform == 'darwin' else sys.platform
        if (not isinstance(declaration, dict) or declaration.get('family') != value['family']
                or declaration.get('qualified') is not True or declaration.get('lifecycle_qualified') is not True
                or platform not in declaration.get('platforms', [])):
            raise Unsupported('packaged native restore qualification is unavailable')
        versions = declaration.get('versions')
        if versions != [{'pi': '0.87.0', 'pi1': '1.5.2'}[value['runtime']]]:
            raise Unsupported('installed autoload policy is unqualified for this native version')
        evidence = [row for row in declaration.get('evidence', [])
                    if self._qualified(row, versions[0], platform, value['native_mode'])
                    and row.get('native_execution') == 'private-native']
        if len(evidence) != 1 or (require_resume and evidence[0].get('resume') != 'qualified'):
            raise Unsupported('native saved-session idle resume is not qualified')
        query = declaration.get('version_query_argv')
        if not (len(value['executable_argv']) == 1 and query == ['{executable}', '--version']
                or len(value['executable_argv']) == 2 and query == ['{executable}', '{script}', '--version']
                and value['executable_argv'] in declaration.get('qualified_prefixes', [])):
            raise Unsupported('approved executable prefix qualification changed')
        autoload = self.installed_autoload(value)
        template, source = self._source(declaration.get('plugin'))
        if template.count(SENTINEL.encode()) != 1:
            raise Unsupported('installed observer template changed')
        config = {'profile': value['id'], 'profile_revision': value['revision'], 'activation_path': str(store.marker(value))}
        expected = template.replace(SENTINEL.encode(), json.dumps(config, ensure_ascii=False).encode())
        # Reuse the installer's read-only ownership/CAS/marker/receipt validation, not its build/version runner.
        current = store.preview(value, [])
        receipt = current.get('already_installed')
        target = str(Path(value['config_dir']) / 'extensions/vqro-session.ts')
        owned = [row for row in (receipt or {}).get('files', []) if row.get('role') == 'asset' and row.get('path') == target]
        if len(owned) != 1 or owned[0].get('after_sha256') != digest(expected):
            raise Unsupported('installed observer is missing, changed or differs from the catalogue')
        return {'profile': value, 'asset': {'path': target, 'sha256': digest(expected), 'size': len(expected)},
                'sources': [source], 'version': versions[0], 'autoload': autoload}

    def _build_package(self, value, store, home):
        """Explicit owner Preview only; shared custody/compiler, never discovery or resume."""
        from vqro_plugin import FEATURES, parse_registry, feature_projection
        from vqro_plugin_plan import package_manifest, package_bundle, native_plan
        from native_executable_identity import capture
        if sys.platform not in ('linux', 'darwin') or value['native_mode'] != 'tui':
            raise Unsupported('package native layout unsupported on this platform/mode')
        catalogue = self._catalogue()
        row = catalogue.get('runtimes', {}).get(value['runtime']) if catalogue.get('v') == 2 else None
        if not isinstance(row, dict) or not isinstance(row.get('package'), dict):
            raise Unsupported('reviewed package catalogue unavailable')
        declared = row['package']
        candidate = dict(value, enabled=False, lifecycle_qualified=False,
                         package={key: declared.get(key) for key in ('id', 'version')},
                         installed_asset_revision=declared.get('asset_revision'))
        initial_receipt, receipt = store._json(store.receipt(value), with_snapshot=True)
        updating = bool(receipt and receipt.get('state') in ('installed-unobserved', 'installed; awaiting native trust'))
        if receipt:
            if not updating and not (receipt.get('state') == 'off' or receipt.get('state') == 'revoked-loaded'
                                      and receipt.get('cleanup_complete') is True):
                raise Unsupported('inspect partial package receipt before another Preview')
            if updating and receipt.get('profile', {}).get('v') != 2:
                raise Unsupported('explicitly remove the legacy observer before package migration')
            if candidate['revision'] < receipt['profile']['revision']:
                raise Unsupported('selected revision is older than its ownership receipt')
        parsed = parse_registry({'v': 2, 'profiles': [candidate]})['profiles'][candidate['id']]
        manifest = package_manifest(parsed, catalogue)
        platform = 'macos' if sys.platform == 'darwin' else sys.platform
        query = row.get('version_query_argv')
        prefix = candidate['executable_argv']
        if not (len(prefix) == 1 and query == ['{executable}', '--version'] or len(prefix) == 2
                and query == ['{executable}', '{script}', '--version'] and prefix in row.get('qualified_prefixes', [])):
            raise Unsupported('approved executable prefix qualification missing')
        layouts = row.get('install_layouts')
        layouts = [layout for layout in layouts if isinstance(layout, dict)
                   and layout.get('runtime') == parsed['runtime']
                   and layout.get('asset_revision') == parsed['installed_asset_revision']
                   and self._qualified(layout, layout.get('version_stdout'), platform, parsed['native_mode'])
                   ] if isinstance(layouts, list) and len(layouts) <= 64 else []
        if not layouts:
            raise Unsupported('reviewed package install layout is pending; no version query')
        sources = [self.catalogue_source] if self.catalogue_source else []
        source_bytes = {}
        for asset in manifest['assets']:
            path = self.root / asset['path']  # EXACT Assets.root-relative preserved tree, no fallback
            snapshot = self.files.read(path)
            data = self.files.bytes(snapshot)
            bound = 128 * 1024 * 1024 if asset['role'] == 'reporter' else 128 * 1024
            if data is None or not 0 < len(data) <= bound or digest(data) != asset['sha256']:
                raise Unsupported('measured package source missing/changed')
            source_bytes[asset['path']] = data
            if asset['role'] == 'reporter': snapshot.pop('data', None)
            sources.append({'path': str(path), 'snapshot': snapshot, 'content': asset['role'] != 'reporter'})
        named = {}
        if parsed['family'] == 'pi':
            sources.extend(self.installed_autoload(candidate))
            # Snapshot membership from a retained directory descriptor; never delete human extras.
            from contextlib import ExitStack
            with ExitStack() as stack:
                parent, links = self.files._parent(Path(candidate['config_dir']) / 'extensions/vqro/index.ts', stack)
                if parent is not None:
                    fresh = os.open('.', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                    try: names = set(os.listdir(fresh))
                    finally: os.close(fresh)
                    if names not in (set(), {'index.ts'}):
                        raise Unsupported('native package entry directory contains extra entries')
                    self.files._verify(links)
            path = Path(candidate['config_dir']) / 'extensions/vqro/index.ts'
            named['index.ts'] = self.files.read(path)
            sources.append({'path': str(path), 'snapshot': named['index.ts']})
        else:
            names = ('config.toml', 'hooks.json') if parsed['family'] == 'codex' else ('settings.json',)
            for name in names:
                path = Path(candidate['config_dir']) / name
                named[name] = self.files.read(path)
                sources.append({'path': str(path), 'snapshot': named[name]})
        bundle = package_bundle(parsed, catalogue, source_bytes, str(store.root.parent))
        compiled = native_plan(parsed, bundle, named, update=updating)
        if updating and candidate['revision'] == receipt['profile']['revision']:
            plan = store.preview(candidate, [])
            if 'already_installed' not in plan:
                raise Unsupported('an explicit newer revision is required for a package update')
            self.installed(dict(candidate, enabled=True), store)  # same complete readonly verifier; NO query
            if self.files.read(store.receipt(value)) != initial_receipt:
                raise Unsupported('receipt changed during unchanged package verification')
            plan.update(sources=sources, native_version=candidate['installed_native_tuple']['version_stdout'],
                        features={}, verify_installed=True, resume=[])
            return plan
        env = self._version_environment(candidate, home)
        before_image = capture(prefix, env=env)
        version = self.version_runner(dict(candidate, _version_query_argv=prefix + ['--version']), home)
        images = capture(prefix, env=env, expected=before_image)
        matching = [layout for layout in layouts if layout['version_stdout'] == version]
        if len(matching) != 1:
            raise Unsupported('selected native version has no unique reviewed install layout')
        candidate['installed_native_tuple'] = {'runtime': parsed['runtime'], 'version_stdout': version,
            'platform': platform, 'native_mode': parsed['native_mode'], 'activation_source': 'installed',
            'profile_revision': candidate['revision'], 'asset_revision': candidate['installed_asset_revision'],
            'executable_identity': images}
        parsed = parse_registry({'v': 2, 'profiles': [candidate]})['profiles'][candidate['id']]
        facts = dict(candidate['installed_native_tuple'])
        projections = {feature: feature_projection(dict(parsed, enabled=True), feature, catalogue, facts) for feature in FEATURES}
        if any(parsed['features'][feature] and not projections[feature]['admitted'] for feature in ('testing', 'accounts')):
            raise Unsupported('selected client-only feature is not natively qualified')
        plan = store.preview(candidate, compiled['writes'], fragments=compiled['fragments'],
                             owner_command=compiled['owner_command'], update=updating)
        if plan['receipt_before'] != initial_receipt:
            raise Unsupported('receipt changed while deriving package Preview')
        plan.update(sources=sources, native_version=version, features=projections, package_manifest=manifest,
                    executable_identity={'prefix': prefix, 'expected': images, 'env': env}, verify_installed=True,
                    qualification={key: matching[0][key] for key in ('native_execution', 'native_mode', 'resume', 'platform')},
                    resume=prefix + {'pi': ['--session', '<exact native file>'], 'claude-code': ['--resume', '<exact native id>'],
                                     'codex': ['resume', '<exact native id>']}[parsed['family']])
        return plan

    def build(self, value, store, home):
        value = profile(value)
        if value['v'] == 2:
            from vqro_plugin import PluginPolicyError
            from native_executable_identity import NativeIdentityError
            try: return self._build_package(value, store, home)
            except (PluginPolicyError, NativeIdentityError) as error: raise Unsupported(str(error)) from None
        if value['native_mode'] != 'tui':
            raise Unsupported('only explicit hand-typed TUI profiles can be readied here; missing/RPC mode proof cannot qualify them')
        catalogue = self._legacy_catalogue()
        if catalogue.get('v') != 1 or not isinstance(catalogue.get('runtimes'), dict):
            raise Unsupported('observer asset catalogue version unsupported')
        declaration = catalogue['runtimes'].get(value.get('runtime'))
        retained_revision, retained_receipt = None, None
        legacy_receipt_snapshot, existing = store._json(store.receipt(value), with_snapshot=True)
        if existing and existing.get('state') in ('installed-unobserved', 'installed; awaiting native trust') and isinstance(declaration, dict):
            # Validate the actual old profile, owned bytes and marker before retaining an
            # opaque historical token (old tokens also hashed unrelated runtime assets).
            verified = store.preview(value, [])['already_installed']
            if verified != existing or store.files.read(store.receipt(value)) != legacy_receipt_snapshot:
                raise Unsupported('legacy receipt changed during retained asset verification')
            retained_receipt = verified
            available, _ = self._source(declaration.get('plugin' if value['family'] == 'pi' else 'reporter'),
                                        reporter=value['family'] != 'pi')
            target = str(store.root / 'bin/vqro-session-report')
            if value['family'] == 'pi':
                if available.count(SENTINEL.encode()) != 1:
                    raise Unsupported('Pi observer configuration sentinel changed')
                config = {'profile': value['id'], 'profile_revision': value['revision'], 'activation_path': str(store.marker(value))}
                available = available.replace(SENTINEL.encode(), json.dumps(config, ensure_ascii=False).encode())
                target = str(Path(value['config_dir']) / 'extensions/vqro-session.ts')
            owned = [row for row in verified['files'] if row['role'] == 'asset' and row['path'] == target]
            if len(owned) != 1 or owned[0]['after_sha256'] != digest(available):
                raise LegacyUpdateAvailable('update available: upgrade to the vqro plugin')
            retained_revision = value['installed_asset_revision']
        platform = 'macos' if sys.platform == 'darwin' else sys.platform
        if (not isinstance(declaration, dict) or declaration.get('family') != value['family']
                or declaration.get('qualified') is not True or not isinstance(declaration.get('versions'), list) or not declaration['versions']
                or not isinstance(declaration.get('platforms'), list) or platform not in declaration['platforms']
                or not isinstance(declaration.get('evidence'), list)
                or not any(self._qualified(row, row.get('version_stdout') if isinstance(row, dict) else None, platform, value['native_mode'])
                           for row in declaration['evidence'])):
            raise Unsupported('selected runtime/profile is not supported yet; reviewed platform/native qualification pending')
        if value['family'] != 'pi' and declaration.get('reporter_runtime') != ('claude' if value['family'] == 'claude-code' else 'codex'):
            raise Unsupported('reporter runtime declaration does not match the approved ABI')
        query = declaration.get('version_query_argv')
        prefixes = declaration.get('qualified_prefixes', [])
        single = len(value['executable_argv']) == 1 and query == ['{executable}', '--version']
        loader = (len(value['executable_argv']) == 2 and query == ['{executable}', '{script}', '--version']
                  and isinstance(prefixes, list) and value['executable_argv'] in prefixes)
        if not (single or loader):
            raise Unsupported('selected executable prefix has no exact catalogue-qualified version query')
        query = value['executable_argv'] + ['--version']
        asset, source = self._source(declaration.get('plugin' if value['family'] == 'pi' else 'reporter'), reporter=value['family'] != 'pi')
        version = self.version_runner(dict(value, _version_query_argv=query), home)
        evidence = [row for row in declaration.get('evidence', []) if self._qualified(row, version, platform, value['native_mode'])]
        if version not in declaration['versions'] or len(evidence) != 1:
            raise Unsupported('selected executable version has no reviewed lifecycle qualification; output is not published')
        revision = declaration.get('asset_revision')
        if not isinstance(revision, str) or not revision or len(revision.encode()) > 256:
            raise Unsupported('observer asset revision missing')
        value = dict(value, installed_asset_revision=retained_revision or revision,
                     lifecycle_qualified=declaration.get('lifecycle_qualified') is True and evidence[0]['native_execution'] == 'private-native')
        writes, sources, fragments, owner_command = [], ([self.catalogue_source] if self.catalogue_source else []) + [source], {}, None
        marker = str(store.marker(value))
        resume = value['executable_argv'] + {'claude-code': ['--resume', '<exact native id>'],
                                           'pi': ['--session', '<exact native file>'],
                                           'codex': ['resume', '<exact native id>']}[value['family']]
        final_receipt_snapshot, existing = store._json(store.receipt(value), with_snapshot=True)
        if retained_receipt is not None and (existing != retained_receipt or final_receipt_snapshot != legacy_receipt_snapshot):
            raise Unsupported('legacy receipt changed during unchanged Preview')
        if existing and existing.get('state') in ('installed-unobserved', 'installed; awaiting native trust'):
            plan = store.preview(value, [])
            if retained_receipt is not None and (plan.get('already_installed') != retained_receipt
                    or store.files.read(store.receipt(value)) != legacy_receipt_snapshot):
                raise Unsupported('legacy receipt changed during unchanged Preview')
            plan.update(sources=sources, native_version=version, resume=resume,
                        qualification={key: evidence[0][key] for key in ('native_execution', 'native_mode', 'resume', 'platform')})
            return plan
        if value['family'] == 'pi':
            text = asset.decode('utf-8')
            if text.count(SENTINEL) != 1:
                raise Unsupported('Pi observer configuration sentinel changed')
            config = {'profile': value['id'], 'profile_revision': value['revision'], 'activation_path': marker}
            installed = text.replace(SENTINEL, json.dumps(config, ensure_ascii=False)).encode()
            writes.append({'path': Path(value['config_dir']) / 'extensions/vqro-session.ts',
                           'role': 'asset', 'data': installed, 'mode': 0o600})
        else:
            reporter = store.root / 'bin/vqro-session-report'
            writes.append({'path': reporter, 'data': asset, 'mode': 0o700, 'role': 'asset', 'shared': True, 'binary': True})
            command = shlex.join([str(reporter), 'claude' if value['family'] == 'claude-code' else 'codex', '--profile', value['id'],
                                  '--revision', str(value['revision']), '--profile-state', marker])
            owner_command = '--profile ' + value['id']
            for event in ('SessionStart', 'SessionEnd'):
                fragments[event] = {'matcher': '*', 'hooks': [{'type': 'command', 'command': command, 'timeout': 1}]}
            target = Path(value['config_dir']) / ('settings.json' if value['family'] == 'claude-code' else 'hooks.json')
            before = self.files.read(target)
            document = Document(self.files.bytes(before))
            if any(key in document.value and type(document.value[key]) is not bool for key in ('disableAllHooks', 'allowManagedHooksOnly')):
                raise Unsupported('unsupported native hook policy; left untouched')
            if document.value.get('disableAllHooks') is True or document.value.get('allowManagedHooksOnly') is True:
                raise Unsupported('native hooks disabled/managed-only; policy is not bypassed')
            if value['family'] == 'codex':
                # No speculative feature writes: trust/config qualification must be explicit for this native version.
                policy_path = Path(value['config_dir']) / 'config.toml'
                policy_snapshot = self.files.read(policy_path)
                sources.append({'path': str(policy_path), 'snapshot': policy_snapshot})
                policy = self.files.bytes(policy_snapshot)
                if policy is not None:
                    try: config = tomllib.loads(policy.decode('utf-8'))
                    except (ValueError, UnicodeError) as error: raise Unsupported('unsupported Codex TOML; left untouched') from error
                    if not isinstance(config.get('features', {}), dict):
                        raise Unsupported('unsupported Codex feature table; config.toml left untouched')
                    if ('hooks' in config.get('features', {}) and type(config['features']['hooks']) is not bool
                            or 'allow_managed_hooks_only' in config and type(config['allow_managed_hooks_only']) is not bool):
                        raise Unsupported('unsupported Codex hook policy; left untouched')
                    if config.get('features', {}).get('hooks') is False or config.get('allow_managed_hooks_only') is True:
                        raise Unsupported('Codex hooks disabled/managed-only; left untouched')
                if declaration.get('native_trust') != 'required' or declaration.get('hooks_enabled_without_config_write') is not True:
                    raise Unsupported('Codex feature/trust qualification missing; config.toml left untouched')
            writes.append({'path': target, 'data': merge_hooks(self.files.bytes(before), fragments), 'role': 'config',
                           'mode': before.get('mode', 0o600)})
        plan = store.preview(value, writes, fragments=fragments, owner_command=owner_command)
        plan['sources'] = sources
        plan['native_version'] = version
        plan['qualification'] = {key: evidence[0][key] for key in ('native_execution', 'native_mode', 'resume', 'platform')}
        plan['resume'] = resume
        return plan
