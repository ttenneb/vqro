#!/usr/bin/env python3
"""Private core + credited fake bridge with thousands of real Pi-shaped items.

Usage: python3 tests/agent_pane_window.py --vqro PATH --root SHORT_PRIVATE_ROOT
No runtime, credentials, native sessions, network, or default backend is used.
"""
import argparse
import asyncio
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'extensions'))
from vqro_provider import Provider
from vqro_provider_stream import Stream
from e2e_sidebar_scale import Client
from extension_layout import install_extensions
from python_interpreter import python
from test_agent_window import line, message


class PiItemsFixture(Provider):
    """Only fixture adaptation: Python's terminal stream pump already implements byte credit."""
    def __init__(self, body_bytes):
        super().__init__('window-fixture', 'private', {'items.stream': {'entities': 8192, 'entity_bytes': 8 * 1024 * 1024}}, role='backend')
        self.opens = 0
        self.body_bytes = body_bytes
        self.sent = asyncio.Event()
        self.tail = asyncio.Event()
        self.closed_streams = []

    def _notification(self, method, params):
        if method == 'stream.close':
            self.closed_streams.append(params)
        return super()._notification(method, params)

    async def _open(self, params):
        assert params.get('channel') == 'items'
        self.opens += 1
        ident = params['stream']
        self._stream_ids.add(ident, self.limits.identities)
        stream = self.streams[ident] = Stream(self, params)
        self._work(self.produce(stream))
        return stream, {'initial': 'reset', 'epoch': 'e1'}

    async def produce(self, stream):
        try:
            await stream.send(line({'op': 'snapshot', 'phase': 'begin', 'epoch': 'e1', 'coverage': 'all_retained'}))
            # Batch records like a bridge snapshot, rather than flooding the core's
            # bounded outbound *frame* queue with thousands of tiny writes.
            batch = bytearray()
            # Full real-size Pi envelopes, plus tool results as the bridge projects them.
            for i in range(6000):
                value = message(i, f'item {i}: ' + 'x' * self.body_bytes)
                kind = 'message'
                if i % 3 == 1:
                    kind = 'tool'
                    value = {'position': i, 'title': 'bash', 'status': 'completed',
                             'input': {'command': 'fixture-only'}, 'content': value['content'],
                             'started_ms': 1763600000000 + i, 'ended_ms': 1763600000010 + i}
                record = line({'op': 'put', 'kind': kind, 'id': f'item{i}', 'rev': 1, 'value': value})
                if len(batch) + len(record) > 60 * 1024:
                    if not await stream.send(bytes(batch)):
                        return
                    # A public read-only callback is a fixture delivery fence: the
                    # agent extension's reader has drained preceding snapshot frames.
                    # This avoids manufacturing slow_consumer failures with a burst.
                    await self.call('command.invoke', {'name': 'agents.context', 'args': {}})
                    batch.clear()
                batch.extend(record)
            if batch and not await stream.send(bytes(batch)):
                return
            await stream.send(line({'op': 'snapshot', 'phase': 'end', 'seq': 0}))
            self.sent.set()
            await self.tail.wait()
            for seq in range(1, 5):
                await stream.send(line({'op': 'put', 'kind': 'message', 'id': f'live{seq}', 'rev': 1, 'seq': seq,
                                        'value': message(6000 + seq, f'WINDOW LIVE FENCE {seq}')}))
        except Exception:
            if not stream.closed:
                raise


async def until(predicate, seconds=25):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.05)
    raise AssertionError('private agent pane did not reach its visible fence')


async def run(args):
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    for name in ('ext', 'state', 'run', 'home'):
        (root / name).mkdir()
    install_extensions(REPO / 'extensions', root / 'ext', include=('*.py', 'pi_bridge/**', 'pi_accounts/**', 'tasking_tools/**'))
    if args.agents_before:
        shutil.copy2(args.agents_before, root / 'ext/agents.py')
    # Instrument only stream endings/rejections in the private fixture, never behavior.
    (root / 'ext/window_agents.py').write_text('''import agents, json, sys
from pathlib import Path
class Observed(agents.Conversation):
    def rejected(self, rejection):
        pending = self.view._pending
        Path(__file__).with_name('rejection.json').write_text(json.dumps(dict(rejection, retained_entities=len(pending[2]) if pending else len(self.view.entities), retained_bytes=pending[3] if pending else self.view.entity_bytes)))
        super().rejected(rejection)
    def ended(self, kind, reason, generation=None):
        Path(__file__).with_name('stream-end.json').write_text(json.dumps({'kind': kind, 'reason': reason, 'errors': self.view.errors, 'pending': self.view.snapshot_pending}))
        super().ended(kind, reason, generation)
agents.Conversation = Observed
ext = agents.Extension('agents')
agents.Agents(ext)
ext.run()
''')
    (root / 'ext/defaults.json').write_text(json.dumps({'version': 1, 'extensions': [
        {'name': 'agents', 'argv': [python(), str(root / 'ext/window_agents.py')]}]}))
    endpoint = str(root / 'v.sock')
    assert len(endpoint.encode()) < 103
    env = {'HOME': str(root / 'home'), 'PATH': os.environ['PATH'], 'LANG': 'C.UTF-8',
           'VQRO_SOCKET': endpoint, 'VQRO_STATE_DIR': str(root / 'state'), 'VQRO_EXTENSIONS_DIR': str(root / 'ext'),
           'VQRO_HERDR': '["/bin/false"]', 'XDG_RUNTIME_DIR': str(root / 'run'),
           'HC_SOCKET': str(root / 'h.sock'), 'HC_SESSION': 'window-fixture'}
    fixture = PiItemsFixture(args.body_bytes)
    observer = None
    log = (root / 'core.log').open('w')
    core = subprocess.Popen([str(args.vqro.resolve()), 'serve', '--fake'], env=env, stdout=log, stderr=log)
    try:
        await until(lambda: (root / 'v.sock').exists())
        await fixture.connect(endpoint)
        observer = await asyncio.to_thread(Client, endpoint)
        await asyncio.to_thread(observer.call, 'events.subscribe', {'types': ['view.content']})
        await until(lambda: any(row['name'] == 'agents.context'
                                for row in observer.call('command.list')['commands']))
        await fixture.sync([{'ref': 'pi', 'incarnation': 'private', 'kind': 'agent', 'state': 'live', 'name': 'Pi fixture',
                             'data': {'agent': {'v': 0, 'epoch': 'e1', 'lifecycle': 'live', 'state': 'idle'}}}])
        resources = await asyncio.to_thread(observer.call, 'resource.list')
        rid = next(r['id'] for r in resources['resources'] if r.get('provider') == 'window-fixture')
        view = 'agents-' + rid
        def text():
            with observer.cv:
                return json.dumps(observer.last.get(view, {}))
        outcome = await until(lambda: ('frozen' if 'stopped updating' in text() else
                                      'window' if 'Earlier messages not shown' in text() else None), 35)
        if outcome == 'frozen':
            result = {'outcome': 'frozen', 'opens': fixture.opens, 'panel': observer.last.get(view)}
            (root / 'receipt.json').write_text(json.dumps(result, indent=2))
            raise AssertionError(f'RED: agent pane froze after {fixture.opens} attaches; see receipt.json')
        fixture.tail.set()
        await until(lambda: 'WINDOW LIVE FENCE 4' in text())
        panel = observer.last[view]
        shown = text()
        assert shown.count('Earlier messages not shown') == 1, shown[:500]
        assert fixture.opens == 1, fixture.opens
        assert 'stopped updating' not in shown
        assert len(json.dumps(panel, ensure_ascii=False).encode()) < 1024 * 1024
        result = {'outcome': 'following', 'snapshot_items': 6000, 'body_bytes': args.body_bytes,
                  'opens': fixture.opens, 'live_fence': 4, 'visible_note_count': 1,
                  'panel_bytes': len(json.dumps(panel, ensure_ascii=False).encode())}
        (root / 'receipt.json').write_text(json.dumps(result, indent=2))
        print(json.dumps(result), flush=True)
    finally:
        if observer:
            (root / 'last-panel.json').write_text(json.dumps(observer.last, indent=2))
            (root / 'fixture.json').write_text(json.dumps({'opens': fixture.opens, 'sent': fixture.sent.is_set(),
                                                         'closed_streams': fixture.closed_streams}, indent=2))
        await fixture.close()
        if observer:
            try:
                await asyncio.to_thread(observer.call, 'core.shutdown')
            except Exception:
                core.terminate()
            await asyncio.to_thread(observer.close)
        elif core.poll() is None:
            core.terminate()
        await asyncio.to_thread(core.wait, 15)
        log.close()


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--vqro', type=Path, required=True)
    ap.add_argument('--root', type=Path, required=True)
    ap.add_argument('--body-bytes', type=int, default=2048)
    ap.add_argument('--agents-before', type=Path, help='Optional old agents.py for the identical RED fixture')
    asyncio.run(run(ap.parse_args()))
