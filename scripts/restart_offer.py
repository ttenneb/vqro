"""Read-only installed bridge/plugin fingerprints and a never-automatic report offer."""
import hashlib
import json
from pathlib import PurePosixPath

BRIDGES = ('vqro-bridge-pi', 'vqro-bridge-codex', 'vqro-bridge-claude')

# Exact managed guard imports and shipped Python bridge entry/import closure.
# In particular, pi_accounts/limits.py and limit_messages.json are workspace
# Accounts policy, never imported by index.mjs/provider.mjs in the native agent.
LOADED_FILES = ('pi_accounts/index.mjs', 'pi_accounts/provider.mjs', 'pi_accounts/session.mjs',
                'pi_bridge/launch.py', 'pi_bridge/python_launch.py', 'pi_bridge/__init__.py',
                'pi_bridge/__main__.py', 'pi_bridge/program.py', 'pi_bridge/client.py',
                'pi_bridge/control.py', 'pi_bridge/display.py', 'pi_bridge/testing.py',
                'vqro_process.py', 'vqro_provider.py', 'vqro_ext.py', 'vqro_extension_names.py',
                'vqro_transport.py', 'vqro_display.py')


def snapshot(extensions, binaries):
    try:
        paths = {name: binaries / name for name in BRIDGES if (binaries / name).is_file()}
        if extensions is not None and extensions.is_dir():
            selected = set(LOADED_FILES)
            catalogue = extensions / 'agent-integrations-assets.json'
            if catalogue.is_file():
                # The existing producer declares each native agent's closed
                # package assets. Measure the actual files, not catalogue notes,
                # workspace policy directories or an arbitrary suffix sweep.
                runtimes = json.loads(catalogue.read_bytes())['runtimes']
                for runtime in runtimes.values():
                    for asset in runtime['assets']:
                        name = asset['path']
                        relative = PurePosixPath(name)
                        if not isinstance(name, str) or relative.is_absolute() or '..' in relative.parts:
                            return None
                        if not (extensions / relative).is_file(): return None
                        selected.add(name)
            for name in selected:
                path = extensions / name
                if path.is_symlink(): return None
                if path.is_file(): paths['extensions/' + name] = path
        return {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in sorted(paths.items())}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None  # Report an unknown baseline, never claim unchanged bytes.


def offer(before, after):
    unknown = before is None or after is None
    changed = [] if unknown else sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))
    offered = unknown or bool(changed)
    return {'offered': offered, 'automatic': False, 'changed': changed,
            'reason': 'bridge/plugin change unknown: fingerprint unavailable' if unknown else
                      'bridge/plugin assets changed' if changed else 'bridge/plugin assets unchanged',
            'command': 'vqro run agents.restart_all',
            'text': ('Offer: Restart all agents… (vqro run agents.restart_all opens one confirmation; never automatic). '
                     'Busy agents wait; a missing native restart guard needs a causal status read and explicit risk confirmation. '
                     'Launch-notice relations do not carry over yet.') if offered else 'No bridge/plugin restart offer needed.'}
