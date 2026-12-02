"""Strict bounded JSON hook edits preserving all bytes outside the owned insertions.

No whole-file pretty-printing: unrelated settings (including secrets) never appear in
our workspace documents, logs or preview diff. The installer alone keeps private originals.
"""
import json


class Document:
    def __init__(self, data, *, max_bytes=256 * 1024):
        if data and len(data) > max_bytes:
            raise ValueError('selected JSON exceeds its bounded integration size')
        self.text = data.decode('utf-8') if data else '{}\n'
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

    def add(self, path, key, value):
        current = self.value
        for part in path: current = current[part]
        start, end = self.spans[path]
        content = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
        if isinstance(current, dict):
            content = json.dumps(key) + ':' + content
        elif not isinstance(current, list):
            raise ValueError('hook container is not an object or array')
        at = end - 1
        return (self.text[:at] + (',' if current else '') + content + self.text[at:]).encode('utf-8')


def merge_hooks(data, fragments):
    result = data or b'{}\n'
    for event, fragment in fragments.items():
        doc = Document(result)
        hooks = doc.value.get('hooks')
        if 'hooks' not in doc.value:
            result = doc.add((), 'hooks', {event: [fragment]})
        elif not isinstance(hooks, dict):
            raise ValueError('hooks must be an object')
        elif event not in hooks:
            result = doc.add(('hooks',), event, [fragment])
        elif not isinstance(hooks[event], list):
            raise ValueError('native hook event must be an array')
        elif fragment in hooks[event]:
            raise ValueError('owned hook already exists without an ownership receipt')
        else:
            result = doc.add(('hooks', event), None, fragment)
    return result


def remove_hooks(data, fragments, owner_command):
    """Selective semantic removal; changed owned commands/fragments require human conflict resolution."""
    result = data
    for event, fragment in fragments.items():
        doc = Document(result)
        hooks = doc.value.get('hooks', {})
        if not isinstance(hooks, dict): raise ValueError('hooks changed type; removal conflict')
        entries = hooks.get(event, [])
        if not isinstance(entries, list): raise ValueError('hook event changed type; removal conflict')
        indexes = [i for i, value in enumerate(entries) if value == fragment]
        if len(indexes) > 1:
            raise ValueError('duplicated owned fragment; removal conflict')
        if not indexes:
            if any(owner_command in json.dumps(entry, ensure_ascii=False) for entry in entries):
                raise ValueError('owned hook was edited; keep it and request a fresh removal decision')
            continue  # already removed by the human; never resurrect it from backup
        i = indexes[0]
        start, end = doc.spans[('hooks', event, i)]
        if i + 1 < len(entries):
            end = doc.spans[('hooks', event, i + 1)][0]
        elif i:
            start = doc.spans[('hooks', event, i - 1)][1]
        result = (doc.text[:start] + doc.text[end:]).encode('utf-8')
    Document(result)
    return result
