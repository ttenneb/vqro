#!/usr/bin/env python3
"""Cheap source-wide popup/declaration contract, including untested new emitters.

Read actual contribute/set/declarations paths; expand literal loops and aliases,
and compare dynamic names by their nonempty prefix patterns. No view-name list.
"""
import argparse
import ast
import itertools
from functools import cache
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Scope:
    def __init__(self, node, parent, filename):
        self.node, self.parent, self.filename = node, parent, filename
        self.bindings, self.subscripts = {}, {}
        self.imports = {}

    def bind(self, target, value):
        if isinstance(target, ast.Name):
            self.bindings.setdefault(target.id, []).append(value)
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
            self.subscripts.setdefault(target.value.id, []).append(target.slice)


class Contract:
    def __init__(self, sources):
        self.scopes, self.modules, self.nodes, self.functions = [], {}, {}, {}
        for filename, source in sources.items():
            tree = ast.parse(source, filename=filename)
            scope = self.index(tree, None, filename)
            self.modules[filename.removesuffix('.py').replace('/', '.')] = scope
            self.modules.setdefault(Path(filename).stem, scope)
        for scope in self.scopes:
            for node in self.local_nodes(scope.node):
                if isinstance(node, ast.For):
                    for env in self.environments(node.target, node.iter, scope, {}):
                        for name, strings in env.items():
                            for string in strings:
                                scope.bind(ast.Name(id=name), ast.Constant(value=string))
        self.declarations, self.popups, self.unresolved = [], [], set()
        for scope in self.scopes:
            for node in self.local_nodes(scope.node):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'contribute' and node.args:
                    for key in self.keys(node.args[0], scope):
                        if key.startswith('view/'):
                            self.declarations.append((key[5:], scope))
                if isinstance(node, ast.Dict):
                    fields = {key.value: val for key, val in zip(node.keys, node.values) if isinstance(key, ast.Constant)}
                    if isinstance(fields.get('op'), ast.Constant) and fields['op'].value == 'set' and 'key' in fields:
                        self.declarations.extend((key[5:], scope) for key in self.strings(fields['key'], scope) if key.startswith('view/'))
                    if 'client' in fields:
                        self.client_popups(fields['client'], scope, node.lineno)
                if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant) and target.slice.value == 'client':
                            self.client_popups(node.value, scope, node.lineno)
                if isinstance(node, ast.Call):
                    if ((isinstance(node.func, ast.Name) and node.func.id == 'dict')
                            or (isinstance(node.func, ast.Attribute) and node.func.attr == 'update')):
                        for keyword in node.keywords:
                            if keyword.arg == 'client':
                                self.client_popups(keyword.value, scope, node.lineno)
                    if (isinstance(node.func, ast.Attribute) and node.func.attr == 'setdefault' and len(node.args) > 1
                            and isinstance(node.args[0], ast.Constant) and node.args[0].value == 'client'):
                        self.client_popups(node.args[1], scope, node.lineno)
                if isinstance(node, ast.Call) and ((isinstance(node.func, ast.Name) and node.func.id == 'confirm_popup')
                        or isinstance(node.func, ast.Attribute) and node.func.attr == 'confirm_popup') and len(node.args) > 1:
                    self.popups.extend((name, scope, node.lineno) for name in self.strings(node.args[1], scope))

    def client_popups(self, client, scope, line, seen=frozenset()):
        # A bookkeeping field named popup is not a client hint. Resolve only
        # dictionaries reachable from a client field, including both alias layers.
        token = (id(client), id(scope))
        if token in seen or isinstance(client, ast.Constant) or getattr(scope.node, 'name', '') == 'confirm_popup':
            return
        seen = seen | {token}
        for hint, owner in self.dictionaries(client, scope):
            if hint is None:
                # Forwarding another command's opaque client result introduces no
                # popup field here; its emitter owns the declaration check.
                continue
            for key, popup in zip(hint.keys, hint.values):
                if key is None:
                    self.client_popups(popup, owner, line, seen)
                    continue
                if not isinstance(key, ast.Constant) or key.value != 'popup' or isinstance(popup, ast.Constant):
                    continue
                for expression, popup_owner in self.dictionaries(popup, owner):
                    if expression is None:
                        self.unresolved.add(f'{scope.filename}:{line}: unresolved popup {ast.unparse(popup)}')
                        continue
                    for field, view in zip(expression.keys, expression.values):
                        if isinstance(field, ast.Constant) and field.value == 'view':
                            self.popups.extend((name, popup_owner, line) for name in self.strings(view, popup_owner))

    def local_nodes(self, node):
        yield node
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            yield from self.local_nodes(child)

    def index(self, node, parent, filename):
        scope = Scope(node, parent, filename)
        self.scopes.append(scope)
        self.nodes[id(node)] = scope
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.functions.setdefault(node.name, []).append(scope)
        for child in self.local_nodes(node):
            if isinstance(child, ast.Assign):
                for target in child.targets:
                    scope.bind(target, child.value)
            elif isinstance(child, ast.AnnAssign) and child.value:
                scope.bind(child.target, child.value)
            elif isinstance(child, ast.ImportFrom) and child.module:
                for alias in child.names:
                    scope.imports[alias.asname or alias.name] = (child.module, alias.name)
        for child in ast.walk(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and id(child) not in self.nodes:
                self.index(child, scope, filename)
        return scope

    def lookup(self, name, scope):
        current = scope
        while current:
            if name in current.bindings:
                return [(value, current) for value in current.bindings[name]]
            if name in current.imports:
                module, imported = current.imports[name]
                owner = self.modules.get(module)
                if owner:
                    return self.lookup(imported, owner)
            current = current.parent
        return []

    def strings(self, node, scope, env=None, seen=frozenset()):
        env = env or {}
        token = (id(node), id(scope))
        if token in seen:
            return {'{cycle}'}
        seen = seen | {token}
        if isinstance(node, ast.Constant):
            return {str(node.value)} if isinstance(node.value, (str, int)) else set()
        if isinstance(node, ast.Name):
            if node.id in env:
                return env[node.id]
            values = self.lookup(node.id, scope)
            return set().union(*(self.strings(value, owner, env, seen) for value, owner in values)) if values else {'{' + node.id + '}'}
        if isinstance(node, ast.Attribute):
            values = self.lookup(node.attr, scope)
            return set().union(*(self.strings(value, owner, env, seen) for value, owner in values)) if values else {'{' + node.attr + '}'}
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return {a + b for a in self.strings(node.left, scope, env, seen) for b in self.strings(node.right, scope, env, seen)}
        if isinstance(node, ast.JoinedStr):
            parts = [self.strings(part.value if isinstance(part, ast.FormattedValue) else part, scope, env, seen) for part in node.values]
            return {''.join(row) for row in itertools.product(*parts)}
        if isinstance(node, ast.IfExp):
            return self.strings(node.body, scope, env, seen) | self.strings(node.orelse, scope, env, seen)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'str' and node.args:
            return self.strings(node.args[0], scope, env, seen)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'replace' and len(node.args) == 2:
            old, new = node.args
            if isinstance(old, ast.Constant) and isinstance(new, ast.Constant):
                return {s.replace(old.value, new.value) for s in self.strings(node.func.value, scope, env, seen)}
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            returns = [self.strings(statement.value, function, env, seen)
                       for function in self.functions.get(node.func.id, []) if function.filename == scope.filename
                       for statement in self.local_nodes(function.node) if isinstance(statement, ast.Return) and statement.value]
            if returns:
                return set().union(*returns)
        if isinstance(node, ast.Subscript):
            return {'{' + ast.unparse(node.value) + '.' + ast.unparse(node.slice) + '}'}
        return {'{' + (node.func.attr if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) else 'dynamic') + '}'}

    def rows(self, node, scope, env):
        if isinstance(node, (ast.Tuple, ast.List)):
            for element in node.elts:
                if isinstance(element, ast.Starred):
                    yield from self.rows(element.value, scope, env)
                else:
                    yield element, env
        elif isinstance(node, ast.GeneratorExp):
            environments = [env]
            for generator in node.generators:
                environments = [e for old in environments for e in self.environments(generator.target, generator.iter, scope, old)]
            for environment in environments:
                yield node.elt, environment
        else:
            yield ast.Name(id='item'), env

    def environments(self, target, iterable, scope, env):
        for row, row_env in self.rows(iterable, scope, env):
            out = dict(row_env)
            if isinstance(target, (ast.Tuple, ast.List)):
                values = row.elts if isinstance(row, (ast.Tuple, ast.List)) else [ast.Name(id=getattr(name, 'id', 'item')) for name in target.elts]
                for name, val in zip(target.elts, values):
                    if isinstance(name, ast.Name):
                        out[name.id] = self.strings(val, scope, row_env)
            elif isinstance(target, ast.Name):
                out[target.id] = self.strings(row, scope, row_env)
            yield out

    def dictionaries(self, node, scope, seen=frozenset()):
        token = (id(node), id(scope))
        if token in seen:
            yield None, scope
            return
        seen = seen | {token}
        if isinstance(node, ast.Dict):
            yield node, scope
            return
        if isinstance(node, (ast.Name, ast.Attribute)):
            name = node.id if isinstance(node, ast.Name) else node.attr
            values = self.lookup(name, scope)
            if values:
                for value, owner in values:
                    yield from self.dictionaries(value, owner, seen)
                return
        if isinstance(node, ast.IfExp):
            yield from self.dictionaries(node.body, scope, seen)
            yield from self.dictionaries(node.orelse, scope, seen)
            return
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == 'dict' and not node.args and all(keyword.arg for keyword in node.keywords):
                yield ast.Dict(keys=[ast.Constant(value=keyword.arg) for keyword in node.keywords],
                               values=[keyword.value for keyword in node.keywords]), scope
                return
            returns = [(statement.value, function) for function in self.functions.get(node.func.id, [])
                       if function.filename == scope.filename for statement in self.local_nodes(function.node)
                       if isinstance(statement, ast.Return) and statement.value]
            if returns:
                for value, owner in returns:
                    yield from self.dictionaries(value, owner, seen)
                return
        yield None, scope

    def keys(self, node, scope, env=None, seen=frozenset()):
        env = env or {}
        token = (id(node), id(scope))
        if token in seen:
            return set()
        seen = seen | {token}
        if isinstance(node, ast.Dict):
            return set().union(*(self.keys(value, scope, env, seen) if key is None else self.strings(key, scope, env)
                                 for key, value in zip(node.keys, node.values)))
        if isinstance(node, ast.DictComp):
            environments = [env]
            for generator in node.generators:
                environments = [e for old in environments for e in self.environments(generator.target, generator.iter, scope, old)]
            return set().union(*(self.strings(node.key, scope, environment) for environment in environments))
        if isinstance(node, (ast.Name, ast.Attribute)):
            name = node.id if isinstance(node, ast.Name) else node.attr
            values = self.lookup(name, scope)
            # Class constants such as Collections.PANELS.
            if not values:
                values = [(value, owner) for owner in self.scopes if owner.filename == scope.filename
                          and isinstance(owner.node, ast.ClassDef) for value in owner.bindings.get(name, [])]
            keys = set().union(*(self.keys(value, owner, env, seen) for value, owner in values))
            keys.update(key for expression in scope.subscripts.get(name, []) for key in self.strings(expression, scope, env))
            return keys
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            keys = set()
            for function in self.functions.get(node.func.attr, []):
                if function.filename == scope.filename:
                    for statement in self.local_nodes(function.node):
                        if isinstance(statement, ast.Return) and statement.value:
                            keys.update(self.keys(statement.value, function, env, seen))
            return keys
        return set()

    @staticmethod
    def covers(declared, emitted):
        """A declaration may generalize an emitter, never merely overlap it.

        Treat each unresolved substitution as an indivisible wildcard token.
        Declaration literals cannot consume an emitter's unresolved token;
        declaration wildcards can consume either literals or wildcard tokens.
        """
        def tokens(template):
            return tuple(token for part in re.split(r'(\{[^}]*\})', template) if part
                         for token in ((None,) if part.startswith('{') and part.endswith('}') else tuple(part)))
        declaration, emission = tokens(declared), tokens(emitted)

        @cache
        def match(i, j):
            if i == len(declaration):
                return j == len(emission)
            if declaration[i] is None:
                return match(i + 1, j) or j < len(emission) and match(i, j + 1)
            return (j < len(emission) and emission[j] is not None and declaration[i] == emission[j]
                    and match(i + 1, j + 1))
        return match(0, 0)

    def failures(self):
        failures = set(self.unresolved)
        def literal_prefix(template):
            return re.sub(r'\{[^}]*\}', '', template)
        for name, owner, line in self.popups:
            matched = any((bool(literal_prefix(declared)) and bool(literal_prefix(name))
                           and self.covers(declared, name))
                          or (declared == name and source is owner) for declared, source in self.declarations)
            if not matched:
                failures.add(f'{owner.filename}:{line}: undeclared popup {name}')
        return sorted(failures)


def sources(root):
    return {str(path.relative_to(root / 'extensions')): path.read_text() for path in (root / 'extensions').rglob('*.py')}


class PopupContractTests(unittest.TestCase):
    def test_all_bundled_popup_declaration_paths(self):
        contract = Contract(sources(ROOT))
        self.assertFalse(contract.failures(), '\n'.join(contract.failures()))

    def test_declaration_must_cover_the_whole_dynamic_emitter_pattern(self):
        emitter = "def show(rid):\n return {'client': {'popup': {'view': 'agents-' + rid}}}\n"
        for declaration in (
            "ext.contribute({'view/agents-known': {'kind': 'panel'}})\n",
            "def setup(ext, suffix):\n ext.contribute({'view/agents-known-' + suffix: {'kind': 'panel'}})\n",
        ):
            with self.subTest(declaration=declaration):
                self.assertIn('agents-{rid}', '\n'.join(Contract({'new.py': declaration + emitter}).failures()))
        covering = "def setup(ext, rid):\n ext.contribute({'view/agents-' + rid: {'kind': 'panel'}})\n"
        self.assertEqual(Contract({'new.py': covering + emitter}).failures(), [])

    def test_aliased_popup_dictionaries_cannot_hide_undeclared_targets(self):
        for code in (
            "def show():\n popup = {'view': 'brand-new-popup'}\n return {'client': {'popup': popup}}\n",
            "def show():\n original = {'view': 'brand-new-popup'}\n popup = original\n client = {'popup': popup}\n return {'client': client}\n",
        ):
            with self.subTest(code=code):
                self.assertIn('brand-new-popup', '\n'.join(Contract({'new.py': code}).failures()))
                declaration = "ext.contribute({'view/brand-new-popup': {'kind': 'panel'}})\n"
                self.assertEqual(Contract({'new.py': declaration + code}).failures(), [])
        unresolved = "def show(popup):\n return {'client': {'popup': popup}}\n"
        self.assertIn('unresolved popup', '\n'.join(Contract({'new.py': unresolved}).failures()))

    def test_bookkeeping_popup_fields_are_not_client_hints(self):
        for code in (
            "def remember(token, popup):\n previews = {}\n previews[token] = {'view': 'saved-view', 'popup': popup}\n return previews\n",
            "def remember():\n popup = {'view': 'bookkeeping-only'}\n return {'popup': popup}\n",
        ):
            with self.subTest(code=code):
                contract = Contract({'new.py': code})
                self.assertEqual(contract.popups, [])
                self.assertEqual(contract.failures(), [])

    def test_real_client_hint_remains_fail_closed_through_aliases(self):
        code = ("def show():\n popup = {'view': 'undeclared-client-popup'}\n previews = {'popup': popup}\n"
                " hint = {'popup': popup}\n alias = hint\n return {'client': alias}\n")
        contract = Contract({'new.py': code})
        self.assertIn('undeclared popup undeclared-client-popup', '\n'.join(contract.failures()))
        self.assertEqual(len(contract.popups), 1)
        unresolved = "def show(popup):\n hint = {'popup': popup}\n alias = hint\n return {'client': alias}\n"
        self.assertIn('unresolved popup', '\n'.join(Contract({'new.py': unresolved}).failures()))
        for aliased in (
            "def show():\n popup = dict(view='undeclared-client-popup')\n hint = dict(popup=popup)\n return dict(client=hint)\n",
            "def show():\n popup = {'view': 'undeclared-client-popup'}\n hint = {'popup': popup}\n return {'client': {**hint}}\n",
        ):
            with self.subTest(code=aliased):
                self.assertIn('undeclared popup undeclared-client-popup', '\n'.join(Contract({'new.py': aliased}).failures()))

    def test_client_subscript_assignment_cannot_hide_a_popup(self):
        code = ("def show():\n result = {}\n popup = {'view': 'assigned-client-popup'}\n"
                " hint = {'popup': popup}\n result['client'] = hint\n return result\n")
        self.assertIn('undeclared popup assigned-client-popup', '\n'.join(Contract({'new.py': code}).failures()))
        declaration = "ext.contribute({'view/assigned-client-popup': {'kind': 'panel'}})\n"
        self.assertEqual(Contract({'new.py': declaration + code}).failures(), [])
        unresolved = "def show(popup):\n result = {}\n result['client'] = {'popup': popup}\n return result\n"
        self.assertIn('unresolved popup', '\n'.join(Contract({'new.py': unresolved}).failures()))

    def test_client_setdefault_and_update_cannot_hide_a_popup(self):
        for setter in ("result.setdefault('client', hint)", "result.update(client=hint)"):
            code = ("def show():\n result = {}\n popup = {'view': 'mutated-client-popup'}\n"
                    " hint = {'popup': popup}\n " + setter + "\n return result\n")
            with self.subTest(setter=setter):
                self.assertIn('undeclared popup mutated-client-popup', '\n'.join(Contract({'new.py': code}).failures()))
                declaration = "ext.contribute({'view/mutated-client-popup': {'kind': 'panel'}})\n"
                self.assertEqual(Contract({'new.py': declaration + code}).failures(), [])

    def test_opaque_client_forwarding_introduces_no_popup_field(self):
        code = "def forward(result):\n return {'client': dict(result['client'], close=True)}\n"
        self.assertEqual(Contract({'new.py': code}).failures(), [])

    def test_new_untested_popup_is_rejected(self):
        code = "def new_command(ext):\n return {'client': {'popup': {'view': 'new-untested-popup'}}}\n"
        self.assertIn('new-untested-popup', '\n'.join(Contract({'new.py': code}).failures()))
        contract = Contract(sources(ROOT))
        added = code.replace('new-untested-popup', 'agents-new-untested-r999')
        contract.popups.extend(Contract({'new.py': added}).popups)
        self.assertIn('agents-new-untested-r999', '\n'.join(contract.failures()))
        declared = "ext.contribute({'view/new-untested-popup': {'kind': 'panel'}})\n" + code
        self.assertEqual(Contract({'new.py': declared}).failures(), [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args()
    contract = Contract(sources(args.root))
    failures = contract.failures()
    for failure in failures:
        print(failure)
    print(f'Popup contract: {len(contract.popups)} popup patterns, {len(failures)} missing declarations')
    return bool(failures)


if __name__ == '__main__':
    raise SystemExit(main())
