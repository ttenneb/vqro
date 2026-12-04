"""Explicit inert Codex native-template registration; never dispatch or discover.

Common code owns qualification, real saved-file/backend proof, installed bytes,
claim/final read, bundle custody and exactly-once effects. This module supplies
only native tuple/template constraints; a DTO/reference is NOT saved-file proof.
"""
from collections.abc import Mapping
from pathlib import PurePosixPath
from uuid import UUID

from identity_restore_runtime import RestoreContext, ResumeTemplate, RuntimeHooks, RuntimeRefused
from codex_plugin import native_policy


def resume(context):
    """Codex 0.170 installed TUI resume by its exact serialized native ThreadId.

    ThreadId's UUID serialization is native protocol, not a guessed rollout-name
    pattern. Source: openai/codex at29eb79e9, protocol/src/thread_id.rs Display
    and Serialize. Names/options/latest selectors must never substitute for it.
    """
    if (not isinstance(context, RestoreContext)
            or any(not isinstance(value, Mapping) for value in
                   (context.profile, context.session, context.native_tuple))):
        raise RuntimeRefused('codex_restore_context_invalid')
    profile, session, native = context.profile, context.session, context.native_tuple
    if (profile.get('runtime') != 'codex' or profile.get('family') != 'codex'
            or native.get('runtime') != 'codex'
            or native.get('version_stdout') != 'codex-cli 0.170.0'
            or native.get('platform') not in ('linux', 'macos')
            or profile.get('native_mode') != 'tui' or native.get('native_mode') != 'tui'
            or native.get('activation_source') != 'installed'):
        raise RuntimeRefused('codex_restore_tuple_unsupported')
    # Native POSIX path semantics only after the explicit Linux/macOS tuple gate.
    # Future platforms require their separately reviewed native path/restore policy.
    for value in (profile.get('config_dir'), session.get('file'), session.get('cwd')):
        if not isinstance(value, str) or not PurePosixPath(value).is_absolute():
            raise RuntimeRefused('codex_restore_path_invalid')
    target = session.get('id')
    try:
        canonical = isinstance(target, str) and str(UUID(target)) == target
    except (ValueError, AttributeError, TypeError):
        canonical = False
    if not canonical:
        raise RuntimeRefused('codex_restore_identity_invalid')
    return ResumeTemplate(('resume',), 'id')


def register(registry):
    registry.register(RuntimeHooks(runtime='codex', family='codex', config_env='CODEX_HOME',
                                   resume=resume, native_policy=native_policy))
