#!/usr/bin/env python3
"""Private e2e wrapper: hold a real collections generation after its marker commit.

The owner must replace the declaration and observe this process exit. There is no
release/retry path, simulated migration, product fault switch or native agent input.
"""
import json
import os
from pathlib import Path
import runpy
import socket
import sys

script, endpoint = Path(sys.argv[1]).resolve(), sys.argv[2]
sys.path.insert(0, str(script.parent))
from vqro_ext import Extension

original_apply = Extension.apply
held = False


def apply(self, ops, note, **kwargs):
    global held
    result = original_apply(self, ops, note, **kwargs)
    if not held and any(op.get('key') == 'doc/collections/default-collapsed-migration'
                        and op.get('op') == 'set' for op in ops):
        held = True
        birth = Path('/proc/self/stat').read_bytes().rsplit(b')', 1)[1].split()[19].decode()
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(30)
            connection.connect(endpoint)
            state = self.snapshot_header['extensions'][self.public_name]
            connection.sendall(json.dumps({'pid': os.getpid(), 'birth': birth,
                                            'actual_author': self.info['actual_author'],
                                            'actor': self.info['actor'], 'principal': self.info['principal'],
                                            'epoch': self.epoch, 'generation': state['generation'],
                                            'spec_version': state['spec_version']}).encode() + b'\n')
            # No continuation after the marker: only a real supervised replacement can finish.
            connection.recv(1)
            raise RuntimeError('marker barrier closed without observed supervised replacement')
    return result


Extension.apply = apply
sys.argv = [str(script)]
runpy.run_path(str(script), run_name='__main__')
