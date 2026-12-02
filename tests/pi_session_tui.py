"""Opt-in actual Pi/Pi1 no-model TUI autoload/start/normal-quit control; private PTY/HOME/config.

No conversation text or login is sent. Ctrl-D is the native empty-editor exit binding
(dist/core/keybindings.js app.exit); no signals count as qualified normal quit.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time


class ControlFailure(RuntimeError):
    pass


def publication_diagnostics(trace, audit, ordinary_loaded, screen, installed):
    """Observation stages only; absence never fabricates a producer timeout/load cause."""
    methods = [row['stage'] for row in trace]
    plain = re.sub(rb'\x1b\[[0-?]*[ -/]*[@-~]', b'', screen).decode('utf-8', 'replace')
    factory = re.search(re.escape(str(installed)) + r' factory: ([0-9]+)ms', plain)
    imported = re.search(re.escape(str(installed)) + r' module import: ([0-9]+)ms', plain)
    if 'publication_received' in methods:
        stage = 'publication_received'
    elif 'hello_received' in methods:
        stage = 'hello_received_without_publication'
    elif 'connection_accepted' in methods:
        stage = 'connection_accepted_without_hello'
    elif factory:
        stage = 'native_observer_factory_seen_without_transport'
    elif audit and audit.get('session_start_unix_ms') is not None:
        stage = 'native_session_start_audited_observer_transport_absent'
    else:
        stage = 'no_native_start_audit_or_transport'
    return {'stage': stage, 'wire_trace': trace, 'native_timing_enabled': True,
            'native_observer_factory_seen': factory is not None,
            'native_observer_factory_ms': int(factory.group(1)) if factory else None,
            'native_observer_module_import_seen': imported is not None,
            'native_observer_module_import_ms': int(imported.group(1)) if imported else None,
            'audit_extension': audit, 'ordinary_extension_loaded': ordinary_loaded,
            'cause': 'not-established', 'timing_scope': 'receiver receipt/native diagnostic labels; not invocation order'}


def run(package, profile, exact_session=False):
    if sys.platform not in ('linux', 'darwin'):
        return {'profile': profile, 'native_mode': 'tui', 'platform': sys.platform,
                'lifecycle_qualified': False, 'qualified': False, 'reason': 'unsupported_platform'}
    import fcntl
    import pty
    import struct
    import termios

    expected = {'pi': '0.87.0', 'pi1': '1.5.2'}[profile]
    node = shutil.which('node')
    package = Path(package)
    cli = package / 'dist' / 'bundle' / 'cli.js'
    source = Path(__file__).resolve().parents[1] / 'extensions' / 'vqro-session.ts'
    observer = source.read_text(encoding='utf-8')
    receipt = {'profile': profile, 'version': None, 'platform': 'macos' if sys.platform == 'darwin' else sys.platform,
               'native_mode': 'tui', 'native_execution': 'private-native', 'private_config': True,
               'observer_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
               'autoload_start_qualified': False, 'start_end_qualified': False,
               'lifecycle_qualified': False, 'qualified': False, 'qualification_status': 'not-qualifiable',
               'model_turns': 0, 'model_configuration_supplied': False,
               'tested_events': [], 'transitions_qualified': False}
    with tempfile.TemporaryDirectory(prefix='vqt-') as temporary:
        root = Path(temporary).resolve()
        home, cwd = root / 'home', root / 'cwd'
        config = home / '.pi' / ('agent' if profile == 'pi' else 'agent1')
        (config / 'extensions').mkdir(parents=True)
        cwd.mkdir()
        endpoint, activation = root / 's', root / 'activation.json'
        audit, model_audit = root / 'tui-audit.json', root / 'unexpected-model-turn'
        other_extension = root / 'ordinary-extension-loaded'
        identity = profile + '-private-tui'
        activation.write_text(json.dumps({'v': 1, 'id': identity, 'revision': 1, 'family': 'pi',
            'integration': 'identity-only', 'enabled': True, 'installed_asset_revision': 'fixture'}), encoding='utf-8')
        activation.chmod(0o600)
        sentinel = '/* VQRO_SESSION_PROFILE */ null'
        if observer.count(sentinel) != 1:
            raise AssertionError('observer substitution sentinel is not unique')
        selected = {'profile': identity, 'profile_revision': 1, 'activation_path': str(activation)}
        compiled = observer.replace(sentinel, json.dumps(selected)).encode('utf-8')
        installed = config / 'extensions' / 'vqro-session.ts'
        installed.write_bytes(compiled)
        receipt['installed_observer'] = {'path': str(installed), 'sha256': hashlib.sha256(compiled).hexdigest()}
        (config / 'extensions' / 'qualification-other.ts').write_text(
            'import fs from "node:fs";export default function(pi){pi.on("session_start",()=>fs.writeFileSync('
            + json.dumps(str(other_extension)) + ',"loaded",{mode:0o600}));}', encoding='utf-8')
        # Audit genuine idle TUI context/no model turn. Built-in model metadata is not a model call or login.
        (config / 'extensions' / 'qualification-audit.ts').write_text(
            'import fs from "node:fs"; export default function(pi) {'
            'const state={factory_entered_unix_ms:Date.now()};const save=()=>fs.writeFileSync('
            + json.dumps(str(audit)) + ',JSON.stringify(state),{mode:0o600});save();'
            'pi.on("session_start",(_event,ctx)=>{Object.assign(state,'
            '{session_start_unix_ms:Date.now(),mode:ctx.mode,has_ui:ctx.hasUI,is_idle:ctx.isIdle(),'
            'model_present:ctx.model!==undefined&&ctx.model!==null});save();});'
            'pi.on("before_agent_start",()=>{fs.writeFileSync(' + json.dumps(str(model_audit)) + ',"unexpected",{mode:0o600});});}',
            encoding='utf-8')
        env = {'HOME': str(home), 'PATH': os.environ.get('PATH', ''), 'TERM': 'xterm-256color',
               'PI_OFFLINE': '1', 'PI_SKIP_VERSION_CHECK': '1', 'PI_TELEMETRY': '0',
               'PI_CODING_AGENT_DIR': str(config), 'NODE_NO_WARNINGS': '1', 'PI_TIMING': '1'}
        version = subprocess.run([node, str(cli), '--version'], cwd=cwd, env=env, capture_output=True,
                                 text=True, timeout=10)
        receipt['version_stdout'] = version.stdout
        receipt['version'] = version.stdout.strip()
        if version.returncode or receipt['version'] != expected:
            receipt['reason'] = 'version_not_in_reviewed_set'
            return receipt
        if len(os.fsencode(endpoint)) >= 103:
            receipt['reason'] = 'private_endpoint_too_long'
            return receipt
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(endpoint))
        listener.listen()
        listener.setblocking(False)
        selector = selectors.DefaultSelector()
        selector.register(listener, selectors.EVENT_READ, 'listener')
        sessions = root / 'sessions'
        fixture_program = '''
import path from 'node:path'; import {pathToFileURL} from 'node:url';
const {SessionManager}=await import(pathToFileURL(path.join(process.env.FIXTURE_PACKAGE,'dist/core/session-manager.js')));
const m=SessionManager.create(process.env.FIXTURE_CWD,process.env.FIXTURE_SESSIONS);
const entry=m.appendMessage({role:'user',content:'private synthetic fork fixture',timestamp:0});
m.appendMessage({role:'assistant',content:[{type:'text',text:'private synthetic saved fixture'}],api:'openai-completions',
 provider:'fixture',model:'fixture',usage:{input:0,output:0,cacheRead:0,cacheWrite:0,totalTokens:0,
 cost:{input:0,output:0,cacheRead:0,cacheWrite:0,total:0}},stopReason:'stop',timestamp:0});
m.appendSessionInfo('qualification-fixture');
console.log(JSON.stringify({file:m.getSessionFile(),id:m.getSessionId(),entry}));
'''
        seeded = subprocess.run([node, '--input-type=module', '-e', fixture_program], cwd=cwd,
            env={**env, 'FIXTURE_PACKAGE': str(package), 'FIXTURE_CWD': str(cwd), 'FIXTURE_SESSIONS': str(sessions)},
            capture_output=True, text=True, timeout=10)
        if seeded.returncode:
            receipt['reason'] = 'native_private_fixture_creation_failed'
            listener.close()
            selector.close()
            return receipt
        fixture = json.loads(seeded.stdout)
        env.update(VQRO_SOCKET=str(endpoint), VQRO_OBSERVATION_CONTEXT='private-tui-fixture')
        argv = [node, str(cli), '--offline', '--no-tools', '--no-skills', '--no-context-files', '--no-prompt-templates']
        if exact_session:
            argv.extend(['--session', fixture['file']])
            receipt.update(qualification_scope='saved-session-idle-resume', saved_session_idle_resume_qualified=False,
                           expected_native={'id': fixture['id'], 'file': fixture['file'], 'cwd': str(cwd)})
        else:
            argv.extend(['--session-dir', str(sessions)])
        assert not any(flag in argv for flag in ('-e', '--extension', '--no-extensions'))
        receipt['native_argv'] = argv
        began = time.monotonic()
        pid, master = pty.fork()
        if pid == 0:
            if not os.isatty(0) or not os.isatty(1):
                os._exit(126)
            os.chdir(cwd)
            os.execvpe(node, argv, env)
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack('HHHH', 40, 120, 0, 0))
        os.set_blocking(master, False)
        selector.register(master, selectors.EVENT_READ, 'pty')
        peers, packets, wire_trace = {}, [], []
        def trace(stage):
            wire_trace.append({'stage': stage, 'elapsed_ms': (time.monotonic() - began) * 1000})
        screen, screen_hash = bytearray(), hashlib.sha256()
        child_status = None

        def child_poll():
            nonlocal child_status
            if child_status is None:
                seen, status = os.waitpid(pid, os.WNOHANG)
                if seen:
                    child_status = os.waitstatus_to_exitcode(status)
            return child_status

        def pump(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                for key, _ in selector.select(min(0.05, max(0, end - time.monotonic()))):
                    if key.data == 'listener':
                        peer, _ = listener.accept()
                        trace('connection_accepted')
                        peer.setblocking(False)
                        peers[peer] = bytearray()
                        selector.register(peer, selectors.EVENT_READ, 'peer')
                    elif key.data == 'pty':
                        try:
                            data = os.read(master, 65536)
                        except BlockingIOError:
                            continue
                        except OSError:
                            data = b''
                        if not data:
                            try: selector.unregister(master)
                            except KeyError: pass
                        else:
                            screen_hash.update(data)
                            if len(screen) < 2 * 1024 * 1024:
                                screen.extend(data[:2 * 1024 * 1024 - len(screen)])
                    else:
                        peer = key.fileobj
                        try:
                            data = peer.recv(65536)
                        except BlockingIOError:
                            continue
                        except ConnectionResetError:
                            data = b''
                        if not data:
                            trace('connection_closed')
                            selector.unregister(peer)
                            peer.close()
                            peers.pop(peer, None)
                            continue
                        peers[peer].extend(data)
                        if len(peers[peer]) > 32768:
                            raise AssertionError('unbounded observer wire frame')
                        while b'\n' in peers[peer]:
                            line, _, tail = peers[peer].partition(b'\n')
                            peers[peer] = bytearray(tail)
                            row = json.loads(line)
                            if row['method'] == 'hello':
                                trace('hello_received')
                                if set(row['params']) != {'client', 'observation_context'}:
                                    raise AssertionError('unexpected identity or authority fields')
                                result = {'provides': ['ability/vqro.terminal-observation@1'], 'observation': {
                                    'verified': True, 'resource': 'r-tui', 'provider': 'fake',
                                    'terminal_incarnation': 'inc-1', 'context_id': 'ctx-1', 'epoch': 'e1'}}
                            else:
                                if row['method'] != 'terminal.observe' or row['params']['stream'] != 'agent-session':
                                    raise AssertionError('unexpected observer authority/stream')
                                trace('publication_received')
                                packets.append(row['params']['payload'])
                                result = {'outcome': 'observed', 'seq': len(packets)}
                            try:
                                peer.sendall((json.dumps({'id': row['id'], 'result': result}) + '\n').encode())
                                trace('hello_reply_sent' if row['method'] == 'hello' else 'publication_reply_sent')
                            except (BrokenPipeError, ConnectionResetError):
                                pass  # shutdown write can precede process exit; no fabricated ACK or event
                child_poll()
        def key(data, settle=0.1):
            if child_status is not None or model_audit.exists():
                raise ControlFailure('native_tui_not_idle_or_model_turn_attempted')
            os.write(master, data)
            pump(settle)

        def command(text):
            if text not in ('/new', '/resume', '/fork', '/reload'):
                raise AssertionError('only native lifecycle commands are permitted')
            for character in text:
                key(character.encode(), 0.025)
            key(b'\r', 0.4)

        def observed(kind, source, timeout=6):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if model_audit.exists():
                    raise ControlFailure('native_model_turn_attempted')
                item = next((item for item in packets if item.get('event') == kind and item.get('source') == source), None)
                if item:
                    pump(0.15)  # idle publication ACK before the next control, not a shutdown delay
                    return item
                if child_status is not None:
                    break
                pump(0.1)
            raise ControlFailure('native_tui_control_unqualified_' + source)

        try:
            deadline = time.monotonic() + 12
            start = None
            while time.monotonic() < deadline and child_status is None:
                pump(0.1)
                start = next((item for item in packets if item.get('event') == 'start' and item.get('source') == 'startup'), None)
                if start and audit.is_file():
                    break
            if not start or not audit.is_file() or child_status is not None:
                receipt['reason'] = 'no_model_free_tui_start'
            else:
                receipt['startup_ms'] = (time.monotonic() - began) * 1000
                native = json.loads(audit.read_text(encoding='utf-8'))
                receipt['native_context'] = native
                receipt['autoload_start_qualified'] = (native.get('mode') == 'tui' and native.get('has_ui') is True
                    and native.get('is_idle') is True and start.get('profile') == identity and start.get('root') == 'native-root'
                    and start.get('native_mode') == 'tui'
                    and start.get('session', {}).get('cwd') == str(cwd) and bool(start.get('session', {}).get('id')))
                pump(1.5)  # let the real renderer and publication ACK settle; not a native shutdown wait
                if exact_session:
                    expected_native = receipt['expected_native']
                    receipt['ordinary_extension_loaded'] = other_extension.is_file()
                    receipt['actual_start_native'] = start.get('session')
                    matches = start.get('session') == expected_native
                    if (receipt['autoload_start_qualified'] and matches and receipt['ordinary_extension_loaded']
                            and child_status is None and not model_audit.exists()):
                        key(b'\x04')
                        receipt['normal_quit_control'] = 'ctrl-d-empty-editor'
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline and child_status is None:
                            pump(0.1)
                        pump(0.1)
                        end = next((item for item in packets if item.get('event') == 'end' and item.get('source') == 'quit'
                                    and item.get('session') == expected_native and item.get('native_mode') == 'tui'), None)
                        receipt['actual_end_native'] = end.get('session') if end else None
                        receipt['start_end_qualified'] = child_status == 0 and end is not None and not model_audit.exists()
                        receipt['saved_session_idle_resume_qualified'] = receipt['start_end_qualified']
                        receipt['qualified'] = receipt['saved_session_idle_resume_qualified']
                        receipt['qualification_status'] = 'qualified' if receipt['qualified'] else 'not-qualifiable'
                        receipt['tested_events'] = ['saved-session-start', 'normal-quit'] if receipt['qualified'] else ['saved-session-start']
                        receipt['reason'] = None if receipt['qualified'] else 'exact_session_normal_quit_unqualified'
                        # This receipt does not borrow transition/core/bundle/installer evidence.
                    else:
                        receipt['reason'] = 'exact_session_identity_idle_or_autoload_mismatch'
                elif receipt['autoload_start_qualified'] and child_status is None and not model_audit.exists():
                    def ensure(condition, reason):
                        if not condition:
                            raise ControlFailure(reason)
                    try:
                        receipt['tested_events'] = ['start']
                        ensure(start['session']['id'] != fixture['id'], 'startup_must_be_fresh_not_fixture_resume')
                        command('/new')
                        new = observed('start', 'new')
                        changed = observed('transition', 'new')
                        ensure(new['session']['id'] != start['session']['id'] and changed['session']['id'] == start['session']['id'],
                               'new_identity_mismatch')
                        ensure(new.get('previous', {}).get('file') == start['session'].get('file'), 'new_continuity_mismatch')
                        receipt['tested_events'].append('new')
                        command('/resume')
                        pump(0.8)  # native session picker: exactly one private persisted fixture
                        key(b'\r')
                        resumed = observed('start', 'resume')
                        changed = observed('transition', 'resume')
                        ensure(resumed['session']['id'] == fixture['id'] and changed['session']['id'] == new['session']['id'],
                               'resume_identity_mismatch')
                        ensure(resumed.get('previous', {}).get('file') == new['session'].get('file'), 'resume_continuity_mismatch')
                        receipt['tested_events'].append('resume')
                        command('/fork')
                        pump(0.5)  # native message picker: one private generated user entry
                        key(b'\r')
                        forked = observed('start', 'fork')
                        changed = observed('transition', 'fork')
                        ensure(forked['session']['id'] != fixture['id'] and changed['session']['id'] == fixture['id'],
                               'fork_identity_mismatch')
                        ensure(forked.get('previous', {}).get('file') == resumed['session'].get('file'), 'fork_continuity_mismatch')
                        receipt['tested_events'].append('fork')
                        key(b'\x03', 0.6)  # one native clear key discards the fixture draft; it is NEVER submitted
                        command('/reload')
                        reloaded = observed('start', 'reload')
                        changed = observed('transition', 'reload')
                        ensure(reloaded['session']['id'] == forked['session']['id'] and changed['session']['id'] == forked['session']['id'],
                               'reload_identity_mismatch')
                        ensure('previous' not in reloaded, 'reload_is_not_previous_file_continuity')
                        receipt['tested_events'].append('reload')
                        receipt['transitions_qualified'] = True
                        key(b'\x04')  # native empty-editor Ctrl-D; never a conversation/login input
                        receipt['normal_quit_control'] = 'ctrl-d-empty-editor'
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline and child_status is None:
                            pump(0.1)
                        pump(0.1)
                        end = next((item for item in packets if item.get('event') == 'end' and item.get('source') == 'quit'
                                    and item.get('session', {}).get('id') == reloaded['session']['id']), None)
                        receipt['start_end_qualified'] = child_status == 0 and end is not None and not model_audit.exists()
                        if receipt['start_end_qualified']:
                            receipt['tested_events'].append('normal-quit')
                        ensure(all(item.get('native_mode') == 'tui' for item in packets), 'native_tui_payload_mode_mismatch')
                        receipt['lifecycle_qualified'] = receipt['transitions_qualified'] and receipt['start_end_qualified']
                        receipt['qualified'] = receipt['lifecycle_qualified']
                        receipt['qualification_status'] = 'qualified' if receipt['qualified'] else 'not-qualifiable'
                        receipt['reason'] = None if receipt['qualified'] else 'normal_tui_quit_unqualified'
                    except ControlFailure as error:
                        receipt['reason'] = str(error)
                else:
                    receipt['reason'] = 'tui_not_idle_or_requires_model_turn'
            audit_state = None
            if audit.is_file():
                try:
                    audit_state = json.loads(audit.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    audit_state = {'read_error': True}
            receipt['diagnostics'] = publication_diagnostics(wire_trace, audit_state, other_extension.is_file(), bytes(screen), installed)
            receipt['model_turns'] = int(model_audit.exists())
            receipt['exit_code'] = child_status
            receipt['rendered_tui_bytes'] = len(screen)
            receipt['screen_sha256'] = screen_hash.hexdigest()
            if not receipt['tested_events'] and start:
                receipt['tested_events'] = ['start']
            receipt['packets'] = [{'event': item.get('event'), 'source': item.get('source'),
                                  'profile': item.get('profile'), 'root': item.get('root'),
                                  'native_mode': item.get('native_mode')} for item in packets]
            return receipt
        finally:
            if child_poll() is None:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
            for peer in peers:
                peer.close()
            selector.close()
            listener.close()
            os.close(master)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('package')
    parser.add_argument('profile', choices=('pi', 'pi1'))
    parser.add_argument('--exact-session', action='store_true')
    args = parser.parse_args()
    print(json.dumps(run(args.package, args.profile, args.exact_session), separators=(',', ':')))
