"""Strict bounded JSON hook edits preserving all bytes outside the owned insertions.

No whole-file pretty-printing: unrelated settings (including secrets) never appear in
our workspace documents, logs or preview diff. The installer alone keeps private originals.
"""
import hashlib
import json
import re
import shlex

EDITED_ENTRY = 'conflict: edited vqro entry left in place, remove it by hand or restore it'


class Document:
    def __init__(self, data, *, max_bytes=256 * 1024):
        if data and len(data) > max_bytes:
            raise ValueError('selected JSON exceeds its bounded integration size')
        self.text = data.decode('utf-8') if data is not None else '{}\n'
        self.spans = {}
        self.decoder = json.JSONDecoder(object_pairs_hook=self._object,
                                        parse_constant=lambda value: (_ for _ in ()).throw(ValueError('non-finite JSON number')))
        self.value, end = self.decoder.raw_decode(self.text.lstrip())
        if self.text.lstrip()[end:].strip() or not isinstance(self.value, dict):
            raise ValueError('selected hook settings must be one JSON object')
        self._scan(self._white(0), ())

    @staticmethod
    def _object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate JSON key; no installation attempted')
            result[key] = value
        return result

    def _white(self, i):
        while i < len(self.text) and self.text[i].isspace(): i += 1
        return i

    def _scan(self, i, path):
        if len(path) > 64:
            raise ValueError('JSON exceeds integration nesting bound')
        start = i
        char = self.text[i]
        if char in '{[':
            object_ = char == '{'
            end_char = '}' if object_ else ']'
            i = self._white(i + 1)
            n = 0
            while self.text[i] != end_char:
                if object_:
                    key, end = self.decoder.raw_decode(self.text, i)
                    i = self._white(end)
                    if self.text[i] != ':': raise ValueError('invalid JSON member')
                    i = self._white(i + 1)
                else: key = n
                i = self._scan(i, path + (key,))
                i = self._white(i)
                if self.text[i] == ',': i = self._white(i + 1)
                else: break
                n += 1
            if self.text[i] != end_char: raise ValueError('invalid JSON container')
            end = i + 1
        else:
            _, end = self.decoder.raw_decode(self.text, i)
        self.spans[path] = (start, end)
        return end

    def replace(self, path, content):
        start, end = self.spans[path]
        return (self.text[:start] + content + self.text[end:]).encode('utf-8')

    def add(self, path, key, value, *, with_edit=False):
        current = self.value
        for part in path: current = current[part]
        start, end = self.spans[path]
        content = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
        if isinstance(current, dict):
            content = json.dumps(key) + ':' + content
        elif not isinstance(current, list):
            raise ValueError('hook container is not an object or array')
        at = end - 1
        inserted = (',' if current else '') + content
        before = self.text.encode('utf-8')
        after = (self.text[:at] + inserted + self.text[at:]).encode('utf-8')
        offset = len(self.text[:at].encode('utf-8'))
        edit = {'before_offset': offset, 'before_end': offset, 'after_offset': offset,
                'after_end': offset + len(inserted.encode('utf-8')), 'removed': '', 'added': inserted,
                'before_sha256': hashlib.sha256(before).hexdigest(), 'after_sha256': hashlib.sha256(after).hexdigest()}
        return (after, edit) if with_edit else after


def merge_hooks(data, fragments, *, with_edits=False):
    result = b'{}\n' if data is None else data
    edits = []
    if data is None:
        edits.append({'stage': 1, 'before_offset': 0, 'before_end': 0, 'after_offset': 0, 'after_end': len(result),
                      'removed': '', 'added': result.decode(), 'before_sha256': hashlib.sha256(b'').hexdigest(),
                      'after_sha256': hashlib.sha256(result).hexdigest()})
    for event, fragment in fragments.items():
        doc = Document(result)
        hooks = doc.value.get('hooks')
        if 'hooks' not in doc.value:
            result, edit = doc.add((), 'hooks', {event: [fragment]}, with_edit=True)
        elif not isinstance(hooks, dict):
            raise ValueError('hooks must be an object')
        elif event not in hooks:
            result, edit = doc.add(('hooks',), event, [fragment], with_edit=True)
        elif not isinstance(hooks[event], list):
            raise ValueError('native hook event must be an array')
        elif fragment in hooks[event]:
            raise ValueError('owned hook already exists without an ownership receipt')
        else:
            result, edit = doc.add(('hooks', event), None, fragment, with_edit=True)
        edits.append(dict(edit, stage=len(edits) + 1))
    Document(result)  # final inserted entity must also satisfy strict JSON and size bounds
    return (result, edits) if with_edits else result


def _commands(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key == 'command' and isinstance(child, str): yield child
            elif isinstance(child, (dict, list)): yield from _commands(child)
    elif isinstance(value, list):
        for child in value: yield from _commands(child)


def _flag_values(argv, flag):
    return {argv[index + 1] for index, word in enumerate(argv[:-1]) if word == flag} | {
        word[len(flag) + 1:] for word in argv if word.startswith(flag + '=')}


def _plugin_profiles(argv):
    """Negative ownership recognition only, never plugin admission or command execution."""
    from vqro_plugin import SAFE_ID
    result = set()
    for raw in _flag_values(argv, '--plugin-config'):
        try:
            config = Document(raw.encode(), max_bytes=8192).value
            binding = config.get('binding')
            identifier = binding.get('profile') if isinstance(binding, dict) else None
            # A selected-profile witness remains ours when other fields are malformed.
            # Admission validation here would silently turn edited ownership into foreign data.
            if isinstance(identifier, str) and SAFE_ID.fullmatch(identifier):
                result.add(identifier)
        except (ValueError, UnicodeError):
            continue
    return result


def _owned_reference(value, fragment):
    """Recognize parsed reporter/profile/activation identity; NEVER execute shell text.

    A re-spaced, quoted or edited own command is a conflict, not evidence of removal.
    Another runtime's generic --profile flag alone does not make its hook ours.
    """
    expected = [shlex.split(command) for command in _commands(fragment)]
    selected = set().union(*(_plugin_profiles(argv) for argv in expected))
    if selected:
        # Negative witness only. Syntax damage cannot erase our marker or grant admission.
        # Scan the bounded hook entry, not a repaired/parsed command; preserve moved markers too.
        raw = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        if len(raw.encode()) > 1024 * 1024:
            raise ValueError(EDITED_ENTRY)  # uncertainty fails closed, never "foreign"
        witness = raw.replace('\\', '')
        if any(re.search(r'"profile"\s*:\s*"' + re.escape(identifier) + r'"', witness) for identifier in selected):
            return True
    for command in _commands(value):
        try: actual = shlex.split(command)
        except ValueError: actual = []
        for argv in expected:
            if not argv: continue
            profiles = _flag_values(argv, '--profile')
            states = _flag_values(argv, '--profile-state')
            plugin_profiles = _plugin_profiles(argv)
            if plugin_profiles & _plugin_profiles(actual):
                return True  # changed revision/executable is a conflict, never newly foreign ownership
            if not actual and '--plugin-config' in command and argv[0] in command and any(
                    re.search(r'"profile"\s*:\s*"' + re.escape(identifier) + r'"', command.replace('\\"', '"'))
                    for identifier in plugin_profiles):
                return True
            if (argv[0] in actual and profiles & _flag_values(actual, '--profile')
                    or states & _flag_values(actual, '--profile-state')):
                return True
            if not actual and (any(path in command for path in states) or argv[0] in command and any(
                    re.search(r'--profile(?:\s+|=)[\"\x27]?' + re.escape(name) + r'(?:[\"\x27]?(?:\s|$))', command)
                    for name in profiles)):
                return True  # malformed shell quoting around a recognizable owned marker: fail closed
    return False


def remove_hooks(data, fragments, _owner_command=None, *, with_edits=False):
    """Selective semantic removal; changed owned commands/fragments require human conflict resolution."""
    result, edits = data, []
    hooks = Document(result).value.get('hooks', {})
    if not isinstance(hooks, dict): raise ValueError('hooks changed type; removal conflict')
    for event, entries in hooks.items():
        if event not in fragments and any(_owned_reference(entries, fragment) for fragment in fragments.values()):
            raise ValueError(EDITED_ENTRY)
    for event, fragment in fragments.items():
        doc = Document(result)
        hooks = doc.value.get('hooks', {})
        if not isinstance(hooks, dict): raise ValueError('hooks changed type; removal conflict')
        entries = hooks.get(event, [])
        if not isinstance(entries, list): raise ValueError('hook event changed type; removal conflict')
        indexes = [i for i, value in enumerate(entries) if value == fragment]
        if any(value != fragment and _owned_reference(value, fragment) for value in entries):
            raise ValueError(EDITED_ENTRY)
        if len(indexes) > 1:
            raise ValueError('duplicated owned fragment; removal conflict')
        if not indexes:
            continue  # already removed by the human; never resurrect it from backup
        i = indexes[0]
        start, end = doc.spans[('hooks', event, i)]
        if i + 1 < len(entries):
            end = doc.spans[('hooks', event, i + 1)][0]
        elif i:
            start = doc.spans[('hooks', event, i - 1)][1]
        result = (doc.text[:start] + doc.text[end:]).encode('utf-8')
        offset = len(doc.text[:start].encode('utf-8'))
        removed = doc.text[start:end]
        edits.append({'stage': len(edits) + 1, 'before_offset': offset,
                      'before_end': offset + len(removed.encode('utf-8')), 'after_offset': offset,
                      'after_end': offset, 'removed': removed, 'added': '',
                      'before_sha256': hashlib.sha256(doc.text.encode('utf-8')).hexdigest(),
                      'after_sha256': hashlib.sha256(result).hexdigest()})
    Document(result)
    return (result, edits) if with_edits else result
