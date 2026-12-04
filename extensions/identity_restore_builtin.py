"""Pure explicit Pi/Pi1/Claude templates; never evidence, effect, discovery or grant.

Common code retains actual saved-file/backend proof, installed qualification and
claim/final-cut custody. Native eligibility here does NOT qualify a feature.
"""
from collections.abc import Mapping
from pathlib import PurePosixPath
from uuid import UUID
from agent_integrations_json import Document
from claude_plugin import native_policy as claude_policy
from identity_restore_runtime import RestoreContext, ResumeTemplate, RuntimeHooks, RuntimeRefused


def _admit(context, runtime, family, version):
    if (not isinstance(context, RestoreContext)
            or any(not isinstance(value, Mapping) for value in (context.profile, context.session, context.native_tuple))):
        raise RuntimeRefused('native_restore_context_invalid')
    profile, session, native = context.profile, context.session, context.native_tuple
    if (profile.get('runtime') != runtime or profile.get('family') != family
            or native.get('runtime') != runtime or native.get('version_stdout') != version
            or native.get('platform') not in ('linux', 'macos') or profile.get('native_mode') != 'tui'
            or native.get('native_mode') != 'tui' or native.get('activation_source') != 'installed'):
        raise RuntimeRefused('native_restore_tuple_unsupported')
    for value in (profile.get('config_dir'), session.get('file'), session.get('cwd')):
        if (not isinstance(value, str) or not PurePosixPath(value).is_absolute()
                or '..' in PurePosixPath(value).parts):
            raise RuntimeRefused('native_restore_path_invalid')
    return session


def pi_resume(context):
    _admit(context, 'pi', 'pi', '0.87.0')
    return ResumeTemplate(('--session',), 'file')


def pi1_resume(context):
    _admit(context, 'pi1', 'pi', '1.5.2')
    return ResumeTemplate(('--session',), 'file')


def claude_resume(context):
    session = _admit(context, 'claude', 'claude-code', '2.1.329 (Claude Code)')
    target = session.get('id')
    try:
        valid = isinstance(target, str) and str(UUID(target)) == target
    except (ValueError, AttributeError, TypeError):
        valid = False
    if not valid:
        raise RuntimeRefused('claude_restore_identity_invalid')
    return ResumeTemplate(('--resume',), 'id')


def pi_policy(named):
    """Conservative existing autoload prerequisite rule over admitted bytes only.

    Whole-directory/ancestor/actual installed bytes remain common-reader duties.
    No native trust or loading is inferred from this pure result.
    """
    forbidden = {'extensions/' + name for name in
                 ('package.json', 'index.ts', 'index.js', '.gitignore', '.ignore', '.fdignore')}
    forbidden.add('extensions/vqro/package.json')
    supported = isinstance(named, dict) and set(named) == forbidden | {'settings.json'}
    if supported:
        supported = all(named[key] is None for key in forbidden)
    if supported:
        raw = named['settings.json']
        try:
            supported = raw is None or isinstance(raw, bytes)
            settings = Document(raw).value if supported else {}
            supported = supported and all(key not in settings or settings[key] == [] for key in ('extensions', 'packages'))
        except (ValueError, UnicodeError, RecursionError, IndexError):
            supported = False
    return {'supported': supported, 'hooks_enabled': None, 'native_trust': 'not-reported',
            'reasons': [] if supported else ['pi_autoload_policy_unproven']}


def register(registry):
    registry.register(RuntimeHooks('pi', 'pi', 'PI_CODING_AGENT_DIR', pi_resume, pi_policy))
    registry.register(RuntimeHooks('pi1', 'pi', 'PI_CODING_AGENT_DIR', pi1_resume, pi_policy))
    registry.register(RuntimeHooks('claude', 'claude-code', 'CLAUDE_CONFIG_DIR', claude_resume, claude_policy))
