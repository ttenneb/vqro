"""Read-only bounded context joins. Placement never proves caller identity."""
import json
import time

import copy
import hashlib
import agent_native_queue
from vqro_provider import _text_controls
from vqro_display import sender_text
from vqro_ext import VqroError

HELP = '✉ inbox: vqro run agents.inbox | jq -r .text'
INBOX_HELP = HELP
LIVE_SENDS = frozenset(('recorded', 'dispatched', 'running', 'choosing'))
ENDED = frozenset(('finished', 'gone', 'ended', 'closed'))

MAX_RESULT_BYTES = 64 * 1024
MAX_RESOURCES, MAX_VIEWS, MAX_LOCATIONS = 64, 128, 256  # global result-list caps


def mapping(value):
    return value if isinstance(value, dict) else {}


def text(value):
    # Do not shorten opaque identifiers into a different identity; an over-bound fact stays unknown.
    return value if isinstance(value, str) and value and len(value.encode()) <= 256 else None


def multiplicity(count, uncertain=False):
    return 'ambiguous' if count > 1 else 'unique' if count == 1 and not uncertain else 'unknown'


def omitted(count, noun):
    return f'truncated: {count} more {noun}' if count else None


def locations(node, path=()):
    """Every genuine view occurrence, or (None, path) for an unknown subtree. Leaf extras are opaque."""
    if not isinstance(node, dict) or len(path) > 192:  # store depth is bounded; guard unknown future shapes too
        yield None, list(path)
        return
    if isinstance(node.get('view'), str):
        yield node['view'], list(path)
        return  # Core admits leaves without validating unused children/tabs extras.
    known = False
    for field in ('children', 'tabs'):
        if field not in node:
            continue
        children = node[field]
        if not isinstance(children, list):
            yield None, list(path)
            continue
        known = True
        for index, child in enumerate(children):
            child_path = (*path, field, index)
            if field == 'tabs':
                child, child_path = mapping(child).get('node'), (*child_path, 'node')
            yield from locations(child, child_path)
    if not known:
        yield None, list(path)


def query(ext):
    # Do NOT hello on the extension connection and call that the invoker's identity.
    caller = dict(ext.caller() or {})  # SDK callback: original core-bound hello fields, including forwarding.
    snapshot = ext.vqro.call('workspace.snapshot', {})
    identity = {key: caller.get(key) for key in ('principal', 'actor', 'initiator')}
    identity.update(actual_author=caller.get('author'), source='core command callback (hello-bound invoker)')
    principal = identity['principal']
    entries = snapshot['entries']
    owner = mapping(entries.get('doc/principals/owner')).get('value')
    known = isinstance(principal, str) and principal not in ('', 'undeclared', 'owner-unset')
    # Charge each bounded row BEFORE appending. The other half reserves the fixed envelope, JSON nesting,
    # counters and completeness labels (also bounded by the list caps). No full expanded result is built first.
    remaining = MAX_RESULT_BYTES // 2
    def fits(row):
        nonlocal remaining
        size = len(json.dumps(row, ensure_ascii=True).encode()) + 2
        if size > remaining:
            return False
        remaining -= size
        return True

    resources, total_resources = {}, 0
    for resource in sorted(snapshot['resources'], key=lambda r: r['id']):
        facts = mapping(mapping(resource.get('data')).get('agent'))
        tag = resource.get('principal') or facts.get('principal')  # same precedence as wave-1 agents.send
        if not known or tag != principal:
            continue
        total_resources += 1
        session_id = text(mapping(facts.get('session')).get('id'))
        row = {'resource': resource['id'], 'kind': text(resource.get('kind')),
               'incarnation': text(resource.get('incarnation')),
               'available': resource.get('available') if type(resource.get('available')) is bool else None,
               'session': {'id': session_id} if session_id else None, 'agent_epoch': text(facts.get('epoch')),
               'binding_source': 'resource.principal' if resource.get('principal') else 'resource.data.agent.principal',
               'binding_age_ms': None, 'views': [], 'views_more': 0, 'location': 'unknown', 'truncated': None}
        if len(resources) < MAX_RESOURCES and fits(row):
            resources[resource['id']] = row

    views, location_counts = {}, {rid: 0 for rid in resources}
    for key, entry in sorted(entries.items()):
        if not key.startswith('view/'):
            continue
        rid = mapping(entry.get('value')).get('resource')
        if not isinstance(rid, str) or rid not in resources:
            continue
        row = {'view': text(key[5:]), 'version': entry.get('version'), 'locations': [],
               'location': 'unknown', 'locations_more': 0, 'truncated': None}
        if row['view'] and len(views) < MAX_VIEWS and fits(row):
            resources[rid]['views'].append(row)
            views[key[5:]] = (row, rid, 0)
        else:
            resources[rid]['views_more'] += 1

    unknown, kept_locations = 0, 0
    for key, entry in sorted(entries.items()):
        if not key.startswith('layout/'):
            continue
        for view, path in locations(entry.get('value')):
            if view is None:
                unknown += 1
                continue
            rid = mapping(mapping(entries.get('view/' + view)).get('value')).get('resource')
            if not isinstance(rid, str) or rid not in resources:
                continue
            location_counts[rid] += 1  # includes occurrences of views omitted from the result
            if view not in views:
                continue
            row, rid, count = views[view]
            views[view] = row, rid, count + 1
            location = {'layout': text(key), 'version': entry.get('version'), 'path': path}
            if location['layout'] and kept_locations < MAX_LOCATIONS and fits(location):
                row['locations'].append(location)
                kept_locations += 1
            else:
                row['locations_more'] += 1
    for row, _, count in views.values():
        row['location'] = multiplicity(count, unknown > 0)
        row['truncated'] = omitted(row['locations_more'], 'locations')
    for rid, row in resources.items():
        row['location'] = multiplicity(location_counts[rid], unknown > 0)
        row['truncated'] = omitted(row['views_more'], 'views')
    more = total_resources - len(resources)
    notice_binding = {'state':'unknown','reason':'protected notice resolver unavailable'}
    try:
        resolved = ext.invoke('coordination.notice.parent', {})
        if (isinstance(resolved, dict) and resolved.get('state') in ('bound','held','owner','unbound','ambiguous','unsupported','unknown')
                and len(json.dumps(resolved, ensure_ascii=True).encode()) <= 4096):
            notice_binding = resolved
    except Exception:
        pass  # generic snapshot associations remain useful without the optional notice resolver
    continuity = {'state': 'unknown', 'reason': 'no confirmed protected restart explanation'}
    explained = mapping(notice_binding.get('continuity'))
    if (notice_binding.get('state') == 'bound' and explained.get('state') == 'confirmed'
            and explained.get('meaning') == 'same conversation, restarted'
            and all(text(explained.get(key)) for key in ('predecessor', 'successor', 'lineage'))
            and explained.get('successor') == mapping(notice_binding.get('parent')).get('id')):
        continuity = {key: explained[key] for key in ('state', 'meaning', 'predecessor', 'successor', 'lineage')}
    return {'inbox_help': INBOX_HELP, 'identity': identity, 'binding': multiplicity(total_resources), 'notice_binding':notice_binding,
            'continuity':continuity, 'resources': list(resources.values()),
            'resources_more': more, 'truncated': omitted(more, 'resources'), 'qualification': 'unknown',
            'owner_principal': principal == owner if known else None,
            'observation': {'epoch': snapshot['epoch'], 'seq': snapshot['seq'], 'at_ms': time.time_ns() // 1_000_000,
                            'source': 'workspace.snapshot', 'binding_age_ms': None, 'layout_parts_unknown': unknown},
            'notice': 'Snapshot associations only; native binding age unknown. notice_binding separately reports protected parent-notice eligibility. Verify session/incarnation with the launcher receipt. '
                      'Owner inheritance and delegation are not endpoint identity proof. '
                      'View/layout paths and workspace/active never prove identity.'}


# Recipient-bound inbox projection; existing context associations above remain read-only hints.
def assertable(value):
    if not isinstance(value, str):
        return False
    try:
        if not 0 < len(value.encode('utf-8')) <= 256:
            return False
    except UnicodeEncodeError:
        return False
    if any(char.isspace() or _text_controls(char) for char in value):
        return False
    folded = value.encode('ascii', 'replace').decode().lower()
    return folded not in ('undeclared', 'owner-unset', 'system') and not folded.startswith(('extension:', 'host:', 'system:'))


def refuse(message, next_text='Use agents.list, then ask the workspace owner to select the agent.'):
    raise VqroError(message, 'unavailable', data={'outcome': 'rejected', 'next': {'text': next_text}})


def recipient(ext, args):
    """Current callback authority only; no args/context/native-agent principal fallback or lease."""
    if not isinstance(args, dict):
        refuse('Inbox arguments must be an object.', 'Use agents.inbox with no arguments to list messages.')
    principal = mapping(ext.caller()).get('principal')
    if not assertable(principal) or getattr(ext, 'degraded', None):
        refuse("Your agent isn't known here.")
    with ext.cache_lock:
        if 'agent' in args:
            if principal != ext.owner():
                refuse('Only the workspace owner can select another agent.')
            rid = args['agent']
            resource = ext.resources.get(rid) if isinstance(rid, str) else None
            if not resource or resource.get('kind') != 'agent':
                refuse("That agent isn't available here.")
            return rid
        matches = []
        for rid, resource in ext.resources.items():
            if resource.get('kind') != 'agent':
                continue
            host_id = resource.get('host')
            host = ext.resources.get(host_id) if isinstance(host_id, str) else None
            if (host and host.get('kind') == 'terminal' and assertable(host.get('principal'))
                    and host['principal'] == principal):
                matches.append((rid, resource, host))
        if len(matches) != 1:
            refuse("Your agent isn't uniquely known here.")
        rid, resource, host = matches[0]
        if any(row.get('stale') or row.get('available') is False or row.get('state') in ENDED for row in (resource, host)):
            refuse("Your agent's connection isn't current.")
        return rid


def stamp(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def visible(value, limit=160):
    return sender_text(str(value)).encode('utf-8')[:limit].decode('utf-8', errors='ignore')


def body_text(value):
    return '\n'.join(sender_text(line) for line in value.split('\n'))


class Inbox:
    def __init__(self, agents):
        self.agents, self.ext = agents, agents.ext
        self.observations = {}  # Same bounded native correlation algorithm as the existing agent pane.

    def _target(self, rid):
        args = {'agent': rid} if mapping(self.ext.caller()).get('principal') == self.ext.owner() else {}
        if recipient(self.ext, args) != rid:
            refuse('Your agent changed while reading the inbox.', 'List the inbox again.')

    def _coord_count(self, rid):
        """A bounded revision-qualified read, not an owner bypass or a recipient disposition."""
        try:
            before = self.ext.invoke('coord.inbox.window', {})
            if not isinstance(before, dict) or not isinstance(before.get('epoch'), str):
                return None
            cursor, revision, count, seen = None, None, 0, set()
            for _ in range(64):
                args = {'target': rid}
                if cursor is not None:
                    args['page'] = cursor
                page = self.ext.invoke('coord.inbox.list', args)
                if (not isinstance(page, dict) or not isinstance(page.get('items'), list) or len(page['items']) > 64
                        or not isinstance(page.get('revision'), str) or not page['revision'] or len(page['revision']) > 256
                        or 'next' not in page):
                    return None
                if revision is not None and revision != page['revision']:
                    return None
                revision = page['revision']
                for row in page['items']:
                    if (not isinstance(row, dict) or row.get('stale') or row.get('read_only')
                            or mapping(row.get('to')).get('agent') != rid
                            or not isinstance(row.get('delivery'), str) or row['delivery'] in seen):
                        return None
                    seen.add(row['delivery'])
                    count += row.get('state') in ('recorded', 'held')
                cursor = page['next']
                if cursor is None:
                    after = self.ext.invoke('coord.inbox.window', {})
                    return count if isinstance(after, dict) and after.get('epoch') == before['epoch'] else None
                if not isinstance(cursor, str) or not cursor or len(cursor) > 4096:
                    return None
            return None
        except (VqroError, OSError, EOFError):
            return None  # Unknown is not an empty inbox, and no read is automatically retried.

    def _sender(self, record, resources, owner):
        principal = record.get('principal')
        if not assertable(principal):
            return {'label': 'unknown', 'kind': 'unknown'}
        if principal == owner:
            return {'label': 'You', 'kind': 'owner'}  # Configured owner, not proof of personhood.
        associated = []
        for rid, resource in resources.items():
            host = resources.get(resource.get('host')) if isinstance(resource.get('host'), str) else None
            if resource.get('kind') == 'agent' and host and host.get('kind') == 'terminal' and host.get('principal') == principal:
                associated.append((rid, resource))
        if len(associated) == 1:
            rid, resource = associated[0]
            return {'label': visible(resource.get('name') or 'Agent', 80), 'kind': 'agent', 'agent': rid}
        return {'label': 'unknown', 'kind': 'unknown'}

    def _collect(self, rid):
        self._target(rid)
        with self.agents.lock, self.ext.cache_lock:
            self._target(rid)
            resources = copy.deepcopy(self.ext.resources)
            resource = resources[rid]
            facts = mapping(mapping(resource.get('data')).get('agent'))
            records = copy.deepcopy(list(self.agents.send_queue.records.values()))
            owner = self.ext.owner()
            if rid not in self.observations:
                if len(self.observations) >= 64:
                    self.observations.pop(next(iter(self.observations)))
                self.observations[rid] = {}
            queue = facts.get('queue')
            incomplete = facts.get('incomplete', [])
            known = (isinstance(queue, list) and len(queue) <= 32 and not resource.get('stale')
                     and resource.get('available') is not False and resource.get('state') not in ENDED
                     and facts.get('lifecycle') != 'ended' and isinstance(incomplete, list) and 'queue' not in incomplete
                     and all(isinstance(item, dict) and isinstance(item.get('preview'), str)
                             and len(item['preview'].encode('utf-8', errors='replace')) <= 256 for item in queue))
            matched = agent_native_queue.matches(resource, facts, records, self.observations[rid]) if known else {}
        rows, correlated = [], set()
        host = resources.get(resource.get('host')) if isinstance(resource.get('host'), str) else None
        revision = stamp([getattr(self.ext, 'epoch', None), rid, resource.get('host'),
                          mapping(host).get('principal'),
                          resource.get('incarnation'), facts.get('epoch'), facts.get('session'), queue])
        if known:
            for index, item in enumerate(queue):
                record = matched.get(index)
                complete = item.get('preview_complete') is True or (
                    item.get('preview_complete') is None and mapping(resource.get('status')).get('app') == 'pi'
                    and len(item['preview'].encode()) < 253)
                body = record['text'] if record else item['preview'] if complete else None
                if record:
                    correlated.add(record['delivery'])
                rows.append({'source': 'pi', 'locator': {'source': 'pi', 'id': str(index + 1), 'revision': revision},
                             'sender': self._sender(record, resources, owner) if record else {'label': 'in Pi', 'kind': 'unknown'},
                             'sender_evidence': 'matched_submission' if record else 'unknown', 'identity': 'observation',
                             'mode': item.get('mode'), 'state': 'waiting', 'preview': item['preview'],
                             'body_available': body is not None, '_body': body, 'allowed_actions': ['read']})
        send_count = 0
        for record in records:
            if (record.get('resource') != rid or record.get('command') or record.get('stage') not in LIVE_SENDS
                    or record.get('delivery') in correlated or not self.agents.send_queue.matches(record, resource)):
                continue
            send_count += 1
            rows.append({'source': 'send', 'locator': {'source': 'send', 'id': record['delivery'],
                                                      'revision': self.agents.send_queue.revision(record)},
                         'sender': self._sender(record, resources, owner), 'sender_evidence': 'submission',
                         'mode': record.get('mode'), 'state': {'recorded': 'queued', 'choosing': 'waiting'}.get(record['stage'], 'sending'),
                         'preview': record['text'], 'body_available': True, '_body': record['text'], 'allowed_actions': ['read']})
        coord = self._coord_count(rid)
        self.ext.fresh()
        self._target(rid)  # Blocking observations are not an authority lease.
        incomplete = ([] if known else ['pi']) + ([] if coord is not None else ['coord'])
        counts = {'pi': len(queue) if known else None, 'send': send_count, 'coord': coord}
        for n, row in enumerate(rows, 1):
            row['n'] = n
            row['preview'] = row['preview'].encode()[:256].decode('utf-8', errors='ignore')
        return {'version': 1, 'agent': rid, 'counts': counts, 'incomplete': incomplete,
                'rows': rows, 'send_history_gap': self.agents.send_queue.history_gap,
                'observed_at_ms': time.time_ns() // 1_000_000, 'help': HELP}

    def project(self, rid):
        """The single public normalized list projection, also used by the coordination facade."""
        return self._render(self._collect(rid), 'list')

    def run(self, args):
        args = {} if args is None else args
        self.ext.fresh()
        rid = recipient(self.ext, args)
        action = args.get('action', 'list')
        if action not in ('list', 'read'):
            message = ('Not taken: clearing this queue cannot yet return every message safely.'
                       if action == 'take_all' else 'This inbox is read-only here.')
            refuse(message, 'Let the messages deliver; list or read them without taking.')
        result = self._collect(rid)
        rows = result['rows']
        if action == 'read':
            if 'locator' in args:
                selected = [row for row in rows if row['locator'] == args['locator']]
            else:
                n = args.get('n')
                selected = [row for row in rows if type(n) is int and row['n'] == n]
            if len(selected) != 1:
                refuse('That message is no longer in this list.', 'List the inbox again and choose its number or locator.')
            rows = result['rows'] = selected
        return self._render(result, action)

    @staticmethod
    def _render(result, action):
        rows = result['rows']
        if action == 'read':
            row = rows[0]
            heading = ('In Pi' if row['source'] == 'pi' and row['sender']['kind'] == 'unknown' else
                       'Sender unknown' if row['sender']['kind'] == 'unknown' else 'From ' + row['sender']['label'])
            result['text'] = (heading + '\n' + body_text(row['_body']) if row['body_available']
                              else 'Full text is not available here; let the message deliver.\n' + body_text(row['preview']) + ' …cut')
        else:
            count = sum(value for value in result['counts'].values() if type(value) is int)
            noun = 'waiting' if not result['incomplete'] and all(row['state'] != 'sending' for row in rows) else 'visible'
            result['text'] = f'{count} {noun}' + (' · some queues are unavailable' if result['incomplete'] else '')
            for row in rows:
                quoted = json.dumps(visible(row['preview'], 120), ensure_ascii=False)
                detail = ({'boundary': 'steer', 'settle': 'follow-up'}.get(row['mode'], 'waiting')
                          if row['source'] == 'pi' and isinstance(row['mode'], str) else row['state'])
                result['text'] += f"\n  {row['n']}  {row['sender']['label']}  {detail}  {quoted}"
            if result['counts']['coord']:
                result['text'] += f"\n  {result['counts']['coord']} in coordination"
        for row in rows:
            body = row.pop('_body')
            row['body_complete'] = action == 'read' and row['body_available']
            if row['body_complete']:
                row['body'] = body
        return result
