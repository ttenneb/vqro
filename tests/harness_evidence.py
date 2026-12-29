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


def scalar_fields(value, names):
    """Explicit diagnostic metadata only; never copy messages, argv or native payloads."""
    value = value if isinstance(value, dict) else {}
    return {key: value[key][:128] if isinstance(value[key], str) else value[key]
            for key in names if key in value and (isinstance(value[key], str) or
                type(value[key]) in (bool, int) or value[key] is None)}


def attempt_summary(reply):
    if 'capture_error' in reply:
        return {'capture_error': reply['capture_error']}
    entry = reply.get('entry')
    if not isinstance(entry, dict):
        return {'present': False}
    value = entry.get('value')
    value = value if isinstance(value, dict) else {}
    fields = scalar_fields(value, ('state', 'phase', 'kind', 'epoch', 'resource', 'source',
                                   'session', 'native_id', 'binding_version', 'record_fingerprint'))
    refusal = value.get('refusal')
    if isinstance(refusal, dict):
        fields['refusal'] = scalar_fields(refusal, ('kind', 'phase', 'source', 'runtime', 'session'))
        resources = refusal.get('resources')
        if isinstance(resources, list):
            fields['refusal'].update(resources_count=len(resources),
                resources=[item[:128] for item in resources[:8] if isinstance(item, str)],
                resources_truncated=len(resources) > 8)
    return {'present': True, 'version': entry.get('version'), 'fields': fields,
            'fields_omitted': len(set(value) - set(fields))}


def resource_summary(reference, resources):
    value = resources.get(reference) if isinstance(reference, str) else None
    value = value if isinstance(value, dict) else {}
    result = dict(present=bool(value), **scalar_fields(value, (
        'id', 'kind', 'state', 'available', 'stale', 'provider', 'provider_generation', 'host')))
    if isinstance(reference, str):
        result.setdefault('id', reference[:128])
    if isinstance(value.get('exit'), dict):
        result['exit'] = scalar_fields(value['exit'], ('reason', 'exit_code', 'signal'))
    return result


def provider_summary(name, providers):
    value = providers.get(name) if isinstance(name, str) else None
    value = value if isinstance(value, dict) else {}
    result = dict(present=bool(value), **scalar_fields(value, ('role', 'connected', 'synced', 'generation')))
    if isinstance(name, str):
        result['name'] = name[:128]
    result['identity_persistence'] = scalar_fields(value.get('identity_persistence'), ('state',))
    return result


def pass_summary(reply):
    result = attempt_summary(reply)
    entry = reply.get('entry')
    value = entry.get('value') if isinstance(entry, dict) else None
    views = value.get('views') if isinstance(value, dict) else None
    if isinstance(views, list):
        result.update(views=[view[:128] for view in views[:32] if isinstance(view, str)],
                      views_count=len(views), views_truncated=len(views) > 32)
    return result


def health_summary(phase, snapshot, agents, attempts, plan=None, decisions=None):
    rows = []
    resources = {row['id']: row for row in (snapshot.get('resources') or [])
                 if isinstance(row, dict) and isinstance(row.get('id'), str)}
    providers = snapshot.get('providers') or {}
    providers = providers if isinstance(providers, dict) else {}
    for rid in agents[:32]:
        view = 'agents-' + rid
        binding = snapshot.get('entries', {}).get('view/' + view)
        binding = binding if isinstance(binding, dict) else {}
        content = snapshot.get('live', {}).get(view)
        items = content.get('items', []) if isinstance(content, dict) else []
        items = items if isinstance(items, list) else []
        types = {}
        for item in items:
            kind = item.get('type') if isinstance(item, dict) else None
            kind = kind if kind in ('composer', 'text', 'button', 'table', 'input', 'row', 'column') else 'other'
            types[kind] = types.get(kind, 0) + 1
        record_row = snapshot.get('entries', {}).get('doc/agent-restore/views/' + view)
        record = record_row.get('value') if isinstance(record_row, dict) else None
        record = record if isinstance(record, dict) else {}
        source_id = record.get('resource') if isinstance(record.get('resource'), str) else rid
        source = resources.get(source_id, {})
        host_id = record.get('host') or source.get('host')
        host = resources.get(host_id, {}) if isinstance(host_id, str) else {}
        lifecycle = {'record': dict(present=bool(record), **scalar_fields(record, ('resource', 'host', 'provider', 'runtime'))),
                     'source': resource_summary(source_id, resources),
                     'host': resource_summary(host_id, resources),
                     'backend': provider_summary(record.get('provider') or host.get('provider'), providers),
                     'runtime_provider': provider_summary(source.get('provider'), providers)}
        state = (decisions or {}).get(rid)
        if isinstance(state, str):
            lifecycle['candidate_snapshot_guard_state'] = state[:128]  # derived, not a protected attempt
        rows.append({'agent': rid[:128], 'view': view[:128],
            'lifecycle': lifecycle,
            'binding': dict(present=bool(binding), version=binding.get('version'),
                **scalar_fields(binding.get('value'), ('publication_paused', 'resource', 'agent_binding'))),
            'live': {'present': isinstance(content, dict), 'item_count': len(items), 'types': types,
                     'has_composer': bool(types.get('composer'))},
            'attempts': {name: attempt_summary(reply) for name, reply in attempts.get(rid, {}).items()}})
    return {'phase': phase[:128], 'clock': clock(), 'affected_count': len(agents),
            'snapshot_epoch': scalar_fields(snapshot, ('epoch',)).get('epoch'),
            'restore_pass': pass_summary(plan or {}), 'observations_are_atomic': False,
            'agents_truncated': len(agents) > 32, 'agents': rows}


class Trace:
    def __init__(self, limit=2048):
        self.records = deque(maxlen=limit)
        self.pending = OrderedDict()
        self.lock = threading.Lock()
        self.uncertain = None
        self.limit = limit
        self.health_failures = deque(maxlen=4)

    def health_failure(self, phase, snapshot, agents, attempts, *, plan=None, decisions=None):
        with self.lock:
            self.health_failures.append(health_summary(phase, snapshot, agents, attempts, plan, decisions))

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
            health = json.loads(json.dumps({'failures': list(self.health_failures)}))
        (destination / 'rpc.json').write_text(json.dumps(data, indent=2) + '\n')
        while len(json.dumps(health).encode()) + 1 > FILE_BYTES:
            health['truncated'] = True
            if len(health['failures']) > 1:
                health['failures'].pop(0)
            else:
                health['failures'][0]['agents'].pop()
                health['failures'][0]['agents_truncated'] = True
        (destination / 'health-failures.json').write_text(json.dumps(health) + '\n')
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
