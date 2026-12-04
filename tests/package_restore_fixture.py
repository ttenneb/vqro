"""Private installed-byte fixture; SYNTHETIC qualification, no native CLI execution."""
import copy
import json
from pathlib import Path
from agent_integrations_assets import Assets
from agent_integrations_files import digest
from agent_integrations_store import Store
from native_executable_identity import capture
from vqro_plugin import parse_registry
from vqro_plugin_plan import PI_ASSETS, PI_ENTRY, CONFIG_SENTINEL, ROOT_SENTINEL, package_bundle, render_native_entry, reporter_command
from test_vqro_plugin import profile
from identity_saved_file import capture as saved_capture


def installed_cut(root, runtime, feature_requests=None):
    def put(path, data, mode=0o600):
        path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data); path.chmod(mode)
    family, package, version = {'pi': ('pi', 'vqro.pi', '0.87.0'), 'pi1': ('pi', 'vqro.pi1', '1.5.2'),
        'claude': ('claude-code', 'vqro.claude-code', '2.1.329 (Claude Code)'), 'codex': ('codex', 'vqro.codex', 'codex-cli 0.170.0')}[runtime]
    value = profile(); value.update(runtime=runtime, family=family, config_dir=str(root / 'config'),
                                    package={'id': package, 'version': '0.1.0'})
    value['features']['identity_restore'] = True
    if feature_requests:
        value['features'].update(feature_requests)
    executable = root / 'native-never-executed'; put(executable, b'private native image, NOT executed', 0o700)
    value['executable_argv'] = [str(executable)]
    value['installed_native_tuple'] = {'runtime': runtime, 'version_stdout': version, 'platform': 'linux',
        'native_mode': 'tui', 'activation_source': 'installed', 'profile_revision': value['revision'],
        'asset_revision': value['installed_asset_revision'], 'executable_identity': capture([str(executable)])}
    parsed = parse_registry({'v': 2, 'profiles': [value]})['profiles']['p']
    if family == 'pi':
        source = {name: ('private fixture:' + name).encode() for name in PI_ASSETS}
        source[PI_ENTRY] = b'const config = ' + CONFIG_SENTINEL + b'; const root = ' + ROOT_SENTINEL + b';'
    else: source = {'observer-bin/vqro-session-report': b'private reporter bytes, NOT executed'}
    assets = [{'path': name, 'sha256': digest(data), 'role': 'entry' if name == PI_ENTRY else 'module' if family == 'pi' else 'reporter'}
              for name, data in source.items()]
    catalogue = {'v': 2, 'runtimes': {runtime: {'family': family, 'package': dict(value['package'], asset_revision=value['installed_asset_revision']),
                  'version_query_argv': ['{executable}', '--version'], 'assets': assets}}}
    state = root / 'state'; store = Store(state)
    bundle = package_bundle(parsed, catalogue, source, str(state))
    files, fragments = [], {}
    for name, data in source.items(): put(root / 'source' / name, data, 0o700 if family != 'pi' else 0o600)
    for row in bundle['writes']:
        put(Path(row['path']), row['data'], row['mode'])
        files.append({'path': row['path'], 'role': 'asset', 'mode': row['mode'], 'after_sha256': row['sha256']})
    if family == 'pi':
        entry = Path(value['config_dir']) / 'extensions/vqro/index.ts'; data = render_native_entry(parsed, bundle); role = 'asset'
    else:
        if runtime == 'claude': from claude_plugin import build_hooks
        else: from codex_plugin import build_hooks
        fragments = build_hooks(parsed, parsed['features'], {'command': reporter_command(parsed, bundle)})
        entry = Path(value['config_dir']) / ('settings.json' if runtime == 'claude' else 'hooks.json')
        data = json.dumps({'hooks': {event: [node] for event, node in fragments.items()}}).encode(); role = 'config'
    put(entry, data)
    files.append({'path': str(entry), 'role': role, 'mode': 0o600, 'after_sha256': digest(data)})
    private = copy.deepcopy(value); private['enabled'] = False
    put(store.receipt(value), json.dumps({'v': 1, 'profile': private, 'state': 'installed-unobserved', 'files': files,
        'fragments': fragments, 'installed_native_tuple': value['installed_native_tuple']}).encode())
    snapshot = Assets(root / 'source', catalogue=catalogue).installed(value, store)
    # Test-only policy admission; this fixture does NOT establish native qualification.
    snapshot['features']['identity_restore'] = {'admitted': True, 'qualification': {'lifecycle_qualified': True, 'resume_qualified': True}}
    native_id = '12345678-1234-1234-1234-123456789abc'
    native_file = (Path(value['config_dir']) / 'projects/work' / (native_id + '.jsonl') if runtime == 'claude' else
        Path(value['config_dir']) / 'sessions/2026/12/03' / ('rollout-private-' + native_id + '.jsonl') if runtime == 'codex' else root / 'exact-observed-pi-session')
    put(native_file, b'\xffprivate opaque native bytes, NOT parsed')
    cwd = root / 'work'; cwd.mkdir(mode=0o700)
    session = {'id': native_id, 'file': str(native_file), 'cwd': str(cwd)}
    return {'v': 2, 'resource': 'old', 'profile': value, 'plugin_contract': 1, 'plugin_binding': snapshot['binding'],
            'selection': {'session': session}, 'installed': snapshot, 'native_saved_file': saved_capture(value, session)}, state
