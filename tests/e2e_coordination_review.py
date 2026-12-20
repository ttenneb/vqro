#!/usr/bin/env python3
"""Public-RPC regressions for coordination review: managed extension, real core,
fake provider, no native runtime/model or live endpoint. Derived from the
independent review driver. Usage: --binary PATH [--extensions PATH] [case ...].
The core binary defaults to the repository debug build; roots are private.
"""
from python_interpreter import python
from harness_evidence import Trace, MUTATIONS
import argparse, json, os, socket, subprocess, sys, tempfile, threading, time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--binary', type=Path, default=Path(os.environ.get('CARGO_TARGET_DIR') or REPO / 'target') / 'debug/vqro', help='disposable-test core binary')
parser.add_argument('--extensions', type=Path, default=Path(__file__).resolve().parents[1] / 'extensions')
parser.add_argument('cases', nargs='*')
ARGS = parser.parse_args()
W = REPO / '.run'
W.mkdir(parents=True, exist_ok=True)
BIN = ARGS.binary.resolve()
EXT = ARGS.extensions.resolve()
ROOT = Path(tempfile.mkdtemp(prefix='k2c-', dir=W))
for name in ('home', 'run', 'state', 'extensions'):
    (ROOT / name).mkdir(mode=0o700)
ENV = {'HOME': str(ROOT / 'home'), 'PATH': '/usr/bin:/bin', 'XDG_RUNTIME_DIR': str(ROOT / 'run'),
       'VQRO_STATE_DIR': str(ROOT / 'state'), 'VQRO_SOCKET': str(ROOT / 'p'),
       'VQRO_EXTENSIONS_DIR': str(ROOT / 'extensions'), 'VQRO_HERDR': '["/bin/false"]',
       'HC_SOCKET': str(ROOT / 'h'), 'HC_SESSION': 'k2-review'}


TRACE = Trace()


class RPCError(Exception):
    def __init__(self, error):
        super().__init__(error.get('message'))
        self.kind = (error.get('data') or {}).get('kind')


class Client:
    def __init__(self, identity=None, handler=None, deadline=None, core=None):
        self.handler = handler
        self.startup_core = core
        self.sock = socket.socket(socket.AF_UNIX)
        self.file = self.reader = None
        self.lock = threading.Lock(); self.cv = threading.Condition()
        self.next, self.replies, self.closed = 0, {}, False
        self.trace_connection = str(id(self))
        try:
            if deadline is not None:
                self.sock.settimeout(max(.001, deadline - time.monotonic()))
            self.sock.connect(str(ROOT / 'p'))
            # The reader must never inherit a startup socket timeout: a recv already
            # in progress keeps it even if another thread later resets the socket.
            self.sock.settimeout(None)
            self.file = self.sock.makefile('rb')
            self.reader = threading.Thread(target=self.read, daemon=True)
            self.reader.start()
            hello = {'client': 'k2-review'}
            if identity: hello['identity'] = identity
            self.call('hello', hello, timeout=20 if deadline is None else max(0, deadline - time.monotonic()))
            self.startup_core = None
        except Exception:
            self.close()
            raise

    def close(self):
        try: self.sock.shutdown(socket.SHUT_RDWR)
        except OSError: pass
        self.sock.close()
        if self.reader:
            self.reader.join(1)
        if self.file:
            self.file.close()

    def read(self):
        try:
            for line in self.file:
                msg = json.loads(line)
                if 'method' in msg and 'id' in msg:
                    if self.handler:
                        try:
                            result = self.handler(msg['method'], msg.get('params') or {})
                            self.send({'jsonrpc': '2.0', 'id': msg['id'], 'result': result})
                        except Exception as error:
                            self.send({'jsonrpc': '2.0', 'id': msg['id'], 'error': {'code': -32000, 'message': str(error), 'data': {'kind': 'backend'}}})
                    else:
                        self.send({'jsonrpc': '2.0', 'id': msg['id'], 'error': {'code': -32000, 'message': 'no', 'data': {'kind': 'unsupported'}}})
                elif 'method' not in msg:
                    TRACE.received(msg['id'], self.trace_connection, 'error' in msg)
                    with self.cv: self.replies[msg['id']] = msg; self.cv.notify_all()
        except (OSError, ValueError):
            pass
        finally:
            with self.cv: self.closed = True; self.cv.notify_all()

    def send(self, value):
        with self.lock: self.sock.sendall((json.dumps(value) + '\n').encode())

    def call(self, method, params=None, timeout=20):
        if TRACE.uncertain is not None and method in MUTATIONS:
            raise RuntimeError('uncertain prior mutation; no further effects or replay')
        with self.cv: self.next += 1; ident = self.next
        started = time.monotonic()
        token = TRACE.sent(method, ident, self.trace_connection, STEP)
        try:
            self.send({'jsonrpc': '2.0', 'id': ident, 'method': method, 'params': params or {}})
            with self.cv:
                end = started + timeout
                while ident not in self.replies and not self.closed:
                    if self.startup_core is not None and self.startup_core.poll() is not None:
                        raise RuntimeError('core exited during ' + method)
                    remaining = end - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(describe_timeout(method, params, time.monotonic() - started))
                    self.cv.wait(min(.05, remaining))
                if ident not in self.replies: raise RuntimeError('core closed during ' + method)
                reply = self.replies.pop(ident)
        except (OSError, RuntimeError) as error:
            TRACE.failed(token, error)
            raise
        if 'error' in reply:
            error = reply['error']
            if (error.get('data') or {}).get('outcome') == 'indeterminate':
                TRACE.failed(token, RPCError(error))
            raise RPCError(error)
        return reply['result']


STEP = {'case': None}  # the running case, so a timeout says where it happened


def describe_timeout(method, params, elapsed):
    """Name the stalled call: its command (coord.<name>), the op/scope/action/agent args, elapsed time and case."""
    params = params or {}
    detail = {'method': method, 'elapsed_s': round(elapsed, 1), 'case': STEP['case']}
    if method == 'command.invoke':
        args = params.get('args') if isinstance(params.get('args'), dict) else {}
        detail['command'] = params.get('name')
        detail.update({key: args[key] for key in ('action', 'scope', 'op', 'agent', 'to', 'mode') if key in args})
    elif isinstance(params.get('key'), str):
        detail['key'] = params['key']
    return json.dumps(detail, sort_keys=True)


def error_detail(error):
    detail = {'type': type(error).__name__, 'message': str(error)[:2048]}
    if isinstance(error, RPCError):
        detail['kind'] = error.kind
    return detail


def wait(fn, seconds=15, *, label='settle', pass_deadline=False, core=None):
    started = time.monotonic()
    end = started + seconds
    last_error = None
    while time.monotonic() < end:
        if core is not None and core.poll() is not None:
            raise RuntimeError(f'{label}: core exited ({core.returncode}); last error={last_error!r}') from last_error
        try:
            v = fn(end) if pass_deadline else fn()
            if v: return v
        except (OSError, RPCError, KeyError) as error:
            last_error = error
        except RuntimeError as error:
            if not pass_deadline: raise
            last_error = error
        time.sleep(min(.05, max(0, end - time.monotonic())))
    if pass_deadline:
        label += f' elapsed_s={time.monotonic() - started:.3f}'
    if last_error is not None:
        raise TimeoutError(label + ': last error ' + json.dumps(error_detail(last_error), sort_keys=True)) from last_error
    raise TimeoutError(label)


owner = None
OUT = {'root': str(ROOT), 'core_binary': str(BIN), 'extensions': str(EXT), 'cases': {}}


def cmd(name, args=None, client=None):
    return (client or owner).call('command.invoke', {'name': 'coord.' + name, 'args': args or {}})


def op(label):
    return cmd('inbox.window')['epoch'] + ':' + label + ':' + str(time.monotonic_ns())


def scope(action):
    # Provider facts may finish arriving between the two RPCs. A rejected stale
    # preview made no gate change; obtain a new cut and a new operation ID.
    for attempt in range(4):
        preview = cmd('scope', {'action': 'preview', 'scope': 'workspace'})
        try:
            return cmd('scope', {'op': op(action), 'action': action, 'scope': 'workspace', 'expect': preview['expect']})
        except RPCError as error:
            if error.kind != 'conflict' or 'scope preview is stale' not in str(error) or attempt == 3:
                raise


def raw_set(key, value):
    cur = owner.call('workspace.get', {'key': key})
    return owner.call('workspace.apply', {'ops': [{'op': 'set', 'key': key, 'value': value, 'expect': cur['version'] if cur else 0}]})


PROVIDERS = []
GEN = {}


def agent(ref, native, name=None, instance='stable', incarnation='i1', handler=None):
    name = name or ('k2-' + ref)
    """Register (once per name) a fake backend and publish one agent resource; return its rid."""
    peer = Client(handler=handler)
    reg = peer.call('provider.register', {'name': name, 'role': 'backend', 'instance': instance,
        'software': {'name': 'fake', 'version': '0'}, 'provider_version': '0',
        'capabilities': {'agent': {}, **{key: {} for key in native.get('caps', {}) if key.startswith('agent.')}}})
    facts = {'ref': ref, 'incarnation': incarnation, 'kind': 'agent', 'state': 'live',
             'status': {'state': native.get('state', 'idle'), 'app': 'fake'}, 'data': {'agent': native}}
    peer.call('provider.sync', {'generation': reg['generation'], 'resources': [facts], 'final': True})
    PROVIDERS.append(peer)
    GEN[ref] = (peer, reg['generation'], facts)
    return wait(lambda: next((r['id'] for r in owner.call('workspace.snapshot')['resources']
                              if r.get('provider') == name and r.get('backend_ref') == ref), None))


def native(state='idle', pull=None, principal=None):
    n = {'v': 0, 'state': state, 'lifecycle': 'live', 'session': {'id': 's1'}, 'epoch': 'e1',
         'host': {'opaque': 'fixture', 'owns_lifecycle': False}, 'caps': {'rev': 1}}
    if pull: n['pull'] = pull
    if principal: n['principal'] = principal
    return n


def case_idle():
    pull = {'points': {'idle': {'precision': 'approximate'}}, 'insert': 'context', 'evidence': 'none',
            'framing': {'idle': {'role': 'context', 'frame': 'system_reminder'}}}
    rid = agent('idle-agent', native('running', pull)); scope('resume')
    sent = cmd('inbox.send', {'op': (o := op('idle-send')), 'submission': o, 'to': rid, 'mode': 'start', 'render': ['context'],
                              'content': [{'type': 'text', 'text': 'start while busy'}]})
    cmd('inbox.reconcile', {'op': op('idle-rec'), 'agent': rid, 'consumer': 'c-idle', 'records': []})
    took = cmd('inbox.take', {'op': op('idle-take'), 'agent': rid, 'consumer': 'c-idle', 'at': 'idle', 'accept': ['text'], 'max_bytes': 5000, 'limit': 1})
    return {'agent_state': 'running', 'precision': 'approximate', 'mode': 'start',
            'claimed': [r['delivery'] for r in took.get('records', [])], 'held': took.get('held'),
            'violation': bool(took.get('records'))}


def case_membership(rounds=20):
    a = agent('m-a', native()); b = agent('m-b', native()); scope('resume')
    cycles, outcomes = 0, []
    for i in range(rounds):
        raw_set(f'doc/agents/members/{a}', {'project': 'p', 'reports_to': None})
        raw_set(f'doc/agents/members/{b}', {'project': 'p', 'reports_to': None})
        va = owner.call('workspace.get', {'key': f'doc/agents/members/{a}'})['version']
        vb = owner.call('workspace.get', {'key': f'doc/agents/members/{b}'})['version']
        c1, c2 = Client({'kind': 'owner'}), Client({'kind': 'owner'})
        res = {}
        def move(client, rid, parent, ver, tag):
            try: res[tag] = cmd('membership.set', {'op': op('mv' + tag + str(i)), 'agent': rid, 'project': 'p', 'reports_to': parent, 'expect': ver}, client)['state']
            except RPCError as e: res[tag] = 'err:' + str(e.kind)
            except Exception as e: res[tag] = 'exc:' + repr(e)[:80]
        t = [threading.Thread(target=move, args=(c1, a, b, va, 'a')), threading.Thread(target=move, args=(c2, b, a, vb, 'b'))]
        [x.start() for x in t]; [x.join(20) for x in t]
        ma = owner.call('workspace.get', {'key': f'doc/agents/members/{a}'})['value']
        mb = owner.call('workspace.get', {'key': f'doc/agents/members/{b}'})['value']
        cyc = ma.get('reports_to') == b and mb.get('reports_to') == a
        outcomes.append((res.get('a'), res.get('b'), cyc))
        if cyc:
            cycles += 1
            try: after = cmd('status')['state']
            except RPCError as e: after = 'err:' + str(e.kind) + ':' + str(e)
            try:
                o2 = op('after-cycle'); cmd('inbox.send', {'op': o2, 'submission': o2, 'to': a, 'mode': 'start', 'content': [{'type': 'text', 'text': 'x'}]}); send_after = 'accepted'
            except RPCError as e: send_after = 'err:' + str(e.kind) + ': ' + str(e)
            return {'rounds': i + 1, 'cycle_formed': True, 'outcomes': outcomes[-3:], 'status_after': after, 'send_after_cycle': send_after}
    return {'rounds': rounds, 'cycle_formed': False, 'outcomes': outcomes[-5:]}


ORDINARY = []
def case_identity():
    out = {}
    ORDINARY.append(agent('ordinary', native())); scope('resume')
    for tag, inst, ref in (('ascii', 'i' * 256, 'r' * 128), ('control', '\x01' * 256, 'c' * 128), ('nonascii', '\u00e9' * 128, 'e' * 128)):
        try:
            rid = agent(ref, native(), name=('p' * 120) + tag[:8], instance=inst, incarnation='n' * 128)
        except Exception as e:
            out[tag] = {'admitted': False, 'error': repr(e)[:200]}; continue
        try:
            scope('resume'); out[tag] = {'admitted': True, 'workspace_resume': 'ok'}
        except RPCError as e:
            out[tag] = {'admitted': True, 'workspace_resume': 'err:' + str(e.kind) + ': ' + str(e)}
            try: out[tag]['status_after'] = cmd('status')['state']
            except RPCError as e2: out[tag]['status_after'] = 'err:' + str(e2.kind)
            try:
                o = op('other'); cmd('inbox.send', {'op': o, 'submission': o, 'to': ORDINARY[0], 'mode': 'start', 'content': [{'type': 'text', 'text': 'y'}]})
                out[tag]['ordinary_agent_send'] = 'accepted'
                out[tag]['ordinary_agent_record'] = cmd('inbox.list', {'target': ORDINARY[0]})
            except RPCError as e3: out[tag]['ordinary_agent_send'] = 'err:' + str(e3.kind) + ': ' + str(e3)
            return out
        try:
            o = op('big-id-' + tag); r = cmd('inbox.send', {'op': o, 'submission': o, 'to': rid, 'mode': 'start', 'content': [{'type': 'text', 'text': 'x'}]})
            out[tag].update(send='accepted', state=r.get('state'))
        except RPCError as e:
            out[tag].update(send='refused', kind=e.kind, error=str(e))
    return out


def case_reconcile():
    pull = {'points': {'tool': {'precision': 'exact'}}, 'insert': 'user', 'evidence': 'entry',
            'framing': {'tool': {'role': 'user', 'frame': 'sender_header'}}}
    rid = agent('rec-agent', native('idle', pull)); scope('resume')
    raw_set(f'doc/agents/grants/all-admit-{rid}', {'who': '*', 'on': f'agent:{rid}', 'can': ['send:admit']})
    cmd('inbox.reconcile', {'op': op('rec0'), 'agent': rid, 'consumer': 'c0', 'records': []})
    senders = {}
    rows, deliveries = [], []
    for batch in range(4):
        for n in range(16):
            p = 'p:s' + str(batch * 2 + n // 8)
            senders.setdefault(p, Client({'kind': 'principal', 'principal': p}))
            o = op(f's{batch}-{n}')
            cmd('inbox.send', {'op': o, 'submission': o, 'to': rid, 'mode': 'admit', 'send_new': True, 'content': [{'type': 'text', 'text': 'm'}]}, senders[p])
        took = cmd('inbox.take', {'op': op(f't{batch}'), 'agent': rid, 'consumer': f'c{batch}', 'at': 'tool', 'accept': ['text'], 'max_bytes': 5000, 'limit': 16})
        deliveries.extend(row['delivery'] for row in took.get('records', []))
        try:
            r = cmd('inbox.reconcile', {'op': op(f'r{batch}'), 'agent': rid, 'consumer': f'c{batch + 1}', 'records': []})
            pages, processed = 1, len(r.get('records', []))
            while r['state'] == 'reconciling' and pages < 32:
                held = cmd('inbox.take', {'op': op('mid-reconcile'), 'agent': rid, 'consumer': f'c{batch + 1}', 'at': 'tool'})
                assert held['records'] == [] and held['held'] == 'reconciling', held
                prior = r['remaining']
                r = cmd('inbox.reconcile', {'op': op('rec-next'), 'agent': rid, 'consumer': f'c{batch + 1}', 'records': []})
                assert r['remaining'] < prior, r
                processed += len(r['records']); pages += 1
            assert r['state'] == 'reconciled' and len(took['records']) == 16, (r, took)
            rows.append({'batch': batch, 'taken': len(took.get('records', [])), 'reconciled_unknown': processed, 'pages': pages, 'state': r['state']})
        except RPCError as e:
            rows.append({'batch': batch, 'taken': len(took.get('records', [])), 'reconcile': 'err:' + str(e.kind) + ': ' + str(e)})
            try:
                t2 = cmd('inbox.take', {'op': op('t-after'), 'agent': rid, 'consumer': f'c{batch}', 'at': 'tool', 'accept': ['text'], 'max_bytes': 5000, 'limit': 16})
                rows.append({'take_after_failed_reconcile': t2.get('held') or len(t2.get('records', []))})
            except RPCError as e2:
                rows.append({'take_after_failed_reconcile': 'err:' + str(e2.kind)})
            break
    assert len(deliveries) == 64, deliveries
    proofs = [{'delivery': delivery, 'entry': 'entry-' + delivery} for delivery in deliveries]
    positive = cmd('inbox.reconcile', {'op': op('positive'), 'agent': rid, 'consumer': 'positive', 'records': proofs})
    assert positive['state'] == 'reconciling' and positive['remaining'] == 8, positive
    held = cmd('inbox.take', {'op': op('positive-mid'), 'agent': rid, 'consumer': 'positive', 'at': 'tool'})
    assert held['records'] == [] and held['held'] == 'reconciling', held
    final = cmd('inbox.reconcile', {'op': op('positive-final'), 'agent': rid, 'consumer': 'positive', 'records': proofs})
    assert final['state'] == 'reconciled' and len(final['records']) == 8, final
    return {'rows': rows, 'positive_pages': 2, 'positive_remaining': final['remaining']}


def case_names():
    a = agent('n-a', native(principal='p:legit')); b = agent('n-b', native()); scope('resume')
    raw_set(f'doc/agents/members/{a}', {'project': 'p', 'reports_to': None})
    raw_set(f'doc/agents/grants/names-only-{a}', {'who': 'p:attacker', 'on': f'agent:{a}', 'can': ['names']})
    raw_set(f'doc/agents/grants/team-send-{b}', {'who': f'team:{a}', 'on': f'agent:{b}', 'can': ['send:start']})
    attacker = Client({'kind': 'principal', 'principal': 'p:attacker'})
    def try_send(tag):
        try:
            o = op(tag); cmd('inbox.send', {'op': o, 'submission': o, 'to': b, 'mode': 'start', 'content': [{'type': 'text', 'text': 'from attacker'}]}, attacker)
            return 'accepted'
        except RPCError as e:
            return 'err:' + str(e.kind)
    before = try_send('before')
    try:
        bound = cmd('names', {'op': op('bind'), 'handle': '@root', 'agent': a, 'expect': 0, 'endpoint_principal': 'p:attacker'}, attacker)
        bound = bound.get('outcome', bound)
    except RPCError as e:
        bound = 'err:' + str(e.kind) + ': ' + str(e)
    after = try_send('after')
    return {'send_before_names': before, 'names_bind': bound, 'send_after_names': after,
            'escalated': before.startswith('err') and after == 'accepted'}


def case_brick():
    good = agent('good', native()); scope('resume')
    big = agent('c' * 128, native(), name=('p' * 120) + 'ctl', instance='\x01' * 256, incarnation='n' * 128)
    out = {}
    for action in ('pause', 'resume'):
        try: scope(action); out[action] = 'ok'
        except RPCError as e: out[action] = 'err:' + str(e.kind) + ': ' + str(e)
    try:
        preview = cmd('scope', {'action': 'preview', 'scope': 'agent:' + good})
        cmd('scope', {'op': op('single'), 'action': 'resume', 'scope': 'agent:' + good, 'expect': preview['expect']}); out['resume_only_good_agent'] = 'ok'
    except RPCError as e: out['resume_only_good_agent'] = 'err:' + str(e.kind) + ': ' + str(e)
    return out


def case_request_fence_reset():
    preview = cmd('request_route', {'action': 'inspect_fences'})
    declared = cmd('status')['identity_cache']['capacity']
    assert not preview['incomplete'] and preview['capacity'] == declared, preview
    raw_set('doc/agents/grants/fence-helper', {'who': 'p:fence-helper', 'on': '*', 'can': ['recover', 'configure']})
    helper = Client({'kind': 'principal', 'principal': 'p:fence-helper'})
    try:
        cmd('request_route', {'op': op('not-owner'), 'action': 'reset_fences', 'expect': preview['revision']}, helper)
        raise AssertionError('non-owner reset fence history')
    except RPCError as error:
        assert error.kind == 'no_grant', error
    requested = {'op': op('owner-fences'), 'action': 'reset_fences', 'expect': preview['revision']}
    result = cmd('request_route', requested)
    assert result['state'] == 'recorded' and result['capacity'] == declared and result['native'] is None, result
    current = cmd('request_route', {'action': 'inspect_fences'})
    assert current['generation'] == preview['generation'] + 1 and current['entries'] == preview['entries'], current
    assert cmd('request_route', requested)['historical']
    assert cmd('request_route', {'action': 'inspect_fences'})['generation'] == current['generation']
    try:
        cmd('request_route', {**requested, 'op': op('stale-fences')})
        raise AssertionError('stale fence revision was accepted')
    except RPCError as error:
        assert error.kind == 'conflict', error
    assert cmd('status')['request_routing']['fences']['revision'] == current['revision']
    return {'owner_only': True, 'actual_core_capacity': declared, 'cas_refused_stale': True,
            'historical_no_second_reset': True, 'retained_entries': current['entries'], 'native': None}


def case_membership_repair():
    native_calls = []
    def receive(method, params):
        native_calls.append(params)
        return {'outcome': 'observed'}
    agents = [agent('repair-' + str(i), native(), handler=receive) for i in range(4)]
    a, b, c, d = agents
    for rid, parent in [(a, b), (b, a), (c, d), (d, c)]:
        raw_set('doc/agents/members/' + rid, {'project': 'repair', 'reports_to': parent})
    raw_set('doc/agents/grants/repair-team', {'who': 'p:repair-team', 'on': 'team:' + a, 'can': ['membership']})
    raw_set('doc/agents/grants/repair-project', {'who': 'p:repair-project', 'on': 'project:repair', 'can': ['membership']})
    wait(lambda: not cmd('status')['configuration']['membership_valid'])
    def args(roots=(a, c)):
        return {'op': op('repair'), 'action': 'repair',
                'membership_revision': cmd('status')['configuration']['membership_revision'],
                'changes': [{'agent': rid, 'project': 'repair', 'reports_to': None,
                             'expect': owner.call('workspace.get', {'key': 'doc/agents/members/' + rid})['version']}
                            for rid in roots]}
    before = {rid: owner.call('workspace.get', {'key': 'doc/agents/members/' + rid}) for rid in agents}
    control = cmd('scope', {'action': 'preview', 'scope': 'agent:' + a})['expect']
    try:
        cmd('membership.set', args((a,)))
        raise AssertionError('partial repair of two cycles was accepted')
    except RPCError as error:
        assert error.kind == 'invalid', error
    assert all(owner.call('workspace.get', {'key': 'doc/agents/members/' + rid}) == before[rid] for rid in agents)
    team = Client({'kind': 'principal', 'principal': 'p:repair-team'})
    try:
        cmd('membership.set', args(), team)
        raise AssertionError('invalid team conferred repair authority')
    except RPCError as error:
        assert error.kind == 'membership_invalid', error
    stale = args(); stale['changes'][0]['expect'] -= 1
    try:
        cmd('membership.set', stale)
        raise AssertionError('stale repair row was accepted')
    except RPCError as error:
        assert error.kind == 'conflict', error
    project = Client({'kind': 'principal', 'principal': 'p:repair-project'})
    requested = args()
    repaired = cmd('membership.set', requested, project)
    assert repaired['state'] == 'accepted', repaired
    wait(lambda: cmd('status')['configuration']['membership_valid'])
    assert set(cmd('scope', {'action': 'preview', 'scope': 'team:' + a})['targets']) == {a, b}
    assert set(cmd('scope', {'action': 'preview', 'scope': 'team:' + c})['targets']) == {c, d}
    assert all(owner.call('workspace.get', {'key': 'doc/agents/members/' + rid}) == before[rid] for rid in (b, d))
    replay = cmd('membership.set', requested, project)
    assert replay['historical'], replay
    txn = repaired['coordination']['data']['txn']
    owner.call('workspace.revert', {'txn': txn})
    wait(lambda: not cmd('status')['configuration']['membership_valid'])
    assert all(owner.call('workspace.get', {'key': 'doc/agents/members/' + rid})['value'] == before[rid]['value'] for rid in agents)
    assert cmd('membership.set', args(), project)['state'] == 'accepted'
    wait(lambda: cmd('status')['configuration']['membership_valid'])
    after = cmd('scope', {'action': 'preview', 'scope': 'agent:' + a})['expect']
    assert (after['control_epoch'], after['control_revision']) == (control['control_epoch'], control['control_revision'])
    assert native_calls == [], native_calls
    return {'two_cycles_atomic': True, 'incomplete_refused': True, 'invalid_team_denied': True,
            'project_authorized': True, 'stale_row_refused': True, 'untouched_rows_unchanged': True,
            'ordinary_undo_restores_invalid_then_explicit_repair': True, 'historical_no_reapply': True,
            'gate_control_unchanged': True, 'native_writes': 0}


def case_rawcycle():
    pull = {'points': {'tool': {'precision': 'exact'}}, 'insert': 'user', 'evidence': 'entry'}
    a = agent('raw-a', native(principal='p:forest-native'))
    b = agent('raw-b', native(pull=pull))
    raw_set(f'doc/agents/members/{a}', {'project': 'broken', 'reports_to': b})
    raw_set(f'doc/agents/members/{b}', {'project': 'broken', 'reports_to': a})
    for tag, who, on in [('recovery', 'p:recovery', '*'), ('project-only', 'p:project-only', 'project:broken'),
                          ('exact-only', 'p:exact-only', f'agent:{b}'), ('team-only', 'p:team-only', f'team:{a}'),
                          ('team-subject', f'team:{a}', f'agent:{b}')]:
        raw_set(f'doc/agents/grants/{tag}', {'who': who, 'on': on,
                'can': ['pause', 'resume', 'send:start', 'receive']})
    status = wait(lambda: (s if not (s := cmd('status'))['configuration']['membership_valid'] else None))
    assert 'cycle' in json.dumps(status['configuration']) and a in json.dumps(status['configuration']), status
    sent = []
    clients = {}
    for principal in ('p:recovery', 'p:project-only', 'p:exact-only'):
        client = clients[principal] = Client({'kind': 'principal', 'principal': principal})
        o = op(principal)
        result = cmd('inbox.send', {'op': o, 'submission': o, 'to': b, 'mode': 'start', 'send_new': True,
                     'content': [{'type': 'text', 'text': principal}]}, client)
        assert result['state'] in ('recorded', 'held'), result
        sent.append(result['delivery'])
    selected = {}
    for target, principal in [('workspace', 'p:recovery'), ('project:broken', 'p:project-only'), (f'agent:{b}', 'p:exact-only')]:
        for action in ('pause', 'resume'):
            preview = cmd('scope', {'action': 'preview', 'scope': target})
            result = cmd('scope', {'op': op(target + action), 'action': action, 'scope': target,
                                  'expect': preview['expect']}, clients[principal])
            assert result['state'] == 'accepted', result
            selected[target] = result['selected']
    snapshot = owner.call('workspace.snapshot')
    known = {row['id'] for row in snapshot['resources']
             if row.get('kind') == 'agent' or (row.get('status') or {}).get('app')}
    # Ordinary membership survives backend removal: those tombstones remain in
    # workspace recovery selection even though the resource census omits them.
    for key, entry in snapshot['entries'].items():
        if key.startswith('doc/agents/members/'):
            known.add(key.rsplit('/', 1)[1])
            parent = (entry.get('value') or {}).get('reports_to')
            if parent:
                known.add(parent)
    assert selected['workspace'] == len(known) and selected['project:broken'] == 2 and selected[f'agent:{b}'] == 1, selected
    try:
        cmd('scope', {'action': 'preview', 'scope': f'team:{a}'})
        raise AssertionError('invalid team scope was expanded')
    except RPCError as error:
        assert error.kind == 'membership_invalid' and 'cycle' in str(error), str(error)
    for principal in ('p:team-only', 'p:forest-native'):
        client = Client({'kind': 'principal', 'principal': principal})
        try:
            o = op('blocked-team')
            cmd('inbox.send', {'op': o, 'submission': o, 'to': b, 'mode': 'start', 'send_new': True,
                               'content': [{'type': 'text', 'text': 'must not expand team'}]}, client)
            raise AssertionError('invalid team grant authorized a send')
        except RPCError as error:
            assert error.kind == 'membership_invalid' and 'cycle' in str(error), str(error)
    cmd('inbox.reconcile', {'op': op('raw-reconcile'), 'agent': b, 'consumer': 'raw-consumer', 'records': []}, clients['p:recovery'])
    o = op('raw-pull-send')
    delivery = cmd('inbox.send', {'op': o, 'submission': o, 'to': b, 'mode': 'admit', 'send_new': True,
                                'content': [{'type': 'text', 'text': 'pull remains usable'}]})['delivery']
    took = cmd('inbox.take', {'op': op('raw-pull'), 'agent': b, 'consumer': 'raw-consumer', 'at': 'tool'}, clients['p:recovery'])
    assert [r['delivery'] for r in took['records']] == [delivery], took
    # The durable cycle remains exactly as written: no quiet repair.
    assert owner.call('workspace.get', {'key': f'doc/agents/members/{a}'})['value']['reports_to'] == b
    assert owner.call('workspace.get', {'key': f'doc/agents/members/{b}'})['value']['reports_to'] == a
    return {'selected': selected, 'direct_sends': len(sent), 'pull_claims': 1, 'team_denied': 2,
            'cycle_visible': True, 'raw_cycle_preserved': True}


def case_invalid_declaration():
    rid = agent('bad-point-list', native(pull={'points': ['tool'], 'insert': 'user', 'evidence': 'entry'}))
    scope('resume')
    cmd('inbox.reconcile', {'op': op('list-reconcile'), 'agent': rid, 'consumer': 'list-consumer', 'records': []})
    try:
        cmd('inbox.take', {'op': op('list-take'), 'agent': rid, 'consumer': 'list-consumer', 'at': 'tool'})
        raise AssertionError('list points silently accepted')
    except RPCError as error:
        assert error.kind == 'invalid' and 'declaration_invalid' in str(error), str(error)
        return {'explicit_invalid_declaration': True}


def case_window():
    rid = agent('window', native(pull={'points': {'tool': {'precision': 'exact'}}, 'insert': 'user', 'evidence': 'entry'}))
    scope('resume')
    sent_op = op('window-send')
    sent = cmd('inbox.send', {'op': sent_op, 'submission': sent_op, 'to': rid, 'mode': 'admit',
                            'content': [{'type': 'text', 'text': 'lost take'}]})
    cmd('inbox.reconcile', {'op': op('window-rec'), 'agent': rid, 'consumer': 'window-c', 'records': []})
    take_op = op('window-take')
    take_args = {'op': take_op, 'agent': rid, 'consumer': 'window-c', 'at': 'tool'}
    took = cmd('inbox.take', take_args)
    assert len(took['records']) == 1, took
    original = took['records'][0]
    epoch = cmd('inbox.window')['epoch']
    count = 0
    while cmd('inbox.window')['epoch'] == epoch and count < 1300:
        try:
            cmd('inbox.report', {'op': op('rotate'), 'delivery': 'd:missing', 'claim': 'x', 'stage': 'read'})
        except RPCError:
            pass
        count += 1
    assert cmd('inbox.window')['epoch'] != epoch, count
    frozen = cmd('inbox.get', {'delivery': sent['delivery']})
    historical_replays = 0
    # Rollover expires admission, not necessarily a lazy-cached result. Observe
    # actual eviction instead of assuming64 unrelated hash-bucket writes did it.
    for compacted in range(cmd('inbox.window')['to'] + 1):
        before = cmd('inbox.window')
        try:
            replay = cmd('inbox.take', take_args)
        except RPCError as error:
            assert error.kind == 'expired_operation', str(error)
            assert cmd('inbox.window') == before, 'expired take mutated its operation window'
            break
        assert replay.get('historical') is True and replay['records'] == [], replay
        assert len(replay['claims']) == 1 and replay['claims'][0]['claim'] == original['claim'], replay
        assert replay['claims'][0]['delivery'] == sent['delivery'], replay
        assert cmd('inbox.get', {'delivery': sent['delivery']}) == frozen, 'historical take changed its claim'
        assert cmd('inbox.window') == before, 'historical take mutated its operation window'
        historical_replays += 1
        try:
            cmd('inbox.report', {'op': op('compact'), 'delivery': 'd:missing', 'claim': 'x', 'stage': 'read'})
        except RPCError:
            pass
    else:
        raise AssertionError('fixture could not observe take-result eviction in a bounded operation window')
    history = cmd('inbox.op', {'op': take_op})
    assert history['records'] == [] and len(history['claims']) == 1, history
    assert history['claims'][0]['delivery'] == sent['delivery'] and history['claims'][0]['claim'] == original['claim'], history
    assert cmd('inbox.get', {'delivery': sent['delivery']}) == frozen
    return {'refusals_to_rotate': count, 'compactions_to_expiry': compacted, 'expiry_observed': True,
            'historical_replays': historical_replays, 'history_claims': 1, 'content_replayed': False}


def case_handover():
    received = []
    def handle(method, params):
        assert method == 'effect.invoke' and params['op'] == 'agent.send', (method, params)
        origin = params['args']['origin']
        assert origin['principal'] == params['principal'] and origin['actor'] == params['actor'], (origin, params)
        assert origin['sender']['principal'] == 'owner' and origin['sender']['provenance'] == 'inbox-record', origin
        received.append(params['args'])
        return {'outcome': 'accepted', 'data': {'receipt': {'stage': 'admitted'}}}
    dst_native = native()
    dst_native['session'] = {'id': 's2'}
    dst_native['caps']['agent.send'] = {'modes': {'start': {'busy': 'reject'}},
        'origin': [{'as': 'attributed_user', 'role': 'user', 'frame': 'sender_header'}]}
    dst = agent('successor', dst_native, handler=handle)
    def prepare(ref, stages=None):
        src = agent(ref, native())
        scope('pause')
        o = op(ref)
        sent = cmd('inbox.send', {'op': o, 'submission': o, 'to': src, 'mode': 'start',
                                'content': [{'type': 'text', 'text': ref}]})
        peer, generation, facts = GEN[ref]
        facts['data']['agent']['lifecycle'] = 'ended'
        peer.call('provider.sync', {'generation': generation, 'resources': [facts], 'final': True})
        wait(lambda: cmd('inbox.get', {'delivery': sent['delivery']})['reason'] == 'agent_ended')
        args = {'op': op('handover'), 'from': {'agent': src, 'incarnation': 'i1'},
                'to': {'agent': dst, 'incarnation': 'i1'}, 'deliveries': [sent['delivery']]}
        if stages:
            args['bind'] = stages
        return src, sent, cmd('handover', args)['plan']
    src, sent, plan = prepare('predecessor')
    completed = cmd('handover', {'op': op('complete'), 'action': 'complete', 'plan': plan})
    assert completed['state'] == 'completed', completed
    before_repeat = cmd('inbox.get', {'delivery': sent['delivery']})
    try:
        cmd('handover', {'op': op('repeat-complete'), 'action': 'complete', 'plan': plan})
        raise AssertionError('completed handover was completed again')
    except RPCError as error:
        assert error.kind == 'conflict' and 'already final' in str(error), str(error)
    assert cmd('inbox.get', {'delivery': sent['delivery']}) == before_repeat
    record = cmd('inbox.get', {'delivery': sent['delivery']})
    assert record['to']['session'] == 's2' and record['handed_over_from']['session'] == 's1', record
    assert not received, received
    scope('resume')
    wait(lambda: cmd('inbox.get', {'delivery': sent['delivery']})['state'] == 'accepted')
    assert len(received) == 1 and received[0]['guard']['session'] == 's2', received
    stages = [{'handle': '@accepted-before-abort', 'agent': dst, 'expect': 0},
              {'handle': '@bad-before-abort', 'agent': dst, 'expect': 99}]
    src2, second, plan2 = prepare('abort-predecessor', stages)
    cmd('handover', {'op': op('good-stage'), 'action': 'stage', 'plan': plan2, 'stage': 0})
    try:
        cmd('handover', {'op': op('bad-stage'), 'action': 'stage', 'plan': plan2, 'stage': 1})
        raise AssertionError('bad stage accepted')
    except RPCError as error:
        assert error.kind == 'conflict', str(error)
    aborted = cmd('handover', {'op': op('abort'), 'action': 'abort', 'plan': plan2})
    assert aborted['state'] == 'aborted' and aborted['configuration'] == 'not_reverted', aborted
    restored = cmd('inbox.get', {'delivery': second['delivery']})
    assert restored['to']['agent'] == src2 and restored['state'] == 'held' and not restored.get('handover_plan'), restored
    assert owner.call('workspace.get', {'key': 'doc/agents/names/@accepted-before-abort'})['value']['agent'] == dst
    assert len(received) == 1, received
    return {'successor_session': 's2', 'native_writes': 1, 'sender_provenance': 'inbox-record',
            'transport_matches_core': True, 'abort_restores_held': True, 'accepted_config_not_reverted': True,
            'repeated_complete_already_final': True}


def case_archive():
    rid = agent('archive', native())
    scope('pause')
    o = op('archive-send')
    sent = cmd('inbox.send', {'op': o, 'submission': o, 'to': rid, 'mode': 'start',
                            'content': [{'type': 'text', 'text': 'archive evidence'}]})
    destination = ROOT / 'archive'; destination.mkdir(mode=0o700)
    plan = cmd('inbox.archive', {'op': op('freeze'), 'agents': [rid], 'destination': str(destination)})['archive']
    cmd('inbox.archive', {'op': op('export'), 'action': 'export', 'archive': plan})
    freed = cmd('inbox.archive', {'op': op('free'), 'action': 'free', 'archive': plan})
    assert freed['state'] == 'completed' and len(freed['freed']) == 1, freed
    assert cmd('inbox.get', {'delivery': sent['delivery']})['state'] == 'archived'
    Path(freed['locator']).unlink()  # this test created the private artifact
    assert cmd('inbox.get', {'delivery': sent['delivery']})['state'] == 'unknown'
    return {'verified_free': True, 'missing_artifact_unknown': True}


def case_ordering_visibility():
    calls = []
    def handle(method, params):
        assert params['op'] == 'agent.send', params
        calls.append(params['args']['delivery'])
        return {'outcome': 'indeterminate' if len(calls) == 1 else 'accepted'}
    facts = native()
    facts['caps']['agent.send'] = {'modes': {'start': {'busy': 'reject'}},
        'origin': [{'as': 'attributed_user', 'role': 'user', 'frame': 'sender_header'}]}
    rid = agent('ordering-visibility', facts, handler=handle)
    def send(label):
        o = op(label)
        return cmd('inbox.send', {'op': o, 'submission': o, 'to': rid, 'mode': 'start',
            'send_new': True, 'content': [{'type': 'text', 'text': label}]})['delivery']
    scope('pause'); predecessor = send('unknown predecessor'); scope('resume')
    wait(lambda: cmd('inbox.get', {'delivery': predecessor})['state'] == 'unknown')
    successor = send('blocked successor')
    wait(lambda: cmd('inbox.get', {'delivery': successor}).get('reason') == 'ordering_unknown')
    for _ in range(3):
        got = cmd('inbox.get', {'delivery': successor})
        listed = next(row for row in cmd('inbox.list', {'target': rid, 'state': 'held'})['items'] if row['delivery'] == successor)
        for row in (got, listed):
            assert row['ordering_predecessor'] == predecessor, row
        attention = cmd('status')['attention']
        assert any(row.get('delivery') == successor and row.get('ordering_predecessor') == predecessor
                   for row in attention['items']), attention
    assert calls == [predecessor] and cmd('inbox.get', {'delivery': predecessor})['state'] == 'unknown'
    other = Client({'kind': 'principal', 'principal': 'p:i22-other'})
    try:
        cmd('inbox.resolve', {'op': op('unauthorized-resolution'), 'delivery': predecessor, 'as': 'not_delivered'}, other)
        raise AssertionError('ungranted principal resolved predecessor')
    except RPCError as error:
        assert error.kind == 'no_grant', str(error)
    scope('pause')
    cmd('inbox.resolve', {'op': op('authorized-resolution'), 'delivery': predecessor, 'as': 'not_delivered'})
    wait(lambda: cmd('inbox.get', {'delivery': successor}).get('reason') == 'paused')
    assert 'ordering_predecessor' not in cmd('inbox.get', {'delivery': successor})
    scope('resume')
    wait(lambda: cmd('inbox.get', {'delivery': successor})['state'] == 'accepted')
    assert calls == [predecessor, successor], calls
    return {'get_list_attention_name_predecessor': True, 'reads_do_not_resolve_or_replay': True,
            'authorized_resolution_rechecks_pause': True, 'native_writes': len(calls)}


def case_recipe_history(principal=None):
    calls = []
    error_kind = 'busy' + 'k' * 124 if principal is not None else 'busy'
    def handle(method, params):
        operation = params['op']; calls.append(operation)
        if operation == 'agent.send':
            return {'outcome': 'rejected', 'error': {'kind': error_kind, 'message': 'competing start'},
                    'data': {'opaque': 'x' * 20000}}
        return {'outcome': 'observed', 'data': {'opaque': 'y' * 20000}}
    facts = native('running')
    facts['caps'].update({'agent.send': {'modes': {'start': {'busy': 'reject'}},
        'origin': [{'as': 'attributed_user', 'role': 'user', 'frame': 'sender_header'}]},
        'agent.queue': {'actions': ['clear']},
        'agent.interrupt': {'pending': 'unknown', 'scope': 'foreground', 'waits': 'idle'}})
    rid = agent('recipe-history-' + str(len(PROVIDERS)), facts, handler=handle)
    sender = owner
    if principal is not None:
        sender = Client({'kind': 'principal', 'principal': principal})
        raw_set('doc/agents/grants/history-' + rid, {'who': principal, 'on': 'agent:' + rid,
                'can': ['send:interrupt_then_start', 'queue', 'interrupt', 'send:start']})
    scope('pause')
    o = op('i11-recipe')
    args = {'op': o, 'submission': o.ljust(256, 's') if principal is not None else o,
            'to': rid, 'mode': 'preempt', 'strategy': 'interrupt_then_start',
            'content': [{'type': 'text', 'text': 'partial recipe content'}]}
    delivery = cmd('inbox.send', args, sender)['delivery']
    scope('resume')
    def settled():
        row = cmd('inbox.get', {'delivery': delivery})
        return row if row.get('state') == 'partial' and row.get('incomplete') else None
    record = wait(settled)
    expected = [('agent.queue', 'observed'), ('agent.interrupt', 'observed'), ('agent.send', 'rejected')]
    assert [(s['op'], s['outcome']) for s in record['attempt']['steps']] == expected, record
    if principal is None:
        assert record['result']['native']['error_kind'] == error_kind, record
    else:
        assert record['result']['incomplete'], record
    assert calls == [op for op, _ in expected], calls
    repeated = cmd('inbox.send', dict(args, op=op('i11-repeat')), sender)
    assert repeated['delivery'] == delivery and len(calls) == 3, (repeated, calls)
    marked = 'principal_hash' in record['from']
    if principal is not None:
        listed = cmd('inbox.list', {'sender': principal})['items']
        assert [r['delivery'] for r in listed] == [delivery], listed
        if marked:
            assert cmd('inbox.list', {'sender': record['from']['principal_hash']})['items'] == []
        assert cmd('status')['maintenance'] is None
    return {'all_step_outcomes': expected, 'compacted': True, 'native_writes': len(calls),
            'duplicate_recreated': False, 'principal_hash': marked}


def case_request_routing():
    delivered, source_calls = [], []
    answered = [False]
    def receive(method, params):
        delivered.append(params)
        return {'outcome': 'accepted', 'data': {'receipt': {'stage': 'admitted'}}}
    def source(method, params):
        source_calls.append(params)
        args = params.get('args') or {}
        if (params['op'] == 'agent.respond' and not answered[0]
                and (args.get('epoch'), args.get('request'), args.get('revision')) == ('e1', 'q-route', 3)):
            answered[0] = True
            return {'outcome': 'observed', 'data': {'response_recorded': True}}
        return {'outcome': 'rejected', 'error': {'kind': 'stale', 'message': 'request already answered or fences changed'}}
    coordinator = native(principal='p:route-coordinator')
    coordinator['caps']['agent.send'] = {'modes': {'admit': {}}, 'origin': [{'as': 'attributed_user', 'role': 'user', 'frame': 'sender_header'}]}
    parent = agent('request-parent', coordinator, handler=receive)
    requester = native(principal='p:requester')
    requester['caps']['agent.respond'] = {'methods': ['confirm'], 'scopes': ['session']}
    requester['requests'] = [{'request': 'q-route', 'revision': 3, 'method': 'confirm', 'title': 'Continue?',
                              'params': {}, 'scope': {'session': 's1'}, 'status': 'pending', 'agent': 'spoof'}]
    child = agent('request-child', requester, handler=source)
    raw_set('doc/agents/members/' + parent, {'project': None, 'reports_to': None})
    raw_set('doc/agents/members/' + child, {'project': None, 'reports_to': parent})
    grant = 'doc/agents/grants/request-answer'
    raw_set(grant, {'who': 'p:route-coordinator', 'on': 'agent:' + child, 'can': ['answer']})
    other = Client({'kind': 'principal', 'principal': 'p:route-stranger'})
    try:
        cmd('request_route', {'op': op('route-denied'), 'action': 'set', 'agent': child, 'route': 'both', 'expect': 0}, other)
        raise AssertionError('ungranted configure accepted')
    except RPCError as error:
        assert error.kind == 'no_grant', error.kind
    cmd('request_route', {'op': op('route-set'), 'action': 'set', 'agent': child, 'route': 'coordinator', 'expect': 0})
    def mail():
        rows = cmd('inbox.list', {'target': parent})['items']
        return next((r for r in rows if r.get('request_notice', {}).get('agent') == child), None)
    row = wait(mail)
    assert not delivered, delivered  # new receiver gates have not been resumed
    payload = json.loads(row['content'][0]['text'].split('\n', 1)[1])
    assert (payload['agent'], payload['epoch'], payload['request'], payload['revision'], payload['scope']) == (child, 'e1', 'q-route', 3, {'session': 's1'}), payload
    assert row['from']['principal'] == 'extension:coord', row
    def projection():
        return owner.call('workspace.snapshot')['live'].get('coord-requests-' + child)
    wait(lambda: projection() and projection()['human'] is False)
    assert not source_calls, source_calls  # routing never answers
    raw_set(grant, {'who': 'p:elsewhere', 'on': 'agent:' + child, 'can': ['answer']})
    wait(lambda: projection() and projection()['fallback_reason'] == 'coordinator_no_answer_right')
    raw_set(grant, {'who': 'p:route-coordinator', 'on': 'agent:' + child, 'can': ['answer']})
    scope('resume')
    wait(lambda: len(delivered) == 1)
    agents_decl = {'enabled': True, 'argv': [python(), str(EXT / 'agents.py')], 'cwd': str(EXT),
                   'manifest': json.loads((EXT / 'manifests/agents.json').read_text())}
    raw_set('extension/agents', agents_decl)
    def show_agent():
        try:
            owner.call('command.invoke', {'name': 'agents.show', 'args': {'resource': child}})
        except RPCError as error:
            if error.kind not in ('not_found', 'unavailable'):
                raise
        panel = owner.call('workspace.snapshot')['live'].get('agents-' + child) or {}
        return next((r for r in panel.get('items', []) if r.get('id') == 'waiting'), None)
    def routed_waiting():
        row = show_agent()
        return row if row and 'command' not in row and 'is waiting for ' + parent in row.get('text', '') else None
    routed_row = wait(routed_waiting)
    current = cmd('request_route', {'action': 'inspect', 'agent': child})
    cmd('request_route', {'op': op('route-both'), 'action': 'set', 'agent': child, 'route': 'both', 'expect': current['version']})
    wait(lambda: projection() and projection()['configured'] == 'both' and projection()['human'])
    wait(lambda: (show_agent() or {}).get('command') == 'agents.answer')
    assert len(delivered) == 1 and not source_calls
    coord_entry = owner.call('workspace.get', {'key': 'extension/coord'})
    original = coord_entry['value']
    raw_set('extension/coord', dict(original, enabled=False))
    wait(lambda: 'coord.control' not in {c['name'] for c in owner.call('command.list')['commands']})
    owner.call('command.invoke', {'name': 'agents.answer', 'args': {'resource': child, 'request': 'q-route',
                    'epoch': 'e1', 'revision': 3, 'value': True}})
    assert len(source_calls) == 1 and source_calls[0]['op'] == 'agent.respond', source_calls
    assert source_calls[0]['args']['epoch'] == 'e1' and source_calls[0]['args']['revision'] == 3
    raw_set('extension/coord', original)
    wait(lambda: cmd('status')['state'] == 'ready')
    scope('resume')
    wait(lambda: projection() and projection()['human'])
    assert len(delivered) == 1, 'router restart recreated a notice'
    peer, generation, _ = GEN['request-child']
    peer.call('provider.sync', {'generation': generation, 'resources': [], 'final': True})
    wait(lambda: not owner.call('resource.list', {'id': child})['resources'])
    destination = ROOT / 'absent-notice-archive'; destination.mkdir(mode=0o700)
    archive = cmd('inbox.archive', {'op': op('absent-freeze'), 'action': 'freeze', 'agents': [parent],
                   'deliveries': [row['delivery']], 'destination': str(destination)})['archive']
    cmd('inbox.archive', {'op': op('absent-export'), 'action': 'export', 'archive': archive})
    freed = cmd('inbox.archive', {'op': op('absent-free'), 'action': 'free', 'archive': archive})
    assert 'message/' + row['delivery'] in freed['freed'], freed
    return {'exact_coordinator': True, 'source_scope_correlated': True, 'held_is_recorded_not_refused': True,
            'revoked_right_human_fallback': True, 'both_human': True, 'coordinator_waiting_row': True,
            'native_notice_writes': 1, 'automatic_native_answers': 0, 'explicit_raw_recovery_attempts': 1,
            'restart_recreated_notice': False, 'absent_source_archive_freed': True}


def case_declarations():
    status = cmd('status')
    snapshot = owner.call('workspace.snapshot')
    stats, cache = snapshot['identity_reservations'], status['identity_cache']
    assert cache['capacity'] == stats['max_entries'] and cache['max_entry_bytes'] == stats['max_entry_bytes'], (cache, stats)
    assert cache['source_epoch'] == snapshot['epoch'] and not cache['incomplete'], cache
    assert cache['source'] == 'workspace.snapshot.identity_reservations' and 'count' not in cache, cache
    assert status['control_latency_ms'] == 3000, status
    conditions = status['control_latency_conditions']
    assert conditions['historical'] and not conditions['runtime_guarantee'] and not conditions['current_release_verified'], conditions
    assert conditions['measurement']['samples'] == {'interrupt': 80, 'respond': 80}, conditions
    return {'capacity': cache['capacity'], 'max_entry_bytes': cache['max_entry_bytes'],
            'control_latency_ms': 3000, 'historical_conditional_only': True, 'native_writes': 0}


def case_compaction_identities():
    result = {}
    for label, character in (('quotes', '"'), ('backslashes', '\\'), ('plain', 'x')):
        principal = 'p:' + character * 254
        assert len(principal.encode()) == 256
        result[label] = case_recipe_history(principal)
        if label != 'plain':
            assert result[label]['principal_hash'], result
    return {'identities': result, 'native_writes': 9, 'maintenance_error': None}


def case_pause_reporting():
    calls, entered, released = [], threading.Event(), threading.Event()
    def handle(method, params):
        assert params['op'] == 'agent.send', params
        calls.append(params['args']['delivery'])
        entered.set()
        if not released.wait(8):
            raise AssertionError('owned H4 native reply barrier was not released')
        return {'outcome': 'accepted'}
    facts = native()
    facts['caps']['agent.send'] = {'modes': {'start': {'busy': 'reject'}},
        'origin': [{'as': 'attributed_user', 'role': 'user', 'frame': 'sender_header'}]}
    rid = agent('h4-reporting', facts, handler=handle)
    scope('pause')
    o = op('h4-send')
    delivery = cmd('inbox.send', {'op': o, 'submission': o, 'to': rid, 'mode': 'start',
        'content': [{'type': 'text', 'text': 'H4 private insertion'}]})['delivery']
    assert not cmd('inbox.get', {'delivery': delivery}).get('attempt') and not calls
    scope('resume')
    assert entered.wait(4), 'native call did not start'
    try:
        claimed = cmd('inbox.get', {'delivery': delivery})
        assert claimed['state'] == 'claimed', claimed
        attempt = claimed['attempt']['id']
        paused = scope('pause')
        assert next(item for item in paused['outstanding'] if item['agent'] == rid)['attempts'] == [attempt], paused
        assert paused['outstanding_count'] >= 1 and not paused['outstanding_incomplete'], paused
        assert 'H4 private insertion' not in json.dumps(paused)
        history = cmd('scope', {'action': 'result', 'receipt': paused['receipt']})
        assert history['outstanding_count'] == paused['outstanding_count'] and history['outstanding_incomplete'], history
        assert history['outstanding_hash'] == paused['outstanding_hash'] and attempt not in json.dumps(history)
    finally:
        released.set()
    wait(lambda: cmd('inbox.get', {'delivery': delivery})['state'] == 'accepted')
    later_op = op('h4-later')
    later = cmd('inbox.send', {'op': later_op, 'submission': later_op, 'to': rid, 'mode': 'start',
        'content': [{'type': 'text', 'text': 'stays behind closed gate'}]})['delivery']
    wait(lambda: cmd('inbox.get', {'delivery': later})['reason'] == 'paused')
    assert not cmd('inbox.get', {'delivery': later}).get('attempt') and calls == [delivery], calls
    return {'pause_wins_no_claim': True, 'winning_attempt_reported': True,
            'historical_details_incomplete': True, 'native_writes': len(calls)}


def case_queue_epoch():
    calls, runtime = [], {'running': True}
    def handle(method, params):
        operation, args = params['op'], params['args']
        calls.append({'operation': operation, 'epoch': args.get('epoch')})
        if operation == 'agent.queue':
            if args.get('epoch') != 'e1':
                return {'outcome': 'rejected', 'error': {'kind': 'stale', 'message': 'queue epoch mismatch'}}
        elif operation == 'agent.interrupt':
            runtime['running'] = False
        elif operation == 'agent.send':
            assert not runtime['running'], 'start before native interrupt observation'
        return {'outcome': 'accepted' if operation == 'agent.send' else 'observed'}
    facts = native('running')
    facts['caps'].update({'agent.send': {'modes': {'start': {'busy': 'reject'}},
        'origin': [{'as': 'attributed_user', 'role': 'user', 'frame': 'sender_header'}]},
        'agent.queue': {'actions': ['clear', 'list']},
        'agent.interrupt': {'pending': 'unknown', 'scope': 'foreground', 'waits': 'idle'}})
    rid = agent('queue-epoch', facts, handler=handle)
    scope('pause')
    o = op('recipe')
    delivery = cmd('inbox.send', {'op': o, 'submission': o, 'to': rid, 'mode': 'preempt',
        'strategy': 'interrupt_then_start', 'content': [{'type': 'text', 'text': 'recipe input'}]})['delivery']
    scope('resume')
    wait(lambda: cmd('inbox.get', {'delivery': delivery})['state'] == 'accepted')
    assert [row['operation'] for row in calls] == ['agent.queue', 'agent.interrupt', 'agent.send'], calls
    assert calls[0]['epoch'] == 'e1', calls
    default = cmd('control', {'op': op('queue-list'), 'target': rid, 'action': 'queue', 'args': {'action': 'list'}})
    assert default['state'] == 'observed' and calls[-1]['epoch'] == 'e1', (default, calls)
    stale = cmd('control', {'op': op('queue-stale'), 'target': rid, 'action': 'queue', 'args': {'action': 'list', 'epoch': 'old'}})
    assert stale['state'] == 'rejected' and calls[-1]['epoch'] == 'old', (stale, calls)
    return {'native_recipe_steps': 3, 'queue_epoch': 'e1', 'explicit_stale_preserved': True}


def case_handover_withdrawn():
    results = []
    for action, withdrawn_count in [('complete', 1), ('abort', 1), ('abort', 2), ('complete', 2)]:
        tag = action + str(withdrawn_count)
        src = agent('withdraw-src-' + tag, native())
        dst = agent('withdraw-dst-' + tag, dict(native(), session={'id': 's2'}))
        scope('pause')
        deliveries = []
        for n in range(2):
            o = op('withdraw-source')
            deliveries.append(cmd('inbox.send', {'op': o, 'submission': o, 'to': src, 'mode': 'start', 'send_new': True,
                                'content': [{'type': 'text', 'text': str(n)}]})['delivery'])
        peer, generation, facts = GEN['withdraw-src-' + tag]
        facts['data']['agent']['lifecycle'] = 'ended'
        peer.call('provider.sync', {'generation': generation, 'resources': [facts], 'final': True})
        wait(lambda: cmd('inbox.get', {'delivery': deliveries[0]})['reason'] == 'agent_ended')
        plan = cmd('handover', {'op': op('withdraw-plan'), 'from': {'agent': src, 'incarnation': 'i1'},
                   'to': {'agent': dst, 'incarnation': 'i1'}, 'deliveries': deliveries})['plan']
        for delivery in deliveries[:withdrawn_count]:
            record = cmd('inbox.get', {'delivery': delivery})
            cmd('inbox.withdraw', {'op': op('withdraw-mid-plan'), 'delivery': delivery, 'expect': record['revision']})
        result = cmd('handover', {'op': op('finalize-withdrawn'), 'action': action, 'plan': plan})
        assert result['state'] == ('completed' if action == 'complete' else 'aborted'), result
        for n, delivery in enumerate(deliveries):
            record = cmd('inbox.get', {'delivery': delivery})
            assert not record.get('handover_plan'), record
            if n < withdrawn_count:
                assert record['state'] == 'withdrawn', record
            else:
                assert record['state'] == 'held' and record['to']['agent'] == (dst if action == 'complete' else src), record
        results.append({'action': action, 'withdrawn': withdrawn_count, 'final': result['state']})
    return {'variants': results, 'nonpending_never_replayed': True}


def case_handover_archive():
    results = []
    for action in ('complete', 'abort'):
        ref = 'archive-handover-' + action
        src = agent(ref, native()); dst = agent(ref + '-dst', native())
        scope('pause')
        deliveries = []
        for n in range(2):
            o = op(ref)
            deliveries.append(cmd('inbox.send', {'op': o, 'submission': o, 'to': src, 'mode': 'start',
                'send_new': True, 'content': [{'type': 'text', 'text': str(n)}]})['delivery'])
        peer, generation, facts = GEN[ref]
        facts['data']['agent']['lifecycle'] = 'ended'
        peer.call('provider.sync', {'generation': generation, 'resources': [facts], 'final': True})
        wait(lambda: cmd('inbox.get', {'delivery': deliveries[0]})['reason'] == 'agent_ended')
        plan = cmd('handover', {'op': op(ref + '-plan'), 'from': {'agent': src, 'incarnation': 'i1'},
            'to': {'agent': dst, 'incarnation': 'i1'}, 'deliveries': deliveries})['plan']
        destination = ROOT / ref; destination.mkdir()
        try:
            cmd('inbox.archive', {'op': op('open-plan-freeze'), 'agents': [dst], 'destination': str(destination)})
            raise AssertionError('archive accepted open handover members')
        except RPCError as error:
            assert error.kind == 'conflict' and 'handover' in str(error), str(error)
        result = cmd('handover', {'op': op('finish-plan'), 'action': action, 'plan': plan})
        assert result['state'] == ('completed' if action == 'complete' else 'aborted'), result
        target = dst if action == 'complete' else src
        archive = cmd('inbox.archive', {'op': op('finished-plan-freeze'), 'agents': [target],
            'destination': str(destination)})['archive']
        assert cmd('inbox.archive', {'op': op('finished-plan-export'), 'action': 'export', 'archive': archive})['state'] == 'accepted'
        freed = cmd('inbox.archive', {'op': op('finished-plan-free'), 'action': 'free', 'archive': archive})
        assert freed['state'] == 'completed' and len(freed['freed']) == 2, freed
        results.append({'action': action, 'open_freeze_refused': True, 'freed_after_finish': 2})
    return {'variants': results}


def case_archive_abort():
    src = agent('archive-abort-source', native())
    dst = agent('archive-abort-destination', native())
    scope('pause')
    deliveries = []
    for n in range(6):
        o = op('archive-abort-send')
        deliveries.append(cmd('inbox.send', {'op': o, 'submission': o, 'to': src, 'mode': 'start',
                          'send_new': True, 'content': [{'type': 'text', 'text': str(n)}]})['delivery'])
    peer, generation, facts = GEN['archive-abort-source']
    facts['data']['agent']['lifecycle'] = 'ended'
    peer.call('provider.sync', {'generation': generation, 'resources': [facts], 'final': True})
    wait(lambda: cmd('inbox.get', {'delivery': deliveries[0]})['reason'] == 'agent_ended')
    destination = ROOT / 'archive-abort'; destination.mkdir()
    archive = cmd('inbox.archive', {'op': op('freeze-abort'), 'agents': [src], 'destination': str(destination)})['archive']
    for _ in range(3):
        cmd('inbox.archive', {'op': op('empty-plan'), 'agents': [src], 'deliveries': [], 'destination': str(destination)})
    frozen = cmd('inbox.get', {'delivery': deliveries[0]})
    try:
        cmd('handover', {'op': op('frozen-handover'), 'from': {'agent': src, 'incarnation': 'i1'},
                        'to': {'agent': dst, 'incarnation': 'i1'}, 'deliveries': [deliveries[0]]})
        raise AssertionError('handover changed frozen evidence')
    except RPCError as error:
        assert error.kind == 'conflict' and 'frozen' in str(error), str(error)
    assert cmd('inbox.get', {'delivery': deliveries[0]}) == frozen
    raw_set('doc/agents/grants/archive-abort-recover', {'who': 'p:archive-recover', 'on': 'agent:' + src, 'can': ['recover']})
    recoverer = Client({'kind': 'principal', 'principal': 'p:archive-recover'})
    try:
        cmd('inbox.archive', {'op': op('nonowner-abort'), 'action': 'abort', 'archive': archive}, recoverer)
        raise AssertionError('recover right conferred archive-abort ownership')
    except RPCError as error:
        assert error.kind == 'no_grant', str(error)
    aborted = cmd('inbox.archive', {'op': op('owner-abort'), 'action': 'abort', 'archive': archive})
    assert aborted['state'] == 'aborted' and aborted['released'] == 6, aborted
    audit = cmd('inbox.archive', {'action': 'inspect', 'archive': archive})
    assert audit['abort']['principal'] == frozen['from']['principal'], audit
    replanned = cmd('inbox.archive', {'op': op('replan'), 'agents': [src], 'destination': str(destination)})['archive']
    assert cmd('inbox.archive', {'op': op('re-export'), 'action': 'export', 'archive': replanned})['state'] == 'accepted'
    freed = cmd('inbox.archive', {'op': op('re-free'), 'action': 'free', 'archive': replanned})
    assert freed['state'] == 'completed' and len(freed['freed']) == 6 and freed['changed'] == [], freed
    return {'owner_only': True, 'handover_frozen_refused': True, 'released_slot_reused': True, 'replanned_freed': 6}


def case_admission_recovery():
    """An absent/unreachable gate holds durable input; restoration alone delivers once."""
    original = owner.call('workspace.get', {'key': 'extension/agents'})['value']
    stub = ROOT / 'gate_unavailable.py'
    unavailable_calls = ROOT / 'gate_unavailable.calls'
    stub.write_text('import sys\nsys.path.insert(0, ' + repr(str(EXT)) + ')\n'
                    'from vqro_ext import Extension, VqroError\n'
                    'ext = Extension("agents")\n'
                    'def unavailable(args):\n'
                    '    with open(' + repr(str(unavailable_calls)) + ', "a") as log: log.write("call\\n")\n'
                    '    raise VqroError("fixture gate unavailable", "unavailable")\n'
                    'ext.command("agents.restart.admission", "Unavailable fixture gate")(unavailable)\next.run()\n')
    def registered():
        return any(row['name'] == 'agents.restart.admission' for row in owner.call(
            'command.list', {'paged': True, 'prefix': 'agents.restart.admission', 'limit': 4})['commands'])
    results = {}
    for index, kind in enumerate(('missing', 'unreachable')):
        STEP['loop_index'] = index
        scope('pause')
        raw_set('extension/agents', dict(original, enabled=False))
        wait(lambda: not registered(), label=kind + ': gate withdrawn')
        if kind == 'unreachable':
            raw_set('extension/agents', dict(original, argv=[python(), str(stub)]))
            wait(registered, label=kind + ': unavailable gate registered')
        calls = []
        def receive(method, params):
            calls.append(params)
            return {'outcome': 'accepted', 'data': {'receipt': {'stage': 'admitted'}}}
        facts = native()
        facts['caps']['agent.send'] = {'modes': {'admit': {}},
            'origin': [{'as': 'attributed_user', 'role': 'user', 'frame': 'sender_header'}]}
        rid = agent('admission-' + kind, facts, handler=receive)
        operation = op('admission-' + kind)
        sent = cmd('inbox.send', {'op': operation, 'submission': operation, 'to': rid, 'mode': 'admit',
                                'content': [{'type': 'text', 'text': 'durable gate fixture ' + kind}]})
        scope('resume')
        def completed_local_attempt():
            row = cmd('inbox.get', {'delivery': sent['delivery']})
            return row if row.get('result') else None
        held = wait(completed_local_attempt, label=kind + ': local attempt held')
        assert held['state'] in ('recorded', 'held') and held['attempt'] is None, held
        assert held['reason'] == 'waiting_for_agents_extension' and held['failures'] == 0, held
        assert held['result']['status'] == 'waiting for the agents extension', held
        assert calls == [], calls
        time.sleep(1.2)  # observe quietness; implementation has no timer/polling retry
        quiet = cmd('inbox.get', {'delivery': sent['delivery']})
        assert quiet['state'] == 'held' and quiet['attempt'] is None and calls == [], quiet
        if kind == 'unreachable':
            assert len(unavailable_calls.read_text().splitlines()) == 1, 'missing gate caused a hot retry loop'
        # A normal extension restart retains this original durable delivery.
        coord = owner.call('workspace.get', {'key': 'extension/coord'})['value']
        raw_set('extension/coord', dict(coord, enabled=False))
        wait(lambda: not any(row['name'] == 'coord.status' for row in owner.call('command.list')['commands']),
             label=kind + ': coordination withdrawn')
        raw_set('extension/coord', coord)
        wait(lambda: cmd('status')['state'] == 'ready', 30, label=kind + ': coordination restarted')
        persisted = cmd('inbox.get', {'delivery': sent['delivery']})
        assert persisted['state'] in ('recorded', 'held') and persisted['attempt'] is None, persisted
        scope('resume')  # ordinary restart recovery is paused; no input is recreated
        raw_set('extension/agents', original)
        wait(registered, label=kind + ': real gate restored')
        wait(lambda: cmd('inbox.get', {'delivery': sent['delivery']})['state'] == 'accepted',
             label=kind + ': exactly one native delivery after restore')
        assert [row['args']['delivery'] for row in calls] == [sent['delivery']], calls
        # Queries and the next existing maintenance pass cannot redeliver an ACK.
        for _ in range(3):
            assert cmd('inbox.get', {'delivery': sent['delivery']})['state'] == 'accepted'
        assert len(calls) == 1, calls
        results[kind] = {'pending_before_restore': True, 'durable_after_coord_restart': True,
                         'native_before_restore': 0, 'native_after_restore': 1, 'same_delivery': True}
    return results


def case_admission_open():
    """Actual restart-cut/capacity release wakes the oldest lane without native changes."""
    outcomes = {}
    for index, condition in enumerate(('restart_cut', 'capacity')):
        STEP['loop_index'] = index
        calls = []
        def receive(method, params):
            calls.append(params['args']['delivery'])
            return {'outcome': 'accepted', 'data': {'receipt': {'stage': 'admitted'}}}
        facts = native()
        facts['caps']['agent.send'] = {'modes': {'admit': {}},
            'origin': [{'as': 'attributed_user', 'role': 'user', 'frame': 'sender_header'}]}
        rid = agent('admission-open-' + condition, facts, handler=receive)
        holders, leases = [], []
        try:
            if condition == 'restart_cut':
                cut = owner.call('command.invoke', {'name': 'agents.restart.admission',
                    'args': {'resource': rid, 'reservation': 'fixture-cut'}})
                assert cut['closed'], cut
            else:
                for _ in range(8):
                    holder = Client({'kind': 'owner'})
                    holders.append(holder)
                    for _ in range(32):
                        lease = holder.call('command.invoke', {'name': 'agents.restart.admission',
                            'args': {'action': 'enter', 'resource': rid}})
                        leases.append((holder, lease['lease']))
            scope('resume')
            operation = op('admission-head-' + condition)
            original = cmd('inbox.send', {'op': operation, 'submission': operation, 'to': rid,
                'mode': 'admit', 'content': [{'type': 'text', 'text': 'older'}]})['delivery']
            wait(lambda: cmd('inbox.get', {'delivery': original}).get('reason') == 'waiting_for_agents_extension',
                 label=condition + ': original deferred')
            operation = op('admission-tail-' + condition)
            newer = cmd('inbox.send', {'op': operation, 'submission': operation, 'to': rid,
                'mode': 'admit', 'priority': 'high', 'send_new': True,
                'content': [{'type': 'text', 'text': 'newer'}]})['delivery']
            wait(lambda: cmd('inbox.get', {'delivery': newer}).get('reason') == 'waiting_for_agents_extension',
                 label=condition + ': same-lane successor held')
            assert calls == [], calls
            if condition == 'restart_cut':
                owner.call('command.invoke', {'name': 'agents.restart.admission',
                    'args': {'action': 'release', 'resource': rid, 'reservation': 'fixture-cut'}})
            else:
                holder, lease = leases.pop()
                holder.call('command.invoke', {'name': 'agents.restart.admission',
                    'args': {'action': 'leave', 'resource': rid, 'lease': lease}})
            wait(lambda: len(calls) == 2, label=condition + ': availability revision wakes lane')
            assert calls == [original, newer], calls
            outcomes[condition] = {'generic_revision_only': True, 'native_fact_change': False,
                                   'oldest_delivered_first': True, 'native_writes': 2}
        finally:
            for holder, lease in leases:
                holder.call('command.invoke', {'name': 'agents.restart.admission',
                    'args': {'action': 'leave', 'resource': rid, 'lease': lease}})
            for holder in holders:
                holder.close()
    return outcomes


# Witness the bounded attention view before bulk uncertain-history fixtures fill it.
CASES = {'admission_open': case_admission_open, 'admission_recovery': case_admission_recovery, 'request_fence_reset': case_request_fence_reset, 'membership_repair': case_membership_repair, 'request_routing': case_request_routing, 'ordering_visibility': case_ordering_visibility, 'brick': case_brick, 'idle': case_idle, 'membership': case_membership, 'identity': case_identity, 'reconcile': case_reconcile, 'names': case_names,
         'rawcycle': case_rawcycle, 'invalid_declaration': case_invalid_declaration,
         'window': case_window, 'handover': case_handover, 'archive': case_archive, 'queue_epoch': case_queue_epoch, 'handover_withdrawn': case_handover_withdrawn, 'archive_abort': case_archive_abort, 'handover_archive': case_handover_archive, 'pause_reporting': case_pause_reporting, 'recipe_history': case_recipe_history, 'compaction_identities': case_compaction_identities, 'declarations': case_declarations}
def run_cases(names):
    for index, name in enumerate(names):
        STEP.update(case=name, case_index=index, loop_index=None)
        try:
            result = CASES[name]()
            if name == 'idle':
                assert not result['violation'], result
            elif name == 'membership':
                assert not result['cycle_formed'], result
            elif name == 'identity':
                assert all(row.get('admitted') and row.get('workspace_resume') == 'ok' and row.get('send') == 'accepted' for row in result.values()), result
            elif name == 'reconcile':
                assert len(result['rows']) == 4 and all(row.get('state') == 'reconciled' for row in result['rows']), result
            elif name == 'names':
                assert result['send_before_names'] == result['send_after_names'] == 'err:no_grant' and not result['escalated'], result
            elif name == 'brick':
                assert result['pause'] == result['resume'] == result['resume_only_good_agent'] == 'ok', result
            OUT['cases'][name] = dict(result, passed=True)
        except Exception as error:
            OUT['cases'][name] = {'harness_error': repr(error)[:300]}
        if TRACE.uncertain is not None:
            OUT['stopped_after'] = 'uncertain mutation in ' + name + '; no dependent cases or replay'
            OUT['cases'][name]['passed'] = False
            OUT['not_run'] = names[index + 1:]
            break


core = None
try:
    core = subprocess.Popen([str(BIN), 'serve', '--fake'], env=ENV, cwd=ROOT, stdout=open(ROOT / 'core.log', 'wb'), stderr=subprocess.STDOUT)
    def connect(deadline):
        global owner
        owner = Client({'kind': 'owner'}, deadline=deadline, core=core); return owner
    try:
        wait(connect, label='startup connect', pass_deadline=True, core=core)
    except Exception as error:
        OUT['startup_error'] = error_detail(error)
        if error.__cause__ is not None:
            OUT['startup_error']['last_error'] = error_detail(error.__cause__)
        raise
    snap = owner.call('workspace.snapshot')
    ops = [{'op': 'set', 'key': k, 'expect': r['version'], 'value': dict(r['value'], enabled=False)}
           for k, r in snap['entries'].items() if k.startswith('extension/') and isinstance(r['value'], dict) and r['value'].get('enabled')]
    if ops: owner.call('workspace.apply', {'ops': ops})
    decl = {'enabled': True, 'argv': [python(), str(EXT / 'coordination.py')], 'cwd': str(EXT),
            'manifest': json.loads((EXT / 'manifests/coord.json').read_text())}
    agents_decl = {'enabled': True, 'argv': [python(), str(EXT / 'agents.py')], 'cwd': str(EXT),
                   'manifest': json.loads((EXT / 'manifests/agents.json').read_text())}
    owner.call('workspace.apply', {'ops': [
        {'op': 'set', 'key': 'extension/agents', 'expect': 0, 'value': agents_decl},
        {'op': 'set', 'key': 'extension/coord', 'expect': 0, 'value': decl}]})
    wait(lambda: any(row['name'] == 'agents.restart.admission' for row in owner.call(
        'command.list', {'paged': True, 'prefix': 'agents.restart.admission', 'limit': 4})['commands']), 30)
    wait(lambda: cmd('status')['state'] == 'ready', 30)
    scope('resume')
    run_cases(ARGS.cases or list(CASES))
finally:
    try:
        TRACE.capture(ROOT, ROOT / 'evidence', 'pre-cleanup')
    except Exception as error:
        OUT['pre_cleanup_evidence_error'] = error_detail(error)
    try:
        if owner: owner.call('core.shutdown')
    except Exception:
        pass
    if owner: owner.close()
    if core:
        try: core.wait(10)
        except subprocess.TimeoutExpired: core.kill(); core.wait()
    try:
        TRACE.capture(ROOT, ROOT / 'evidence', 'post-stop')
    except Exception as error:
        OUT['post_stop_evidence_error'] = error_detail(error)
    (ROOT / 'report.json').write_text(json.dumps(OUT, indent=2) + '\n')
    OUT['result'] = 'pass' if OUT['cases'] and all(row.get('passed') for row in OUT['cases'].values()) and not any(key.endswith('evidence_error') for key in OUT) else 'fail'
    (ROOT / 'report.json').write_text(json.dumps(OUT, indent=2) + '\n')
    print(json.dumps(OUT, indent=2))
raise SystemExit(0 if OUT['result'] == 'pass' else 1)
