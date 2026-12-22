"""Explicit, per-launch Pi setup-testing assets; never edits the user's Pi profile."""
from pathlib import Path
import sys


OFF_NOTICE = "Testing is off; hooks not restored"


def testing_enabled(ext):
    """Read the current declaration, never a startup cache or asset-presence guess.

    The declaration's ordinary omitted-enabled default is on; no declaration
    means there is no enabled testing extension. Transport errors remain errors.
    """
    entry = ext.vqro.call("workspace.get", {"key": "extension/test-unit"})
    value = entry.get("value") if isinstance(entry, dict) else None
    return isinstance(value, dict) and value.get("enabled", True) is True


def final_testing_check(ext, selected):
    """Last dispatch cut: a prior optional selection cannot override current OFF.

    A launch with no hooks remains safe if testing was enabled in the meantime;
    do not add new hooks after preparation or retry an effect.
    """
    if not testing_enabled(ext) and selected:
        from vqro_ext import VqroError
        raise VqroError('Testing settings changed; confirm the launch again', 'stale')


def require_testing_enabled(ext):
    """A sealed testing profile cannot be silently stripped or re-approved."""
    if not testing_enabled(ext):
        from vqro_ext import VqroError
        raise VqroError('Testing is off, and this approved profile includes the testing plugin. '
                        'Open profile settings (agent-integrations.show) to turn testing on or re-approve the profile without it.',
                        'unavailable')


def without_testing(env):
    return {key: value for key, value in env.items() if not key.startswith("VQRO_TESTING_")}


def restore_notice(ext, record, params=None, *, prepared_testing=None):
    # A switch changed after dispatch cannot unload hooks already requested.
    # This read is presentation only: its failure must not turn an observed
    # native resume into a false no-effect outcome.
    from vqro_ext import VqroError
    try:
        enabled = testing_enabled(ext)
    except VqroError:
        enabled = None
    # Reconstructed read-only recovery has no native argv. Its absence is not
    # evidence that a prior launch dropped hooks; never require or replay it.
    if enabled is False and params is not None and '--testing-plugin' not in params['argv']:
        return OFF_NOTICE
    if (prepared_testing is False and record.get('testing_enabled') is True and params is not None
            and '--testing-plugin' not in params['argv']):
        return 'Testing was off when this launch was prepared; restart to load testing hooks.'
    if 'testing_enabled' not in record:
        return 'testing hooks not restored: original setting unknown'
    return None


def testing_environment(ext, extensions_dir):
    """Bind this plugin to the managed selection, not ambient endpoint/path overrides."""
    info = getattr(ext, "info", {})
    result = {variable: info[key] for variable, key in
              (("VQRO_TESTING_SOCKET", "socket"), ("VQRO_TESTING_STATE_DIR", "state_dir"))
              if isinstance(info.get(key), str) and info[key]}
    if result:
        result["VQRO_TESTING_EXTENSIONS_DIR"] = str(Path(extensions_dir).resolve())
    return result


def testing_args(extensions_dir, ext=None):
    root = Path(extensions_dir)
    candidates = (root / "tier1", root.parent / "integrations/pi")
    for base in candidates:
        plugin = base / "vqro-testing.ts"
        skill = base / "skills/vqro-setup-testing/SKILL.md"
        if plugin.is_file() and skill.is_file():
            return ["-e", str(plugin), "--skill", str(skill)]
    # Testing is cooperative: missing optional assets must not stop native Pi work.
    testing_notice(ext, "testing plugin unavailable: Pi setup-testing plugin/skill is missing; launching without testing hooks (NOT VERIFIED)")
    return []


def rpc_testing_args(extensions_dir, ext=None):
    """One named bridge field, never native -e or a development-tree fallback."""
    root = Path(extensions_dir).resolve()
    plugin = root / "tier1/vqro-testing.ts"
    skill = root / "tier1/skills/vqro-setup-testing/SKILL.md"
    try:
        if plugin.resolve(strict=True) == plugin and skill.resolve(strict=True).is_relative_to(root) and plugin.is_file() and skill.is_file():
            return ["--testing-plugin", str(plugin)]
    except (OSError, RuntimeError):
        pass
    testing_notice(ext, "testing plugin unavailable: installed RPC testing assets are missing; launching without testing hooks (NOT VERIFIED)")
    return []


def rpc_testing_launch(ext, extensions_dir, launcher, default_launcher, env):
    """Select current installed testing assets for either a new launch or an exact resume."""
    env = dict(env)
    testing = []
    if len(launcher) >= 3 and launcher[-1] == default_launcher[-1] and '-I' in launcher[1:-1]:
        testing = rpc_testing_args(extensions_dir, ext)
    else:
        testing_notice(ext, 'testing plugin unsupported for configured RPC launcher; launching without testing hooks (NOT VERIFIED)')
    selectors = {key: value for key, value in testing_environment(ext, extensions_dir).items()
                 if key in ('VQRO_TESTING_SOCKET', 'VQRO_TESTING_STATE_DIR')}
    for key in ('VQRO_TESTING_SOCKET', 'VQRO_TESTING_STATE_DIR'):
        env.pop(key, None)
    if testing and len(selectors) == 2:
        env.update(selectors)
    elif testing:
        testing = []
        testing_notice(ext, 'testing plugin unavailable: managed socket/state selectors missing; launching without testing hooks (NOT VERIFIED)')
    return testing, env


def testing_notice(ext, message):
    """A per-extension-lifetime notice, never a native launch veto."""
    if ext is not None and not getattr(ext, "_testing_unavailable_notified", False):
        ext._testing_unavailable_notified = True
        try:
            ext.notify(message, "warn")
        except Exception:
            pass  # A warning transport failure must not turn optional testing into a launch veto.
        try:
            ext.log(message)
        except Exception:
            try:
                print(message, file=sys.stderr, flush=True)
            except OSError:
                pass
