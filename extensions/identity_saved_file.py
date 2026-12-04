"""Exact observed-file byte custody + native name binding, NOT session contents.

Only authorised restore calls capture. Never parse/retain transcript data, scan a
folder, select a latest session, run native code or create observation authority.
"""
import hashlib
import json
from pathlib import PurePosixPath
import re
from uuid import UUID
from agent_integrations_files import Files
from identity_restore_runtime import NativeSavedSessionProof


class SavedFileRefused(ValueError):
    pass


def _path(value):
    try:
        valid = (isinstance(value, str) and 0 < len(value.encode('utf-8')) <= 4096 and value.isprintable()
                 and PurePosixPath(value).is_absolute() and '..' not in PurePosixPath(value).parts
                 and str(PurePosixPath(value)) == value)
    except UnicodeError:
        valid = False
    if not valid: raise SavedFileRefused('native_saved_path_unavailable')
    return PurePosixPath(value)


def binding(profile, session):
    if not isinstance(profile, dict) or not isinstance(session, dict):
        raise SavedFileRefused('native_saved_binding_invalid')
    runtime, native_id = profile.get('runtime'), session.get('id')
    root, path, cwd = _path(profile.get('config_dir')), _path(session.get('file')), _path(session.get('cwd'))
    if not isinstance(native_id, str) or not native_id or len(native_id.encode('utf-8')) > 1024 or not native_id.isprintable():
        raise SavedFileRefused('native_saved_identity_invalid')
    if runtime in ('claude', 'codex'):
        try: canonical = str(UUID(native_id)) == native_id
        except (ValueError, TypeError): canonical = False
        if not canonical: raise SavedFileRefused('native_saved_identity_invalid')
        if runtime == 'claude':
            if path.name != native_id + '.jsonl' or path.parent.parent != root / 'projects':
                raise SavedFileRefused('native_saved_name_unbound')
        elif (not re.fullmatch(r'rollout-.+-' + re.escape(native_id) + r'\.jsonl', path.name)
              or not any(path.is_relative_to(root / name) for name in ('sessions', 'archived_sessions'))):
            raise SavedFileRefused('native_saved_name_unbound')
    elif runtime not in ('pi', 'pi1'):
        raise SavedFileRefused('native_saved_runtime_unsupported')
    # Pi preserves the existing piece-4 exact-file rule; no filename inference.
    return {'v': 1, 'runtime': runtime, 'session_id': native_id, 'file': str(path),
            'cwd': str(cwd), 'config_dir': str(root)}


def capture(profile, session, *, files=None):
    selected = binding(profile, session)
    try:
        snapshot = (files or Files()).read(selected['file'], content=False)
    except (OSError, ValueError):
        raise SavedFileRefused('native_saved_file_unavailable') from None
    if not snapshot.get('exists'):
        raise SavedFileRefused('native_saved_file_unavailable')
    return dict(selected, snapshot={key: snapshot[key] for key in ('exists', 'sha256', 'size', 'mode')})


def reference(value):
    """Correlation only; common/backend custody must accompany this DTO."""
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()
    return NativeSavedSessionProof(value['session_id'], value['file'], 'sha256:' + hashlib.sha256(raw).hexdigest())


def validate(value, profile, session=None):
    if not isinstance(value, dict) or set(value) != {'v', 'runtime', 'session_id', 'file', 'cwd', 'config_dir', 'snapshot'}:
        raise SavedFileRefused('native_saved_descriptor_invalid')
    session = session or {'id': value['session_id'], 'file': value['file'], 'cwd': value['cwd']}
    selected = binding(profile, session)
    if any(value.get(key) != expected for key, expected in selected.items()) or type(value['v']) is not int:
        raise SavedFileRefused('native_saved_binding_changed')
    snapshot = value['snapshot']
    if (not isinstance(snapshot, dict) or set(snapshot) != {'exists', 'sha256', 'size', 'mode'}
            or snapshot['exists'] is not True or type(snapshot['size']) is not int or snapshot['size'] < 0
            or type(snapshot['mode']) is not int or not 0 <= snapshot['mode'] <= 0o777 or snapshot['mode'] & 0o022
            or not isinstance(snapshot['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', snapshot['sha256'])):
        raise SavedFileRefused('native_saved_descriptor_invalid')
    return selected


def resume(value, package, plan, command=None, env=None, cwd=None):
    """Check the sealed common adapter plan against the actual execution inputs."""
    profile = {'runtime': package.get('runtime'), 'config_dir': package.get('config_dir')}
    selected = validate(value, profile)
    if not isinstance(plan, dict) or set(plan) != {'argv', 'env', 'cwd'}:
        raise SavedFileRefused('native_resume_plan_invalid')
    prefix = package.get('executable_prefix')
    argv = plan['argv']
    config_env = {'pi': 'PI_CODING_AGENT_DIR', 'pi1': 'PI_CODING_AGENT_DIR',
                  'claude': 'CLAUDE_CONFIG_DIR', 'codex': 'CODEX_HOME'}[selected['runtime']]
    target = selected['file'] if selected['runtime'] in ('pi', 'pi1') else selected['session_id']
    if (not isinstance(prefix, list) or not isinstance(argv, list) or len(argv) <= len(prefix) + 1
            or argv[:len(prefix)] != prefix or argv[-1] != target
            or any(not isinstance(word, str) or not word or not word.isprintable() for word in argv)
            or plan['env'] != {config_env: selected['config_dir']} or plan['cwd'] != selected['cwd']):
        raise SavedFileRefused('native_resume_plan_invalid')
    if command is not None:
        if (list(command) != argv or not isinstance(env, dict) or env.get(config_env) != selected['config_dir']
                or cwd != selected['cwd']):
            raise SavedFileRefused('native_resume_inputs_changed')
        verify(value, profile)


def verify(value, profile):
    selected = validate(value, profile)
    actual = capture(profile, {'id': selected['session_id'], 'file': selected['file'], 'cwd': selected['cwd']})
    if actual != value:
        raise SavedFileRefused('native_saved_file_changed')
