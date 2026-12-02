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
    subprocess.run(['node', '--experimental-strip-types', str(Path(__file__).with_name('tier1_restore_pi_report.mjs')),
                    args[args.index('-e') + 1], ident, str(session_file), os.getcwd()], check=True)
with (root / 'native-launches.jsonl').open('a') as log:
    log.write(json.dumps({'runtime': runtime, 'argv': args, 'session': ident, 'cwd': os.getcwd(),
                          'principal': os.environ.get('VQRO_PRINCIPAL'), 'terminal': os.environ.get('VQRO_AGENT')}) + '\n')
while True:
    time.sleep(60)  # idle forever; no prompt read and no model/tool API
