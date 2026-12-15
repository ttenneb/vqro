"""Private installed layouts use selected product-map rows, never checkout shims."""
import argparse
from fnmatch import fnmatchcase
import importlib.util
import json
from pathlib import Path


def _matches(path, pattern):
    """Slash-anchored installed path selectors; a trailing /** includes descendants."""
    if pattern.endswith('/**'):
        return path.startswith(pattern[:-2])
    parts, masks = path.split('/'), pattern.split('/')
    return len(parts) == len(masks) and all(fnmatchcase(part, mask) for part, mask in zip(parts, masks))


def install_extensions(source, destination, *, defaults=True, include=None):
    """Install only requested map destinations; None means the complete product map.

    Selectors address stable installed paths, so moved sources still resolve through
    the map. Fixtures retain their previous Python/package/metadata/asset subset.
    defaults=False preserves an existing fixture preset or its deliberate absence.
    """
    source, destination = Path(source), Path(destination)
    preset = destination / 'defaults.json'
    previous = preset.read_bytes() if not defaults and preset.is_file() else None
    spec = importlib.util.spec_from_file_location('_vqro_fixture_install', source.parent / 'scripts/install_extensions.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    files = None
    if isinstance(include, (str, bytes)):
        raise ValueError('fixture selectors must be a collection')
    if include is not None:
        mapping = json.loads((source.parent / module.MAP).read_text(encoding='utf-8'))
        platform = module.selected_platform(None)
        candidates = [row['destination'] for row in mapping['files']
                      if platform in row.get('platforms', ['unix', 'windows'])]
        for pattern in include:
            if not any(_matches(path, pattern) for path in candidates):
                raise ValueError('unmapped fixture selector: ' + pattern)
        files = [path for path in candidates if any(_matches(path, pattern) for pattern in include)]
    rows = module.inventory(source.parent, files=files)
    module.install(source.parent, destination, files=files)
    if not defaults:
        if previous is None:
            preset.unlink(missing_ok=True)
        else:
            preset.write_bytes(previous)
    return [Path(row['destination']) for row in rows]


def copy_packages(source, destination):
    source = Path(source)
    spec = importlib.util.spec_from_file_location('_vqro_fixture_packages', source / 'vqro_packages.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.copy_packages(source, Path(destination))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--include', action='append', help='installed path selector; omission selects the full map')
    parser.add_argument('--no-defaults', action='store_true')
    args = parser.parse_args()
    install_extensions(args.source, args.destination, defaults=not args.no_defaults, include=args.include)
