"""Credential-free Pi RPC lifecycle fixture; no core/model/auth access."""
import json
import os
import signal
import sys
import time

if '--version' in sys.argv:
    print('fixture-pi-exit')
    sys.exit(0)
mode = sys.argv[1]
if mode == 'early23':
    sys.exit(23)
for line in sys.stdin:
    command = json.loads(line)
    if command['type'] == 'get_state':
        print(json.dumps({'type': 'response', 'id': command['id'], 'command': 'get_state',
                          'success': True, 'data': {'sessionId': 'private-fixture'}}), flush=True)
    elif command['type'] == 'get_commands':
        # A completed native turn is not evidence of a clean process exit.
        for event in ({'type': 'agent_start'}, {'type': 'message_end', 'message': {
                'role': 'assistant', 'content': [{'type': 'text', 'text': 'fixture turn complete'}],
                'stopReason': 'stop'}}, {'type': 'agent_end', 'messages': [], 'willRetry': False},
                {'type': 'agent_settled', 'aborted': False}):
            print(json.dumps(event), flush=True)
        if mode == 'protocol':
            print('not JSON', flush=True)
            time.sleep(30)
        elif mode == 'eof':
            os.close(1)
            time.sleep(30)
        elif mode == 'signal':
            os.kill(os.getpid(), signal.SIGTERM)
        else:
            sys.exit(23 if mode == 'exit23' else 0)
