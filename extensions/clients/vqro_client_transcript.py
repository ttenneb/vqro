"""Passive plain transcript projection. No terminal effects, runtime access or producer imports."""
import unicodedata
import vqro_client_model as model

INPUT_BYTES = 64 * 1024
LOGICAL_LINES = 4096
CELLS = 65_536


def _bytes(text):
    # Exact metadata without allocating another whole publication-sized UTF-8 buffer.
    return sum(len(text[i:i + 4096].encode('utf-8')) for i in range(0, len(text), 4096))


def _prefix(text, limit):
    # At most four times the fixed byte limit is encoded, regardless of source length.
    return text[:limit].encode('utf-8')[:limit].decode('utf-8', errors='ignore')


def _control(c):
    return unicodedata.category(c) == 'Cc'


def _string_end(text, start, osc):
    at = start
    while at < len(text):
        if text[at] == '\u009c' or osc and text[at] == '\a':
            return at + 1
        if text.startswith('\x1b\\', at):
            return at + 2
        at += 1
    return len(text)


def _csi_end(text, start):
    at = start
    while at < len(text):
        if '@' <= text[at] <= '~':
            return at + 1
        at += 1
    return len(text)


def _escape_end(text, at):
    c, next_ = text[at], at + 1
    if c == '\x1b':
        if next_ == len(text):
            return next_
        second, start = text[next_], next_ + 1
        if second == '[':
            return _csi_end(text, start)
        if second == ']':
            return _string_end(text, start, True)
        if second in 'PX^_':
            return _string_end(text, start, False)
        end = next_
        while end < len(text) and ' ' <= text[end] <= '/':
            end += 1
        return min(end + 1, len(text))
    if c == '\u009b':
        return _csi_end(text, next_)
    if c == '\u009d':
        return _string_end(text, next_, True)
    if c in '\u0090\u0098\u009e\u009f':
        return _string_end(text, next_, False)
    return None


def _command_text(text):
    # A quoted tab is command data, not spaces to put in the clipboard.
    out, at = [], 0
    while at < len(text):
        end = _escape_end(text, at)
        if end is not None:
            at = end
            continue
        c = text[at]
        if not _control(c) or c in '\n\t':
            out.append(c)
        at += 1
    return ''.join(out)


def _project(text, max_cells, max_lines):
    if max_lines == 0:
        return [], bool(text), 0
    lines, cursor, cells, limited = [[]], 0, 0, False

    def clear(line, at):
        if at >= len(line):
            return
        lead = at
        while lead > 0 and line[lead] is None:
            lead -= 1
        end = lead + 1
        while end < len(line) and line[end] is None:
            end += 1
        for pos in range(lead, end):
            line[pos] = ' '

    def put(grapheme):
        nonlocal cursor, cells, limited
        line = lines[-1]
        width = model._md_width(grapheme)
        if width == 0:
            if 0 < cursor <= len(line):
                lead = cursor - 1
                while lead > 0 and line[lead] is None:
                    lead -= 1
                line[lead] += grapheme
            return
        end = cursor + width
        added = max(0, end - len(line))
        if cells + added > max_cells:
            limited = True
            return
        cells += added
        line.extend([' '] * added)
        for pos in range(cursor, end):
            clear(line, pos)
        line[cursor] = grapheme
        for pos in range(cursor + 1, end):
            line[pos] = None
        cursor = end

    at = 0
    while at < len(text) and not limited:
        c = text[at]
        next_ = at + 1
        end = _escape_end(text, at)
        if end is not None:
            at = end
            continue
        if c == '\n':
            if len(lines) == max_lines:
                limited = True
            else:
                lines.append([])
                cursor = 0
            at = next_
        elif c == '\r':
            cursor, at = 0, next_
        elif c == '\b':
            cursor, at = max(0, cursor - 1), next_
        elif c == '\t':
            for _ in range(8 - cursor % 8):
                put(' ')
            at = next_
        elif _control(c):
            at = next_
        else:
            end = next_
            while end < len(text) and not _control(text[end]):
                end += 1
            for grapheme in model._md_graphemes(text[at:end]):
                put(grapheme)
                if limited:
                    break
            at = end
    return [''.join(c for c in line if c is not None) for line in lines], limited, cells


def projection(item):
    """Known terminal row -> bounded plain parts and presentation lines; invalid -> caption fallback."""
    if not isinstance(item, dict) or item.get('type') != 'terminal':
        return None
    source = item.get('transcript')
    if not isinstance(source, dict) or not isinstance(source.get('output'), str):
        return None
    raw_command = source.get('command') if isinstance(source.get('command'), str) else None
    raw_output = source['output']
    command = _prefix(raw_command, INPUT_BYTES) if raw_command is not None else None
    output = _prefix(raw_output, INPUT_BYTES - _bytes(command or ''))
    command_plain = _command_text(command) if command is not None else None
    command_lines, command_limit, command_cells = _project(command_plain, CELLS, LOGICAL_LINES) if command_plain is not None else ([], False, 0)
    output_lines, output_limit, _ = _project(output, CELLS - command_cells, LOGICAL_LINES - len(command_lines))
    output_plain = '\n'.join(output_lines)
    lines = list(command_lines)
    if source.get('shell') is True and command is not None:
        lines[0] = '$ ' + lines[0]
    if lines:
        lines.append('')
    lines.extend(output_lines)
    command_cut = source.get('command_cut_bytes')
    if type(command_cut) is int and 0 < command_cut <= (1 << 64) - 1:
        lines.append(f'Command cut — {command_cut} bytes omitted')
    if command_limit or raw_command is not None and len(raw_command) > len(command):
        lines.append('Command preview clipped')
    cut = source.get('cut_bytes')
    if type(cut) is int and 0 < cut <= (1 << 64) - 1:
        lines.append(f'Output cut at {_bytes(raw_output) / 1000:.1f} KB — {cut} bytes omitted')
    if output_limit or len(raw_output) > len(output):
        lines.append('Output preview clipped')
    return {'command': command_plain, 'output': output_plain, 'lines': lines}
