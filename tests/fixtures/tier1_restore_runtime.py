#!/usr/bin/env python3
"""Fake native tier-1 CLI for private restore E2E; never invokes a model."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import uuid

runtime, root, *args = sys.argv[1:]
root = Path(root)
if runtime == 'claude':
    ident = args[args.index('--resume') + 1] if '--resume' in args else str(uuid.uuid4())
    settings = json.loads(Path(args[args.index('--settings') + 1]).read_text())
    command = settings['hooks']['SessionStart'][0]['hooks'][0]['command']
    subprocess.run(command, shell=True, input=json.dumps({'hook_event_name': 'SessionStart',
                   'source': 'resume' if '--resume' in args else 'startup',
                   'session_id': ident, 'cwd': os.getcwd()}), text=True, check=True)
else:
    assert '-e' in args and Path(args[args.index('-e') + 1]).is_file()
    session_file = Path(args[args.index('--session') + 1]) if '--session' in args else root / ('pi-' + uuid.uuid4().hex + '.jsonl')
    ident = json.loads(session_file.read_text())['id'] if session_file.exists() else str(uuid.uuid4())
    session_file.write_text(json.dumps({'id': ident}))
    with socket.socket(socket.AF_UNIX) as conn:
        conn.connect(os.environ['VQRO_SOCKET'])
        reader = conn.makefile('rb')
        seq = 0

        def call(method, params):
            global seq
            seq += 1
            conn.sendall((json.dumps({'jsonrpc': '2.0', 'id': seq, 'method': method, 'params': params}) + '\n').encode())
            while True:
                reply = json.loads(reader.readline())
                if reply.get('id') == seq:
                    if 'error' in reply:
                        raise RuntimeError(reply['error'])
                    return reply['result']

        call('hello', {'client': 'fake-native-pi', 'identity': {'kind': 'principal', 'principal': os.environ['VQRO_PRINCIPAL']}})
        key = 'doc/agents/terminals/' + os.environ['VQRO_AGENT']
        row = call('workspace.get', {'key': key})
        value = dict(row['value'], session={'id': ident, 'file': str(session_file), 'cwd': os.getcwd()})
        call('workspace.apply', {'ops': [{'op': 'set', 'key': key, 'expect': row['version'], 'value': value}]})
with (root / 'native-launches.jsonl').open('a') as log:
    log.write(json.dumps({'runtime': runtime, 'argv': args, 'session': ident, 'cwd': os.getcwd(),
                          'principal': os.environ.get('VQRO_PRINCIPAL'), 'terminal': os.environ.get('VQRO_AGENT')}) + '\n')
while True:
    time.sleep(60)  # idle forever; no prompt read and no model/tool API
