"""Entry writer evidence from the existing bounded transaction history. No persistence/cache."""
import hashlib

from vqro_ext import VqroError
from vqro_display import label

HISTORY_LIMIT = 100
WRITER_LIMIT = 10
ATTRIBUTION = ('actor', 'principal', 'initiator', 'label')


def known(value):
    return 'unknown' if value is None else value


def inspect_entry(rpc, key, *, limit=HISTORY_LIMIT):
    if not isinstance(key, str) or not key.strip() or len(key.encode('utf-8')) > 1024:
        raise VqroError('invalid key: expected an entry key (for example workspace/active)', 'invalid')
    if type(limit) is not int or not 1 <= limit <= HISTORY_LIMIT:
        raise VqroError(f'invalid limit: expected 1 to {HISTORY_LIMIT} recent transactions', 'invalid')
    reason = None
    try:
        txns = rpc.call('workspace.history', {'limit': limit})['txns']
    except VqroError as error:
        txns = []
        reason = 'history unavailable (' + str(error.kind) + '); writer unknown'
    # Read AFTER history: a matching version is positive evidence, not a cached "last author" guess.
    # A write between these reads produces an unmatched version, hence unknown rather than misattribution.
    entry = rpc.call('workspace.get', {'key': key})
    version = entry['version'] if entry is not None else None
    writers = []
    for record in txns:
        change = next((change for change in record['changes'] if change['key'] == key), None)
        if change is None:
            continue
        after = change.get('after_version')
        writers.append({'txn': record['id'], 'version': after, 'operation': 'delete' if after is None else 'set',
                        'author': known(record.get('author')),
                        'attribution': {**{field: known(record.get(field)) for field in ATTRIBUTION},
                                        **{field: record[field] for field in ('cause', 'correlation') if field in record}},
                        'on_behalf_of': known(record.get('on_behalf_of')), 'at_ms': known(record.get('at_ms'))})
        if len(writers) == WRITER_LIMIT:
            break
    current = next((writer for writer in writers if writer['version'] == version), 'unknown') if entry is not None else 'unknown'
    if current == 'unknown' and reason is None:
        reason = ('no current entry version; recent deletions are historical evidence only' if entry is None else
                  'current version not in the retained/requested history (evicted, outside window, or changed during read)')
    return {'key': key, 'present': entry is not None, 'version': version, 'current_writer': current, 'writers': writers,
            'history': {'source': 'workspace.history', 'limit': limit, 'transactions_read': len(txns),
                        'writer_limit': WRITER_LIMIT, 'older_writers': 'unknown', 'reason': reason}}


def panel(result):
    rows = [{'type': 'text', 'text': 'Entry: ' + label(result['key'], 256), 'style': 'bold'},
            {'type': 'text', 'text': ('Observed version: ' + str(result['version'])) if result['present'] else 'Entry absent'},
            {'type': 'text', 'text': 'Current writer: ' + ('unknown' if result['current_writer'] == 'unknown' else
                                                         label(str(result['current_writer']['author']), 256))}]
    if result['history']['reason']:
        rows.append({'type': 'text', 'text': result['history']['reason'], 'style': 'dim'})
    rows.append({'type': 'text', 'text': f"Recent writers from {result['history']['transactions_read']} retained transactions "
                 f"(requested {result['history']['limit']}); older writers unknown", 'style': 'dim'})
    for writer in result['writers']:
        rows.append({'type': 'text', 'style': 'bold',
                     'text': f"Transaction {writer['txn']} · {writer['operation']} · version {writer['version']}"})
        fields = [('author (actual writer)', writer['author']),
                  ('actor', writer['attribution']['actor']), ('effective principal', writer['attribution']['principal']),
                  ('initiator', writer['attribution']['initiator']), ('label', writer['attribution']['label']),
                  ('on_behalf_of (forwarded invoker)', writer['on_behalf_of']), ('time (Unix ms)', writer['at_ms'])]
        fields.extend((field, writer['attribution'][field]) for field in ('cause', 'correlation') if field in writer['attribution'])
        rows.extend({'type': 'text', 'text': name + ': ' + label(str(value), 256)} for name, value in fields)
    rows.append({'text': 'Refresh evidence', 'command': 'settings.inspect',
                 'args': {'key': result['key'], 'limit': result['history']['limit']}})
    return {'title': 'Entry inspector', 'requires': ['items', 'menu'], 'items': rows}


def open_inspector(ext, args):
    key = args.get('key', args.get('text'))
    if key is None:
        raise VqroError('missing key (or text): pass an entry key such as workspace/active', 'invalid')
    result = inspect_entry(ext.vqro, key, limit=args.get('limit', HISTORY_LIMIT))
    view = 'settings.entry-inspector-' + hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]
    ext.contribute({'view/' + view: {'kind': 'panel', 'title': 'Entry inspector', 'items': []}}, exclusive=False)
    ext.publish(view, panel(result))
    return dict(result, client={'popup': {'view': view, 'width': 76}})
