"""Shared discovery for the optional development OpenTUI runtime; never installs it."""
import os
from pathlib import Path
import shutil


def find_bun():
    candidate = shutil.which('bun') or str(Path.home() / '.local/bin/bun')
    path = Path(candidate)
    return str(path.resolve()) if path.is_file() and os.access(path, os.X_OK) else None


def find_modules(source, explicit=None):
    """The OpenTUI node_modules to use, read-only: an explicit path (the gate's --modules or
    VQRO_UPGRADE_OPENTUI_MODULES), else the checkout's own. Returns (path, problem): problem is
    None when it holds @opentui and its package.json/bun.lock match the checkout's client."""
    source = Path(source)
    chosen = explicit or os.environ.get('VQRO_UPGRADE_OPENTUI_MODULES') or str(source / 'node_modules')
    modules = Path(chosen).resolve()
    if not (modules / '@opentui').is_dir():
        return modules, 'missing @opentui in ' + str(modules)
    for name in ('package.json', 'bun.lock'):
        mine, theirs = source / name, modules.parent / name
        if not theirs.is_file() or mine.read_bytes() != theirs.read_bytes():
            return modules, 'dependency tree does not match ' + name
    return modules, None
