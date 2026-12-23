"""Opt-in real Pi1.5.2 + Rust bridge path/queue regression, with an offline public provider.

python3 tests/pi_path_send_real.py --run --bin <target>/debug --hc <hc>
Uses a private user/process/network namespace; no credentials, paid model or live service.
"""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
import traceback
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]
PACKAGE = Path(os.environ.get('PI_TEST_PACKAGE', str(Path.home() / '.local/share/pi1/node_modules/@earendil-works/pi-coding-agent')))
CLI = PACKAGE / 'dist/bundle/cli.js'
PATH_TEXT = '/srv/private/x.zip please look'
WORD_TEXT = '/unknown-private-word please look'


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def lines(path):
    if not path.exists():
        return []
    # The launched binary's separate --version probe shares this wrapper; retain only complete JSON records.
    return [json.loads(line) for line in path.read_text().splitlines() if line.startswith('{') and line.endswith('}')]


def run(args):
    assert args.parent_net != os.readlink('/proc/self/ns/net')
    assert not any(key.startswith('HERDR_') for key in os.environ)
    assert json.loads((PACKAGE / 'package.json').read_text())['version'] == '1.5.2'
    sys.path[:0] = [str(REPO / 'tests'), str(REPO / 'extensions')]
    from pi_provider_e2e import E2E, identity, live
    from extension_layout import install_extensions
    options = SimpleNamespace(isolated_root=args.inside, vqro=args.bin / 'vqro', hc=args.hc,
                              agents_extension=True, rust_bridge=True)
    test = E2E(options)
    root = test.root
    receipt = {'Pi_version': '1.5.2', 'Pi_CLI': str(CLI), 'result': 'FAIL',
               'bridge_sha256': hashlib.sha256((args.bin / 'vqro-bridge-pi').read_bytes()).hexdigest(),
               'harness_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
               'scope': 'real Pi and bridge; private namespace, offline public provider, no external model or credentials'}

    def effect(name, values):
        return test.call('command.invoke', {'name': name, 'args': values})

    def panel(rid):
        return test.snapshot()['live']['agents-' + rid]

    def queue(rid):
        return [row for row in walk(panel(rid)) if str(row.get('id', '')).startswith('send:')]

    try:
        subprocess.run(['/usr/bin/ip', 'link', 'set', 'lo', 'up'], check=True, capture_output=True)
        (root / 'release').touch()
        (root / 'agent/settings.json').write_text(json.dumps({'retry': {'enabled': False}, 'compaction': {'enabled': False}}))
        fixture = root / 'offline.ts'
        source = (REPO / 'tests/fixtures/pi_real_barrier.ts').read_text()
        source = source.replace('trace("input", { text: event.text });',
                                'trace("input", { text: event.text }); if(event.text==="QUEUE-EDIT-SEED") return {action:"transform",text:null};')
        if args.queue_dismiss:
            # A declared path-shaped native command lets literal agents.send produce a real no-effect refusal.
            source = source.replace('trace("loaded", { pid: process.pid });',
                                    'trace("loaded", { pid: process.pid }); pi.registerCommand("srv/x/refused.zip", {handler:async()=>{}});')
        fixture.write_text(source)
        wrapper = root / 'pi152'
        wrapper.write_text('#!' + sys.executable + '\nimport os,sys,subprocess,threading\n'
            'env=dict(os.environ,PI_CODING_AGENT_DIR=' + repr(str(root / 'agent')) + ',A1_REAL_ROOT=' + repr(str(root)) + ',PI_SKIP_VERSION_CHECK="1")\n'
            'env.pop("AWS_PROFILE",None);env.pop("AWS_BEARER_TOKEN_BEDROCK",None)\n'
            'child=subprocess.Popen(["/usr/bin/node",' + repr(str(CLI)) + ']+sys.argv[1:]+["-e",' + repr(str(fixture)) + '],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=open(' + repr(str(root / 'native-stderr.log')) + ',"ab"),env=env)\n'
            'def copy():\n for line in sys.stdin.buffer:\n  with open(' + repr(str(root / 'native-input.jsonl')) + ',"ab") as f:f.write(line)\n  child.stdin.write(line);child.stdin.flush()\n child.stdin.close()\n'
            'threading.Thread(target=copy,daemon=True).start()\n'
            'try:\n for line in child.stdout:\n  with open(' + repr(str(root / 'native-output.jsonl')) + ',"ab") as f:f.write(line)\n  sys.stdout.buffer.write(line);sys.stdout.buffer.flush()\n sys.exit(child.wait())\n'
            'finally:\n if child.poll() is None:child.terminate();child.wait(timeout=3)\n')
        wrapper.chmod(0o700)
        install_extensions(REPO / 'extensions', root / 'ext', defaults=False,
                           include=('*.py', 'manifests/*.json', 'pi_bridge/**', 'pi_accounts/**'))
        test.env['VQRO_PRINCIPAL'] = 'owner'
        test.start()
        test.hc_process = identity(test.hc('server', 'start')['pid'])
        values = {'extension/' + name: {'enabled': True, 'argv': [sys.executable, str(root / 'ext' / (module + '.py'))]}
                  for name, module in [('agents', 'agents'), ('pi', 'pi'), ('tabs', 'tabs'), ('panes', 'panes')]}
        values['doc/settings/pi'] = {'runtimes': [{'name': 'private-pi152', 'argv': [str(wrapper), '--mode', 'rpc',
                                                    '--provider', 'a1-offline', '--model', 'barrier', '--thinking', 'off']}]}
        snapshot = test.snapshot()
        test.call('workspace.apply', {'ops': [{'op': 'set', 'key': key, 'value': value,
                   'expect': snapshot['entries'].get(key, {}).get('version', 0)} for key, value in values.items()]})
        test.wait(lambda: {'pi.new', 'agents.compose'} <= {row['name'] for row in test.call('command.list')['commands'] if row.get('available')}, 'extensions')
        created = effect('pi.new', {'runtime': 'private-pi152', 'cwd': str(root / 'work')})
        rid = created['agent']
        receipt['created'] = created
        test.wait(lambda: any(row.get('type') == 'composer' for row in walk(panel(rid))) and
                  test.resource(rid)['data']['agent']['state'] == 'idle', 'real native inventory')

        def compose(text, **extra):
            row = next(row for row in walk(panel(rid)) if row.get('type') == 'composer')
            return effect('agents.compose', dict(row['args'], text=text, mode='auto', **extra))

        # Establish exact native behavior independently of the bridge's slash guard.
        direct = subprocess.Popen(['/usr/bin/node', str(CLI), '--mode', 'rpc', '--no-session', '--provider', 'a1-offline',
                                   '--model', 'barrier', '--thinking', 'off', '-e', str(fixture)], cwd=root / 'work',
                                  env=dict(test.env, PATH='/usr/bin:/bin', PI_CODING_AGENT_DIR=str(root / 'agent'),
                                           A1_REAL_ROOT=str(root), PI_SKIP_VERSION_CHECK='1'),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(root / 'direct-stderr.log', 'wb'))
        try:
            native = []
            for text in (PATH_TEXT, WORD_TEXT):
                direct.stdin.write((json.dumps({'id': 'native-path', 'type': 'prompt', 'message': text}) + '\n').encode())
                direct.stdin.flush()
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if not select.select([direct.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                        raise AssertionError('native prompt did not settle')
                    row = json.loads(direct.stdout.readline())
                    native.append(row)
                    if row.get('type') == 'agent_end':
                        break
            receipt['direct_native'] = native
            users = [row['message']['content'] for row in native if row.get('type') == 'message_end' and row['message'].get('role') == 'user']
            assert users == [[{'type': 'text', 'text': text}] for text in (PATH_TEXT, WORD_TEXT)], users
        finally:
            direct.terminate()
            direct.wait(timeout=4)

        for text in (PATH_TEXT, WORD_TEXT, 'File: ' + PATH_TEXT):
            reply = compose(text)
            test.wait(lambda: any(row.get('type') == 'message_end' and row['message'].get('role') == 'user' and
                      row['message'].get('content') == [{'type': 'text', 'text': text}] for row in lines(root / 'native-output.jsonl')) and
                      test.resource(rid)['data']['agent']['state'] == 'idle', 'exact bridge user message')
            test.wait(lambda: not queue(rid), 'exact user-message correlation retires queue row')
            receipt.setdefault('submissions', []).append({'text': text, 'reply': reply, 'panel': panel(rid)})

        before = len([row for row in lines(root / 'native-input.jsonl') if row.get('type') == 'prompt'])
        refused = test.call('command.invoke', {'name': 'agents.compose', 'args': dict(next(row for row in walk(panel(rid)) if row.get('type') == 'composer')['args'], text='/quit', mode='auto')}, allow_error=True)
        assert refused.returncode and 'Not sent:' in refused.stderr and '— next:' in refused.stderr
        assert not queue(rid)
        assert len([row for row in lines(root / 'native-input.jsonl') if row.get('type') == 'prompt']) == before
        receipt['quit_refusal'] = refused.stderr

        # Fault-inject an invalid input transform in real Pi: failed ACK, not invented no-effect proof.
        first = compose('QUEUE-EDIT-SEED')
        test.wait(lambda: queue(rid) and 'Not confirmed' in queue(rid)[0]['text'], 'native failed prompt receipt')
        stable_id = queue(rid)[0]['id']
        second = effect('agents.send_retry', {'resource': rid, 'delivery': first['delivery'], 'value': True})
        assert second['delivery'] != first['delivery']
        test.wait(lambda: len(queue(rid)) == 1 and queue(rid)[0]['id'] == stable_id and 'Not confirmed' in queue(rid)[0]['text'], 'retry settles in same row')
        def resize_native(width):
            test.ui('resize-window', '-t', 'ui:0', '-x', str(width), '-y', '24')
            # tmux resize does not acknowledge the TUI redraw; its single-cell bottom border follows the popup.
            test.wait(lambda: any(line.startswith('└') and line.endswith('┘') and len(line) == width
                                  for line in test.ui('capture-pane', '-p', '-t', 'ui:0.0').splitlines()),
                      f'native UI redrawn at {width} columns', timeout=10)

        def capture_editor(delivery, label, text, button, typed_path=None):
            key = 's' if label == 'edit-waiting' else 'e'
            menu_label = 'Edit waiting fixture' if key == 's' else 'Edit unconfirmed fixture'
            test.call('workspace.apply', {'ops': [{'op': 'set', 'key': 'binding/path-edit-' + key,
                'value': {'key': key, 'label': menu_label, 'command': 'agents.send_edit', 'args': {'resource': rid, 'delivery': delivery}}}]})
            if test.ui_running:
                previous_server = identity(int(test.ui('display-message', '-p', '-t', 'ui:0.0', '#{pid}').strip()))
                test.stop_ui()
                test.wait(lambda: not live(previous_server), 'previous private tmux server exited', timeout=10)
            if not test.ui_running:
                test.ui('new-session', '-d', '-s', 'ui', '-x', '80', '-y', '24', '/usr/bin/env', '-i',
                        *[key + '=' + value for key, value in test.env.items()], str(args.bin / 'vqro'), 'tui')
                test.ui_running = True
                test.ui_frame('initial', 'vqro')
            test.ui('send-keys', '-t', 'ui:0.0', 'C-g', key)
            capture_tag = label
            for width in (80, 40):
                resize_native(width)
                screen = test.ui_frame(label + '-' + str(width), 'Edit queued message', text, button)
                # Rust paints a reversed-cell software cursor (src/tui/panel.rs), not the terminal cursor.
                def focused():
                    raw = test.ui('capture-pane', '-p', '-e', '-t', 'ui:0.0')
                    (root / ('ui-' + capture_tag + '-' + str(width) + '.ansi')).write_text(raw)
                    for y, line in enumerate(raw.splitlines()):
                        plain = re.sub(r'\x1b\[[0-9;]*m', '', line)
                        ends = {match.end() for match in re.finditer(re.escape(text), plain)}
                        if not ends:
                            continue
                        x, reverse = 0, False
                        for token in re.split(r'(\x1b\[[0-9;]*m)', line):
                            if token.startswith('\x1b['):
                                # Skip color payloads: 38/48;2;r;g;b or 38/48;5;n are not SGR modifiers.
                                codes = [int(code or 0) for code in token[2:-1].split(';')]
                                i = 0
                                while i < len(codes):
                                    code = codes[i]
                                    if code in (38, 48) and i + 1 < len(codes):
                                        i += 5 if codes[i + 1] == 2 else 3
                                        continue
                                    if code == 0: reverse = False
                                    if code == 7: reverse = True
                                    if code == 27: reverse = False
                                    i += 1
                            else:
                                for char in token:
                                    if x in ends and reverse:
                                        return {'x': x, 'y': y, 'software_cursor': True}
                                    x += 1
                    return None
                cursor = test.wait(focused, 'editor focused with cursor at literal text end')
                receipt.setdefault('captures', []).append({'width': width, 'file': 'ui-' + label + '-' + str(width) + '.txt', 'cursor': cursor})
            test.ui('resize-window', '-t', 'ui:0', '-x', '80', '-y', '24')
            if typed_path is None:
                test.ui('send-keys', '-t', 'ui:0.0', 'Escape', 'Escape')
                return
            test.ui('send-keys', '-t', 'ui:0.0', 'End', *(['BSpace'] * len(text)))
            test.ui('send-keys', '-t', 'ui:0.0', '-l', '/')
            text, width, capture_tag = '/', 80, label + '-slash'
            test.wait(focused, 'typing slash inserts into focused popup composer, not its filter')
            test.ui_frame(label + '-slash-80', 'Edit queued message', button)
            test.ui('send-keys', '-t', 'ui:0.0', '-l', typed_path[1:])
            text, capture_tag = typed_path, label + '-path'
            for width in (80, 40):
                test.ui('resize-window', '-t', 'ui:0', '-x', str(width), '-y', '24')
                test.ui_frame(label + '-path-' + str(width), 'Edit queued message', typed_path, button)
                cursor = test.wait(focused, 'typed leading path retained with cursor at its end')
                receipt['captures'].append({'width': width, 'file': 'ui-' + capture_tag + '-' + str(width) + '.txt',
                                            'cursor': cursor, 'typed_slash_inserted': True, 'path': typed_path})
            test.ui('send-keys', '-t', 'ui:0.0', 'Enter')

        capture_editor(second['delivery'], 'edit-unconfirmed', 'QUEUE-EDIT-SEED', 'Send again')
        popup = test.snapshot()['live']['agents-send-edit-' + rid]
        editor = next(row for row in walk(popup) if row.get('type') == 'composer')
        assert editor['prefill'] == 'QUEUE-EDIT-SEED' and editor.get('autofocus')
        edited_text = '/srv/private/edited.zip please look'
        third = effect('agents.compose', dict(editor['args'], text=edited_text))
        assert third['delivery'] != second['delivery']
        test.wait(lambda: not queue(rid) and any(row.get('type') == 'message_end' and row['message'].get('content') == [{'type': 'text', 'text': edited_text}]
                  for row in lines(root / 'native-output.jsonl')), 'edited path delivered, one row retired')
        receipt['replacement'] = {'row_id': stable_id, 'deliveries': [first['delivery'], second['delivery'], third['delivery']], 'popup': popup}
        keyboard_seed = compose('QUEUE-EDIT-SEED')
        test.wait(lambda: queue(rid) and 'Not confirmed' in queue(rid)[0]['text'], 'keyboard resend source')
        keyboard_path = '/srv/x/file.md please check'
        capture_editor(keyboard_seed['delivery'], 'edit-resend-typed', 'QUEUE-EDIT-SEED', 'Send again', typed_path=keyboard_path)
        test.wait(lambda: not queue(rid) and any(row.get('type') == 'message_end' and row['message'].get('content') == [{'type': 'text', 'text': keyboard_path}]
                  for row in lines(root / 'native-output.jsonl')), 'keyboard Enter resends exact leading path')
        receipt['keyboard_resend'] = {'path': keyboard_path, 'native_exact_user_message': True, 'queue_retired': True}
        held = compose('LOCAL-HELD-SAVE', _choose=True)
        before = len([row for row in lines(root / 'native-input.jsonl') if row.get('type') == 'prompt'])
        save_path = '/srv/x/save.md please check'
        capture_editor(held['delivery'], 'edit-waiting', 'LOCAL-HELD-SAVE', 'Save', typed_path=save_path)
        test.wait(lambda: len(queue(rid)) == 1 and save_path in queue(rid)[0]['text'], 'keyboard Enter saves leading path locally')
        delivery = next(action['args']['delivery'] for action in queue(rid)[0]['actions'] if action['text'] == 'Edit')
        saved = effect('agents.delivery_status', {'resource': rid, 'delivery': delivery})
        assert saved['stage'] == 'choosing'
        assert len([row for row in lines(root / 'native-input.jsonl') if row.get('type') == 'prompt']) == before
        receipt['local_save'] = dict(saved, path=save_path, native_prompts_unchanged=True)
        if args.queue_dismiss:
            refused_path = '/srv/x/refused.zip please check'
            refused = test.call('command.invoke', {'name': 'agents.send', 'args': {'resource': rid, 'mode': 'start', 'text': refused_path}}, allow_error=True)
            assert refused.returncode and 'agent.command' in refused.stderr
            pending = compose('QUEUE-EDIT-SEED')
            test.wait(lambda: any('Not confirmed' in row['text'] for row in queue(rid)), 'unconfirmed row for local dismissal')
            preview = effect('agents.queue_dismiss', {'resource': rid, 'preview': True})
            assert len(preview['would_remove']) == 2 and not preview['removed'] and preview['confirmation_required']
            effect('agents.command', {'resource': rid, 'name': 'get_state'})  # ordered native empty-count observation
            facts = test.resource(rid)['data']['agent']
            queue_args = {'resource': rid, 'op': 'agent.queue', 'args': {'v': 0, 'epoch': facts['epoch'], 'action': 'list'}}
            native_before = test.call('resource.invoke', queue_args)['data']
            mutation_types = {'prompt', 'steer', 'follow_up', 'clear_queue', 'abort', 'new_session'}
            before_mutations = [row for row in lines(root / 'native-input.jsonl') if row.get('type') in mutation_types]

            def clear_click():
                screen = test.ui('capture-pane', '-p', '-t', 'ui:0.0').splitlines()
                y, line = next((y, line) for y, line in enumerate(screen) if 'Queue ·' in line and 'Clear' in line)
                # This header's prefix contains only single-cell borders/ASCII/queue punctuation.
                x = line.index('Clear') + 2
                test.ui('send-keys', '-t', 'ui:0.0', '-l', f'\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m')

            for width in (80, 40):
                resize_native(width)
                name = 'queue-clear-' + str(width)
                screen = test.ui_frame(name, 'not confirmed', 'Clear')
                header = next(line for line in screen.splitlines() if 'Queue ·' in line and 'Clear' in line)
                assert 'not confirmed' in header, header  # condition words and action must both fit at 40
                (root / ('ui-' + name + '.ansi')).write_text(test.ui('capture-pane', '-p', '-e', '-t', 'ui:0.0'))
                receipt['captures'].append({'width': width, 'file': 'ui-' + name + '.txt',
                                            'ansi': 'ui-' + name + '.ansi', 'kind': 'queue-clear-header'})
            clear_click()
            for width in (80, 40):
                resize_native(width)
                name = 'queue-clear-confirm-' + str(width)
                test.ui_frame(name, '1 message may have arrived', 'Cancel', 'Clear from list')
                (root / ('ui-' + name + '.ansi')).write_text(test.ui('capture-pane', '-p', '-e', '-t', 'ui:0.0'))
                receipt['captures'].append({'width': width, 'file': 'ui-' + name + '.txt',
                                            'ansi': 'ui-' + name + '.ansi', 'kind': 'queue-clear-confirmation'})
            test.ui('send-keys', '-t', 'ui:0.0', 'Enter')  # default Cancel
            test.wait(lambda: 'may have arrived' not in test.ui('capture-pane', '-p', '-t', 'ui:0.0'), 'Cancel closes only confirmation')
            assert len(effect('agents.queue_dismiss', {'resource': rid, 'preview': True})['would_remove']) == 2
            clear_click()
            test.ui_frame('queue-dismiss-again', '1 message may have arrived', 'Cancel', 'Clear from list')
            test.ui('send-keys', '-t', 'ui:0.0', 'Down', 'Enter')
            test.wait(lambda: len(queue(rid)) == 1 and save_path in queue(rid)[0]['text'], 'confirmed dismissal removes failed and unknown only')
            after = effect('agents.queue_dismiss', {'resource': rid, 'preview': True})
            assert after['would_remove'] == []
            native_after = test.call('resource.invoke', queue_args)['data']
            after_mutations = [row for row in lines(root / 'native-input.jsonl') if row.get('type') in mutation_types]
            assert native_after == native_before and before_mutations == after_mutations
            delivered = receipt['submissions'][0]['reply']['delivery']
            assert effect('agents.delivery_status', {'resource': rid, 'delivery': delivered})['outcome'] == 'observed'
            receipt['queue_dismiss'] = {'preview': preview, 'after': after, 'native_queue_before': native_before,
                'native_queue_after': native_after, 'native_mutations_unchanged': True, 'delivered_lookup_preserved': delivered,
                'cancel_preserves_rows': True, 'refused_path': refused_path}
        receipt['native_input'] = lines(root / 'native-input.jsonl')
        receipt['native_output'] = lines(root / 'native-output.jsonl')
        receipt['native_trace'] = lines(root / 'native.jsonl')
        receipt['result'] = 'PASS'
    except Exception:
        receipt['error'] = traceback.format_exc()
        print(receipt['error'], file=sys.stderr)
    finally:
        if test.ui_running:
            test.stop_ui()
        test.stop()
        receipt['cleanup'] = 'core stopped; private process namespace reaps all descendants on exit'
        receipt['log'] = test.log
        (root / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
        print(json.dumps({'result': receipt['result'], 'receipt': str(root / 'receipt.json')}))
    return 0 if receipt['result'] == 'PASS' else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--bin', type=Path, required=True)
    parser.add_argument('--hc', type=Path, required=True)
    parser.add_argument('--queue-dismiss', action='store_true', help='also verify local dismissal and native queue non-effects')
    parser.add_argument('--inside', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--parent-net', help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.bin, args.hc = args.bin.resolve(), args.hc.resolve()
    if args.inside:
        return run(args)
    if not args.run or sys.platform != 'linux':
        parser.error('--run and Linux namespaces required; no unisolated fallback')
    # Private roots go under VQRO_REAL_TEST_ROOT when set (e.g. a scratch directory), else the system temp dir.
    parent = Path(os.environ.get('VQRO_REAL_TEST_ROOT') or tempfile.gettempdir())
    parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='real-', dir=parent))
    (root / 'home').mkdir()
    command = ['/usr/bin/unshare', '-Urnpmf', '--kill-child=KILL', '--mount-proc', sys.executable, str(Path(__file__).resolve()),
               '--inside', str(root), '--parent-net', os.readlink('/proc/self/ns/net'), '--bin', str(args.bin), '--hc', str(args.hc)]
    if args.queue_dismiss:
        command.append('--queue-dismiss')
    result = subprocess.run(command, cwd=root, env={'HOME': str(root / 'home'), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8',
                                                 'PI_TEST_PACKAGE': str(PACKAGE)}, timeout=120)
    print(json.dumps({'code': result.returncode, 'root': str(root)}))
    return result.returncode


if __name__ == '__main__':
    raise SystemExit(main())
