#!/usr/bin/env python3
"""Upgrade a live-shaped private install through the *real* Unix installer.

Full gate only. VQRO_UPGRADE_BASE must identify the previously installed commit;
no live installation is read. --candidate is for historical RED/GREEN proofs.
One reusable Cargo target builds base then candidate (run this gate step alone).
Both clients and their existing dependencies are required, not silently skipped.
Only small receipts/logs survive; every fixture process and private install is removed.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

from e2e_barriers import identity, owned_processes
from harness_evidence import Trace
from python_interpreter import python

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'extensions'))
from vqro_testing import SandboxClient
from agent_restore import managed_restart_state

FIXTURE = json.loads((REPO / 'tests/fixtures/upgrade_workspace.json').read_text())
COLLECTIONS_MIGRATION = 'doc/collections/default-collapsed-migration'
COLLECTIONS_PLAN = 'doc/collections/default-collapsed-plan'
COLLECTIONS_MIGRATION_NOTE = 'collections: collapse children by default (undo restores)'


HC_HOLDER_SUFFIX = len('.holder.') + 8 + len('.sock')  # herdr-core per-session holder socket


def clean_environment(root, target, tools):
    """Construct, never filter, the environment; no HERDR_*, credentials or live endpoints."""
    home = Path.home()
    env = {'HOME': str(root / 'home'), 'PATH': os.pathsep.join([
        str(root / 'home/.local/bin'), str(Path(python()).parent),
        str(Path(tools['cargo']).parent), '/usr/bin', '/bin']),
        'SHELL': '/bin/sh', 'TERM': 'xterm-256color', 'LANG': 'C.UTF-8',
        'XDG_CONFIG_HOME': str(root / 'config'), 'XDG_STATE_HOME': str(root / 'xstate'),
        'XDG_RUNTIME_DIR': str(root / 'run'), 'XDG_CACHE_HOME': str(root / 'cache'),
        'HC_SOCKET': str(root / 'h'), 'HC_SESSION': 'upgrade-private',
        'VQRO_SOCKET': str(root / 'p'), 'VQRO_STATE_DIR': str(root / 'state'),
        'VQRO_HERDR': json.dumps([tools['hc'], 'connect']),
        'CARGO_TARGET_DIR': str(target), 'CARGO_NET_OFFLINE': 'true',
        'CARGO_HOME': os.environ.get('CARGO_HOME', str(home / '.cargo')),
        'RUSTUP_HOME': os.environ.get('RUSTUP_HOME', str(home / '.rustup')),
        'VQRO_PYTHON': python(), 'PYTHONDONTWRITEBYTECODE': '1',
        'ZIG': tools['zig'],
        'LIBGHOSTTY_VT_ZIG_PKG_DIR': os.environ.get('LIBGHOSTTY_VT_ZIG_PKG_DIR', str(home / '.cache/vqro/zig-pkg')),
        'VQRO_LIBGHOSTTY_CACHE': os.environ.get('VQRO_LIBGHOSTTY_CACHE', str(home / '.cache/vqro/libghostty-vt'))}
    assert not any(key.startswith('HERDR_') for key in env)
    # herdr-core derives a holder socket next to HC_SOCKET ("<HC_SOCKET>.holder.<8 hex>.sock", 21 more
    # bytes) and refuses past the platform limit, which the provider only reports as an EOF. Refuse here,
    # before any checkout, build or install, keeping the 103-byte macOS margin.
    limits = {'VQRO_SOCKET': len(os.fsencode(env['VQRO_SOCKET'])),
              'HC_SOCKET holder': len(os.fsencode(env['HC_SOCKET'])) + HC_HOLDER_SUFFIX}
    long = {name: size for name, size in limits.items() if size >= 103}
    if long:
        raise SystemExit(f'upgrade scratch root {root} is too long for its sockets ({long}; limit 102 bytes): '
                         'set VQRO_UPGRADE_SCRATCH to a shorter directory')
    return env


def rpc(endpoint, method, params=None, *, trace=None, context=None, deadline=None):
    with socket.socket(socket.AF_UNIX) as sock:
        def remaining():
            left = 25 if deadline is None else min(25, deadline - time.monotonic())
            if left <= 0:
                raise TimeoutError('fixture deadline before RPC dispatch')
            return left
        sock.settimeout(remaining())
        sock.connect(str(endpoint))
        with sock.makefile('rwb', buffering=0) as wire:
            for ident, (name, args) in enumerate([
                ('hello', {'client': 'upgrade-fixture', 'identity': {'kind': 'owner'}}),
                (method, params or {})]):
                token = trace.sent(name, ident, str(id(sock)), context or {}) if trace else None
                try:
                    sock.settimeout(remaining())
                    sock.sendall((json.dumps({'jsonrpc': '2.0', 'id': ident, 'method': name, 'params': args}) + '\n').encode())
                    while True:
                        sock.settimeout(remaining())
                        line = wire.readline()
                        if not line:
                            raise ConnectionError(f'{name}: core closed connection')
                        reply = json.loads(line)
                        if reply.get('id') == ident:
                            break
                except (OSError, ValueError) as error:
                    if trace: trace.failed(token, error)
                    raise
                if trace:
                    trace.received(ident, str(id(sock)), 'error' in reply)
                    if name == 'command.invoke' and args.get('name') in ('pi.new', 'agents.finish_launch') and 'result' in reply:
                        trace.launch_result(ident, str(id(sock)), reply['result'])
                if 'error' in reply:
                    if trace and (reply['error'].get('data') or {}).get('outcome') == 'indeterminate':
                        trace.failed(token, RuntimeError('indeterminate RPC outcome'))
                    raise RuntimeError(f'{name}: {reply["error"]}')
            return reply['result']


def wait(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            value = predicate()
            if value:
                return value
        except (OSError, RuntimeError) as error:
            last = error
        time.sleep(.08)
    raise AssertionError(f'fact did not settle within {timeout}s; last error: {last}')


def scratch_root():
    root = Path(os.environ.get('VQRO_UPGRADE_SCRATCH') or REPO / '.run').resolve()
    root.mkdir(parents=True, exist_ok=True)
    assert shutil.disk_usage(root).free >= 30 * 1024**3, 'less than 30 GiB free; refusing upgrade release builds'
    return root


def settings_preserved(current, original):
    """Additive profile adoption is allowed; changing a user's existing values is not."""
    if not all(current.get(key) == value for key, value in original.items()):
        return False
    profile = current.get('values')
    return not isinstance(profile, dict) or all(profile.get(axis) == value
        for axis, value in original.get('view', {}).items() if axis in ('tools', 'thinking'))


def workspace_layout(spec, agents, terminals):
    """The normalized relay-102 ordinary upgrade shape; no Stack conversions."""
    tabs = [{'title': f'Agent {i:02}', 'node': {'view': 'agents-' + agents[i]}} for i in spec['agents']]
    node = {'tabs': tabs, 'active': 0}
    if spec['split']:
        node = {'split': 'h', 'children': [tabs[0]['node'], {'tabs': tabs[1:], 'active': 0}], 'sizes': [1, 1]}
    return {'split': 'h', 'sizes': [{'cells': FIXTURE['sidebar_cells']}, 1], 'children': [
        {'view': 'upgrade-sidebar'}, {'tabs': [
            {'title': 'Shell', 'node': {'view': terminals[0]}},
            {'title': 'Agents', 'node': node},
            {'title': 'Build', 'node': {'view': terminals[1]}}], 'active': 1}]}


def collections_migration_reset_ops(entries):
    """Private legacy fixture only: reset both documents in the same seed transaction."""
    return [{'op': 'delete', 'key': key, 'expect': entries[key]['version']}
            for key in (COLLECTIONS_MIGRATION, COLLECTIONS_PLAN) if key in entries]


def collapsed_stack_defaults(root):
    """Independent expected upgrade delta: only recognized Stack children gain expanded:false."""
    result = copy.deepcopy(root)
    def visit(node):
        if not isinstance(node, dict):
            return
        if node.get('presentation') == 'stack':
            for child in node.get('tabs', []):
                child['expanded'] = False
        for child in node.get('children', []):
            visit(child)
        for child in node.get('tabs', []):
            visit(child.get('node'))
    visit(result)
    return result


def agent_beside_collection_layout(spec, agents):
    return {'split': 'h', 'sizes': [{'cells': spec['agent_cells']}, 1], 'children': [
        {'view': 'agents-' + agents[spec['agent']]},
        {'presentation': 'stack', 'id': 'upgrade-helpers', 'title': 'Phase 2 agents',
         'tabs': [{'id': f'helper-{index}', 'title': f'Agent {index:02}',
                   'expanded': index in spec.get('migration_expanded_children', []),
                   'size': {'cells': spec.get('body_rows', 14)}, 'min_rows': spec.get('min_rows', 6),
                   'node': {'view': 'agents-' + agents[index]}} for index in spec['children']]}]}


def ordinary_agent_context(snapshot, view):
    """Identify the fixture's ordinary occurrence, not a resource-only Stack picker."""
    def paths(node, path):
        if not isinstance(node, dict):
            return
        if node.get('view') == view:
            yield path
        for index, child in enumerate(node.get('children', [])):
            yield from paths(child, path + [index])
        for index, tab in enumerate(node.get('tabs', [])):
            yield from paths(tab.get('node'), path + [index])
    found = []
    for spec in FIXTURE['layouts']:
        entry = snapshot.get('entries', {}).get('layout/' + spec['name'])
        if not entry:
            continue
        for path in paths(entry['value'], []):
            found.append({'layout': spec['name'], 'layout_version': entry['version'],
                          'path': path, 'view': view})
    assert len(found) == 1, f'expected one explicit legacy ordinary occurrence for {view}: {found}'
    return found[0]


def client_matrix(kind, mode):
    """Keep legacy ordering; D31 limits only the default OpenTUI branch."""
    if mode not in ('smoke', 'full'):
        raise ValueError('OpenTUI matrix must be smoke or full')
    sizes = ((160, 45), (120, 35))
    workspaces = [(key, spec, spec['agents']) for key, spec in zip(('e', 's'), FIXTURE['layouts'])]
    if kind == 'opentui' and mode == 'smoke':
        sizes = sizes[:1]
        workspaces = [(key, spec, indices[:1]) for key, spec, indices in workspaces[:1]]
    return {'sizes': sizes, 'workspaces': workspaces,
            'check_prefix': f'opentui {mode}' if kind == 'opentui' else kind}


def ansi_label_foregrounds(capture, label, row=None):
    """Read emitted SGR per label cell; optional row disambiguates without losing preceding SGR state."""
    foreground = ('default',)
    intensity = set()
    text, colours = [], []
    for part in re.split(r'(\x1b\[[0-9;]*m)', capture):
        if re.fullmatch(r'\x1b\[[0-9;]*m', part):
            codes = [int(value or '0') for value in part[2:-1].split(';')]
            index = 0
            while index < len(codes):
                code = codes[index]
                if code == 0:
                    foreground = ('default',)
                    intensity.clear()
                elif code == 39:
                    foreground = ('default',)
                elif code in (1, 2):
                    intensity.add(code)
                elif code == 22:
                    intensity.clear()
                elif 30 <= code <= 37 or 90 <= code <= 97:
                    foreground = ('ansi', code)
                elif code in (38, 48, 58):
                    if index + 1 >= len(codes):
                        raise AssertionError('incomplete captured SGR colour')
                    mode = codes[index + 1]
                    size = 1 if mode == 5 else 3 if mode == 2 else None
                    if size is None or index + 2 + size > len(codes):
                        raise AssertionError('unsupported/incomplete captured SGR colour')
                    if code == 38:
                        foreground = (mode, *codes[index + 2:index + 2 + size])
                    index += 1 + size
                index += 1
        else:
            if '\x1b' in part:
                raise AssertionError('unexpected non-SGR escape in tmux capture')
            text.extend(part)
            colours.extend([(foreground, tuple(sorted(intensity)))] * len(part))
    plain = ''.join(text)
    matches = [match.start() for match in re.finditer(re.escape(label), plain)
               if row is None or plain.count('\n', 0, match.start()) == row]
    if len(matches) != 1:
        raise AssertionError(f'expected one {label!r} label in captured frame/row {row}')
    start = matches[0]
    return colours[start:start + len(label)]


class Upgrade:
    def __init__(self, args, root, evidence, tools):
        self.args, self.root, self.evidence, self.tools = args, root, evidence, tools
        self.env = clean_environment(root, args.target, tools)
        self.rows, self.checkouts, self.children, self.installs = [], [], [], []
        self.history_evidence = []
        self.started = time.monotonic()
        self.deadline = self.started + 1800  # whole fixture, never an unbounded readiness loop
        self.trace, self.step = Trace(), {'case': 'startup', 'loop_index': None}
        self.bin = root / 'home/.local/bin'
        self.installed = root / 'home/.local/share/vqro/extensions'
        self.harness = [tools['tmux'], '-S', str(root / 't'), '-f', '/dev/null']

    def check(self, name, condition, detail=''):
        row = {'name': name, 'status': 'PASS' if condition else 'FAIL', 'detail': str(detail) if not condition else ''}
        self.rows.append(row)
        print(row['status'], name, row['detail'], flush=True)
        self.receipt()
        return bool(condition)

    def receipt(self):
        result = {'base': self.args.base, 'candidate': self.args.candidate or 'working-checkout',
                  'mode': 'collections-rewrite-only' if getattr(self.args, 'collections_rewrite_only', False) else 'full',
                  'opentui_matrix': getattr(self.args, 'opentui_matrix', 'smoke'),
                  'harness_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  'installs': self.installs, 'checks': self.rows, 'history_evidence': self.history_evidence,
                  'health_timings': getattr(self, 'health_timings', []),
                  'seconds': round(time.monotonic() - self.started, 3)}
        self.args.receipt.write_text(json.dumps(result, indent=2) + '\n')

    def call(self, method, params=None, *, deadline=None):
        limit = getattr(self, 'deadline', None)
        if deadline is not None:
            limit = deadline if limit is None else min(limit, deadline)
        if getattr(self, 'stopping', False):
            limit = None  # cleanup has its own bounded waits, even after fixture expiry
        return rpc(self.env['VQRO_SOCKET'], method, params, trace=getattr(self, 'trace', None),
                   context=getattr(self, 'step', None), deadline=limit)

    def launch_agent(self, runtime):
        deadline = min(self.deadline, time.monotonic() + 40)
        def invoke(name, args):
            budget = min(20000, int((deadline - time.monotonic()) * 1000) - 250)
            assert budget > 0, 'launch fixture deadline exhausted; never replay'
            return self.call('command.invoke', {'name': name, 'args': args, 'deadline_ms': budget}, deadline=deadline)
        def identified(reply):
            return all(isinstance(reply.get(key), str) and reply[key] for key in ('host', 'agent'))
        def observed_partial(reply):
            return reply.get('state') == 'partial' and reply.get('outcome') == 'observed' and identified(reply)
        reply = invoke('pi.new', {'runtime': runtime, 'cwd': str(self.root)})
        if reply.get('state') == 'partial':
            # Historical BASEs can identify an agent despite incomplete setup.
            # Seed it as before; the later composer barrier observes readiness.
            assert observed_partial(reply), f'launch agent unidentified/indeterminate; never replay: {reply}'
            return reply
        if reply.get('ready') is not True:
            assert reply.get('ready') is False and reply.get('state') == 'starting' and reply.get('outcome') == 'observed', f'launch partial/indeterminate; never finish or replay: {reply}'
            host = reply.get('host')
            finish = reply.get('finish_launch') or {}
            args = finish.get('args') or {}
            assert isinstance(host, str) and finish.get('command') == 'agents.finish_launch' and args.get('host') == host, 'launch completion address missing'
            assert set(args) <= {'host', 'launcher'}, 'unexpected launch completion arguments'
            pinned = None
            def registered():
                nonlocal pinned
                hosts = self.call('resource.list', {'id': host}, deadline=deadline)['resources']
                assert len(hosts) == 1, 'launch host disappeared; never finish'
                current = hosts[0]
                assert current.get('kind') == 'terminal' and current.get('available') and current.get('state') == 'live', 'launch host ended/unavailable'
                identity = tuple(current.get(key) for key in ('id', 'provider', 'instance', 'backend_ref', 'incarnation'))
                if pinned is None: pinned = identity
                assert identity == pinned, 'launch host identity changed; never finish'
                rows = self.call('resource.list', {'host': host}, deadline=deadline)['resources']
                agents = [row for row in rows if row.get('kind') == 'agent' and row.get('host') == host and row.get('available')]
                assert len(agents) <= 1, 'ambiguous launched agent'
                return agents[0] if agents else None
            observed = wait(registered, max(0, deadline - time.monotonic()))
            reply = invoke('agents.finish_launch', args)  # once, original owner; never spawn
            assert reply.get('host') == host and reply.get('agent') == observed['id'], 'finished agent identity differs'
        assert identified(reply) and (reply.get('ready') is True or observed_partial(reply)) and reply.get('outcome') != 'indeterminate' and reply.get('state') != 'indeterminate', f'launch agent unidentified/indeterminate; never replay: {reply}'
        return reply

    def snapshot(self):
        return self.call('workspace.snapshot')

    def apply(self, ops):
        return self.call('workspace.apply', {'note': 'Private upgraded-workspace fixture', 'ops': ops})

    def checkout(self, revision, name):
        # A private clone sharing REPO's object store (read-only alternates), never `git worktree`
        # on the shared repository: a killed worktree add/remove left ~/Projects/vqro/.git/index.lock
        # behind and blocked merges. Every lock this can leave lives inside the private root.
        path = self.root / name
        self.checkouts.append(path)
        subprocess.run(['git', 'clone', '--shared', '--no-checkout', '--quiet', str(REPO), str(path)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=45)
        subprocess.run(['git', '-C', str(path), 'checkout', '--quiet', '--detach', revision],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=45)
        return path

    def install(self, checkout, phase):
        log_path = self.evidence / (phase + '-install.log')
        started = time.monotonic()
        with log_path.open('wb') as log:
            # Cargo's timestamp fingerprints can reuse the base executable when another
            # checkout predates that build. Drop only this package's release artifacts:
            # dependencies stay warm, and the actual installer must compile its own source.
            subprocess.run(['cargo', 'clean', '--release', '--package', 'vqro'], cwd=checkout,
                           env=self.env, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=30)
            # Exactly dev-install's full install route; no test-specific copy or mocked installer.
            process = subprocess.Popen(['/bin/sh', str(checkout / 'scripts/dev-install.sh')],
                                       env=self.env, cwd=checkout, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            self.children.append(process)
            try:
                rc = process.wait(timeout=540)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=15)
                rc = 124
        print(f'{phase} installer: exit={rc}, seconds={time.monotonic()-started:.1f}, log={log_path}', flush=True)
        # Preserve warnings from both historical release builds; never downgrade a warning to PASS.
        build_log = log_path.read_text(errors='replace')
        self.check(phase + ': release build has zero warnings',
                   not re.search(r'^warning(?:\[|:)', build_log, re.M), str(log_path))
        self.check(phase + ': release package compiled from the requested checkout',
                   bool(re.search(r'Compiling vqro .*\(' + re.escape(str(checkout)) + r'\)', build_log)), str(log_path))
        binaries = {}
        for name in ('vqro', 'vqro-bridge-pi'):
            if (self.bin / name).is_file():
                binaries[name] = hashlib.sha256((self.bin / name).read_bytes()).hexdigest()
        pin = subprocess.check_output(['git', '-C', str(checkout), 'rev-parse', 'HEAD'], text=True).strip()
        self.installs.append({'phase': phase, 'source_pin': pin, 'installed_sha256': binaries,
                              'seconds': round(time.monotonic() - started, 3), 'exit': rc})
        self.receipt()
        return rc

    def capture_health_failure(self, phase, agents, snapshot):
        # Read-only, best effort, one bounded window; never replay a restore effect.
        deadline = time.monotonic() + 5
        attempts, decisions = {}, {}
        resources = {row['id']: row for row in (snapshot.get('resources') or [])
                     if isinstance(row, dict) and isinstance(row.get('id'), str)}
        inventory = {'resources': resources, 'providers': snapshot.get('providers') or {}}
        for rid in agents[:32]:
            view = 'agents-' + rid
            attempts[rid] = {}
            saved = snapshot.get('entries', {}).get('doc/agent-restore/views/' + view) or {}
            record = saved.get('value') if isinstance(saved, dict) else None
            if isinstance(record, dict) and isinstance(record.get('resource'), str):
                try:
                    decisions[rid] = managed_restart_state(record, inventory)
                except (TypeError, ValueError, AttributeError):
                    decisions[rid] = 'invalid_snapshot'  # diagnostic only, never native admission
            for name, key in (('attempt', view), ('handback', 'handback/' + view)):
                try:
                    if time.monotonic() >= deadline:
                        raise TimeoutError('diagnostic window exhausted')
                    attempts[rid][name] = self.call('operational.get', {
                        'domain': 'agent-restore', 'key': 'operational/agent-restore/' + key}, deadline=deadline)
                except Exception as error:
                    attempts[rid][name] = {'capture_error': type(error).__name__}
        try:
            if time.monotonic() >= deadline:
                raise TimeoutError('diagnostic window exhausted')
            plan = self.call('operational.get', {'domain': 'agent-restore',
                'key': 'operational/agent-restore/pass'}, deadline=deadline)
        except Exception as error:
            plan = {'capture_error': type(error).__name__}
        self.trace.health_failure(phase, snapshot, agents, attempts, plan=plan, decisions=decisions)

    def startup_identity(self, rid):
        # A distinguishing rendered prefix of the published identity line ("Pi · <model> · <cwd>"):
        # runtime plus the next segment, so neither the pane title ("Pi rN · <cwd>") nor a model
        # shown elsewhere satisfies it. Short enough for the narrowest split pane in the matrix.
        # Fail closed (None) when the line has no second segment to distinguish it.
        row = next((row for row in self.snapshot().get('live', {}).get('agents-' + rid, {}).get('items', [])
                    if row.get('id') == 'startup:identity'), None)
        text = row.get('text') if isinstance(row, dict) else None
        parts = text.split(' · ') if isinstance(text, str) else []
        return ' · '.join(parts[:2])[:28].rstrip() if len(parts) >= 2 else None

    def startup_blocks(self, phase):
        # relay-109: every agent pane shows its start-up block (identity line) after the upgrade,
        # including adaptive/Stack panes; hidden start-up rows were a released regression.
        # Scope: the published panel of every upgraded agent. clients() checks the rendering in both
        # clients; a fresh post-upgrade launch is covered by ui-owner's native startup check.
        agents = list(getattr(self, 'agents', []))
        def missing():
            live = self.snapshot().get('live', {})
            return [rid for rid in agents if not any(
                    row.get('id') == 'startup:identity' and 'adaptive_panel@1' not in (row.get('requires_absent') or [])
                    for row in live.get('agents-' + rid, {}).get('items', []))]
        try:
            wait(lambda: not missing(), 15)
        except AssertionError:
            pass
        absent = missing()
        return self.check(phase + ': every agent pane shows its start-up block', bool(agents) and not absent,
                          json.dumps({'agents': len(agents), 'startup_block_missing': absent}))

    def health(self, phase):
        observed = {}
        started = time.monotonic()
        timing = {'phase': phase, 'first_reported_backend_synced_s': None,
                  'first_originals_available_s': None, 'first_composers_s': None}
        def missing_panels():
            agents = getattr(self, 'agents', [])
            if not agents:
                return []
            nonlocal observed
            observed = self.snapshot()
            live = observed.get('live', {})
            missing = [rid for rid in agents if not any(row.get('type') == 'composer'
                       for row in live.get('agents-' + rid, {}).get('items', []))]
            elapsed = round(time.monotonic() - started, 3)
            backends = [row for row in observed.get('providers', {}).values() if row.get('role') == 'backend']
            resources = {row['id']: row for row in observed.get('resources', [])}
            if timing['first_reported_backend_synced_s'] is None and backends and all(
                    row.get('connected') is True and row.get('synced') is True for row in backends):
                timing['first_reported_backend_synced_s'] = elapsed
            if timing['first_originals_available_s'] is None and all(
                    resources.get(rid, {}).get('available') is True and not resources.get(rid, {}).get('stale')
                    for rid in agents):
                timing['first_originals_available_s'] = elapsed
            if timing['first_composers_s'] is None and not missing:
                timing['first_composers_s'] = elapsed
            return missing
        def running():
            rows = self.call('extension.list')['extensions']
            # Spawned is not initialized: the old fallback crash happens after command
            # registration. Observe actual production publications before calling it healthy.
            return rows if all(not row.get('enabled', True) or row.get('running') for row in rows.values()) and not missing_panels() else None
        try:
            rows = wait(running, 25)
        except AssertionError:
            rows = self.call('extension.list')['extensions']
        bad = {name: row for name, row in rows.items() if
               (row.get('enabled', True) and not row.get('running')) or
               row.get('crashes_total', row.get('crashes', 0)) or row.get('failure') or row.get('manifest_error')}
        missing = missing_panels()
        result = self.check(phase + ': every enabled declared extension running, zero crashes', not bad and not missing,
                            json.dumps({'extensions': bad, 'agent_panels_missing': missing}))
        timing.update(seconds=round(time.monotonic() - started, 3), missing_composers=missing[:32], healthy=result)
        self.health_timings = [*getattr(self, 'health_timings', [])[-7:], timing]
        if not result:
            self.capture_health_failure(phase, missing or getattr(self, 'agents', []), observed)
        return result

    def seed(self):
        wait(lambda: all(any(c.get('name') == name and c.get('available') for c in self.call('command.list')['commands'])
                         for name in ('pi.new', 'tabs.open', 'agents.show')), 30)
        # Suppress only the default initial shell; keep all bundled extension declarations intact.
        settings = {'open_shell_when_empty': False}
        self.apply([{'op': 'set', 'key': 'doc/settings/workspaces', 'value': settings}])
        history = [{'role': 'assistant', 'content': [{'type': 'text', 'text': '\n'.join(
            f'Synthetic retained upgrade conversation line {i:03}' for i in range(FIXTURE['history_lines']))}],
                    'timestamp': 1700000000000}]
        (self.root / 'history.json').write_text(json.dumps(history))
        events = []
        thought = {'role': 'assistant', 'content': [{'type': 'thinking', 'thinking': 'Upgrade retained reasoning'}],
                   'timestamp': 1700000000100}
        events += [{'type': kind, 'message': thought} for kind in ('message_start', 'message_end')]
        for index in range(24):
            events.append({'type': 'tool_execution_start', 'toolCallId': 'upgrade-tool-' + str(index),
                           'toolName': 'read', 'args': {'path': 'upgrade-file-' + str(index)}})
            events.append({'type': 'tool_execution_end', 'toolCallId': 'upgrade-tool-' + str(index),
                           'toolName': 'read', 'result': {'content': [{'type': 'text', 'text': 'output ' + 'x' * 4000}]},
                           'isError': False})
        final = {'role': 'assistant', 'content': [{'type': 'text', 'text': 'UPGRADE FINAL REPLY'}],
                 'timestamp': 1700000000200}
        events += [{'type': kind, 'message': final} for kind in ('message_start', 'message_end')]
        (self.root / 'history-events.json').write_text(json.dumps(events))
        shutil.copyfile(REPO / 'tests/fixtures/fake_pi.py', self.root / 'fake_pi.py')
        runtimes = []
        self.view_event_pipes = []
        for i in range(FIXTURE['agents']):
            gate = self.root / f'view-events-{i}'
            os.mkfifo(gate, 0o600)
            self.view_event_pipes.append(gate)
            runtimes.append({'name': f'upgrade-{i}', 'argv': [python(), str(self.root / 'fake_pi.py'),
                '--bridge-e2e', '--session-id-prefix', f'upgrade-agent-{i:02}',
                '--history-file', str(self.root / 'history.json'),
                '--trace-file', str(self.root / f'pi-{i}.jsonl'),
                '--history-events-file', str(self.root / 'history-events.json'),
                '--history-events-pipe', str(gate)],
                'bridge_env': {'PATH': self.env['PATH']}})
        self.apply([{'op': 'set', 'key': 'doc/settings/pi', 'value': {'runtimes': runtimes}}])
        self.agents = []
        for i in range(FIXTURE['agents']):
            self.step.update(case='seed', loop_index=i)
            reply = self.launch_agent(f'upgrade-{i}')
            rid = reply.get('agent')
            assert rid, f'base Pi fixture launch {i} did not identify its agent: {reply}'
            self.agents.append(rid)
        wait(lambda: all(any(row.get('type') == 'composer' for row in
                    self.snapshot().get('live', {}).get('agents-' + rid, {}).get('items', [])) for rid in self.agents), 40)
        # Real shells, owned by the private backend. Their existence exercises mixed persisted layouts.
        self.terminals = []
        for _ in range(3):
            reply = self.call('command.invoke', {'name': 'tabs.open', 'args': {'argv': ['/bin/sh'], 'cwd': str(self.root)}})
            self.terminals.append(reply['client']['focus']['view'])
        snap = self.snapshot()
        disabled = copy.deepcopy(snap['entries']['extension/icons']['value'])
        disabled.update(enabled=False, upgrade_user_choice='keep disabled')
        self.layouts = {spec['name']: workspace_layout(spec, self.agents, self.terminals) for spec in FIXTURE['layouts']}
        beside = FIXTURE['agent_beside_collection']
        self.layouts[beside['name']] = agent_beside_collection_layout(beside, self.agents)
        self.settings = {'view': {'tools': 'summary', 'thinking': 'summary'}}
        # Both preference eras and an ambiguous adoption-shaped conflict. The
        # last is intentionally not forged into core-derived extension adoption proof.
        self.pane_settings = {
            self.agents[0]: {'tools': 'summary', 'thinking': 'summary'},
            self.agents[1]: {'values': {'tools': 'summary', 'thinking': 'summary'}},
            self.agents[2]: {'tools': 'summary', 'thinking': 'summary',
                             'values': {'tools': 'summary', 'thinking': 'hide'}},
        }
        ops = [{'op': 'set', 'key': 'extension/icons', 'value': disabled},
               {'op': 'set', 'key': 'doc/settings/agents', 'value': self.settings},
               {'op': 'set', 'key': 'view/upgrade-sidebar', 'value': {'kind': 'panel', 'items': [{'text': 'Upgrade fixture'}]}},
               # Reuse the real paused-pane crash shape (tests/agent_panel_fallback.py).
               {'op': 'set', 'key': 'view/agents-upgrade-paused', 'value': {'kind': 'panel', 'owner': 'agents',
                    'resource': 'upgrade-old-resource', 'agent_binding': True, 'publication_paused': True,
                    'items': [{'type': 'text', 'text': 'Agents extension is not running.'}]}},
               {'op': 'set', 'key': 'menu/agent-restore.unpause.upgrade', 'value': {'where': 'pane',
                    'when': {'view': 'agents-upgrade-paused'}, 'command': 'agent-restore.unpause', 'label': 'Unpause'}},
               {'op': 'set', 'key': 'workspace/active', 'value': {'layout': FIXTURE['layouts'][0]['name']}}]
        ops += [{'op': 'set', 'key': 'doc/agents/view/' + rid, 'value': value}
                for rid, value in self.pane_settings.items()]
        ops += [{'op': 'set', 'key': 'layout/' + name, 'value': value} for name, value in self.layouts.items()]
        ops += [{'op': 'set', 'key': 'doc/upgrade/saved-layouts', 'value': self.layouts}]
        # Every window owns its current layout. Switch by a real client binding, not by
        # rewriting workspace/active and pretending existing windows follow it.
        ops += [{'op': 'set', 'key': 'binding/upgrade.' + str(i), 'value': {
            'key': key, 'priority': 10000, 'label': 'Private upgrade ' + spec['name'],
            'command': 'client.layout', 'args': {'name': spec['name']}}}
            for i, (key, spec) in enumerate(zip(('e', 's'), FIXTURE['layouts']))]
        ops.append({'op': 'set', 'key': 'binding/upgrade.beside', 'value': {
            'key': 'b', 'priority': 10000, 'label': 'Private upgrade beside collection',
            'command': 'client.layout', 'args': {'name': beside['name']}}})
        # Explicit private legacy fixture, including a same-version plan-aware base.
        # Never reset either migration document in production or live data.
        ops += collections_migration_reset_ops(snap['entries'])
        ops.append({'op': 'set', 'key': 'binding/upgrade.collapse-helpers', 'value': {
            'key': 'F7', 'priority': 10000, 'command': 'client.stack',
            'args': {'action': 'collapse_all', 'stack_id': 'upgrade-helpers'}}})
        self.apply(ops)
        seeded = self.snapshot()['entries']
        self.check('base: explicit legacy folding fixture has no migration marker or plan',
                   all(key not in seeded for key in (COLLECTIONS_MIGRATION, COLLECTIONS_PLAN)))
        wait(lambda: all('Synthetic retained upgrade conversation line 099' in json.dumps(
            self.snapshot().get('live', {}).get('agents-' + rid, {})) for rid in self.agents), 30)
        self.check('base: synthetic retained history reaches every production agent panel', True)
        self.base_defaults = copy.deepcopy(self.snapshot()['entries']['doc/vqro/defaults']['value'])
        resources = self.snapshot()['resources']
        traces = [json.loads((self.root / f'pi-{i}.jsonl').read_text().splitlines()[0]) for i in range(FIXTURE['agents'])]
        self.check('base: live-shaped seed has 15 native fake Pi agents, 3 shells, 2 ordinary workspaces',
                   len(self.agents) >= 12 and len(self.layouts) >= 2 and len(self.terminals) == 3 and
                   all(any(row['id'] == rid and row.get('available') for row in resources) for rid in self.agents))
        sessions = {rid: next((row.get('data', {}).get('agent', {}).get('session', {}).get('id')
                              for row in resources if row['id'] == rid), None) for rid in self.agents}
        self.check('base: fake Pi native session ids are distinct',
                   all(isinstance(value, str) and value for value in sessions.values()) and
                   len(set(sessions.values())) == len(self.agents), json.dumps(sessions))
        self.check('base: fake native runtimes inherit no real Herdr or bootstrap credentials',
                   all(trace['herdr_in_child'] is False and trace['bootstrap_in_child'] is False for trace in traces))
        self.check('base: old paused panel and restore menu are persisted',
                   self.snapshot()['entries']['view/agents-upgrade-paused']['value']['publication_paused'])
        self.legacy_collection_renders()

    def capture_public_history(self, phase):
        # Preserve actual native attribution and before/after versions, not the
        # redacted transaction summary in the general cleanup trace.
        history = self.call('workspace.history', {'limit': 500})
        path = self.evidence / (phase + '-public-history.json')
        path.write_text(json.dumps(history, indent=2) + '\n')
        self.history_evidence.append({'phase': phase, 'path': str(path),
                                      'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                                      'transactions': len(history.get('txns', []))})
        self.receipt()

    def defaults(self, candidate):
        def migrated():
            snap = self.snapshot()['entries']
            return (snap.get(COLLECTIONS_MIGRATION, {}).get('value') == {'version': 1} and
                    all(snap.get('layout/' + name, {}).get('value') == collapsed_stack_defaults(root)
                        for name, root in self.layouts.items()))
        wait(migrated, 15)
        self.capture_public_history('installed')
        snap = self.snapshot()['entries']
        expected = json.loads((candidate / 'extensions/defaults.json').read_text())
        observed = snap['doc/vqro/defaults']['value']
        offered = [row['name'] for row in expected['extensions']
                   if row.get('since', 1) > self.base_defaults.get('version', 1)]
        self.check('upgrade: new defaults adopted exactly once', observed['version'] == expected.get('version', 1)
                   and all(observed['installed'].count(name) == 1 and 'extension/' + name in snap for name in offered),
                   {'offered': offered, 'observed': observed})
        self.check('upgrade: user-disabled extension stays disabled',
                   snap['extension/icons']['value'].get('enabled') is False and
                   snap['extension/icons']['value'].get('upgrade_user_choice') == 'keep disabled')
        retained = {'saved': snap['doc/upgrade/saved-layouts']['value'],
                    'settings': snap['doc/settings/agents']['value'],
                    'layouts': {name: snap['layout/' + name]['value'] for name in self.layouts}}
        self.check('upgrade: saved layouts/settings survive with only declared folding-default changes',
                   retained['saved'] == self.layouts and settings_preserved(retained['settings'], self.settings)
                   and retained['layouts'] == {name: collapsed_stack_defaults(root) for name, root in self.layouts.items()},
                   json.dumps(retained))

    def collection_migration_rewrite(self):
        """Real new-code -> new-code replacement at a held marker, using the installer's public write.

        This does not qualify an old marker-only -> new-code bootstrap interruption: legacy
        no-backfill is deliberate. The ordinary full install remains a separate preceding check.
        """
        self.step.update(case='collections-declaration-rewrite', loop_index=None)
        before = self.snapshot()['entries']
        if before.get(COLLECTIONS_PLAN, {}).get('value', {}).get('status') == 'pending':
            wait(lambda: self.snapshot()['entries'].get(COLLECTIONS_PLAN, {}).get('value', {}).get('status') == 'done', 15)
            before = self.snapshot()['entries']
        original_spec = copy.deepcopy(before['extension/collections']['value'])
        argv = original_spec['argv']
        assert len(argv) == 2 and argv[1].endswith('agent_collections.py'), 'unexpected private collections declaration'
        wrapper = self.root / 'collections-marker-barrier.py'
        shutil.copyfile(REPO / 'tests/fixtures/collections_marker_barrier.py', wrapper)
        endpoint = self.root / 'm'
        wrapped = dict(original_spec, argv=[python(), str(wrapper), argv[1], str(endpoint)])
        probe_key = 'layout/upgrade-migration-restart'
        assert probe_key not in before
        probe = {'presentation': 'stack', 'id': 'upgrade-migration-restart-stack', 'title': 'Private migration probe',
                 'tabs': [{'id': 'probe', 'title': 'Probe', 'expanded': True, 'node': {'view': 'upgrade-sidebar'}}]}
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(str(endpoint))
        listener.listen(1)
        listener.settimeout(20)
        connection, pidfd = None, None
        boundary = {'coverage': 'controlled same-code declaration replacement, not legacy bootstrap recovery',
                    'owned_old_exit_observed': False}
        try:
            self.apply([*collections_migration_reset_ops(before),
                        {'op': 'set', 'key': probe_key, 'value': probe, 'expect': 0},
                        {'op': 'set', 'key': 'extension/collections', 'value': wrapped,
                         'expect': before['extension/collections']['version']}])
            connection, _ = listener.accept()
            connection.settimeout(5)
            message = b''
            while b'\n' not in message:
                part = connection.recv(1024 - len(message))
                assert part and len(message) < 1024, 'incomplete marker barrier identity'
                message += part
            held = json.loads(message)
            # PID is NOT a public extension DTO field. Bind this private socket's actual peer,
            # then compare authenticated hello/snapshot generation facts against the current core.
            peer_pid, peer_uid, _ = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            boundary.update(held_process=held, peer_pid=peer_pid, peer_uid=peer_uid)
            assert peer_uid == os.getuid() and peer_pid == held['pid'], 'marker peer process identity differs'
            state = self.call('extension.list')['extensions']['collections']
            assert (state.get('running') and state['generation'] == held['generation'] and
                    state['spec_version'] == held['spec_version'] and
                    held['actor'] == held['principal'] == 'extension:collections'), 'barrier is not current supervised generation'
            assert identity(peer_pid) == held['birth'], 'barrier process identity changed'
            pidfd = os.pidfd_open(peer_pid)
            assert identity(peer_pid) == held['birth'], 'barrier PID reused before rewrite'
            marked_snapshot = self.snapshot()
            marked = marked_snapshot['entries']
            assert held['epoch'] == marked_snapshot['epoch'], 'marker peer belongs to another core'
            assert held['spec_version'] == marked['extension/collections']['version'], 'marker declaration changed'
            assert marked[COLLECTIONS_MIGRATION]['value'] == {'version': 1}
            assert marked[probe_key]['value'] == probe, 'conversion crossed the held marker barrier'
            boundary.update(held_process=held, peer_pid=peer_pid, peer_uid=peer_uid, held_generation=state['generation'],
                            held_marker=marked[COLLECTIONS_MIGRATION]['value'],
                            held_marker_version=marked[COLLECTIONS_MIGRATION]['version'],
                            held_plan=marked.get(COLLECTIONS_PLAN, {}).get('value'))
            self.check('rewrite: real generation held after marker and before layout conversion', True)
            # Same guarded public declaration update as full-install record_baseline; no fake exit.
            boundary['rewrite_receipt'] = self.call('workspace.apply', {'note': 'Private installer declaration rewrite at collections marker', 'ops': [
                {'op': 'set', 'key': 'extension/collections', 'value': original_spec,
                 'expect': marked['extension/collections']['version']}]})
            with selectors.DefaultSelector() as poll:
                poll.register(pidfd, selectors.EVENT_READ)
                assert poll.select(10), 'replaced collections generation did not exit'
            boundary['owned_old_exit_observed'] = True
            self.check('rewrite: owned held generation exit positively observed', True)
            observed = {}
            def settled():
                nonlocal observed
                observed = self.snapshot()
                entries = observed['entries']
                current = self.call('extension.list')['extensions']['collections']
                return (current.get('running') and current.get('generation', 0) > state['generation'] and
                        current['spec_version'] == entries['extension/collections']['version'] and
                        entries.get(probe_key, {}).get('value') == collapsed_stack_defaults(probe) and
                        entries.get(COLLECTIONS_MIGRATION) == marked[COLLECTIONS_MIGRATION] and
                        entries.get(COLLECTIONS_PLAN, {}).get('value', {}).get('status') == 'done')
            wait(settled, 15)
            self.check('rewrite: fresh generation finishes durable plan without marker replay', True)
            for key, entry in before.items():
                if key.startswith('layout/'):
                    expected = collapsed_stack_defaults(entry['value'])
                    assert observed['entries'][key]['value'] == expected, 'rewrite changed non-expansion layout content: ' + key
                    if expected == entry['value']:
                        assert observed['entries'][key] == entry, 'rewrite rewrote an already-collapsed layout: ' + key
            self.check('rewrite: existing layout content and already-collapsed versions preserved', True)
            self.capture_public_history('collections-declaration-rewrite')
        finally:
            if pidfd is not None:
                os.close(pidfd)
            try:
                # Restore from a fresh private cut with CAS, never blind replay or native input.
                current = self.snapshot()['entries']
                boundary.update(final_marker=current.get(COLLECTIONS_MIGRATION, {}).get('value'),
                                final_marker_version=current.get(COLLECTIONS_MIGRATION, {}).get('version'),
                                final_plan=current.get(COLLECTIONS_PLAN, {}).get('value'),
                                final_probe=current.get(probe_key, {}).get('value'),
                                final_generation=self.call('extension.list')['extensions']['collections'])
                (self.evidence / 'collections-rewrite-boundary.json').write_text(json.dumps(boundary, indent=2) + '\n')
                ops = []
                if current['extension/collections']['value'] == wrapped:
                    ops.append({'op': 'set', 'key': 'extension/collections', 'value': original_spec,
                                'expect': current['extension/collections']['version']})
                else:
                    assert current['extension/collections']['value'] == original_spec, 'unexpected declaration drift'
                for key in (COLLECTIONS_MIGRATION, COLLECTIONS_PLAN, probe_key,
                            *[key for key in before if key.startswith('layout/')]):
                    row, original = current.get(key), before.get(key)
                    if original is None and row is not None:
                        ops.append({'op': 'delete', 'key': key, 'expect': row['version']})
                    elif original is not None and (row is None or row['value'] != original['value']):
                        ops.append({'op': 'set', 'key': key, 'value': original['value'],
                                    'expect': row['version'] if row else 0})
                if ops:
                    self.apply(ops)
            finally:
                if connection is not None:
                    connection.close()
                listener.close()

    def collection_migration_undo(self):
        """Revert only attested, exact-scoped migration transactions; keep Undo through restart."""
        snap = self.snapshot()['entries']
        marker = copy.deepcopy(snap.get(COLLECTIONS_MIGRATION))
        expected = {name: collapsed_stack_defaults(root) for name, root in self.layouts.items()}
        intact = (marker is not None and marker['value'] == {'version': 1} and
                  all(snap.get('layout/' + name, {}).get('value') == root for name, root in expected.items()))
        self.check('upgrade: folding changes only shared expansion defaults', intact)
        if not intact:
            return
        changed = {'layout/' + name: root for name, root in self.layouts.items() if root != expected[name]}
        txns = [row for row in self.call('workspace.history', {'limit': 500}).get('txns', [])
                if row.get('note') == COLLECTIONS_MIGRATION_NOTE and
                any(change.get('key') in changed for change in row.get('changes', []))]
        keys = [row.get('changes', [{}])[0].get('key') if len(row.get('changes', [])) == 1 else None for row in txns]
        scoped = (bool(changed) and len(txns) == len(changed) and set(keys) == set(changed) and
                  all(row.get('actor') == 'extension:collections' and len(row.get('changes', [])) == 1
                      for row in txns))
        self.check('upgrade: exactly one attested folding transaction per changed layout', scoped, txns)
        if not scoped:
            return
        exact = all(row['changes'][0].get('before', {}).get('value') == changed[key]
                    for row, key in zip(txns, keys))
        self.check('upgrade: migration before-images retain exact metadata and references', exact)
        if not exact:
            return
        for row in txns:
            reverted = self.call('workspace.revert', {'txn': row['id']})
            self.check('upgrade: recorded folding transaction Undo is reported',
                       bool(reverted.get('undoable')) and
                       [change['key'] for change in reverted.get('changes', [])] == [row['changes'][0]['key']], reverted)
        after = self.snapshot()['entries']
        self.check('upgrade: Undo restores original expansion, sizes, metadata and references',
                   all(after['layout/' + name]['value'] == root for name, root in self.layouts.items()))
        self.check('upgrade: layout Undo leaves the separate one-time marker untouched',
                   after.get(COLLECTIONS_MIGRATION) == marker)
        self.capture_public_history('collection-migration-undo')

    def inject_view_events(self):
        """One owned fixture barrier after upgrade, never a prompt/native input replay.

        Live 290f0ab5 refuses a chunked lazy thought with its old omit hint.
        Base seeding must stay benign; the candidate must admit that exact case.
        Nonblocking FIFO opens fail rather than hanging if a fixture peer died.
        """
        for gate in self.view_event_pipes:
            fd = os.open(gate, os.O_WRONLY | os.O_NONBLOCK)
            try:
                assert os.write(fd, b'publish\n') == len(b'publish\n')
            finally:
                os.close(fd)

    def view_modes(self, phase):
        """Assert actual producer rows, not only persistence of preference documents."""
        self.capture_public_history(phase.replace(' ', '-'))
        def ready():
            live = self.snapshot().get('live', {})
            return all('UPGRADE FINAL REPLY' in json.dumps(live.get('agents-' + rid, {})) for rid in self.agents)
        wait(ready, 30)
        snap = self.snapshot()
        self.tool_groups = {}
        for index, rid in enumerate(self.agents):
            panel = snap.get('live', {}).get('agents-' + rid, {})
            items = panel.get('items', [])
            tools = [row for row in items if row.get('id', '').startswith('g:')]
            thoughts = [row for row in items if row.get('id', '').startswith('thinking:')]
            inline = [row for row in items if row.get('id', '').startswith(('t:', 'th:'))]
            expected_thinking = 'hide' if index == 2 else 'summary'
            self.check(f'{phase}: agent {index:02} saved modes render groups, not inline steps',
                       len(tools) == 1 and len(thoughts) == int(expected_thinking == 'summary') and not inline,
                       {'tools': len(tools), 'thinking': len(thoughts), 'inline': [row.get('id') for row in inline]})
            if tools:
                self.tool_groups[rid] = tools[0]['id']
            pagers = [row for group in tools for row in group.get('children', [])
                      if row.get('id', '').startswith('pager:')]
            reply = next((i for i, row in enumerate(items) if row.get('text') == 'UPGRADE FINAL REPLY'), -1)
            self.check(f'{phase}: agent {index:02} tools pager stays in table before final reply',
                       len(pagers) == 1 and not any(row.get('id', '').startswith('pager:') for row in items)
                       and tools and items.index(tools[0]) < reply,
                       {'pagers': len(pagers), 'reply_index': reply})
            # Ordinary menu retains all historical values, including Thinking Summary and Tools Hide.
            context = ordinary_agent_context(snap, 'agents-' + rid)
            self.call('command.invoke', {'name': 'agents.pane', 'args': {'resource': rid, 'context': context}})
            menu = self.snapshot().get('live', {}).get('agents-pane-' + rid, {}).get('items', [])
            for axis in ('thinking', 'tools', 'system'):
                row = next((row for row in menu if row.get('args', {}).get('set') == axis), {})
                self.check(f'{phase}: agent {index:02} ordinary {axis} offers all modes',
                           {option.get('value') for option in row.get('options', [])} == {'show', 'summary', 'hide'})

    def tmux(self, *args, check=True):
        reply = subprocess.run([*self.harness, *args], env=self.env, capture_output=True, text=True,
                               timeout=10)
        if check and reply.returncode:
            raise RuntimeError(f'tmux {args[0]}: {reply.stderr.strip()}')
        return reply

    def screen(self):
        return self.tmux('capture-pane', '-t', 'upgrade', '-p').stdout

    def prefix_key(self, key):
        self.tmux('send-keys', '-t', 'upgrade', 'C-g')
        wait(lambda: 'vqro (' in self.screen(), 8)
        self.tmux('send-keys', '-t', 'upgrade', key)

    def clients(self, candidate, modules):
        # OpenTUI is deliberately outside the bundled install map. Run the candidate's trial
        # client against the genuinely installed core, without modifying the immutable closure.
        client_ext = self.root / 'client-ext'
        shutil.copytree(candidate / 'extensions/clients/opentui', client_ext / 'clients/opentui',
                        ignore=shutil.ignore_patterns('node_modules', '__pycache__'))
        shutil.copyfile(candidate / 'extensions/clients/opentui.json', client_ext / 'clients/opentui.json')
        for name in ('package.json', 'bun.lock'):
            assert (candidate / 'extensions/clients/opentui' / name).read_bytes() == (modules.parent / name).read_bytes(), \
                f'OpenTUI dependency source differs: {name}; provide matching preinstalled dependencies'
        (client_ext / 'clients/opentui/node_modules').symlink_to(modules, target_is_directory=True)
        (self.bin / 'bun').symlink_to(self.tools['bun'])
        mode = getattr(self.args, 'opentui_matrix', 'smoke')
        for kind in ('rust', 'opentui'):
            selection = client_matrix(kind, mode)
            smoke = kind == 'opentui' and mode == 'smoke'
            for width, height in selection['sizes']:
                self.harness = [self.tools['tmux'], '-S', str(self.root / f't-{kind}-{width}'), '-f', '/dev/null']
                env = dict(self.env)
                if kind == 'opentui':
                    env['VQRO_EXTENSIONS_DIR'] = str(client_ext)
                argv = [str(self.bin / 'vqro'), *(['tui'] if kind == 'rust' else ['ui', 'opentui'])]
                launch = '/usr/bin/env -i ' + shlex.join([f'{key}={value}' for key, value in env.items()] + argv)
                log = self.evidence / f'{kind}-{width}x{height}.err'
                self.tmux('new-session', '-d', '-s', 'upgrade', '-x', str(width), '-y', str(height),
                          launch + ' 2>' + shlex.quote(str(log)))
                self.tmux('set-option', '-g', 'status', 'off')
                self.tmux('resize-window', '-t', 'upgrade', '-x', str(width), '-y', str(height))
                try:
                    wait(lambda: 'vqro' in self.screen(), 15)
                    for shortcut, spec, indices in selection['workspaces']:
                        self.tmux('send-keys', '-t', 'upgrade', 'C-g')
                        wait(lambda: 'vqro (' in self.screen(), 8)
                        self.tmux('send-keys', '-t', 'upgrade', shortcut)
                        try:
                            wait(lambda: spec['name'] in self.screen(), 8)
                        finally:
                            (self.evidence / f'{kind}-{width}x{height}-{spec["name"]}-switch.txt').write_text(self.screen())
                        for index in indices:
                            layout = copy.deepcopy(self.layouts[spec['name']])
                            group = layout['children'][1]['tabs'][1]['node']
                            if spec['split']:
                                if index != spec['agents'][0]:
                                    group['children'][1]['active'] = spec['agents'].index(index) - 1
                            else:
                                group['active'] = spec['agents'].index(index)
                            self.apply([{'op': 'set', 'key': 'layout/' + spec['name'], 'value': layout},
                                        {'op': 'set', 'key': 'workspace/active', 'value': {'layout': spec['name']}},
                                        {'op': 'set', 'key': 'binding/upgrade.view-modes', 'value': {
                                            'key': 'm', 'priority': 10000, 'label': 'Upgrade mode proof',
                                            'command': 'client.panel', 'args': {'action': 'reveal',
                                                'panel': 'agents-' + self.agents[index],
                                                'row': self.tool_groups.get(self.agents[index], 'missing-group')}}}])
                            name = f'{selection["check_prefix"]} {width}x{height}: agent {index:02}'
                            marker = f'UP{index:02}{width}{kind[0]}'
                            # Bound the expected pane by the seed's actual ordinary split geometry.
                            start = FIXTURE['sidebar_cells']
                            middle = start + (width - start) // 2
                            left = start if not spec['split'] or index == spec['agents'][0] else middle
                            right = middle if spec['split'] and index == spec['agents'][0] else width
                            def composer():
                                text = self.screen()
                                for y, line in enumerate(text.splitlines()):
                                    for match in re.finditer('Message ', line):
                                        if left <= match.start() < right:
                                            return match.start() + 2, y + 1, text
                                return None
                            try:
                                wait(lambda: 'Pi ' + self.agents[index] + ' ' in self.screen(), 8)
                                text = self.screen()
                                if re.search(r'Too small|Input paused', text, re.I):
                                    self.check(name + ' input visible without fallback', False, text)
                                    self.check(name + ' typing reaches its composer', False, 'input admission refused at a required viewport')
                                    continue
                                x, y, text = wait(composer, 8)
                                shown = not re.search(r'Too small|Input paused|fallback|not running', text, re.I)
                                self.check(name + ' input visible without fallback', shown, text)
                                if smoke:
                                    self.tmux('send-keys', '-t', 'upgrade', '-l', f'\x1b[<0;{x+1};{y}M\x1b[<0;{x+1};{y}m')
                                    self.tmux('send-keys', '-t', 'upgrade', '-l', marker)
                                    wait(lambda: any(marker in line[left:right] for line in self.screen().splitlines()), 3)
                                    self.check(name + ' typing reaches its composer', True)
                                    continue
                                # Summary groups are before the 100-line retained reply,
                                # not necessarily in the bottom-following viewport. Reveal
                                # the actual published group via the generic public command.
                                self.tmux('send-keys', '-t', 'upgrade', 'C-g')
                                wait(lambda: 'vqro (' in self.screen(), 8)
                                self.tmux('send-keys', '-t', 'upgrade', 'm')
                                def summary_visible():
                                    pane = '\n'.join(line[left:right] for line in self.screen().splitlines())
                                    return pane if 'Tool Use' in pane else None
                                pane_text = wait(summary_visible, 8)
                                self.check(name + ' renders collapsed summary, not inline steps',
                                           not re.search(r'Step [0-9]+', pane_text), pane_text)
                                # relay-109: a published start-up block was hidden by the client.
                                # Reveal the identity row (the oldest output) and require it on screen.
                                identity = self.startup_identity(self.agents[index])
                                self.apply([{'op': 'set', 'key': 'binding/upgrade.view-modes', 'value': {
                                    'key': 'm', 'priority': 10000, 'label': 'Upgrade start-up proof',
                                    'command': 'client.panel', 'args': {'action': 'reveal',
                                        'panel': 'agents-' + self.agents[index], 'row': 'startup:identity'}}}])
                                self.tmux('send-keys', '-t', 'upgrade', 'C-g')
                                wait(lambda: 'vqro (' in self.screen(), 8)
                                self.tmux('send-keys', '-t', 'upgrade', 'm')
                                def identity_visible():
                                    pane = '\n'.join(line[left:right] for line in self.screen().splitlines())
                                    return pane if identity and identity in pane else None
                                try:
                                    wait(identity_visible, 8)
                                    (self.evidence / f'{kind}-{width}x{height}-agent-{index:02}-startup.txt').write_text(
                                        identity + '\n' + self.screen())
                                    self.check(name + ' renders its start-up identity', True)
                                except AssertionError:
                                    self.check(name + ' renders its start-up identity', False,
                                               json.dumps({'expected': identity, 'screen': self.screen()}))
                                self.tmux('send-keys', '-t', 'upgrade', '-l', f'\x1b[<0;{x+1};{y}M\x1b[<0;{x+1};{y}m')
                                self.tmux('send-keys', '-t', 'upgrade', '-l', marker)
                                def typed():
                                    return any(marker in line[left:right] for line in self.screen().splitlines())
                                wait(typed, 3)
                                self.check(name + ' typing reaches its composer', True)
                            except AssertionError as error:
                                self.check(name + ' editable composer', False, error)
                            finally:
                                (self.evidence / f'{kind}-{width}x{height}-agent-{index:02}.txt').write_text(self.screen())
                finally:
                    (self.evidence / f'{kind}-{width}x{height}-last.txt').write_text(self.screen())
                    self.tmux('kill-server', check=False)
        self.rust_agent_beside_collection()
        self.rust_sidebar_drag()
        self.rust_working_animation()
        self.rust_composed_tail()
        # UI tab activation was deliberate test input, not a restart migration.
        self.apply([{'op': 'set', 'key': 'layout/' + name, 'value': layout} for name, layout in self.layouts.items()])

    def rust_composed_tail(self):
        """relay-138: the generic expansion cap must retain reply, all queued items and input."""
        name = 'upgrade-composed-tail'
        names = [name, name + '-history', name + '-queued']
        keys = ['layout/' + name] + ['view/' + view for view in names]
        snapshot = self.snapshot()
        saved = {key: snapshot['entries'].get(key) for key in keys}
        publisher = None
        root_panel = {'kind': 'panel', 'title': 'Composed tail proof', 'follow': True,
            'requires': ['embedded_views'], 'items': [
                {'type': 'view', 'view': names[1], 'readonly': True, 'text': 'Earlier output unavailable'},
                {'id': 'queue', 'text': 'Queue', 'pin': 'bottom', 'expanded': True,
                 'children': [{'type': 'view', 'view': names[2], 'readonly': True, 'text': 'Queue unavailable'}]},
                {'id': 'compose', 'type': 'composer', 'text': 'Message', 'placeholder': 'Message', 'command': 'example.send',
                 'pin': 'bottom', 'essential': True}]}
        history = [{'id': f'old-{i}', 'text': f'Earlier retained row {i}'} for i in range(2100)]
        history.append({'id': 'latest', 'text': 'NEWEST REPLY'})
        try:
            self.apply([{'op': 'set', 'key': 'view/' + names[1], 'value': {'kind': 'panel', 'items': []}},
                        {'op': 'set', 'key': 'view/' + names[2], 'value': {'kind': 'panel', 'items': []}},
                        {'op': 'set', 'key': 'view/' + name, 'value': root_panel},
                        {'op': 'set', 'key': 'layout/' + name, 'value': {'view': name}}])
            publisher = SandboxClient(self.env['VQRO_SOCKET'], self.root)
            publisher.call('view.publish', {'view': names[1], 'content': {'items': history}})
            publisher.call('view.publish', {'view': names[2], 'content': {'items': [
                {'id': f'q{i}', 'text': f'Queued {i}'} for i in range(1, 6)]}})
            for width in (80, 40):
                self.harness = [self.tools['tmux'], '-S', str(self.root / f't-tail-{width}'), '-f', '/dev/null']
                env = dict(self.env, VQRO_TUI_LAYOUT=name)
                launch = '/usr/bin/env -i ' + shlex.join([f'{key}={value}' for key, value in env.items()] + [str(self.bin / 'vqro'), 'tui'])
                log = self.evidence / f'rust-composed-tail-{width}.err'
                try:
                    self.tmux('new-session', '-d', '-s', 'upgrade', '-x', str(width), '-y', '40', launch + ' 2>' + shlex.quote(str(log)))
                    self.tmux('set-option', '-g', 'status', 'off')
                    labels = ['NEWEST REPLY', *[f'Queued {i}' for i in range(1, 6)], 'Message']
                    def retained():
                        screen = self.screen()
                        return screen if all(label in screen for label in labels) else None
                    text = wait(retained, 8)
                    positions = [next(i for i, line in enumerate(text.splitlines()) if label in line) for label in labels]
                    self.check(f'rust composed tail {width}: newest reply, all five queued rows and composer visible in order',
                               all(a < b for a, b in zip(positions, positions[1:])), text)
                    self.check(f'rust composed tail {width}: no developer cap warning', 'Composed panel row limit' not in text, text)
                except (AssertionError, RuntimeError) as error:
                    self.check(f'rust composed tail {width}: native proof', False, error)
                finally:
                    (self.evidence / f'rust-composed-tail-{width}.txt').write_text(self.tmux('capture-pane', '-t', 'upgrade', '-p', check=False).stdout)
                    (self.evidence / f'rust-composed-tail-{width}.ansi').write_text(self.tmux('capture-pane', '-t', 'upgrade', '-p', '-e', '-N', check=False).stdout)
                    self.tmux('kill-server', check=False)
        finally:
            if publisher is not None:
                try:
                    for view in names[1:]: publisher.call('view.publish', {'view': view, 'content': snapshot.get('live', {}).get(view)})
                finally:
                    publisher.close()
            self.apply([{'op': 'set', 'key': key, 'value': entry['value']} if entry else {'op': 'delete', 'key': key}
                        for key, entry in saved.items()])

    def rust_working_animation(self):
        """relay-133/141: named bottom activity, one glyph, stable phase and tail text at80/40."""
        name = 'upgrade-working-animation'
        key = 'layout/' + name
        view_key = 'view/' + name
        snapshot = self.snapshot()
        saved = {entry_key: snapshot['entries'].get(entry_key) for entry_key in (key, view_key)}
        saved_live = snapshot.get('live', {}).get(name)
        panel = {'kind': 'panel', 'title': 'Animation proof', 'items': [
            {'id': 'turn:u', 'type': 'message', 'text': 'Pi', 'title': 'Pi', 'body': '', 'style': 'agent'},
            {'id': 'thinking:one', 'text': 'Thinking', 'style': 'dim'},
            {'id': 'g:one', 'text': 'Tool Use', 'style': 'dim'},
            {'id': 'working:u', 'text': 'Working', 'style': 'dim', 'spinner': True},
            {'id': 'input', 'type': 'composer', 'text': 'Message', 'command': 'example.send', 'pin': 'bottom'}]}
        self.harness = [self.tools['tmux'], '-S', str(self.root / 't-working'), '-f', '/dev/null']
        frames = []
        publisher = None
        try:
            # Live content does not register a workspace view. Define the view and
            # its occurrence atomically before publishing or launching the client.
            self.apply([{'op': 'set', 'key': view_key, 'value': {'kind': 'panel', 'items': []}},
                        {'op': 'set', 'key': key, 'value': {'view': name}}])
            # Live content belongs to its publishing connection (D15): the ordinary
            # one-shot rpc helper would clear it on disconnect before the TUI sees it.
            publisher = SandboxClient(self.env['VQRO_SOCKET'], self.root)
            publisher.call('view.publish', {'view': name, 'content': panel})
            env = dict(self.env, VQRO_TUI_LAYOUT=name)
            launch = '/usr/bin/env -i ' + shlex.join(
                [f'{key}={value}' for key, value in env.items()] + [str(self.bin / 'vqro'), 'tui'])
            self.tmux('new-session', '-d', '-s', 'upgrade', '-x', '80', '-y', '24', launch)
            self.tmux('set-option', '-g', 'status', 'off')
            for token, activity in (('working', 'Working'), ('tool', 'Tool Use · bash'), ('thinking', 'Thinking'),
                                    ('writing', 'Writing'), ('compacting', 'Compacting…')):
                panel['items'][3]['text'] = activity
                for width in (80, 40):
                    self.tmux('resize-window', '-t', 'upgrade', '-x', str(width), '-y', '24')
                    case_frames, previous = [], None
                    for frame in range(3):
                        publisher.call('view.publish', {'view': name, 'content': dict(panel, revision=f'{token}-{width}-{frame}')})
                        def changed_frame():
                            plain = self.screen()
                            lines = plain.splitlines()
                            found = [(y, line) for y, line in enumerate(lines) if activity in line]
                            if not found or not lines or len(lines[0]) != width or not all(label in plain for label in ('Thinking', 'Tool Use', 'Message')):
                                return None
                            y, line = found[-1]  # the tail, not the identical phase label above it
                            prefix = line[:line.index(activity)].rstrip()
                            if not prefix or prefix[-1] == previous:
                                return None
                            return plain, prefix[-1], y
                        plain, glyph, working_y = wait(changed_frame, 8)
                        ansi = self.tmux('capture-pane', '-t', 'upgrade', '-p', '-e', '-N').stdout
                        lines = plain.splitlines()
                        positions = {label: next(y for y, line in enumerate(lines) if label in line)
                                     for label in ('Pi', 'Thinking', 'Tool Use', 'Message')}
                        styles = {label: ansi_label_foregrounds(ansi, label, row=positions[label]) for label in ('Thinking', 'Tool Use')}
                        tail_style = ansi_label_foregrounds(ansi, activity, row=working_y)
                        prefix = f'rust activity {token} {width} frame{frame}'
                        legacy = token == 'working' and width == 80
                        self.check(f'rust working frame{frame}: spinner only at bottom above input' if legacy else prefix + ': spinner only at bottom above input',
                                   plain.count(glyph) == 1 and max(positions[label] for label in ('Pi', 'Thinking', 'Tool Use')) < working_y < positions['Message'], plain)
                        self.check(f'rust working frame{frame}: Thinking/Tool Use colour stable' if legacy else prefix + ': Thinking/Tool Use colour stable',
                                   not case_frames or styles == case_frames[0]['foregrounds'], styles)
                        self.check(prefix + ': named tail and label style stable',
                                   activity in lines[working_y] and (not case_frames or tail_style == case_frames[0]['tail_style']), tail_style)
                        observation = {'state': token, 'width': width, 'frame': frame, 'glyph': glyph,
                                       'foregrounds': styles, 'tail_style': tail_style, 'monotonic_ns': time.monotonic_ns()}
                        case_frames.append(observation); frames.append(observation)
                        stem = f'rust-activity-{token}-{width}-frame-{frame}'
                        (self.evidence / (stem + '.txt')).write_text(plain)
                        (self.evidence / (stem + '.ansi')).write_text(ansi)
                        if legacy:
                            (self.evidence / f'rust-working-frame-{frame}.txt').write_text(plain)
                            (self.evidence / f'rust-working-frame-{frame}.ansi').write_text(ansi)
                        previous = glyph
                    self.check('rust working animation: three successive animated frame observations' if legacy else f'rust activity {token} {width}: three successive animated frames',
                               len(case_frames) == 3 and all(a['glyph'] != b['glyph'] for a, b in zip(case_frames, case_frames[1:])), case_frames)
        except (AssertionError, RuntimeError) as error:
            self.check('rust working animation native proof', False, error)
            # Retain the actual panel and last screen before teardown, including an
            # empty view caused by publisher disconnect; never diagnose from timeout alone.
            (self.evidence / 'rust-working-last.txt').write_text(
                self.tmux('capture-pane', '-t', 'upgrade', '-p', check=False).stdout)
            (self.evidence / 'rust-working-last.ansi').write_text(
                self.tmux('capture-pane', '-t', 'upgrade', '-p', '-e', '-N', check=False).stdout)
            (self.evidence / 'rust-working-snapshot.json').write_text(json.dumps(self.snapshot(), indent=2))
        finally:
            self.tmux('kill-server', check=False)
            if publisher is not None:
                try:
                    publisher.call('view.publish', {'view': name, 'content': saved_live})
                finally:
                    publisher.close()
            self.apply([{'op': 'set', 'key': entry_key, 'value': entry['value']} if entry
                        else {'op': 'delete', 'key': entry_key}
                        for entry_key, entry in saved.items()])
            (self.evidence / 'rust-working-frames.json').write_text(json.dumps(frames, indent=2))

    def legacy_collection_renders(self):
        """Capture real base-client before images; restore the exact legacy migration seed."""
        spec = FIXTURE['agent_beside_collection']
        key = 'layout/' + spec['name']
        original = self.layouts[spec['name']]
        try:
            for label, expanded in [('collapsed', None), ('one-expanded', spec['children'][0])]:
                root = copy.deepcopy(original)
                for child, index in zip(root['children'][1]['tabs'], spec['children']):
                    child['expanded'] = index == expanded
                self.apply([{'op': 'set', 'key': key, 'value': root}])
                self.collection_before_frame(label)
        finally:
            self.apply([{'op': 'set', 'key': key, 'value': original}])
        self.check('base: before-render captures restore exact legacy migration seed',
                   self.snapshot()['entries'][key]['value'] == original)

    def collection_before_frame(self, label):
        spec = FIXTURE['agent_beside_collection']
        width, height = spec['columns'], spec['rows']
        self.harness = [self.tools['tmux'], '-S', str(self.root / ('t-before-' + label)), '-f', '/dev/null']
        launch = '/usr/bin/env -i ' + shlex.join(
            [f'{key}={value}' for key, value in self.env.items()] + [str(self.bin / 'vqro'), 'tui'])
        stem = 'base-collection-' + label
        log = self.evidence / (stem + '.err')
        self.tmux('new-session', '-d', '-s', 'upgrade', '-x', str(width), '-y', str(height),
                  launch + ' 2>' + shlex.quote(str(log)))
        try:
            self.tmux('set-option', '-g', 'status', 'off')
            self.tmux('resize-window', '-t', 'upgrade', '-x', str(width), '-y', str(height))
            wait(lambda: 'vqro' in self.screen(), 15)
            self.prefix_key('b')
            glyph = '▸' if label == 'collapsed' else '▾'
            wait(lambda: 'Phase 2 agents' in self.screen() and
                 glyph in self.screen().splitlines()[1][spec['agent_cells']:] and
                 'Agent 01' in self.screen().splitlines()[1][spec['agent_cells']:], 8)
            self.check('base Rust before-render ' + label, True)
        finally:
            (self.evidence / (stem + '.txt')).write_text(self.screen())
            (self.evidence / (stem + '.ansi')).write_text(
                self.tmux('capture-pane', '-t', 'upgrade', '-p', '-e', '-N').stdout)
            self.tmux('kill-server', check=False)

    def rust_agent_beside_collection(self):
        """relay-115: normal ordinary-pane fit beside collapsed Helpers; D31 Rust only."""
        spec = FIXTURE['agent_beside_collection']
        width, height, cells = spec['columns'], spec['rows'], spec['agent_cells']
        self.harness = [self.tools['tmux'], '-S', str(self.root / 't-beside'), '-f', '/dev/null']
        launch = '/usr/bin/env -i ' + shlex.join(
            [f'{key}={value}' for key, value in self.env.items()] + [str(self.bin / 'vqro'), 'tui'])
        log = self.evidence / 'rust-beside-collection.err'
        self.tmux('new-session', '-d', '-s', 'upgrade', '-x', str(width), '-y', str(height),
                  launch + ' 2>' + shlex.quote(str(log)))
        self.tmux('set-option', '-g', 'status', 'off')
        self.tmux('resize-window', '-t', 'upgrade', '-x', str(width), '-y', str(height))
        name = 'rust ordinary62 beside collapsed collection'
        try:
            wait(lambda: 'vqro' in self.screen(), 15)
            self.prefix_key('b')
            wait(lambda: 'Phase 2 agents' in self.screen(), 8)
            # Keep the shared Undo-restored legacy tree for the final restart guard;
            # this one window explicitly folds it for the relay-115 presentation case.
            saved_layout = self.snapshot()['entries']['layout/' + spec['name']]
            self.prefix_key('F7')
            def folded_children():
                lines = self.screen().splitlines()
                return all('▸' in lines[row][cells:] and f'Agent {index:02}' in lines[row][cells:]
                           for row, index in enumerate(spec['children'], 1))
            wait(folded_children, 8)
            text = self.screen(); lines = text.splitlines(); top = lines[0]
            frame_x = top.index('Phase 2 agents') - 2
            self.check('rust collection has ordinary outer frame and title in top border',
                       frame_x >= cells and top[frame_x] == '┌' and top[-1] == '┐' and
                       lines[height - 2][frame_x] == '└' and lines[height - 2][-1] == '┘', text)
            self.check('rust collection has no extra heading row; first folded child follows border',
                       'Agent 01' in lines[1][frame_x:] and '▸' in lines[1][frame_x:] and
                       sum('Phase 2 agents' in row[frame_x:] for row in lines) == 1, text)
            self.check('rust Collapse all is local, leaving Undo-restored shared layout unchanged',
                       self.snapshot()['entries']['layout/' + spec['name']] == saved_layout)
            def message_row():
                return next((y for y, line in enumerate(self.screen().splitlines())
                             if 'Message ' in line[:cells]), None)
            # Row zero is the title, so a positive row also works with the existing wait helper.
            y = wait(message_row, 8)
            text = self.screen(); left = [line[:cells] for line in text.splitlines()]
            self.check(name + ' boxed input', left[y - 1].count('─') > 20, text)
            first = next((row for row in range(1, y)
                          if any(ch.isalnum() for ch in left[row][1:cells - 1])), y)
            self.check(name + ' transcript from top without empty band', first <= 2, text)
            rid = self.agents[spec['agent']]
            panel = self.snapshot().get('live', {}).get('agents-' + rid, {})
            footer = next((row.get('text', '') for row in reversed(panel.get('items', []))
                           if row.get('pin') == 'bottom' and row.get('type') == 'text'), '')
            self.check(name + ' facts footer painted', bool(footer) and footer[:12] in left[height - 3], text)
            self.check(name + ' short-body-only producer policy',
                       panel.get('adaptive', {}).get('below_rows') == 18 and
                       'below_cols' not in panel.get('adaptive', {}), panel.get('adaptive'))
            x = left[y].index('Message ') + 2
            self.tmux('send-keys', '-t', 'upgrade', '-l',
                      f'\x1b[<0;{x+1};{y+1}M\x1b[<0;{x+1};{y+1}m')
            self.tmux('send-keys', '-t', 'upgrade', '-l', 'UP-BESIDE-BOX')
            wait(lambda: any('UP-BESIDE-BOX' in line[:cells] for line in self.screen().splitlines()), 3)
            self.check(name + ' local typing retained without send', True)
        except AssertionError as error:
            self.check(name + ' native layout proof', False, error)
        finally:
            (self.evidence / 'rust-beside-collection.txt').write_text(self.screen())
            (self.evidence / 'rust-beside-collection.ansi').write_text(
                self.tmux('capture-pane', '-t', 'upgrade', '-p', '-e', '-N').stdout)
            self.tmux('kill-server', check=False)

    def rust_sidebar_drag(self):
        """relay-120: one delegated Rust drag on the upgraded, ordinary-pane workspace."""
        layout = FIXTURE['layouts'][0]['name']
        def width_state():
            return {key: entry['value'] for key, entry in self.snapshot()['entries'].items()
                    if key.startswith('layout/') or key in ('doc/settings/sidebar', 'workspace/active')}
        before = width_state()
        self.harness = [self.tools['tmux'], '-S', str(self.root / 't-resize'), '-f', '/dev/null']
        try:
            # Use the bundled public frame mechanism; retain the original mixed native pane tree.
            self.call('command.invoke', {'name': 'sidebar.toggle', 'args': {'context': {'layout': layout}}})
            prepared = width_state()
            root = prepared['layout/' + layout]
            assert root['children'][0]['view'] == 'sidebar' and root['resize']['command'] == 'sidebar.resize'
            initial = root['sizes'][0]['cells']
            env = dict(self.env, VQRO_PRINCIPAL='owner')
            launch = '/usr/bin/env -i ' + shlex.join([f'{key}={value}' for key, value in env.items()] + [str(self.bin / 'vqro'), 'tui'])
            self.tmux('new-session', '-d', '-s', 'upgrade', '-x', '160', '-y', '50',
                      launch + ' 2>' + shlex.quote(str(self.evidence / 'rust-sidebar-drag.err')))
            self.tmux('set-option', '-g', 'status', 'off')
            wait(lambda: 'vqro' in self.screen(), 15)
            self.tmux('send-keys', '-t', 'upgrade', 'C-g')
            wait(lambda: 'vqro (' in self.screen(), 8)
            self.tmux('send-keys', '-t', 'upgrade', 'e')
            def marker():
                return next(((y, line.index('Upgrade fixture')) for y, line in enumerate(self.screen().splitlines())
                             if 'Upgrade fixture' in line), None)
            y, column = wait(marker, 8)
            def shifted(cells):
                found = marker()
                return found is not None and found[1] == column + cells - initial
            start = max(txn['id'] for txn in self.call('workspace.history', {'limit': 200})['txns'])
            def mouse(code, cells, suffix='M'):
                self.tmux('send-keys', '-t', 'upgrade', '-l', f'\x1b[<{code};{cells};{y+1}{suffix}')
            mouse(0, initial)
            for cells in (initial + 2, initial + 5, initial + 8):
                mouse(32, cells)
                wait(lambda: shifted(cells), 5)
                txns = [txn for txn in self.call('workspace.history', {'limit': 200})['txns'] if txn['id'] > start]
                self.check('rust upgraded sidebar drag tracks locally before commit: ' + str(cells), not txns, txns)
            mouse(0, cells, 'm')
            def saved():
                rows = [txn for txn in self.call('workspace.history', {'limit': 200})['txns'] if txn['id'] > start]
                return rows if any(txn.get('note') == 'sidebar: resize' for txn in rows) else None
            txns = wait(saved, 10)
            self.check('rust upgraded sidebar drag submits exactly one save', len(txns) == 1 and txns[0]['note'] == 'sidebar: resize', txns)
            wait(lambda: shifted(cells), 5)
            self.call('command.invoke', {'name': 'vqro.revert', 'args': {}})
            wait(lambda: width_state() == prepared, 10)
            wait(lambda: shifted(initial), 5)
            self.check('rust upgraded sidebar drag restores all widths/preferences in one Undo', True)
        except AssertionError as error:
            self.check('rust upgraded sidebar drag', False, error)
        finally:
            (self.evidence / 'rust-sidebar-drag.txt').write_text(
                self.tmux('capture-pane', '-p', '-t', 'upgrade', check=False).stdout)
            self.tmux('kill-server', check=False)
            current = self.snapshot()['entries']
            ops = []
            for key in sorted(set(before) | {key for key in current if key.startswith('layout/') or key in ('doc/settings/sidebar', 'workspace/active')}):
                entry = current.get(key)
                if key in before and (entry is None or entry['value'] != before[key]):
                    ops.append({'op': 'set', 'key': key, 'value': before[key], 'expect': entry['version'] if entry else None})
                elif key not in before and entry is not None:
                    ops.append({'op': 'del', 'key': key, 'expect': entry['version']})
            if ops:
                self.apply(ops)

    def stable_entries(self):
        entries = self.snapshot()['entries']
        keys = ['doc/vqro/defaults', 'extension/icons', 'doc/settings/agents', 'doc/upgrade/saved-layouts', COLLECTIONS_MIGRATION,
                *['layout/' + name for name in self.layouts]]
        return {key: entries[key] for key in keys}

    def restart(self):
        before = self.stable_entries()
        self.call('core.shutdown')
        wait(lambda: not Path(self.env['VQRO_SOCKET']).exists(), 15)
        with (self.evidence / 'second-core.log').open('wb') as log:
            process = subprocess.Popen([str(self.bin / 'vqro'), 'serve'], env=self.env,
                                       stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            self.children.append(process)
        wait(lambda: Path(self.env['VQRO_SOCKET']).exists(), 15)
        def agents_ready():
            snap = self.snapshot()
            return all(any(resource['id'] == rid and resource.get('available') for resource in snap['resources']) and
                       any(row.get('type') == 'composer' for row in snap.get('live', {}).get('agents-' + rid, {}).get('items', []))
                       for rid in self.agents)
        # Health samples agent panels, so it must follow the same composer barrier the
        # next check waits on; a slow persistence commit otherwise races the sample.
        try:
            wait(agents_ready, 30)
            returned = True
        except AssertionError:
            returned = False
        self.health('second restart')
        self.check('second restart: every existing agent returns with its composer', returned)
        self.view_modes('second restart')
        # Tabs legitimately write and clear transient gone hints while providers reconnect.
        # Final layout values must match exactly; defaults/choices must retain their versions too.
        wait(lambda: all(self.stable_entries()[key]['value'] == value['value']
                         for key, value in before.items() if key.startswith('layout/')), 10)
        after = self.stable_entries()
        changed = {key: {'before': before[key], 'after': after[key]} for key in before
                   if (before[key]['value'] != after[key]['value'] if key.startswith('layout/') else before[key] != after[key])}
        self.check('second restart: defaults, user choices, settings and layouts change nothing', not changed, json.dumps(changed))

    def logs(self, phase='pre-cleanup'):
        text = self.trace.capture(self.root, self.evidence, phase)
        if phase == 'pre-cleanup':
            (self.evidence / 'installed-core-extensions.log').write_text(text)
        self.check('upgrade: no panel-item validation errors in ' + phase + ' logs',
                   not re.search(r'every panel item|panel item.*(?:invalid|needs)|invalid.*panel item', text, re.I))

    def cleanup(self):
        self.stopping = True
        self.step = {'case': 'cleanup', 'loop_index': None}
        errors, recorded = [], {}

        def attempt(stage, action):
            # Teardown must finish even if a native stop times out or cleanup itself
            # is interrupted. Preserve every error as a failed cleanup receipt.
            try:
                return action()
            except BaseException as error:
                errors.append({'stage': stage, 'error': repr(error)})
                return None

        def observe():
            recorded.update(owned_processes(self.root))

        attempt('initial ownership scan', observe)
        attempt('tmux stop', lambda: self.tmux('kill-server', check=False))

        def stop_core():
            try:
                self.call('core.shutdown')
            except (FileNotFoundError, ConnectionRefusedError):
                pass  # A failed install need not have started a core.
        attempt('core stop', stop_core)
        if Path(self.env['HC_SOCKET']).exists():
            attempt('backend stop', lambda: subprocess.run([self.tools['hc'], 'server', 'stop'],
                    env=self.env, capture_output=True, check=True, timeout=15))

        def stop_pid(pid, birth, sig):
            if identity(pid) == birth:
                try:
                    os.kill(int(pid), sig)
                except ProcessLookupError:
                    pass

        def stop_child_group(process, sig):
            row = recorded.get(str(process.pid))
            if row and process.poll() is None and identity(process.pid) == row['start']:
                try:
                    # Only our still-live, birth-verified session leaders authorize
                    # group signals. Never signal a recycled completed-child pgid.
                    if os.getpgid(process.pid) == process.pid:
                        os.killpg(process.pid, sig)
                except ProcessLookupError:
                    pass

        def await_owned_exit():
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and any(identity(pid) == row['start'] for pid, row in recorded.items()):
                time.sleep(.05)

        # These stages are unconditional: native stop, scans, signals, each reap,
        # every directory unfreezing and checkout removal cannot skip one another.
        for sig in (signal.SIGTERM, signal.SIGKILL):
            attempt('ownership scan', observe)
            for process in self.children:
                attempt('owned child group signal', lambda p=process: stop_child_group(p, sig))
            for pid, row in recorded.items():
                attempt('owned process signal', lambda p=pid, b=row['start']: stop_pid(p, b, sig))
            attempt('owned process exit observation', await_owned_exit)
        for process in self.children:
            try:
                process.wait(timeout=3)
            except BaseException as error:
                errors.append({'stage': 'child reap', 'error': repr(error)})
                attempt('child kill', process.kill)
                attempt('child final reap', lambda p=process: p.wait(timeout=3))
        survivors = attempt('final ownership scan', lambda: owned_processes(self.root))
        attempt('survivor receipt', lambda: self.check('cleanup: no owned processes survive', survivors == {}, survivors))
        # The installer freezes closures; never traverse the shared dependency symlink.
        directories = attempt('list frozen directories', lambda: list(os.walk(self.root, followlinks=False))) or []
        for directory, _, _ in directories:
            attempt('unfreeze ' + directory, lambda p=directory: Path(p).chmod(0o700))
        # Private clones: removing them touches nothing outside the private root.
        for path in reversed(self.checkouts):
            attempt('checkout removal ' + str(path), lambda p=path: shutil.rmtree(p))
        self.check('cleanup: every teardown stage completed without errors', not errors, json.dumps(errors))


def finish(test):
    log_error = cleanup_error = None
    try:
        test.logs()
    except BaseException as error:
        log_error = error
    finally:
        try:
            test.cleanup()
        except BaseException as error:
            cleanup_error = error
        finally:
            try:
                if log_error is not None:
                    test.check('upgrade: log collection completed', False, repr(log_error))
                if cleanup_error is not None:
                    test.check('cleanup: teardown completed', False, repr(cleanup_error))
            finally:
                try:
                    test.logs('post-stop')
                except BaseException as error:
                    test.check('upgrade: post-stop evidence completed', False, repr(error))
                finally:
                    test.receipt()


def opentui_matrix_mode(value):
    if value not in ('smoke', 'full'):
        raise argparse.ArgumentTypeError('OpenTUI matrix must be smoke or full')
    return value


def argument_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default=os.environ.get('VQRO_UPGRADE_BASE'))
    parser.add_argument('--candidate', help='historical proof revision; default current checkout including changes')
    parser.add_argument('--collections-rewrite-only', action='store_true',
                        help='focused declaration-rewrite RED/GREEN only; not full upgrade qualification')
    parser.add_argument('--target', type=Path, default=Path(os.environ.get('CARGO_TARGET_DIR', REPO / 'target')))
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--opentui-modules', type=Path, default=os.environ.get('VQRO_UPGRADE_OPENTUI_MODULES') or None)
    parser.add_argument('--opentui-matrix', type=opentui_matrix_mode, choices=('smoke', 'full'),
                        default=os.environ.get('VQRO_UPGRADE_OPENTUI_MATRIX', 'smoke'),
                        help='OpenTUI input smoke (default) or full legacy client matrix; Rust is unchanged')
    return parser


def main():
    parser = argument_parser()
    args = parser.parse_args()
    args.target = args.target.resolve()
    args.receipt = args.receipt.resolve()
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform != 'linux':
        print('SKIP e2e-upgrade: Linux private backend/process probes required')
        return 77
    if not args.base:
        parser.error('VQRO_UPGRADE_BASE (or --base) is required; no live install is inspected')
    def revision(value):
        return subprocess.check_output(['git', '-C', str(REPO), 'rev-parse', '--verify', '--end-of-options',
                                        value + '^{commit}'], text=True, timeout=10).strip()
    args.base = revision(args.base)
    if args.candidate:
        args.candidate = revision(args.candidate)
    tools = {name: shutil.which(name) for name in ('cargo', 'zig', 'bun', 'tmux')}
    zon = (REPO / 'vendor/libghostty-vt/build.zig.zon').read_text()
    wanted = re.search(r'\.minimum_zig_version = "([^"]+)"', zon).group(1)
    local_zig = Path.home() / '.local' / ('zig-' + wanted) / 'zig'
    tools['zig'] = os.environ.get('ZIG') or (str(local_zig) if local_zig.is_file() else tools['zig'])
    tools['hc'] = str(Path.home() / '.local/bin/herdr-core')
    assert all(value and Path(value).is_file() for value in tools.values()), f'upgrade tools missing: {tools}'
    modules = (args.opentui_modules or REPO / 'extensions/clients/opentui/node_modules').resolve()
    assert (modules / '@opentui').is_dir(), 'upgrade requires OpenTUI dependencies; provide --opentui-modules (no automatic installation)'
    scratch = scratch_root()
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(128 + signum))
    with tempfile.TemporaryDirectory(prefix='ug-', dir=scratch) as temporary:
        root = Path(temporary)
        for name in ('home/.local/bin', 'config', 'xstate', 'run', 'state', 'cache'):
            (root / name).mkdir(parents=True, exist_ok=True)
        (root / 'run').chmod(0o700)
        (root / 'home/.local/bin/python3').symlink_to(python())
        evidence = args.receipt.parent / (args.receipt.stem + '-logs')
        evidence.mkdir(exist_ok=True)
        test = Upgrade(args, root, evidence, tools)
        try:
            base = test.checkout(args.base, 'base')
            candidate = (base if args.candidate == args.base else test.checkout(args.candidate, 'candidate')) if args.candidate else REPO
            test.step.update(case='base-install', loop_index=None)
            assert test.install(base, 'base') == 0, 'base real installer failed; see base-install.log'
            test.step.update(case='base-health', loop_index=None)
            assert test.health('base'), 'base extensions failed before workspace seed'
            test.step.update(case='seed', loop_index=None)
            test.seed()
            test.step.update(case='candidate-install', loop_index=None)
            rc = test.install(candidate, 'candidate')
            healthy = test.health('upgrade')
            test.check('upgrade: candidate real installer succeeded', rc == 0, 'see candidate-install.log')
            test.step.update(case='defaults', loop_index=None)
            if args.collections_rewrite_only:
                assert healthy and rc == 0, 'controlled rewrite requires a healthy candidate install'
                test.collection_migration_rewrite()
            else:
                test.defaults(candidate)
                if healthy and rc == 0:
                    test.collection_migration_rewrite()
                    test.collection_migration_undo()
                    test.startup_blocks('upgrade')
                    test.inject_view_events()
                    test.view_modes('upgrade')
                    test.step.update(case='clients', loop_index=None)
                    test.clients(candidate, modules)
                    test.health('after client matrix')
                    test.step.update(case='restart', loop_index=None)
                    test.restart()
        except Exception as error:
            test.check('upgrade fixture completed', False, repr(error))
            import traceback
            traceback.print_exc()
        finally:
            finish(test)
        return 1 if any(row['status'] == 'FAIL' for row in test.rows) else 0


if __name__ == '__main__':
    raise SystemExit(main())
