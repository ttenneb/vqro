"""Read-only installed bridge/plugin fingerprints and a never-automatic report offer."""
import hashlib

BRIDGES = ('vqro-bridge-pi', 'vqro-bridge-codex', 'vqro-bridge-claude')


def snapshot(extensions, binaries):
    try:
        paths = {name: binaries / name for name in BRIDGES if (binaries / name).is_file()}
        if extensions is not None and extensions.is_dir():
            for path in extensions.rglob('*'):
                relative = path.relative_to(extensions)
                if '__pycache__' in relative.parts or not path.is_file(): continue
                if path.suffix in ('.ts', '.mjs', '.js') or relative.parts[0] in ('pi_bridge', 'pi_accounts', 'tasking_tools'):
                    paths['extensions/' + relative.as_posix()] = path
        return {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in sorted(paths.items())}
    except OSError:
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
                     'Busy agents wait; older runtimes require their disclosed risk confirmation. '
                     'Launch-notice relations do not carry over yet.') if offered else 'No bridge/plugin restart offer needed.'}
