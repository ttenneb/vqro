"""Shared discovery for the optional development OpenTUI runtime; never installs it."""
import os
from pathlib import Path
import shutil


def find_bun():
    candidate = shutil.which('bun') or str(Path.home() / '.local/bin/bun')
    path = Path(candidate)
    return str(path.resolve()) if path.is_file() and os.access(path, os.X_OK) else None
