"""Bounded local evidence for private fixtures; metadata only, never replay effects."""
from collections import OrderedDict, deque
import json
from pathlib import Path
import threading
import time

MUTATIONS = {'workspace.apply', 'workspace.revert', 'operational.apply', 'operational.register',
             'command.invoke', 'resource.spawn', 'resource.invoke', 'resource.kill', 'resource.forget'}
FILE_BYTES = 65536
MAX_LOGS = 32


def clock():
    before = time.monotonic_ns()
    wall = time.time_ns()
    return {'monotonic_before_ns': before, 'wall_ns': wall, 'monotonic_after_ns': time.monotonic_ns()}


def tail(path, cap=FILE_BYTES):
    with path.open('rb') as stream:
        stream.seek(0, 2)
        size = stream.tell()
        stream.seek(max(0, size - cap))
        return stream.read(cap), size


class Trace:
    def __init__(self, limit=2048):
        self.records = deque(maxlen=limit)
        self.pending = OrderedDict()
        self.lock = threading.Lock()
        self.uncertain = None
        self.limit = limit

    def sent(self, method, request_id, connection, context):
        token = (connection, request_id)
        row = {'method': method, 'request_id': request_id, 'connection': connection,
               'case': context.get('case'), 'loop_index': context.get('loop_index'),
               'case_index': context.get('case_index')}
        with self.lock:
            self.pending[token] = row
            while len(self.pending) > self.limit:
                self.pending.popitem(last=False)
            self.records.append(dict(row, event='send', clock=clock()))
        return token

    def failed(self, token, error):
        with self.lock:
            row = self.pending.get(token)
            if row is None:
                return
            # A timeout/disconnect may follow an admitted write. Preserve it even
            # if a surrounding settle helper catches the exception.
            uncertain = row['method'] in MUTATIONS
            self.records.append(dict(row, event='failed', error=type(error).__name__,
                                     uncertain=uncertain, clock=clock()))
            if uncertain and self.uncertain is None:
                self.uncertain = dict(row)

    def received(self, request_id, connection, error):
        with self.lock:
            row = self.pending.get((connection, request_id))
            if row is not None:
                self.records.append(dict(row, event='error' if error else 'reply', clock=clock()))

    def launch_result(self, request_id, connection, result):
        """Only the bounded launch receipt fields needed to distinguish seed outcomes."""
        if not isinstance(result, dict):
            return
        fields = {}
        for key in ('state', 'outcome', 'host', 'agent', 'notice'):
            if isinstance(result.get(key), str):
                fields[key] = result[key][:512 if key == 'notice' else 256]
        for key in ('ready', 'setup_confirmed'):
            if type(result.get(key)) is bool:
                fields[key] = result[key]
        with self.lock:
            row = self.pending.get((connection, request_id))
            if row is not None:
                self.records.append(dict(row, event='launch.result', result=fields, clock=clock()))

    def capture(self, root, destination, phase):
        """Only known private-fixture files; bounded tails plus a workspace history summary."""
        root, destination = Path(root), Path(destination) / phase
        destination.mkdir(parents=True, exist_ok=True)
        with self.lock:
            data = {'records': list(self.records), 'uncertain': self.uncertain, 'limit': self.limit}
        (destination / 'rpc.json').write_text(json.dumps(data, indent=2) + '\n')
        files = [root / 'core.log', root / 'state/events.jsonl']
        files += sorted((root / 'state').rglob('*.log'))[:MAX_LOGS]
        manifest = []
        texts = []
        for path in dict.fromkeys(files):
            if not path.is_file() or path.is_symlink():
                continue
            content, size = tail(path)
            relative = path.relative_to(root)
            output = destination / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(content)
            manifest.append({'path': str(relative), 'bytes': size, 'retained_bytes': len(content)})
            if path.suffix == '.log':
                texts.append('--- ' + str(relative) + ' ---\n' + content.decode(errors='replace'))
        workspace = root / 'state/workspace.json'
        if workspace.is_file() and not workspace.is_symlink():
            size = workspace.stat().st_size
            summary = {'bytes': size, 'status': 'too_large' if size > 8 * 1024**2 else 'available'}
            if summary['status'] == 'available':
                try:
                    with workspace.open('rb') as stream:
                        state = json.loads(stream.read(8 * 1024**2 + 1))
                    summary.update(rev=state.get('rev'), history=[{
                        'id': row.get('id'), 'at_ms': row.get('at_ms'),
                        'changes': [{'key': str(c.get('key'))[:256], 'after_version': c.get('after_version')}
                                    for c in row.get('changes', [])[:128]]}
                        for row in state.get('history', [])[-128:]])
                except (ValueError, OSError):
                    summary['status'] = 'unreadable_or_midwrite'
            while len(json.dumps(summary).encode()) > FILE_BYTES:
                summary['history'].pop(0)
                summary['history_truncated'] = True
            (destination / 'workspace-history.json').write_text(json.dumps(summary) + '\n')
        (destination / 'manifest.json').write_text(json.dumps({'phase': phase, 'clock': clock(),
            'file_byte_cap': FILE_BYTES, 'log_file_cap': MAX_LOGS, 'files': manifest}, indent=2) + '\n')
        return '\n'.join(texts)
