"""Credential-free Pi RPC lifecycle fixture; no core/model/auth access."""
import json
import os
import signal
import sys

if '--version' in sys.argv:
    print('fixture-pi-exit')
    sys.exit(0)
mode = sys.argv[1]
if mode in ('diagnostics', 'early-diagnostics'):
    sys.stderr.write('earlier detail\n' * 10 + '\x1b[31mfixture native failure\x1b[0m\nAuthorization: Bearer fixture-credential\nAPI_KEY=fixture-key\ncredential:\nprofile-owned-value\nindented continuation\n')
    sys.stderr.flush()
if mode == 'early-diagnostics':
    # A metadata roundtrip in the normal diagnostic mode is the capture barrier;
    # this startup variant deliberately provides no such complete-drain guarantee.
    sys.exit(23)
if mode == 'early23':
    sys.exit(23)
for line in sys.stdin:
    command = json.loads(line)
    if command['type'] == 'get_state':
        data = {'sessionId': 'private-fixture'}
        if mode == 'oversized-state':
            data['extra'] = 'x' * 1200000
        print(json.dumps({'type': 'response', 'id': command['id'], 'command': 'get_state',
                          'success': True, 'data': data}), flush=True)
        if mode == 'oversized-state':
            sys.stdin.read()  # startup verification refuses; the bridge owns teardown
    elif command['type'] == 'get_commands':
        # A completed native turn is not evidence of a clean process exit.
        for event in ({'type': 'agent_start'}, {'type': 'message_end', 'message': {
                'role': 'assistant', 'content': [{'type': 'text', 'text': 'fixture turn complete'}],
                'stopReason': 'stop'}}, {'type': 'agent_end', 'messages': [], 'willRetry': False},
                {'type': 'agent_settled', 'aborted': False}):
            print(json.dumps(event), flush=True)
        if mode == 'protocol':
            print('not JSON', flush=True)
            sys.stdin.read()  # wait on the bridge-owned pipe, until teardown
        elif mode == 'eof':
            os.close(1)
            sys.stdin.read()
        elif mode == 'signal':
            os.kill(os.getpid(), signal.SIGTERM)
        else:
            sys.exit(int(mode[4:]) if mode in ('exit23', 'exit71', 'exit72') else 23 if mode == 'diagnostics' else 0)
