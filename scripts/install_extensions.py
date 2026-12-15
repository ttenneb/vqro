#!/usr/bin/env python3
"""Install the explicit bundled code/data map, without building or starting anything.

Tests and observer/native assets retain their dedicated installers. A source move
changes this map, not installed path semantics. Current rows are byte-for-byte copies.
"""
import argparse
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MAP = 'scripts/extension-install-map.json'


def relative(value):
    """Portable map paths: no drive names, separators or parent traversal aliases."""
    if not isinstance(value, str) or not value or '\\' in value or ':' in value:
        raise ValueError(f'invalid map path: {value!r}')
    path = PurePosixPath(value)
    if path.is_absolute() or any(p in ('', '.', '..') for p in value.split('/')):
        raise ValueError(f'invalid map path: {value!r}')
    return Path(*path.parts)


def plain(path):
    for parent in (path, *path.parents):
        if parent.is_symlink() or (parent.exists() and getattr(parent.lstat(), 'st_file_attributes', 0) & 0x400):
            raise ValueError(f'linked install path: {parent}')


def launcher(entry):
    """Dormant until a move opts in: one in-process bootstrap, also importable.

    Launchers live at the installed root. No cwd, user site or PYTHONPATH imports;
    only explicit product directories and the selecting interpreter's stdlib.
    Native argv and the core's stdin lifetime channel remain in this process.
    """
    relative(entry)
    return '''# Generated compatibility entry; do not edit.
import sys as _sys
_zip = 'python%%d%%d.zip' %% _sys.version_info[:2]
if _sys.platform == 'win32':
    _sys.path[:] = [_sys.base_prefix + '/Lib', _sys.base_prefix + '/DLLs',
                    _sys.base_prefix + '/' + _zip]
else:
    _lib = (getattr(_sys, '_stdlib_dir', None) or _sys.base_prefix + '/' +
            _sys.platlibdir + '/python%%d.%%d' %% _sys.version_info[:2])
    _sys.path[:] = [_lib, _lib + '/lib-dynload',
                    _sys.base_prefix + '/' + _sys.platlibdir + '/' + _zip]
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parent
_entry = _root / %r
_sys.path[:0] = [str(p) for p in (_entry.parent, _root / 'sdk', _root / 'shared', _root)]
__file__ = str(_entry)
if __name__ == '__main__':
    _sys.argv[0] = __file__
exec(compile(_entry.read_bytes(), __file__, 'exec'), globals())
''' % entry


def selected_platform(platform):
    return platform or ('windows' if os.name == 'nt' else 'unix')


def copy_source(source, target, *, metadata=False):
    if metadata:
        shutil.copy2(source, target)
    else:
        # Former plain cp outputs: creation is source mode masked by umask;
        # overwriting preserves the staged destination's existing mode. Write
        # through the creation fd so read-only source modes can still be copied.
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                             stat.S_IMODE(source.stat().st_mode))
        with os.fdopen(descriptor, 'wb') as output, source.open('rb') as stream:
            shutil.copyfileobj(stream, output)


def plan(root, *, platform=None, files=None):
    # Private fixtures may request exact installed destinations from this same
    # map. Unselected source files are not read or required to exist.
    if isinstance(files, (str, bytes)):
        raise ValueError('install selection must be a collection of destinations')
    requested = None if files is None else {relative(value).as_posix().casefold() for value in files}
    platform = selected_platform(platform)
    if platform not in ('unix', 'windows'):
        raise ValueError('unknown install platform')
    root = Path(root)
    plain(root / MAP)
    mapping = json.loads((root / MAP).read_text(encoding='utf-8'))
    if set(mapping) != {'version', 'files', 'replace_directories'} or type(mapping['version']) is not int or mapping['version'] != 1:
        raise ValueError('unsupported install map')
    if not isinstance(mapping['files'], list) or not isinstance(mapping['replace_directories'], list):
        raise ValueError('invalid install map lists')
    rows, destinations = [], set()
    for row in mapping['files']:
        if not isinstance(row, dict) or set(row) - {'source', 'entry', 'destination', 'platforms', 'copy'}:
            raise ValueError('invalid install map row')
        if row.get('copy', 'plain') not in ('plain', 'metadata'):
            raise ValueError('invalid copy semantics')
        platforms = row.get('platforms', ['unix', 'windows'])
        if not isinstance(platforms, list) or not platforms or any(p not in ('unix', 'windows') for p in platforms):
            raise ValueError('invalid install platforms')
        if platform not in platforms:
            continue
        destination = relative(row.get('destination'))
        key = destination.as_posix().casefold()
        if key in destinations or any(key.startswith(p + '/') or p.startswith(key + '/') for p in destinations):
            raise ValueError(f'colliding install destination: {destination}')
        destinations.add(key)
        if ('source' in row) == ('entry' in row):
            raise ValueError('one source or compatibility entry required')
        if requested is not None and key not in requested:
            relative(row.get('source', row.get('entry')))
            continue
        if 'source' in row:
            source = root / relative(row['source'])
            plain(source)
            if not source.is_file():
                raise ValueError(f'missing install source: {source}')
        else:
            if destination.parent != Path('.'):
                raise ValueError('compatibility launchers must live at the installed root')
            relative(row['entry'])
        rows.append(row)
    if requested is not None and requested - destinations:
        raise ValueError('unmapped install selection: ' + ', '.join(sorted(requested - destinations)))
    selected = {row['destination'].casefold() for row in rows}
    for row in rows:
        if 'entry' in row and row['entry'].casefold() not in selected:
            raise ValueError('compatibility entry must be installed by the same map selection')
    replacements = []
    for value in mapping['replace_directories']:
        directory = relative(value)
        prefix = directory.as_posix().casefold() + '/'
        children = {path for path in destinations if path.startswith(prefix)}
        if not children:
            raise ValueError(f'unmapped replacement directory: {directory}')
        # A partial package selection must not delete unselected installed files.
        if children <= selected:
            replacements.append(directory)
    return sorted(rows, key=lambda row: row['destination']), replacements


def inventory(root, *, platform=None, files=None):
    return plan(root, platform=platform, files=files)[0]


def check_destination(destination, rows=()):
    plain(destination)
    if destination.exists():
        if not destination.is_dir():
            raise ValueError('install destination is not a directory')
        for path in destination.rglob('*'):
            plain(path)
            if not path.is_dir() and not path.is_file():
                raise ValueError(f'unsupported install file: {path}')
    for row in rows:
        target = destination / relative(row['destination'])
        if target.exists() and not target.is_file():
            raise ValueError(f'install output is not a file: {target}')
        for parent in target.parents:
            if parent.exists() and not parent.is_dir():
                raise ValueError(f'install parent is not a directory: {parent}')


def install(root, destination, *, platform=None, check=False, files=None):
    root, destination = Path(root), Path(os.path.abspath(destination))
    rows, replacements = plan(root, platform=platform, files=files)
    # Never replace a tree containing checkout inputs (private sibling roots work).
    # A subset must not publish over unselected checkout inputs either. This
    # reads the map only, never the unselected source files themselves.
    all_rows = json.loads((root / MAP).read_text(encoding='utf-8'))['files']
    inputs = [root / MAP, *(root / relative(row['source']) for row in all_rows if 'source' in row)]
    if any(Path(os.path.abspath(source)).is_relative_to(destination) for source in inputs):
        raise ValueError('install destination overlaps source inputs')
    check_destination(destination, rows)
    if check:
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.extension-install-', dir=destination.parent))
    previous, staged = temporary / 'previous', temporary / 'staged'
    published = False
    try:
        if destination.exists():
            shutil.copytree(destination, staged, copy_function=shutil.copy2)
        else:
            staged.mkdir()
        for directory in replacements:
            old = staged / directory
            if old.exists():
                shutil.rmtree(old)
        for row in rows:
            target = staged / relative(row['destination'])
            target.parent.mkdir(parents=True, exist_ok=True)
            if 'source' in row:
                # Windows Copy-Item copied source attributes for every class;
                # Unix package rows used copy2, unlike the former plain cp rows.
                copy_source(root / relative(row['source']), target,
                            metadata=selected_platform(platform) == 'windows' or row.get('copy') == 'metadata')
            else:
                target.write_text(launcher(row['entry']), encoding='utf-8', newline='\n')
        check_destination(destination, rows)
        if destination.exists():
            destination.rename(previous)
        try:
            staged.rename(destination)
            published = True
        except OSError:
            if previous.exists():
                previous.rename(destination)
            raise
    finally:
        # A failed rollback keeps the old complete tree for manual recovery.
        if published or not previous.exists():
            shutil.rmtree(temporary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--platform', choices=('unix', 'windows'))
    args = parser.parse_args()
    install(ROOT, args.destination, platform=args.platform, check=args.check)


if __name__ == '__main__':
    main()
