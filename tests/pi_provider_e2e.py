"""Opt-in public-CLI Pi provider E2E on private vqro + herdr-core.

python3 tests/pi_provider_e2e.py --run --vqro /absolute/vqro --hc /absolute/herdr-core
Add --real-pi-metadata for installed Pi 1.5 metadata-only (no agent effects).
Always re-execs in a new user/network namespace, empty PATH and private HOME,
state/config/runtime/sockets. Never installs or contacts a live/default server.
Retains receipt.json and logs in a unique scratch root. Linux test harness.
"""

import sys
if __name__ == "__main__" and sys.platform != "linux":
    print("SKIP pi_provider_e2e: requires Linux /proc and namespace/process probes")
    raise SystemExit(77)

from python_interpreter import python
from extension_layout import install_extensions
from ui_process_cleanup import capture_ui_groups, stop_ui_groups
from contextlib import contextmanager
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'extensions'))
from vqro_testing import SandboxClient

PACKAGE = Path(os.environ.get('PI_TEST_PACKAGE') or Path(shutil.which('pi') or 'pi').resolve().parents[2])


def identity(pid):
    try:
        rest = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return {'pid': pid, 'birth': rest[19], 'state': rest[0]}
    except FileNotFoundError:
        return None


def sidebar_rows(rows):
    """Every sidebar row, depth first (the sidebar is one tree: places, tabs, panes)."""
    for row in rows:
        yield row
        yield from sidebar_rows(row.get('children', []))


def args_rust(args):
    return getattr(args, 'rust_bridge', False)


def live(process):
    now = identity(process['pid']) if process else None
    return now and now['birth'] == process['birth'] and now['state'] != 'Z'


class E2E:
    def __init__(self, args):
        self.args, self.root = args, args.isolated_root
        self.log, self.core, self.hc_process = [], None, None
        self.tracked = []
        self.ui_running = False
        for name in ('home', 'config', 'state', 'run', 'work', 'ext', 'empty', 'vqro', 'agent', 'sessions'):
            (self.root / name).mkdir(exist_ok=True)
        r = self.root
        if args.agents_extension:
            (r/'empty/python3').symlink_to(python())  # host-resolved, private allowlist only
        if getattr(args, 'rust_bridge', False):
            (r/'empty/vqro-bridge-pi').symlink_to(args.vqro.parent/'vqro-bridge-pi')
        self.env = {'HOME': str(r/'home'), 'PATH': str(r/'empty'), 'LANG': 'C.UTF-8',
                    'XDG_CONFIG_HOME': str(r/'config'), 'XDG_STATE_HOME': str(r/'state'),
                    'XDG_RUNTIME_DIR': str(r/'run'), 'SHELL': '/bin/sh', 'TERM': 'xterm-256color',
                    'HC_SESSION': 'pi-e2e', 'HC_SOCKET': str(r/'h.sock'),
                    'VQRO_STATE_DIR': str(r/'vqro'), 'VQRO_SOCKET': str(r/'p.sock'),
                    'VQRO_EXTENSIONS_DIR': str(r/'ext')}
        assert max(len(self.env[k].encode()) for k in ('HC_SOCKET', 'VQRO_SOCKET')) < 103

    def command(self, argv, allow_error=False):
        p = subprocess.run(argv, env=self.env, cwd=self.root/'work', capture_output=True, text=True, encoding="utf-8", timeout=20)
        try:
            result = json.loads(p.stdout)
        except json.JSONDecodeError:
            result = None
        logged = result
        if isinstance(result, dict) and isinstance(result.get('entries'), dict):
            # Keep the real snapshot for assertions, but do not retain megabytes
            # of known synthetic padding for every polling receipt entry.
            logged = dict(result, entries={key: dict(entry, value={'omitted_test_padding_bytes': len(entry['value'].encode())})
                if key.startswith('doc/test/snapshot-padding-') else entry for key, entry in result['entries'].items()})
        self.log.append({'argv': argv, 'code': p.returncode, 'result': logged, 'stderr': p.stderr})
        if not allow_error and p.returncode:
            raise RuntimeError(self.log[-1])
        return result if not allow_error else p

    def hc(self, *args):
        return self.command([str(self.args.hc), *args])

    def call(self, method, params=None, allow_error=False):
        if self.args.agents_extension and not args_rust(self.args) and method == 'resource.invoke' and (params or {}).get('op', '').startswith('agent.'):
            args = dict(params.get('args') or {}, resource=params['resource'])
            if 'message' in args:
                args['text'] = args.pop('message')
            if 'id' in args:
                args['request'] = args.pop('id')
            if 'confirmed' in args:
                args['value'] = args.pop('confirmed')
            method, params = 'command.invoke', {'name': 'agents.'+params['op'][6:], 'args': args}
        return self.command([str(self.args.vqro), 'call', method, json.dumps(params or {})], allow_error)

    def wait(self, predicate, label, timeout=15):
        end, last = time.monotonic() + timeout, None
        while time.monotonic() < end:
            try:
                last = predicate()
                if last:
                    return last
            except (RuntimeError, OSError, KeyError) as error:
                last = repr(error)
            time.sleep(.1)
        if self.ui_running:
            (self.root/'ui-timeout.txt').write_text(self.ui('capture-pane', '-p', '-t', 'ui:0.0'))
        raise AssertionError(f'{label}: timeout; last={last!r}; see vqro.log and receipt.json')

    def snapshot(self):
        return self.call('workspace.snapshot')

    def resource(self, rid):
        return next((r for r in self.snapshot()['resources'] if r['id'] == rid), None)

    def start(self):
        # Backends run as provider extensions: herdr-core is the `herdr` default extension (vqro-herdr next to
        # the vqro under test), reached through VQRO_HERDR. These private defaults hold only that provider, so
        # the core runs without --safe (safe mode starts nothing, providers included).
        defaults = self.root/'ext'/'defaults.json'
        if not defaults.exists():
            defaults.write_text(json.dumps({'version': 2, 'extensions': [{'name': 'herdr', 'since': 2,
                'argv': [str(Path(self.args.vqro).parent/'vqro-herdr'), '--name', 'herdr'], 'kind': 'provider', 'default': True}]}))
        env = dict(self.env, VQRO_HERDR=json.dumps([str(self.args.hc), 'connect']))
        with (self.root/'vqro.log').open('ab') as output:
            # Safe mode deliberately starts no providers and is not an isolation shortcut.
            self.core = subprocess.Popen([str(self.args.vqro), 'serve'],
                                         cwd=self.root/'work', env=env, stdout=output, stderr=subprocess.STDOUT)
        self.tracked.append(identity(self.core.pid))
        self.log.append({'started_vqro': self.tracked[-1], 'image_sha256': hashlib.sha256(
            Path(f'/proc/{self.core.pid}/exe').read_bytes()).hexdigest()})
        self.wait(lambda: self.snapshot().get('providers', {}).get('herdr', {}).get('connected'), 'vqro herdr registration')
        children = Path(f'/proc/{self.core.pid}/task/{self.core.pid}/children').read_text().split()
        self.tracked.extend(identity(int(pid)) for pid in children)
        if self.args.agents_extension and self.snapshot()['entries'].get('extension/agents'):
            self.wait(self.extension_ready, 'agent commands restored after core restart')

    def extension_ready(self):
        names = {c['name'] for c in self.call('command.list')['commands'] if c.get('available')}
        ready = {'pi.new', 'agents.answer', 'tabs.show', 'panes.close', 'sidebar.show'} <= names
        if getattr(self.args, 'with_coordination', False):
            return ready and 'coord.status' in names and self.call('command.invoke', {'name': 'coord.status'})['state'] == 'ready'
        return ready

    def stop(self, crash=False):
        if self.core and self.core.poll() is None:
            (self.core.kill if crash else self.core.terminate)()
            try:
                self.core.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.core.kill()
                self.core.wait(timeout=3)

    # How long audit_error waits for the core in total (connect, hello, subscribe and the event). Generous because
    # a disk-starved machine can pause the core for seconds; nothing is retried or replayed meanwhile.
    AUDIT_TIMEOUT = 10

    def audit_error(self, cursor, outcome, event_method='resource.invoke', *, ready=None, timeout=None):
        # Observe exact public audits, including CLI errors and physical UI
        # effects. Never repeat an effect merely to discover its outcome.
        # Every row read is kept with its time, so a failure says what arrived and which reply never did.
        started = time.monotonic()
        budget = self.AUDIT_TIMEOUT if timeout is None else timeout
        rows, phase = [], 'connect'
        effect_seen, ready_result = None, None

        def fail(why):
            record = {'audit_failed': why, 'phase': phase, 'cursor': cursor, 'event_method': event_method,
                      'outcome': outcome, 'rows': rows}
            self.log.append(record)
            raise AssertionError(json.dumps(record))

        def note(row):
            params = row.get('params') if isinstance(row.get('params'), dict) else {}
            data = params.get('data') if isinstance(params.get('data'), dict) else {}
            rows.append({'ms': round((time.monotonic() - started) * 1000), 'phase': phase, 'id': row.get('id'),
                         'method': row.get('method'), 'type': params.get('type'), 'seq': params.get('seq'),
                         'event_method': data.get('method'), 'outcome': data.get('outcome'),
                         'resource': data.get('id'), 'text': data.get('text'),
                         'error': row.get('error'), 'result': row.get('result') if row.get('id') else None,
                         'missed': params if row.get('method') == 'missed' else None})

        with socket.socket(socket.AF_UNIX) as sock:
            try:
                sock.settimeout(budget)
                sock.connect(self.env['VQRO_SOCKET'])
                with sock.makefile('rwb', buffering=0) as wire:
                    for ident, method, params in [(1, 'hello', {'client': 'e2e-audit'}),
                            (2, 'events.subscribe', {'from': cursor['seq'], 'epoch': cursor['epoch'],
                                'types': ['effect', 'resource', 'resource.removed', 'notify'] if ready else ['effect']})]:
                        phase = method
                        sock.sendall((json.dumps({'jsonrpc': '2.0', 'id': ident, 'method': method, 'params': params})+'\n').encode())
                        while True:
                            left = budget - (time.monotonic() - started)
                            if left <= 0:
                                raise TimeoutError
                            sock.settimeout(left)
                            line = wire.readline()
                            if not line:
                                fail('the core closed the connection')
                            row = json.loads(line)
                            note(row)
                            if row.get('method') == 'missed':
                                # The cursor's events are gone: the audit can't be observed, so say so now.
                                fail('the core answered the subscription with missed')
                            if row.get('method') == 'event':
                                kind, event = row['params']['type'], row['params']['data']
                                if ready:
                                    candidate = ready(kind, event)
                                    if candidate is not None:
                                        ready_result = candidate
                                if kind == 'effect' and event['method'] == event_method:
                                    assert event['outcome'] == outcome, event
                                    effect_seen = event
                                if effect_seen is not None and (ready is None or ready_result is not None):
                                    self.log.append({'audited_effect': effect_seen, 'audit_ms': rows[-1]['ms']})
                                    if ready:
                                        self.log.append({'launch_ready': ready_result['id'], 'rows': rows})
                                        return effect_seen, ready_result
                                    return effect_seen
                            if row.get('id') == ident:
                                if 'error' in row:
                                    fail(f'{method} was refused')
                                if ident == 1:
                                    break
                                phase = 'event'
            except (TimeoutError, socket.timeout):
                waiting = {'connect': 'the connection', 'hello': 'the hello reply', 'events.subscribe': 'the subscribe reply',
                           'event': f'the {event_method} effect and launch completion' if ready else f'the {event_method} effect event'}[phase]
                fail(f'no {waiting} within {budget} s')

    def invoke(self, rid, op, args=None, outcome='accepted'):
        params = {'resource': rid, 'op': 'agent.'+op, 'args': args or {}}
        if outcome in ('rejected', 'indeterminate'):
            snapshot = self.snapshot()
            cursor = {key: snapshot[key] for key in ('epoch', 'seq')}
            result = self.call('resource.invoke', params, True)
            assert result.returncode, result.stdout
            self.audit_error(cursor, outcome)
            return result
        result = self.call('resource.invoke', params)
        assert result['outcome'] == outcome, result
        return result

    @contextmanager
    def delivery_events(self):
        # Subscribe before the one send. Reuse the public observer, not a sleep/retry of an effect.
        from e2e_sidebar_scale import Client
        observer = Client(self.env['VQRO_SOCKET'])
        try:
            observer.call('events.subscribe', {'types': ['view.content']})
            yield observer
        finally:
            observer.close()

    def wait_delivery_receipt(self, observer, rid, delivery, stages=('admitted', 'inserted')):
        end, last = time.monotonic() + 15, None  # unchanged ordinary observation budget
        while True:
            with observer.cv:
                generation = sum(observer.counts.values())
            # This is a read-only lookup of the exact caller-minted delivery, never another send.
            result = self.invoke(rid, 'receipt', {'v': 0, 'delivery': delivery}, outcome='observed')
            last = result['data']
            assert last.get('delivery') in (None, delivery), last
            if last.get('stage') in stages:
                assert last.get('delivery') == delivery, last
                self.log.append({'later_delivery_evidence': last, 'allowed_stages': list(stages)})
                return last
            left = end - time.monotonic()
            assert left > 0, ('later exact delivery receipt deadline', delivery, stages, last)
            with observer.cv:
                # Check a generation from BEFORE lookup: an event racing its reply is not lost.
                assert observer.cv.wait_for(lambda: sum(observer.counts.values()) > generation, left), (
                    'later exact delivery receipt', delivery, stages, last)

    def agent(self, rid, predicate=lambda r: True):
        def found():
            r = self.resource(rid)
            return r if r and predicate(r) else None
        return self.wait(found, 'agent facts '+rid)

    def probe_terminal_input(self, host):
        resource = self.resource(host)
        caps = self.snapshot()['providers'][resource['provider']]['capabilities']['terminal.input']
        assert caps.get('stream') is True and caps.get('effect') is False, caps
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(5)
            sock.connect(self.env['VQRO_SOCKET'])
            with sock.makefile('rwb', buffering=0) as wire:
                for ident, method, params in [(1, 'hello', {'client': 'input-transport-probe'}),
                        (2, 'resource.invoke', {'resource': host, 'op': 'terminal.input', 'args': {'text': ''}})]:
                    sock.sendall((json.dumps({'jsonrpc': '2.0', 'id': ident, 'method': method, 'params': params})+'\n').encode())
                    while True:
                        row = json.loads(wire.readline())
                        if row.get('id') == ident:
                            break
                    if ident == 1:
                        assert 'error' not in row, row
                assert row['error']['data']['kind'] == 'unsupported', row
                assert row['error']['data']['outcome'] == 'rejected', row
                self.log.append({'declared_stream_only_input_rejected': row})

    def terminal_eof(self, host):
        # Stream handles are connection-scoped: attach and input share one public
        # protocol connection. Agent effects still all use the public vqro CLI.
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(5)
            sock.connect(self.env['VQRO_SOCKET'])
            with sock.makefile('rwb', buffering=0) as wire:
                def request(ident, method, params):
                    sock.sendall((json.dumps({'jsonrpc': '2.0', 'id': ident, 'method': method, 'params': params})+'\n').encode())
                    while True:
                        row = json.loads(wire.readline())
                        if row.get('id') == ident:
                            assert 'error' not in row, row
                            return row['result']
                request(1, 'hello', {'client': 'e2e-terminal-eof'})
                attached = request(2, 'resource.attach', {'resource': host, 'cols': 80, 'rows': 24, 'history': 0})
                result = request(3, 'stream.input', {'stream': attached['stream'], 'text': '\u0004'})
                assert result['outcome'] == 'dispatched', result
                self.log.append({'public_terminal_eof': result})

    def ui(self, *args):
        p = subprocess.run(['/usr/bin/tmux', '-S', str(self.root/'t.sock'), '-f', '/dev/null', *args],
            cwd=self.root/'work', env={'HOME': self.env['HOME'], 'PATH': self.env['PATH'], 'LANG': 'C.UTF-8', 'SHELL': '/bin/sh'},
            capture_output=True, text=True, encoding="utf-8", timeout=5)
        assert not p.returncode, (args, p.stderr)
        return p.stdout

    def ui_frame(self, name, *texts):
        last_screen = None
        def rendered():
            nonlocal last_screen
            last_screen = self.ui('capture-pane', '-p', '-t', 'ui:0.0')
            return last_screen if all(text in last_screen for text in texts) else None
        try:
            screen = self.wait(rendered, 'UI frame '+name, timeout=8)
        except AssertionError as error:
            missing = [text for text in texts if last_screen is None or text not in last_screen]
            self.log.append({'ui_frame_failed': name, 'missing': missing, 'last_frame': last_screen})
            raise AssertionError(f'{error}; missing={missing!r}; captured_frame={last_screen!r}') from None
        (self.root/('ui-'+name+'.txt')).write_text(screen)
        self.log.append({'ui_frame': name, 'contains': texts})
        return screen

    def ui_menu(self, rid, title):
        self.ui('send-keys', '-t', 'ui:0.0', 'C-g')
        self.ui_frame('prefix-menu', 'pane menu')
        self.ui('send-keys', '-t', 'ui:0.0', 'm')
        self.ui_frame('pane-menu', title)
        # The TUI's pane context, as `when` sees it (`zoomed`: Zoom/Unzoom).
        snapshot = self.snapshot()
        context = {'view': 'agents-'+rid, 'kind': 'panel', 'resource': rid, 'resource_kind': 'agent', 'live': True, 'zoomed': False}
        context.update({'menu.' + key: value for key, value in
                        (snapshot.get('live', {}).get('agents-'+rid, {}).get('menu_context') or {}).items()})
        rows = [(v['value'].get('order', 0), k, v['value']) for k, v in snapshot['entries'].items()
                if k.startswith('menu/') and v['value'].get('where') == 'pane'
                and all(context.get(field) == value for field, value in v['value'].get('when', {}).items())]
        rows.sort(key=lambda r: (r[0], r[1]))
        index = next(i for i, (_, _, item) in enumerate(rows) if item.get('label') == title)
        self.ui('send-keys', '-t', 'ui:0.0', *(['Down']*index), 'Enter')

    def ui_command(self, command, title):
        self.ui('send-keys', '-t', 'ui:0.0', 'C-g', ':')
        self.ui('send-keys', '-t', 'ui:0.0', '-l', command)
        self.ui_frame('command-list-' + command, title)
        self.ui('send-keys', '-t', 'ui:0.0', 'Enter')

    def ui_abort(self):
        # Abort remains a command-list action while state-aware right-click support is deferred.
        self.ui_command('agents.abort', 'Abort')

    def ui_launch(self):
        before = self.snapshot()
        cursor = {key: before[key] for key in ('epoch', 'seq')}
        self.ui('new-session', '-d', '-s', 'ui', '-x', '150', '-y', '36', '/usr/bin/env', '-i',
                *[key+'='+value for key, value in self.env.items()], str(self.args.vqro), 'tui')
        self.ui_running = True
        for format_ in ('#{pid}', '#{pane_pid}'):
            self.tracked.append(identity(int(self.ui('display-message', '-p', '-t', 'ui:0.0', format_).strip())))
        self.ui_frame('initial', 'vqro')
        self.ui('send-keys', '-t', 'ui:0.0', 'C-g')
        self.ui_frame('new-binding', 'new Pi agent')
        self.ui('send-keys', '-t', 'ui:0.0', 'a')
        agents, reasons, completion = {}, {}, {}
        def launched(kind, data):
            if kind == 'resource' and data.get('kind') == 'agent':
                agents[data['id']] = data
            elif kind == 'resource.removed':
                agents.pop(data.get('id'), None)
            elif kind == 'notify':
                for agent in agents.values():
                    prefix, text = f"Pi agent {agent['id']}", data.get('text', '')
                    if text.startswith(prefix + ' exists;'):
                        reasons[agent['id']] = text
                    # Match the leading completion state, never the opaque display label.
                    # Retain the recorded pre-plain-notice shapes as compatibility controls.
                    leading = agent['id'] + ' started'
                    status = text.partition(' · ')[0].partition(' [')[0]
                    unconfirmed = (text.startswith(leading + ' · setup unconfirmed · ')
                                   or status == leading + '; setup unconfirmed.')
                    confirmed = not unconfirmed and status in (leading, leading + '.')
                    if agent.get('available') and (confirmed or unconfirmed):
                        reason = reasons.get(agent['id'])
                        assert confirmed or reason, 'unconfirmed launcher completion has no reason'
                        completion.update(agent=agent['id'], setup_confirmed=confirmed,
                                          **({'reason': reason} if not confirmed else {}))
                        self.log.append({'ui_launch_completion': dict(completion)})
                        return agent
            return None
        # Registration precedes route/view/layout creation. Use the same existing 15-second startup
        # budget for the launch completion event, not an early resource followed by an 8-second race.
        # The notice is still asserted, but its four-second toast need not overlap the durable frame.
        event, agent = self.audit_error(cursor, 'observed', 'resource.spawn', ready=launched, timeout=15)
        rid = agent['id']
        if getattr(self.args, 'with_coordination', False):
            assert completion['setup_confirmed'], completion
            route = self.call('command.invoke', {'name': 'coord.request_route', 'args': {'action': 'inspect', 'agent': rid}})
            assert route.get('configured') == route.get('route') == 'human', 'request route is not confirmed: ' + repr(route)
            native_session = (self.resource(rid).get('data', {}).get('agent') or {}).get('session') or {}
            saved = self.snapshot()['entries']['doc/agent-restore/views/agents-' + rid]['value']['session']
            assert isinstance(native_session.get('id'), str) and native_session['id'], 'no observed native session'
            assert saved.get('id') == native_session['id'], 'restore record does not name the observed native session'
            assert not any(row.get('type') == 'prompt' for row in self.trace()), 'UI startup sent native input'
            self.log.append({'ui_setup_verified': {'agent': rid, 'route': 'human', 'session': native_session['id'], 'prompts': 0}})
        if args_rust(self.args):
            # The structured pane has a startup card and composer, not the legacy bridge's prose status.
            # Keep this an untouched-session UI startup smoke before rust_default_checks below; the
            # legacy run/queues/settings/error-turn script has a different facts/rendering contract.
            self.ui_frame('agent-ready', 'Skills', 'Message Pi…', '● idle')
            if not self.args.real_pi_metadata:
                assert not any(row.get('type') == 'prompt' for row in self.trace()), 'UI startup sent native input'
            self.log.append({'rust_ui_startup': 'PASS', 'scope': 'startup smoke; native checks follow'})
            return {'outcome': event['outcome'], 'host': agent['host'], 'agent': rid}
        self.ui_frame('agent-ready', 'Ready for a prompt')
        self.ui_navigation(rid, agent['host'])
        self.ui('send-keys', '-t', 'ui:0.0', 'C-g', 'p')  # typing stays on the prompt key, not right-click
        self.ui_frame('prompt-key-input', 'Prompt agent')
        self.ui('send-keys', '-t', 'ui:0.0', '-l', 'ui-typed-prompt')
        self.ui_frame('prompt-input', 'ui-typed-prompt')
        self.ui('send-keys', '-t', 'ui:0.0', 'Enter')
        self.agent(rid, lambda r: r['data']['run']['active'])
        self.ui_frame('working', 'working', 'Running')
        assert next(row for row in reversed(self.trace()) if row.get('type') == 'prompt')['message'] == 'ui-typed-prompt', 'agent input was implicitly prefilled'
        self.ui_abort()
        self.agent(rid, lambda r: r['data']['run']['settled'] and r['data']['run']['aborted'])
        # Prefix p on the focused agent pane: asks for the text, then the agent receives exactly it.
        prompts = sum(row.get('type') == 'prompt' for row in self.trace())
        self.ui('send-keys', '-t', 'ui:0.0', 'C-g', 'p')
        self.ui_frame('prefix-p-input', 'Prompt agent')
        self.ui('send-keys', '-t', 'ui:0.0', '-l', 'prefix p: exact text')
        self.ui('send-keys', '-t', 'ui:0.0', 'Enter')
        self.agent(rid, lambda r: r['data']['run']['active'])
        sent = [row['message'] for row in self.trace() if row.get('type') == 'prompt']
        assert sent[prompts:] == ['prefix p: exact text'], sent
        self.ui_abort()
        self.agent(rid, lambda r: r['data']['run']['settled'] and r['data']['run']['aborted'])
        self.log.append({'prefix_p_prompt': 'PASS', 'received': sent[prompts:]})
        # Agent settings: the bridge declares Pi's model choices; picking one sends exactly set_model.
        options = lambda: {c['id']: c for c in ((self.resource(rid).get('data') or {}).get('agent') or {}).get('config') or []}
        self.wait(lambda: 'model' in options(), 'declared agent config (data.agent.config)')
        self.ui_menu(rid, 'Agent settings…')
        self.ui_frame('agent-settings', 'Agent settings', 'Model', 'Fake Small', '/compact', '/fixture-template')
        self.ui('send-keys', '-t', 'ui:0.0', 'Enter')
        self.ui_frame('model-options', '● Fake Small', 'Fake Large')  # pick-one opens on the current value
        self.ui('send-keys', '-t', 'ui:0.0', 'Down', 'Enter')
        changed = self.wait(lambda: [row for row in self.trace() if row.get('type') == 'set_model'] or None, 'set_model reached fake Pi')
        assert [{k: row[k] for k in ('provider', 'modelId')} for row in changed] == [{'provider': 'fixture', 'modelId': 'fake-large'}], changed
        # Model values are opaque (a JSON provider/id pair in both bridges); compare with the declared choice.
        large = [c['value'] for c in options()['model'].get('choices') or [] if c.get('label') == 'Fake Large']
        assert large == [json.dumps(['fixture', 'fake-large'], separators=(',', ':'))], large
        self.wait(lambda: options()['model']['value'] == large[0], 'model observed in facts')
        self.ui_frame('model-changed', 'Model', 'Fake Large')
        self.ui('send-keys', '-t', 'ui:0.0', 'Escape')
        self.log.append({'agent_settings_model': 'PASS', 'set_model': changed})
        self.ui('send-keys', '-t', 'ui:0.0', 'C-g', 'p')
        self.ui_frame('failed-turn-prompt-key', 'Prompt agent')
        self.ui('send-keys', '-t', 'ui:0.0', '-l', 'fixture-model-error')
        self.ui('send-keys', '-t', 'ui:0.0', 'Enter')
        failed = self.agent(rid, lambda r: r['status']['state'] == 'error' and r['data']['run']['settled'])
        self.ui_frame('failed-turn', 'ResourceNotFoundException', 'Retry failed (attempt 4/4)', 'Failed')
        panel = self.snapshot()['live']['agents-'+rid]
        assert any(row.get('style') == 'error' and 'ResourceNotFoundException' in row.get('text', '') for row in panel['items'])
        assert failed['data']['retry']['attempt'] == 4
        assert sum(row.get('message') == 'fixture-model-error' for row in self.trace()) == 1, 'bridge replayed a model-failed prompt'
        self.log.append({'failed_turn_ui': 'PASS', 'status': failed['status']['state'], 'native_retry_attempts': 4, 'model_calls': False})
        return {'outcome': event['outcome'], 'host': agent['host'], 'agent': rid}

    def ui_navigation(self, rid, host):
        def leaves(node):
            return ([node['view']] if 'view' in node else []) + [view for child in node.get('children', []) for view in leaves(child)] + [view for tab in node.get('tabs', []) for view in leaves(tab['node'])]
        def layout_views():
            return [view for key, entry in self.snapshot()['entries'].items() if key.startswith('layout/') for view in leaves(entry['value'])]
        views = layout_views()
        assert views.count('agents-'+rid) == 1, views
        assert 'term-'+rid not in views and 'term-'+host not in views, views
        # The first actionable row is the generic bridge-terminal escape hatch.
        self.ui('send-keys', '-t', 'ui:0.0', 'Home', 'Enter')
        self.wait(lambda: 'term-'+host in layout_views(), 'explicit bridge terminal tab')
        self.ui_frame('bridge-terminal', 'Pi '+rid+' bridge', 'core connected')
        # Prefix p on a terminal pane: no prompt, nothing sent or typed into the program; it says so.
        prompts = sum(row.get('type') == 'prompt' for row in self.trace())
        self.ui('send-keys', '-t', 'ui:0.0', 'C-g', 'p')
        self.ui_frame('prefix-p-elsewhere', 'nothing for', 'on this pane')
        assert 'Prompt agent' not in self.ui('capture-pane', '-p', '-t', 'ui:0.0')
        assert sum(row.get('type') == 'prompt' for row in self.trace()) == prompts
        self.log.append({'prefix_p_on_terminal': 'PASS'})
        self.call('command.invoke', {'name': 'sidebar.toggle'})
        # Wait for the coalesced sidebar snapshot, not merely any older sidebar rows.
        def current_rows():
            rows = self.snapshot().get('live', {}).get('sidebar', {}).get('items', [])
            return rows if any(row.get('args', {}).get('resource') == rid for row in sidebar_rows(rows)) else None
        rows = self.wait(current_rows, 'sidebar agent row')
        def agent_line(i, line):
            # The agent's resource row, not a tab row (○/●) of a layout listing the same title.
            return i > 2 and 'Pi' in line[:35] and 'bridge' not in line[:35] and not any(m in line[:35] for m in '○●')
        def settled_agent_screen():
            # Measure the click target only on a current, settled sidebar. It publishes coalesced (at most
            # twice a second), so under load it may still list the layout before the bridge tab opened and
            # then insert that tab's row, moving the agent row down after it was measured (the click then
            # lands on another row: gate flake "sidebar-focused-agent").
            def measure():
                screen = self.ui('capture-pane', '-p', '-t', 'ui:0.0')
                lines = screen.splitlines()
                current = any('Pi '+rid+' bridge' in line[:38] and any(m in line[:38] for m in '○●') for line in lines)
                at = next((i for i, line in enumerate(lines) if agent_line(i, line)), None)
                return (at, screen) if current and at is not None else None
            first = measure()
            if first is None:
                return None
            time.sleep(.7)  # longer than one sidebar publication interval
            second = measure()
            return second[1] if second and second[0] == first[0] else None
        screen = self.wait(settled_agent_screen, 'rendered, settled sidebar agent row')
        (self.root/'ui-sidebar-agent.txt').write_text(screen)
        rows = self.snapshot()['live']['sidebar']['items']  # the settled publication, bridge tab included
        # The agent is a pane of its tab; its bridge is its collapsed child, and otherwise only the pane of the
        # tab that shows the bridge terminal: never an unrelated terminal row.
        agent_row = next(row for row in sidebar_rows(rows) if row.get('args', {}).get('resource') == rid)
        assert agent_row['children'][0]['args']['resource'] == host, rows
        host_rows = [row['id'] for row in sidebar_rows(rows) if row.get('args', {}).get('resource') == host]
        assert len(host_rows) == 2 and host_rows[0].split('@')[0] == 'term:'+host, host_rows
        line = next(i for i, line in enumerate(screen.splitlines()) if agent_line(i, line))
        # On the row's text, not its expander (the agent is a pane, indented under its tab).
        x = screen.splitlines()[line].index('Pi') + 2
        click = f'\x1b[<0;{x};{line+1}M\x1b[<0;{x};{line+1}m'.encode()
        self.ui('send-keys', '-t', 'ui:0.0', '-H', *[f'{byte:02x}' for byte in click])
        self.ui_frame('sidebar-focused-agent', 'Ready for a prompt', 'Bridge terminal')
        self.ui('send-keys', '-t', 'ui:0.0', 'C-g', 'm')
        self.ui_frame('sidebar-click-focus-menu', 'Stop agent…', 'Pane options…')
        self.ui('send-keys', '-t', 'ui:0.0', 'Escape')
        for args in ({'resource': rid}, {'picked': rid}):
            self.call('command.invoke', {'name': 'tabs.show', 'args': args})
        assert layout_views().count('agents-'+rid) == 1
        assert not any(entry['value'].get('kind') == 'terminal' and entry['value'].get('resource') == rid
                       for key, entry in self.snapshot()['entries'].items() if key.startswith('view/'))
        self.call('command.invoke', {'name': 'sidebar.toggle'})
        self.log.append({'agent_navigation': 'PASS', 'one_agent_tab': True, 'bridge_opened_explicitly': host, 'sidebar_mouse_focus': rid})

    def ui_ended(self, rid, host):
        self.call('command.invoke', {'name': 'tabs.show', 'args': {'view': 'agents-'+rid, 'title': 'Pi '+rid}})
        self.ui('new-session', '-d', '-s', 'ui', '-x', '150', '-y', '36', '/usr/bin/env', '-i',
                *[key+'='+value for key, value in self.env.items()], str(self.args.vqro), 'tui')
        self.ui_running = True
        panel_view = 'agents-' + rid
        def agent_tabs(node):
            for tab in node.get('tabs', []):
                if tab['node'].get('view') == panel_view:
                    yield tab
                yield from agent_tabs(tab['node'])
            for child in node.get('children', []):
                yield from agent_tabs(child)
        def gone_panel():
            snap = self.snapshot()
            panel = snap.get('live', {}).get(panel_view, {})
            tabs = [tab for key, entry in snap['entries'].items() if key.startswith('layout/')
                    for tab in agent_tabs(entry['value'])]
            # Resource absence + warning publication establish gone state; the
            # tab hint drives dimming, without changing its title or adding a badge.
            return panel if (self.resource(rid) is None and tabs
                and all(tab.get('state') == 'gone' and tab['title'] == 'Pi '+rid for tab in tabs)
                and any(row.get('style') == 'warn' and 'no longer connected' in row.get('text', '')
                        for row in panel.get('items', []))) else None
        gone = self.wait(gone_panel, 'gone agent publication and dim-tab state')
        screen = self.ui_frame('gone-agent', 'no longer connected', 'Pi '+rid)
        assert '[gone]' not in screen and '[ended]' not in screen, screen
        self.log.append({'gone_panel': gone, 'tab_state': 'gone', 'tab_title': 'Pi '+rid})
        prefs = self.snapshot()['entries'].get('doc/settings/sidebar', {}).get('value') or {}
        old_width = prefs.get('width', 30)
        if type(old_width) is not int or not 1 <= old_width <= 65535:
            old_width = 30  # sidebar_width()'s fallback
        # The old pass matched "Close ended tabs." in the agent pane, not this badge.
        # Attribution: agent-restart/relay103-e2e/attribution/explanation.md (qualification evidence).
        # Give this private fixture's long bridge name room for a REAL visible badge.
        try:
            self.call('command.invoke', {'name': 'sidebar.width', 'args': {'value': 40}})
            self.call('command.invoke', {'name': 'sidebar.toggle'})
            def ended_sidebar():
                rows = self.snapshot().get('live', {}).get('sidebar', {}).get('items', [])
                return [row for row in sidebar_rows(rows) if row.get('args', {}).get('resource') == host
                        and row.get('style') == 'dim'
                        and any(badge.get('text') == 'ended' for badge in row.get('badges', []))]
            ended_rows = self.wait(ended_sidebar, 'dim ended host in sidebar publication')
            screen = self.ui_frame('ended-sidebar', 'ended', 'Pi '+rid+' bridge')
            label_prefix = ended_rows[0]['text'][:12]
            assert any('ended' in line[:40] and label_prefix in line[:40]
                       for line in screen.splitlines()), screen
            self.log.append({'ended_sidebar': ended_rows, 'visible_badge': True, 'fixture_width': 40})
            self.call('command.invoke', {'name': 'sidebar.close_ended'})
            def cleaned():
                snap = self.snapshot()
                rows = snap.get('live', {}).get('sidebar', {}).get('items', [])
                return not any(row.get('args', {}).get('resource') == host for row in sidebar_rows(rows))
            self.wait(cleaned, 'ended host hidden after explicit cleanup')
            self.ui_frame('cleaned-ended', 'main')
        finally:
            self.call('command.invoke', {'name': 'sidebar.width', 'args': {'value': old_width}})
        assert self.snapshot()['entries']['doc/settings/sidebar']['value']['width'] == old_width
        self.log.append({'sidebar_width_restored': old_width})
        self.log.append({'ended_ui': 'PASS', 'gone_agent': rid, 'ended_host': host, 'explicit_cleanup': True})
        self.stop_ui()

    def split_independence(self, rid, native_process):
        self.call('command.invoke', {'name': 'vqro.extension.disable', 'args': {'name': 'pi'}})
        assert live(native_process) and self.resource(rid)['available']
        self.call('workspace.apply', {'ops': [{'op': 'set', 'key': 'extension/other-agent', 'value': {'enabled': True,
            'argv': [python(), str(REPO/'tests/fixtures/other_agent.py')]}}], 'note': 'Other native runtime fixture'})
        other = self.wait(lambda: next((r for r in self.snapshot()['resources'] if r.get('provider') == 'other-agent' and r.get('available')), None), 'non-Pi agent')
        self.wait(lambda: self.snapshot()['entries'].get('menu/agents.'+other['id']+'.pane'), 'declared other pane menu')
        abort_menu = self.snapshot()['entries']['menu/agents.'+other['id']+'.abort']['value']
        assert abort_menu['when'] == {'resource_kind': 'agent', 'resource': other['id'], 'menu.agent_working': True}, abort_menu
        assert 'menu/agents.'+other['id']+'.prompt' not in self.snapshot()['entries']
        self.invoke(other['id'], 'abort', outcome='observed')
        self.call('command.invoke', {'name': 'agents.show', 'args': {'resource': other['id']}})
        if self.args.agents_ui:
            self.ui_frame('other-runtime', 'Other agent', 'abort_count', 'other native runtime')
        children = Path(f'/proc/{self.core.pid}/task/{self.core.pid}/children').read_text().split()
        self.tracked.extend(identity(int(pid)) for pid in children)
        self.call('command.invoke', {'name': 'vqro.extension.disable', 'args': {'name': 'other-agent'}})
        if self.args.agents_ui:
            self.ui_frame('unavailable-agent', 'Agent unavailable')
        self.call('command.invoke', {'name': 'vqro.extension.enable', 'args': {'name': 'pi'}})
        self.wait(self.extension_ready, 'Pi launcher re-enabled')
        self.call('command.invoke', {'name': 'vqro.extension.disable', 'args': {'name': 'agents'}})
        assert live(native_process) and self.resource(rid)['available']
        auxiliary = self.call('command.invoke', {'name': 'pi.new', 'args': {'runtime': 'fake'}})
        host = self.resource(auxiliary['host'])
        terminal = self.hc('get', host['backend_ref'])
        child_ids = Path(f'/proc/{terminal["pid"]}/task/{terminal["pid"]}/children').read_text().split()
        self.tracked.append(identity(terminal['pid']))
        self.tracked.extend(identity(int(pid)) for pid in child_ids)
        assert host['kind'] == 'terminal' and 'term-'+host['id'] in json.dumps(self.snapshot()['entries'])
        assert self.resource(auxiliary['agent'])['available'], 'agents disable killed the runtime'
        self.call('resource.kill', {'resource': host['id']})  # explicit fixture cleanup only
        self.call('command.invoke', {'name': 'vqro.extension.enable', 'args': {'name': 'agents'}})
        self.wait(self.extension_ready, 'neutral agents re-enabled')
        self.log.append({'independent_extensions': 'PASS', 'other_runtime': other['id'], 'terminal_fallback': host['id']})

    def stop_ui(self):
        if self.ui_running:
            errors, groups = [], []
            try:
                # This fixture's explicit tmux socket is ownership authority, not a process name.
                pids = self.ui('list-panes', '-a', '-F', '#{pane_pid}').split()
                groups = capture_ui_groups([int(pid) for pid in pids], self.env)
                # Later sessions (ui_ended) also belong in the unchanged final native survivor check.
                self.tracked.extend({'pid': p['pid'], 'birth': p['birth'], 'state': p['state']}
                                    for group in groups for p in group['witnesses'])
            except BaseException as error:
                errors.append({'stage': 'UI group capture', 'error': repr(error)})
            try:
                self.ui('kill-server')
            except BaseException as error:
                errors.append({'stage': 'tmux stop', 'error': repr(error)})
            try:
                # Capture preceded tmux exit: a surviving Bun remains a birth-checked group witness.
                notes = stop_ui_groups(groups)
                if notes:
                    self.log.append({'ui_stop_notes': notes})
            except BaseException as error:
                errors.append({'stage': 'owned UI groups stop', 'error': repr(error)})
            finally:
                self.ui_running = False
            if errors:
                self.log.append({'ui_stop_error': errors})
                raise RuntimeError('private UI stop failed: ' + repr(errors))

    # The ordinary event-observation bound includes native fixture work; the
    # original 5 s latency budget still grades only the non-native interval.
    PROMPT_SAMPLE_TIMEOUT = 15
    PROMPT_LATENCY_BUDGET = 5

    def prompt_latency(self, rid):
        """Public prompt path: bounded whole samples, native fixture time excluded."""
        samples = []
        client = SandboxClient(self.env['VQRO_SOCKET'], self.root, timeout=self.PROMPT_SAMPLE_TIMEOUT)
        try:
            client.step_deadline = time.monotonic() + self.PROMPT_SAMPLE_TIMEOUT
            client.call('hello', {'client': 'prompt-latency'})
            client.call('events.subscribe', {'types': ['resource', 'view.content']})
            del client.step_deadline
            for index in range(7):
                start = time.monotonic_ns()
                deadline = start / 1e9 + self.PROMPT_SAMPLE_TIMEOUT
                if self.args.agents_extension:
                    method, params = 'command.invoke', {'name': 'agents.prompt', 'args': {'resource': rid, 'text': 'latency-'+str(index)}}
                else:
                    method, params = 'resource.invoke', {'resource': rid, 'op': 'agent.prompt', 'args': {'message': 'latency-'+str(index)}}
                client.next_id += 1
                request = client.next_id
                client.socket.settimeout(max(0, deadline-time.monotonic()))
                client.socket.sendall((json.dumps({'jsonrpc': '2.0', 'id': request, 'method': method, 'params': params})+'\n').encode())
                observed = {}
                while len(observed) < 3:
                    # Check even with queued/noisy events: activity never renews the sample.
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f'prompt latency sample {index}: deadline; observed {sorted(observed)}')
                    row = client.next_event(deadline); now = time.monotonic_ns()
                    assert row.get('method') != 'missed', row
                    if row.get('id') == request:
                        assert row.get('result', {}).get('outcome') == 'accepted', row
                        observed.setdefault('accept', now)
                    elif row.get('method') == 'event':
                        event = row['params']; value = event['data']
                        if event['type'] == 'resource' and value.get('id') == rid and value.get('data', {}).get('run', {}).get('active'):
                            observed.setdefault('facts', now)
                        if event['type'] == 'view.content' and value.get('view') == 'agent-status-'+rid and 'Running' in json.dumps(value.get('content')):
                            observed.setdefault('panel', now)
                native = [json.loads(line) for line in (self.root/'timing.jsonl').read_text().splitlines()]
                receive = next(v for v in reversed(native) if v['event'] == 'receive' and v['command'] == 'prompt' and v['ns'] >= start)
                emitted = next(v for v in native if v['event'] == 'emit' and v['id'] == receive['id'] and v['command'] == 'prompt' and v['ns'] >= receive['ns'])
                sample = {'fake_pi_ms': (emitted['ns']-receive['ns'])/1e6}
                for name, at in observed.items():
                    # Admission can precede native completion. Subtract only the
                    # actual overlap, never the whole future native interval.
                    overlap = max(0, min(at, emitted['ns'])-max(start, receive['ns']))
                    sample[name+'_ms'] = (at-start)/1e6
                    sample['vqro_'+name+'_ms'] = (at-start-overlap)/1e6
                samples.append(sample)
                assert all(sample['vqro_'+name+'_ms'] <= self.PROMPT_LATENCY_BUDGET*1000 for name in observed), ('prompt latency budget exceeded', sample)
                self.invoke(rid, 'abort')
                self.agent(rid, lambda r: r['data']['run']['settled'])
        finally:
            client.close()
        self.log.append({'prompt_latency': samples, 'sample_deadline_s': self.PROMPT_SAMPLE_TIMEOUT,
                         'vqro_budget_s': self.PROMPT_LATENCY_BUDGET,
                         'note': 'persistent public RPC; fake Pi only; native receive-to-emit overlap excluded; seven prompt/abort cycles'})

    def trace(self):
        return [json.loads(line) for line in (self.root/'native.jsonl').read_text().splitlines()]

    def rust_default_checks(self, rid, host, native_process):
        self.log.append({'bridge_profile': 'default-rust-agent-v0', 'agent': rid})
        assert self.resource(rid)['status'].get('app') == 'pi', self.resource(rid)['status']
        facts = self.resource(rid)['data']['agent']
        assert facts['v'] == 0 and facts['caps']['agent']['v'] == 0, facts
        assert facts['session']['cwd'] == str(self.root/'work'), facts
        assert facts['items']['coverage'] == 'all_retained', facts  # the fixture reports an empty native session
        if not self.args.real_pi_metadata:
            usage = self.wait(lambda: self.resource(rid)['data']['agent'].get('usage'), 'native session statistics facts')
            assert usage['context'] == {'window': 4096}, usage  # null native occupancy stays unknown
            assert usage['tokens'] == {'input': 0, 'output': 0, 'cache_read': 0, 'cache_write': 0}, usage
            assert 'cost' not in usage and '_pi_cost' not in usage, usage
            assert 'usage.cost' in self.resource(rid)['data']['agent']['incomplete']
            self.log.append({'native_usage_facts': 'PASS', 'cost': 'omitted: native currency/basis unavailable',
                             'session_cwd': facts['session']['cwd'], 'fresh_history': facts['items']['coverage']})
        before_epoch = facts['epoch']
        if self.args.real_pi_metadata:
            def real_models():
                options = self.resource(rid)['data']['agent']['config']
                return next((option for option in options if option['id'] == 'model' and option.get('choices')), None)
            models = self.wait(real_models, 'actual installed Pi model metadata response')
            self.wait(lambda: any(option['id'] == 'thinking_level' for option in self.resource(rid)['data']['agent']['config']), 'actual installed Pi thinking-level metadata')
            self.log.append({'real_pi1_model_choices_retained': len(models['choices']), 'runtime_version': json.loads((PACKAGE/'package.json').read_text())['version'], 'model_calls': 0})
        if not self.args.real_pi_metadata:
            with self.delivery_events() as events:
                origin = {'principal': 'undeclared', 'actor': 'undeclared', 'kind': 'coordination'}
                def send(mode, text, delivery):
                    current = self.resource(rid)['data']['agent']
                    result = self.invoke(rid, 'send', {'v': 0, 'epoch': current['epoch'], 'caps_rev': current['caps']['rev'],
                        'mode': mode, 'delivery': delivery, 'content': [{'type': 'text', 'text': text}], 'origin': origin,
                        'render': ['attributed_user']}, outcome='dispatched')
                    receipt = result['data']['receipt']
                    assert receipt['delivery'] == delivery and receipt['stage'] == 'recorded', result
                    self.log.append({'local_send_admission': receipt})
                    return result
                owner = self.call('workspace.get', {'key': 'doc/principals/owner'}).get('value')
                if not isinstance(owner, str):
                    self.call('workspace.owner.bootstrap', {'principal': 'p:framing-owner'})
                    owner = self.call('workspace.get', {'key': 'doc/principals/owner'})['value']
                typed = '  Hello?\n\n{"literal": true}\t  '
                previous = self.env.get('VQRO_PRINCIPAL')
                self.env['VQRO_PRINCIPAL'] = owner
                origin = {'kind': 'human'}  # IDs must come from the actual core, not a caller assertion.
                try:
                    send('start', typed, 'rust-default-start')
                    self.wait_delivery_receipt(events, rid, 'rust-default-start')
                    self.agent(rid, lambda r: r['data']['agent']['state'] == 'running')
                    native = next(row for row in reversed(self.trace()) if row.get('type') == 'prompt')
                    assert native['message'].encode() == typed.encode(), native
                    self.log.append({'owner_native_prompt_exact': True, 'typed_bytes': len(typed.encode()),
                                     'origin_identity': 'core-recorded; public owner read', 'model_calls': 0})
                finally:
                    if previous is None:
                        self.env.pop('VQRO_PRINCIPAL', None)
                    else:
                        self.env['VQRO_PRINCIPAL'] = previous
                origin = {'principal': 'undeclared', 'actor': 'undeclared', 'kind': 'coordination'}
                self.invoke(rid, 'send', {'mode': 'start', 'delivery': 'must-not-write', 'content': [{'type': 'text', 'text': 'must-not-write'}], 'origin': origin, 'render': ['attributed_user']}, outcome='rejected')
                send('boundary', 'rust-default-queued', 'rust-default-boundary')
                self.wait_delivery_receipt(events, rid, 'rust-default-boundary', ('queued', 'admitted', 'inserted'))
                self.invoke(rid, 'interrupt', {'v': 0})
                # This fixture emits message_end only on abort, not a correlated insertion witness.
                # Do not turn its queued ACK into a Delivered claim; retain the transcript/write checks below.
                self.agent(rid, lambda r: r['data']['agent']['state'] == 'idle')
                self.wait(lambda: 'rust-default-queued' in json.dumps(self.snapshot().get('live', {}).get('agent-'+rid)), 'derived Rust transcript publication')
                # One native write per send: the start, then the boundary as Pi's prompt with streamingBehavior steer (Pi queues
                # it while busy); never Pi's queue-only steer, which would park it on an idle Pi (relay-13).
                prompts = [row for row in self.trace() if row.get('type') == 'prompt']
                assert [row.get('streamingBehavior') for row in prompts] == [None, 'steer'], self.trace()
                assert not any(row.get('type') in ('steer', 'follow_up') for row in self.trace()), self.trace()
        current = self.resource(rid)['data']['agent']
        self.invoke(rid, 'stop', {'v': 0, 'covers': current['caps']['agent.stop']['covers']}, outcome='observed')
        self.wait(lambda: not live(native_process), 'owned Rust native exit')
        ended = self.resource(rid)
        assert ended is None or (ended['data']['agent']['lifecycle'] == 'ended' and ended['data']['agent']['epoch'] == before_epoch), ended
        self.log.append({'rust_default_v0': 'PASS', 'real_pi_metadata': self.args.real_pi_metadata, 'no_replay': True, 'native_exit_observed': True, 'resource_absent_after_gone': ended is None})

    def run(self):
        self.command([str(self.args.hc), '--version'])
        started = self.hc('server', 'start')
        self.hc_process = identity(started['pid'])
        assert self.hc('server', 'status')['pid'] == started['pid']
        self.log.append({'started_hc': self.hc_process, 'image_sha256': hashlib.sha256(
            Path(f'/proc/{started["pid"]}/exe').read_bytes()).hexdigest()})
        assert self.hc_process and not self.hc('ls', '--all')['terminals']
        # Both direct and extension launches use the installed-directory layout, not source-path
        # imports. Private defaults still enable only herdr until UI extensions are requested.
        install_extensions(REPO / 'extensions', self.root / 'ext', defaults=False,
                           include=('*.py', 'pi_bridge/**', 'pi_accounts/**', 'tasking_tools/**'))
        if self.args.bridge_program:
            shutil.copy2(self.args.bridge_program, self.root/'ext/pi_bridge/program.py')
        self.start()
        if self.args.large_workspace:
            # A normal public RPC connection avoids OS per-argument limits; the
            # production provider still retains its unchanged 1 MiB record cap.
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(20)
                sock.connect(self.env['VQRO_SOCKET'])
                with sock.makefile('rwb') as wire:
                    for ident, method, params in [(1, 'hello', {'client': 'private-large-workspace'}),
                        (2, 'workspace.apply', {'ops': [{'op': 'set', 'key': 'doc/test/snapshot-padding-'+str(index),
                            'value': char*650000} for index, char in enumerate(('x', 'y'))], 'note': 'Private provider-cap regression padding'})]:
                        wire.write((json.dumps({'jsonrpc': '2.0', 'id': ident, 'method': method, 'params': params})+'\n').encode())
                        wire.flush()
                        row = json.loads(wire.readline())
                        assert row.get('id') == ident and 'error' not in row, row
            size = len(json.dumps(self.snapshot()).encode())
            assert size > 1048576, size
            self.log.append({'large_workspace_bytes': size, 'provider_record_cap': 1048576})
        if self.args.real_pi_metadata:
            assert json.loads((PACKAGE/'package.json').read_text())['version'].startswith('1.5.'), 'installed pi1 is not 1.5.x'
            native = ['/usr/bin/node', str(PACKAGE/'dist/bundle/cli.js'), '--mode', 'rpc', '--no-session',
                      '--session-dir', str(self.root/'sessions'), '--no-extensions', '--no-skills',
                      '--no-prompt-templates', '--no-themes', '--no-tools']
        else:
            native = [python(), str(REPO/'tests/fixtures/fake_pi.py'), '--bridge-e2e',
                      '--trace-file', str(self.root/'native.jsonl'), '--timing-file', str(self.root/'timing.jsonl')]
        if self.args.agents_extension:
            assert not self.args.real_pi_metadata, 'extension E2E uses fake Pi only'
            runtime = {'name': 'fake', 'argv': native}
            if not args_rust(self.args):
                runtime['bridge_argv'] = [python(), '-I', str(self.root/'ext/pi_bridge/python_launch.py')]
            ops = [{'op': 'set', 'key': 'doc/settings/agents', 'value': {'runtimes': [runtime]}}]
            ops += [{'op': 'set', 'key': 'extension/'+name, 'value': {'enabled': True,
                    'argv': [python(), str(self.root/'ext'/(name+'.py'))]}}
                    for name in ('tabs', 'panes', 'agents', 'pi', 'sidebar')]
            if self.args.with_coordination:
                ops.append({'op': 'set', 'key': 'extension/coord', 'value': {'enabled': True, 'kind': 'management',
                    'argv': [python(), str(self.root/'ext/coordination.py')]}})
            self.call('workspace.apply', {'ops': ops, 'note': 'Private agents extension conformance'})
            self.wait(self.extension_ready, 'agents/tabs/panes command registration')
            created = self.ui_launch() if self.args.agents_ui else self.call('command.invoke', {'name': 'pi.new', 'args': {'runtime': 'fake', 'cwd': str(self.root/'work')}})
            assert created.get('agent'), created
            spawned = {'outcome': created['outcome'], 'resource': self.resource(created['host'])}
            layout = [entry['value'] for key, entry in self.snapshot()['entries'].items() if key.startswith('layout/')]
            assert 'agents-'+created['agent'] in json.dumps(layout), 'pi.new did not open the neutral agent tab'
            assert self.snapshot()['entries']['doc/settings/pi']['value']['runtimes'][0]['argv'] == native
            children = Path(f'/proc/{self.core.pid}/task/{self.core.pid}/children').read_text().split()
            self.tracked.extend(identity(int(pid)) for pid in children)
        else:
            spawned = self.call('resource.spawn', {'bridge': True, 'name': 'isolated-pi-provider',
                    'argv': [python(), '-I', str(self.root/'ext/pi_bridge'/('launch.py' if args_rust(self.args) else 'python_launch.py')), '--', *native], 'cwd': str(self.root/'work'),
                    'env': {'PI_CODING_AGENT_DIR': str(self.root/'agent'),
                            'PI_SKIP_VERSION_CHECK': '1'}})
        assert spawned['outcome'] == 'observed', spawned
        host = spawned['resource']['id']
        def find_agent():
            agents = [r for r in self.snapshot()['resources'] if r['kind'] == 'agent' and r.get('available')]
            assert len(agents) <= 1, agents
            return agents[0] if agents else None
        agent = self.wait(find_agent, 'runtime registration + one agent')
        rid, provider = agent['id'], agent['provider']
        view_key = 'view/agent-'+rid
        view = self.wait(lambda: self.snapshot()['entries'].get(view_key), 'agent view declaration')
        assert view['value']['kind'] == 'panel'
        live_view = self.wait(lambda: self.snapshot().get('live', {}).get('agent-'+rid), 'live agent panel')
        assert len(json.dumps(live_view).encode()) < 32768
        # Startup metadata (get_state, models, thinking levels, commands) is read and published without
        # disturbing the runtime: with real Pi a too-small record cap once terminated it here (exit 143).
        declared = self.wait(lambda: ((self.resource(rid).get('data') or {}).get('agent') or {}).get('config'), 'declared agent config')
        assert self.resource(rid).get('available') and self.hc('get', spawned['resource']['backend_ref'])['state'] == 'live'
        self.log.append({'startup_metadata': [c['id'] for c in declared]})
        self.log.append({'host': host, 'agent': rid, 'provider': provider, 'view': view_key})
        terminal = self.hc('get', spawned['resource']['backend_ref'])
        bridge_process = identity(terminal['pid'])
        children = Path(f'/proc/{terminal["pid"]}/task/{terminal["pid"]}/children').read_text().split()
        assert len(children) == 1, children
        native_process = identity(int(children[0]))
        self.tracked.extend([bridge_process, native_process])
        if self.args.probe_terminal_invoke:
            self.probe_terminal_input(host)
        if args_rust(self.args):
            self.rust_default_checks(rid, host, native_process)
            return
        if not self.args.real_pi_metadata:
            self.prompt_latency(rid)
            first = self.trace()[0]
            assert not first['bootstrap_in_child'] and not first['herdr_in_child'], first
            assert first['pid'] == native_process['pid']
            assert self.invoke(rid, 'prompt', {'message': 'start'})['data']['disposition'] == 'started'
            self.agent(rid, lambda r: r['data']['run']['active'])
            self.invoke(rid, 'prompt', {'message': 'would-overlap'}, outcome='rejected')
            self.invoke(rid, 'steer', {'message': 'explicit-steering'})
            self.invoke(rid, 'follow_up', {'message': 'explicit-follow-up'})
            queued = self.agent(rid, lambda r: r['data']['queues']['steering'] == ['explicit-steering']
                                and r['data']['queues']['follow_up'] == ['explicit-follow-up'])
            assert not queued['data']['run']['settled']
            if self.args.agents_ui:
                self.ui_frame('queues', 'Queued steering: 1', 'follow-up: 1', 'explicit-steering')
            cleared = self.invoke(rid, 'clear_queue')
            assert cleared['data']['steering'] == ['explicit-steering'], cleared
            self.invoke(rid, 'abort')
            self.agent(rid, lambda r: r['data']['run']['settled'] and r['data']['run']['aborted'])
            self.invoke(rid, 'prompt', {'message': 'fixture-dialog'})
            dialog = self.agent(rid, lambda r: bool(r['data']['requests']))['data']['requests'][0]
            assert dialog['id'] == 'fixture-confirm', dialog
            if self.args.agents_ui:
                before_answer = self.snapshot()
                cursor = {key: before_answer[key] for key in ('epoch', 'seq')}
                self.ui_command('agents.answer', 'Answer pending request')
                self.ui_frame('requests', 'Requests: '+rid, 'Fixture confirmation')
                self.ui('send-keys', '-t', 'ui:0.0', 'Enter')
                self.ui_frame('confirm-options', 'Yes', 'No')
                self.ui('send-keys', '-t', 'ui:0.0', 'Enter')
                self.audit_error(cursor, 'dispatched')
                self.ui_frame('transcript', 'FIXTURE FINAL transcript tail')
            else:
                self.invoke(rid, 'answer', {'id': dialog['id'], 'confirmed': True}, outcome='dispatched')
            self.agent(rid, lambda r: r['data']['run']['settled'] and not r['data']['requests'])
            if self.args.agents_extension:
                self.split_independence(rid, native_process)
            self.invoke(rid, 'prompt', {'message': 'resume-active-run'})
            before = self.agent(rid, lambda r: r['data']['run']['active'])
            trace = self.trace()
        else:
            before = self.agent(rid, lambda r: not r['data']['run']['active'])
        self.stop_ui()  # owned lifecycle tests; do not race a TUI auto-start
        safe_trace = self.trace() if not self.args.real_pi_metadata else None
        self.call('command.invoke', {'name':'vqro.safe_mode','args':{'on':True}})
        self.wait(lambda: not self.resource(rid).get('available'), 'agent unavailable in safe mode')
        assert live(native_process) and live(bridge_process), 'safe mode killed backend-owned execution'
        self.call('command.invoke', {'name':'vqro.safe_mode','args':{'on':False}})
        self.agent(rid, lambda r: r.get('available') and r['instance']==before['instance'])
        assert live(native_process) and live(bridge_process)
        if safe_trace is not None: assert self.trace()==safe_trace, 'safe-mode resume replayed effects'
        if self.args.agents_extension: self.wait(self.extension_ready, 'agent UI after safe mode')
        self.log.append({'safe_mode_resume':'PASS','same_agent':rid,'no_effect_replay':True})
        old_host = self.resource(host)
        self.stop(crash=True)
        time.sleep(.3)
        assert live(native_process) and live(bridge_process), 'Pi/bridge died with core'
        self.start()
        after = self.agent(rid, lambda r: r.get('available') and r['provider'] == provider)
        assert after['data']['run'] == before['data']['run'], (before, after)
        assert self.snapshot()['entries'][view_key] == view, 'owned view rewritten on resume'
        resumed_host = self.resource(host)
        assert resumed_host['backend_ref'] == old_host['backend_ref']
        assert resumed_host['incarnation'] == old_host['incarnation']
        assert after['instance'] == before['instance']
        assert self.hc('get', resumed_host['backend_ref'])['pid'] == bridge_process['pid']
        assert live(native_process), 'Pi replaced on reconnect'
        self.wait(lambda: self.snapshot().get('live', {}).get('agent-'+rid), 'resumed live agent panel')
        if not self.args.real_pi_metadata:
            assert self.trace() == trace, 'native commands replayed or child replaced during core restart'
            self.invoke(rid, 'abort')
            self.invoke(rid, 'prompt', {'message': 'crash'}, outcome='indeterminate')
            self.wait(lambda: self.resource(rid) is None, 'Pi exit -> resource.gone')
            assert sum(c.get('message') == 'start' for c in self.trace()) == 1
            assert sum(c.get('message') == 'resume-active-run' for c in self.trace()) == 1
            assert sum(c.get('type') == 'clear_queue' for c in self.trace()) == 1, 'abort silently cleared queues'
            assert sum(c.get('type') == 'extension_ui_response' for c in self.trace()) == 1
        else:
            # Public terminal.input sends canonical EOT to the bridge, never a Pi prompt.
            self.terminal_eof(host)
            self.wait(lambda: self.resource(rid) is None, 'real Pi metadata-only EOF -> gone')
        def finished():
            t = self.hc('get', resumed_host['backend_ref'])
            return t if t['state'] == 'finished' else None
        exited = self.wait(finished, 'bridge terminal exits without forced cleanup', timeout=6)
        assert exited['exit_code'] == (0 if self.args.real_pi_metadata else 23), exited
        assert exited['signal'] is None, exited
        self.wait(lambda: not live(native_process) and not live(bridge_process), 'native runtime exits')
        if self.args.agents_ui:
            self.ui_ended(rid, host)
        self.log.append({'native_exit': exited, 'result': 'PASS', 'stable_agent_id': rid, 'host': host, 'native_effect_replay': False,
                         'real_pi_metadata_only': self.args.real_pi_metadata,
                         'agents_extension': self.args.agents_extension})

    def cleanup(self):
        errors = []
        def attempt(stage, action):
            # Like upgrade teardown, finish all independent stages even if a
            # prior stop/reap raises (including interruption). Never hide failure.
            try:
                return action()
            except BaseException as error:
                errors.append({'stage': stage, 'error': repr(error)})
                return None

        attempt('UI stop', self.stop_ui)
        attempt('serve stop', self.stop)
        # Preserve the original private process identity guard: an absent backend
        # must not be auto-started by a cleanup status/terminal command.
        if attempt('private backend identity', lambda: live(self.hc_process)):
            def terminals():
                for terminal in self.hc('ls', '--all')['terminals']:
                    if terminal['state'] == 'live':
                        attempt('terminal kill', lambda t=terminal: self.hc('kill', t['address']))
                    attempt('terminal removal', lambda t=terminal: self.hc('rm', t['address']))
            attempt('terminal cleanup', terminals)
            def empty():
                assert not self.hc('ls', '--all')['terminals'], 'private terminals remain'
            attempt('terminal verification', empty)
            attempt('private backend stop', lambda: self.hc('server', 'stop'))
            attempt('private backend exit', lambda: self.wait(
                lambda: not live(self.hc_process), 'private hc exit', timeout=4))
        # If the first forced reap timed out, backend teardown still ran and the
        # owned Popen gets one final bounded reap, never a replayed native effect.
        if self.core is not None:
            attempt('serve final reap', lambda: self.core.wait(timeout=3))
        attempt('owned children exit', lambda: self.wait(
            lambda: all(not live(p) for p in self.tracked if p), 'owned children exit', timeout=5))
        def socket_gone():
            assert not Path(self.env['HC_SOCKET']).exists(), 'private HC socket still exists after stop'
        attempt('socket verification', socket_gone)
        self.log.append({'cleanup': 'FAIL' if errors else 'PASS', 'tracked': self.tracked,
                         'hc': self.hc_process, **({'errors': errors} if errors else {})})
        if errors:
            raise RuntimeError('private cleanup failed: ' + json.dumps(errors))


def main():
    if sys.platform != "linux":
        required = '--account-auto-cutover' in sys.argv
        print(('FAIL required AUTO cutover' if required else 'SKIP pi_provider_e2e')+
              ': requires Linux /proc and namespace/process probes')
        raise SystemExit(1 if required else 77)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--vqro', type=Path, default=Path(os.environ.get('CARGO_TARGET_DIR') or REPO / 'target') / 'debug/vqro')
    parser.add_argument('--hc', type=Path, default=Path(shutil.which('herdr-core') or 'herdr-core').resolve())
    parser.add_argument('--real-pi-metadata', action='store_true')
    parser.add_argument('--account-auto-cutover', action='store_true', help='full-only real bridge/core AUTO account continuation, no model or owner restart click')
    parser.add_argument('--account-auto-unknown-queue', action='store_true', help='AUTO variant: ordinary send leaves native queue unknown after error until one read-only get_state')
    parser.add_argument('--rust-bridge', action='store_true', help='test the actual default Rust launcher/v0 profile, not the explicit legacy Python profile')
    parser.add_argument('--agents-extension', action='store_true', help='drive agents extension commands with fake Pi')
    parser.add_argument('--agents-ui', action='store_true', help='also drive a real TUI in private tmux with fake Pi')
    parser.add_argument('--with-coordination', action='store_true', help='with --agents-ui --rust-bridge, verify real request routing and the recorded native session')
    parser.add_argument('--probe-terminal-invoke', action='store_true', help='assert declared stream-only input rejects an unsupported effect')
    parser.add_argument('--large-workspace', action='store_true', help='exercise startup and resume with a workspace snapshot above the provider record cap')
    parser.add_argument('--bridge-program', type=Path, help='private staged bridge implementation for deterministic old/new regression checks (agents extension only)')
    parser.add_argument('--scratch-parent', type=Path, default=REPO / '.run')
    parser.add_argument('--isolated-root', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--parent-net', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.account_auto_unknown_queue and not args.account_auto_cutover:
        parser.error('--account-auto-unknown-queue requires --account-auto-cutover')
    if args.account_auto_cutover:
        if args.real_pi_metadata or args.agents_ui or args.with_coordination or args.bridge_program:
            parser.error('--account-auto-cutover uses its own model-free native fixture and real Rust bridge')
        args.rust_bridge = args.agents_extension = True
        for program in (args.vqro,args.hc,args.vqro.parent/'vqro-bridge-pi'):
            if not program.is_file() or not os.access(program,os.X_OK):
                parser.error('required AUTO cutover prerequisite is absent/not executable: '+str(program))
    if args.agents_ui:
        args.agents_extension = True
    if args.with_coordination and not (args.agents_ui and args.rust_bridge):
        parser.error('--with-coordination requires --agents-ui --rust-bridge')
    if not args.isolated_root:
        if not args.run:
            parser.error('requires --run; never part of ordinary unit discovery')
        assert args.vqro.is_absolute() and args.hc.is_absolute()
        args.scratch_parent.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix='ep-', dir=args.scratch_parent))
        (root/'.private-e2e').touch()
        (root/'home').mkdir()
        command = ['/usr/bin/unshare', '-Urnpmf', '--kill-child=KILL', '--mount-proc',
                   python(), str(Path(__file__).resolve()), '--run',
                   '--vqro', str(args.vqro), '--hc', str(args.hc), '--isolated-root', str(root),
                   '--parent-net', os.readlink('/proc/self/ns/net')]
        if args.real_pi_metadata:
            command.append('--real-pi-metadata')
        if args.account_auto_cutover:
            command.append('--account-auto-cutover')
        if args.account_auto_unknown_queue:
            command.append('--account-auto-unknown-queue')
        if args.rust_bridge:
            command.append('--rust-bridge')
        if args.probe_terminal_invoke:
            command.append('--probe-terminal-invoke')
        if args.agents_extension:
            command.append('--agents-extension')
        if args.agents_ui:
            command.append('--agents-ui')
        if args.with_coordination:
            command.append('--with-coordination')
        if args.large_workspace:
            command.append('--large-workspace')
        if args.bridge_program:
            assert args.agents_extension and args.bridge_program.is_absolute()
            command.extend(['--bridge-program', str(args.bridge_program)])
        result = subprocess.run(command, cwd=root, env={'HOME': str(root/'home'), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8',
                                                           'PI_TEST_PACKAGE': str(PACKAGE.resolve())})
        print(json.dumps({'code': result.returncode, 'receipt': str(root/'receipt.json')}), flush=True)
        raise SystemExit(result.returncode)
    assert (args.isolated_root/'.private-e2e').is_file()
    assert args.parent_net != os.readlink('/proc/self/ns/net')
    assert not any(k.startswith('HERDR_') for k in os.environ)
    if args.account_auto_cutover:
        from pi_account_cutover_e2e import AccountAuto
        test = AccountAuto(args)
    else:
        test = E2E(args)
    failed = False
    try:
        test.run()
    except BaseException:
        failed = True
        test.log.append({'failure': traceback.format_exc()})
        traceback.print_exc()
    finally:
        try:
            test.cleanup()
        except BaseException:
            failed = True
            test.log.append({'cleanup_failure': traceback.format_exc()})
            traceback.print_exc()
        (test.root/'receipt.json').write_text(json.dumps({'environment': test.env,
            'network_namespace': os.readlink('/proc/self/ns/net'), 'log': test.log}, indent=2)+'\n')
    raise SystemExit(1 if failed else 0)


if __name__ == '__main__':
    main()
