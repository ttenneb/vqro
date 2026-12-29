#!/usr/bin/env python3
"""Coarse stdlib-only audit: names never bound anywhere in a bundled Python module.

Does not import/execute extensions or resolve lexical scopes/dynamic/star imports.
The default inventory is extensions/*.py, as in the independent audit; no vendor tree.
This catches missing imports, not every possible Python name-resolution error.
"""
import ast
import builtins
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def undefined_names(source, filename):
    tree = ast.parse(source, filename=filename)
    defined = set(dir(builtins)) | {'__file__', '__name__', '__doc__', '__package__',
                                  '__spec__', '__loader__', '__cached__', '__builtins__', '__annotations__'}
    star = False
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                star |= alias.name == '*'
                defined.add((alias.asname or alias.name).split('.')[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            defined.add(node.id)
        elif isinstance(node, ast.arg):
            defined.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            defined.update(node.names)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            defined.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            defined.add(node.rest)
    if star:
        return []  # The audit cannot resolve names supplied by a wildcard import.
    return sorted((node.lineno, node.id) for node in ast.walk(tree)
                  if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in defined)


def main(argv=None):
    paths = sorted(map(Path, sys.argv[1:] if argv is None else argv)) or sorted((ROOT / 'extensions').glob('*.py'))
    hits = 0
    for path in paths:
        try:
            findings = undefined_names(path.read_text(encoding='utf-8'), str(path))
        except (OSError, UnicodeError, SyntaxError) as error:
            print(f'{path}: cannot scan: {error}', file=sys.stderr)
            hits += 1
            continue
        for line, name in findings:
            print(f'{path}:{line}: undefined name {name}')
            hits += 1
    print(f'undefined-name scan: {len(paths)} files, {hits} hits')
    return 1 if hits else 0


if __name__ == '__main__':
    raise SystemExit(main())
