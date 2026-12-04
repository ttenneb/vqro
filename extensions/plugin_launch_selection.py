"""Pure normal-launch profile matching; NOT installed-byte proof or admission.

Runtime family and literal approved prefix only. Never resolve aliases/default
roots, pick the first row, or turn an ambiguous/package OFF launch into legacy ON.
"""
import copy
from vqro_plugin import parse_registry, binding_for, PluginPolicyError

AMBIGUOUS = 'several vqro plugin profiles match this agent; pick one in Settings'


def fresh_argv(runtime, argv):
    """Fresh installed launch only. Read-only policy, NEVER a native parser/probe.

    See docs/research/plugin-fresh-launch-argv.md for the versioned source basis.
    Conservative token checks include values/after `--`: uncertainty is plain,
    not permission to reinterpret native loading/session/mode flags.
    """
    if (runtime not in ('pi', 'pi1', 'claude') or not isinstance(argv, list) or not argv or len(argv) > 256
            or any(not isinstance(word, str) or not word or '\x00' in word for word in argv)
            or sum(len(word.encode('utf-8')) for word in argv) > 32 * 1024):
        return False
    denied = ({'--session', '--session-id', '--session-dir', '--resume', '-r', '--continue', '-c', '--fork',
               '--no-session', '--extension', '-e', '--no-extensions', '-ne', '--mode', '--print', '-p'}
              if runtime in ('pi', 'pi1') else
              {'--resume', '-r', '--continue', '-c', '--settings', '--setting-sources', '--managed-settings',
               '--session-id', '--fork-session', '--resume-session-at', '--resume-drops-turn', '--no-session-persistence',
               '--print', '-p', '--input-format', '--output-format'})
    return not any(word.split('=', 1)[0] in denied
                   or (runtime == 'claude' and (word.startswith('--plugin') or word.startswith(('-r', '-c', '-p'))))
                   for word in argv[1:])


def select(registry_entry, runtime, argv):
    if runtime not in ('pi', 'claude'):
        return {'kind': 'plain', 'notice': 'vqro plugin launch runtime is unsupported'}
    if (not isinstance(argv, list) or not argv or any(not isinstance(word, str) or not word for word in argv)):
        return {'kind': 'plain', 'notice': 'vqro plugin launch arguments are unknown'}
    if registry_entry is None:
        return {'kind': 'legacy'}
    if (not isinstance(registry_entry, dict) or type(registry_entry.get('version')) is not int
            or registry_entry['version'] < 1):
        return {'kind': 'plain', 'notice': 'vqro plugin profile registry is unavailable'}
    try:
        profiles = parse_registry(registry_entry.get('value'))['profiles']
    except (PluginPolicyError, TypeError, KeyError):
        return {'kind': 'plain', 'notice': 'vqro plugin profile registry is malformed'}
    family = 'pi' if runtime == 'pi' else 'claude-code'
    matches = [profile for profile in profiles.values() if not profile['legacy'] and profile['family'] == family
               and argv[:len(profile['executable_argv'])] == profile['executable_argv']]
    if not matches:
        return {'kind': 'legacy'}
    if len(matches) != 1:
        return {'kind': 'plain', 'notice': AMBIGUOUS}
    # Disabled/unqualified profiles still determine origin. A later usable-byte/
    # policy gate may choose plain/injected, but may NEVER reclassify as legacy.
    profile = matches[0]
    selected = {'kind': 'package', 'registry_version': registry_entry['version'],
                'profile': copy.deepcopy(profile['descriptor']), 'binding': binding_for(profile, 'installed')}
    if not fresh_argv(profile['runtime'], argv):
        selected.update(kind='plain', notice='native session/loading/mode override is not a fresh vqro plugin launch; starting plainly')
    return selected
