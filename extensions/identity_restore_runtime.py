"""Inert, explicit native restore adapters; never dispatch, discover, grant or perform IO.

Only the authorized common restore path may construct these inputs after admission/proof.
A DTO is NOT evidence or authority. No adapter is registered/imported automatically.
"""
from dataclasses import dataclass
from types import MappingProxyType
import re

_FAMILIES = {'pi': 'pi', 'pi1': 'pi', 'claude': 'claude-code', 'codex': 'codex'}
_PROFILE = ('id', 'revision', 'runtime', 'family', 'config_dir', 'executable_argv', 'native_mode')


class RuntimeRefused(ValueError):
    """Fixed refusal codes only; no native data/exception echo or legacy fallback."""


def _text(value, maximum=4096):
    try:
        return (isinstance(value, str) and 0 < len(value.encode('utf-8')) <= maximum
                and value.isprintable())
    except UnicodeError:
        return False


@dataclass(frozen=True)
class NativeSavedSessionProof:
    """Common-path admitted native-file proof reference, NOT a new wrapper's bundle tag.

    This is a correlation DTO, not a way to verify a file from a claimed reference.
    The common caller retains real source/backend proof custody and qualification.
    No alternative proof kind is offered without a separately reviewed native path.
    """
    session_id: str
    file: str
    reference: str
    kind: str = 'native-file'


@dataclass(frozen=True)
class RestoreContext:
    profile: object
    session: object
    native_tuple: object
    saved_proof: object


@dataclass(frozen=True)
class ResumeTemplate:
    """Native literal suffix words followed by ONE exact saved id or file target."""
    words: tuple
    target: str  # 'id' or 'file'; never a shell command or a caller-selected latest session


@dataclass(frozen=True)
class ResumePlan:
    argv: tuple
    env: tuple
    cwd: str
    expected_session: object
    native_tuple: object


@dataclass(frozen=True)
class RuntimeHooks:
    runtime: str
    family: str
    config_env: str
    resume: object  # pure RestoreContext -> ResumeTemplate
    native_policy: object  # pure admitted named byte snapshots -> native prerequisite result


class RuntimeRegistry:
    def __init__(self):
        self._hooks = {}

    def register(self, hooks):
        if (not isinstance(hooks, RuntimeHooks) or not isinstance(hooks.runtime, str)
                or hooks.runtime not in _FAMILIES or _FAMILIES[hooks.runtime] != hooks.family
                or not callable(hooks.resume) or not callable(hooks.native_policy)
                or not isinstance(hooks.config_env, str)
                or re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', hooks.config_env) is None
                or hooks.config_env.startswith(('VQRO_', 'HERDR_'))
                or hooks.config_env in ('HOME', 'PATH', 'SHELL')):
            raise RuntimeRefused('runtime_registration_invalid')
        if hooks.runtime in self._hooks:
            raise RuntimeRefused('runtime_registration_conflict')
        self._hooks[hooks.runtime] = hooks

    def require(self, runtime, family):
        hooks = self._hooks.get(runtime) if isinstance(runtime, str) else None
        if hooks is None or hooks.family != family:
            raise RuntimeRefused('runtime_unavailable')
        return hooks

    def plan(self, context):
        """Construct data only. Caller still owns final re-read, actual verification and dispatch."""
        if not isinstance(context, RestoreContext) or not isinstance(context.profile, dict):
            raise RuntimeRefused('runtime_context_invalid')
        profile, session, native = context.profile, context.session, context.native_tuple
        hooks = self.require(profile.get('runtime'), profile.get('family'))
        if (not isinstance(session, dict) or not isinstance(native, dict)
                or not _text(session.get('id'), 1024)
                or any(not _text(session.get(key)) for key in ('file', 'cwd'))
                or not _text(profile.get('id'), 64) or type(profile.get('revision')) is not int or profile['revision'] < 1
                or not _text(profile.get('config_dir')) or not _text(profile.get('native_mode'), 256)
                or not isinstance(profile.get('executable_argv'), (list, tuple)) or not profile['executable_argv']
                or len(profile['executable_argv']) > 64 or any(not _text(word) for word in profile['executable_argv'])
                or native.get('runtime') != hooks.runtime
                or any(not _text(native.get(key), 256) for key in ('version_stdout', 'platform', 'native_mode'))
                or native.get('activation_source') not in ('installed', 'injected')):
            raise RuntimeRefused('runtime_context_invalid')
        proof = context.saved_proof
        if (not isinstance(proof, NativeSavedSessionProof) or proof.kind != 'native-file'
                or proof.session_id != session['id'] or proof.file != session['file']
                or not _text(proof.reference, 256)):
            raise RuntimeRefused('native_saved_proof_unavailable')
        # Strip all non-native context, including any accidental workspace client/credentials.
        # Native adapters get immutable primitive snapshots; no caller-owned dictionaries are shared.
        safe_profile = {key: profile[key] for key in _PROFILE if key in profile}
        safe_profile['executable_argv'] = tuple(profile['executable_argv'])
        safe_session = {key: session[key] for key in ('id', 'file', 'cwd')}
        safe_native = {key: native[key] for key in ('runtime', 'version_stdout', 'platform', 'native_mode', 'activation_source')}
        admitted = RestoreContext(MappingProxyType(safe_profile), MappingProxyType(safe_session),
                                  MappingProxyType(safe_native), proof)
        try:
            template = hooks.resume(admitted)
        except Exception:
            raise RuntimeRefused('native_template_refused') from None
        if (not isinstance(template, ResumeTemplate) or not isinstance(template.words, tuple)
                or not 1 <= len(template.words) <= 4 or any(not _text(word, 128) for word in template.words)
                or template.target not in ('id', 'file')):
            raise RuntimeRefused('native_template_invalid')
        return ResumePlan(tuple(profile['executable_argv']) + template.words + (session[template.target],),
                          ((hooks.config_env, profile['config_dir']),), session['cwd'],
                          MappingProxyType(safe_session), MappingProxyType(safe_native))
