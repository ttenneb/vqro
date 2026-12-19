#!/usr/bin/env python3
"""Private core: retired checker selections cannot churn current setup evidence.

No installed state, backend, native agent or model is used. RPC replies are the barriers.
"""
import argparse
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from unittest import mock

from e2e_sidebar_scale import Client

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'extensions'))
import testing_setup as setup
import testing_unit as unit


def run(binary, scratch):
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='sc-', dir=scratch) as temporary:
        root = Path(temporary)
        current, retired = root / 'current', root / 'retired'
        for name in ('home', 'state', 'runtime', 'current', 'retired'):
            (root / name).mkdir()
        for directory, body in ((current, '# current fixture\n'), (retired, '# retired fixture\n')):
            (directory / 'sample.py').write_text(body)
        image = root / 'fixture-image'
        image.write_text('#!/bin/sh\nexit 0\n')
        image.chmod(0o700)
        socket = root / 'p.sock'
        assert len(os.fsencode(socket)) < 103
        env = {'HOME': str(root / 'home'), 'PATH': os.environ['PATH'],
               'VQRO_STATE_DIR': str(root / 'state'), 'VQRO_SOCKET': str(socket),
               'VQRO_EXTENSIONS_DIR': str(current), 'VQRO_HERDR': '["/bin/false"]',
               'XDG_RUNTIME_DIR': str(root / 'runtime'), 'HC_SOCKET': str(root / 'h.sock'),
               'HC_SESSION': 'setup-closure-fixture', 'PYTHONDONTWRITEBYTECODE': '1'}
        process = subprocess.Popen([str(binary), 'serve', '--fake'], env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        client = None
        try:
            for line in process.stderr:
                if ' listening on ' in line:
                    break
            else:
                raise AssertionError('private core exited before listening')
            client = Client(str(socket))
            hello = client.call('hello', {'client': 'setup-closure-fixture'})
            client.call('workspace.apply', {'ops': [
                {'op': 'set', 'key': 'doc/vqro/extension-install', 'value': {
                    'v': 2, 'base_closure': str(current)}},
                {'op': 'set', 'key': 'extension/sample', 'value': {
                    'enabled': False, 'argv': [str(image), str(current / 'sample.py')]}}]})
            store = setup.SetupStore(root / 'state')

            def refresh(selected):
                snapshot, value = setup.scan(client, hello, root / 'state', selected)
                return store.observe(value, snapshot)

            state = refresh(current)
            generation = state['generation']
            for _ in range(12):
                before = store.path.read_bytes()
                try:
                    refresh(retired)
                except ValueError as failure:
                    assert 'this agent was started before the last install; restart it to test the current setup' in str(failure)
                else:
                    raise AssertionError('retired checker selection was accepted')
                assert store.path.read_bytes() == before, 'refusal must not persist or invalidate'
                assert refresh(current)['generation'] == generation
            with mock.patch.object(unit, 'tests_row', side_effect=AssertionError('no stale suite dispatch')):
                before = store.path.read_bytes()
                result = unit.collect(root / 'state', retired, client=client, hello=hello, record=True)
                assert result['recorded'] is False
                assert store.path.read_bytes() == before
            # An extension-only switch changes declarations, not the installed baseline root.
            client.call('workspace.apply', {'ops': [{'op': 'set', 'key': 'extension/sample',
                'value': {'enabled': False, 'argv': [str(image), str(retired / 'sample.py')]}}]})
            assert refresh(current)['generation'] == generation + 1
            for _ in range(12):
                assert refresh(current)['generation'] == generation + 1
            print('PASS: 12 alternating retired/current selections remain stable; real switch changes generation once')
        finally:
            if process.poll() is None:
                if client is not None:
                    client.call('core.shutdown')
                else:
                    process.terminate()
            process.wait(timeout=10)
            process.stderr.close()
            if client is not None:
                client.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('scratch', type=Path)
    args = parser.parse_args()
    run(args.binary.resolve(), args.scratch.resolve())
