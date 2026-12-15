"""Explicit installed-launch testing selectors, verified on the execution host.

No backend Python is copied, no live/default root lookup, no native/test execution.
A descriptor is not authority; the sealed installed-launch path owns its admission.
"""
from pathlib import Path
from agent_integrations_files import Files

FILES = frozenset(('testing_unit.py', 'vqro_testing.py', 'testing_setup.py', 'vqro_process.py', 'vqro_transport.py', 'vqro_extension_names.py'))
SELECTORS = ('VQRO_TESTING_EXTENSIONS_DIR', 'VQRO_TESTING_STATE_DIR', 'VQRO_TESTING_SOCKET')


class TestingContextRefused(ValueError):
    def __init__(self, reason):
        self.reason = reason
        if reason == 'testing_helper_set_changed':
            super().__init__('Testing plugin checker files differ from the approved set; re-approve or reinstall '
                             'the testing plugin through its existing Preview/Apply. Nothing is re-approved '
                             'automatically. (testing_helper_set_changed)')
        else:
            super().__init__(reason)


def _path(value):
    if (not isinstance(value, str) or not value or not value.isprintable() or len(value.encode('utf-8')) > 4096
            or not Path(value).is_absolute() or '..' in Path(value).parts or str(Path(value)) != value):
        raise TestingContextRefused('testing_context_path_invalid')
    return Path(value)


def _snapshot(snapshot):
    return {key: snapshot[key] for key in ('exists', 'sha256', 'size', 'mode')}


def capture(ext, extensions_dir, *, files=None):
    from pi_testing import testing_environment
    selected = testing_environment(ext, extensions_dir)
    if set(selected) != set(SELECTORS):
        raise TestingContextRefused('testing_managed_selection_unavailable')
    root, state = _path(selected[SELECTORS[0]]), _path(selected[SELECTORS[1]])
    socket = selected[SELECTORS[2]]
    if not isinstance(socket, str) or not socket or not socket.isprintable() or len(socket.encode('utf-8')) > 4096:
        raise TestingContextRefused('testing_managed_endpoint_invalid')
    records = []
    for name in sorted(FILES):
        snapshot = (files or Files()).read(root / name, content=False)
        if not snapshot.get('exists') or snapshot['size'] > 1024 * 1024:
            raise TestingContextRefused('testing_backend_helper_unavailable')
        records.append({'name': name, 'snapshot': _snapshot(snapshot)})
    return {'v': 1, 'extensions_dir': str(root), 'state_dir': str(state), 'socket': socket, 'files': records}


def verify(value, state_root, env):
    if (not isinstance(value, dict) or set(value) != {'v', 'extensions_dir', 'state_dir', 'socket', 'files'}
            or type(value.get('v')) is not int or value['v'] != 1 or not isinstance(env, dict)):
        raise TestingContextRefused('testing_context_invalid')
    root, state = _path(value['extensions_dir']), _path(value['state_dir'])
    if (state != _path(str(state_root)) or not isinstance(value['socket'], str) or not value['socket']
            or not value['socket'].isprintable() or len(value['socket'].encode('utf-8')) > 4096
            or value['socket'] != env.get('VQRO_SOCKET')):
        raise TestingContextRefused('testing_backend_selection_changed')
    selected = dict(zip(SELECTORS, (str(root), str(state), value['socket'])))
    if any(env.get(key) != expected for key, expected in selected.items()):
        raise TestingContextRefused('testing_explicit_selectors_changed')
    rows = value['files']
    if (not isinstance(rows, list) or len(rows) != len(FILES) or any(not isinstance(row, dict) for row in rows)
            or {row.get('name') for row in rows} != FILES):
        raise TestingContextRefused('testing_helper_set_changed')
    for row in rows:
        actual = Files().read(root / row['name'], content=False)
        if not actual.get('exists') or _snapshot(actual) != row.get('snapshot'):
            raise TestingContextRefused('testing_backend_helper_changed')
    return selected
