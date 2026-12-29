"""Persistent private exec-fake backend for the opt-in restore reconnect regression.

No real runtime/backend: the driver supplies synthetic JSONL native programs and
owns every process inside its private PID namespace. Native children deliberately
survive this provider's core-connection lifetime, as a backend terminal would.
"""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time

REPO = Path(sys.argv[1])
ROOT = Path(sys.argv[2])
sys.path[:0] = [str(REPO / 'extensions'), str(REPO / 'tests/fixtures')]
from fake_provider import Fake, CAPABILITIES
from vqro_provider import Provider


def event(kind, **values):
    with (ROOT / 'backend-events.jsonl').open('a') as file:
        file.write(json.dumps({'kind': kind, 'time': time.time(), **values}) + '\n')


def identity(pid):
    fields = Path(f'/proc/{pid}/stat').read_text().rpartition(')')[2].split()
    return {'pid': pid, 'birth': fields[19]}


class Backend(Fake):
    def __init__(self, provider):
        super().__init__(provider)
        self.path = ROOT / 'backend-state.json'
        rows = json.loads(self.path.read_text()) if self.path.exists() else []
        self.terms = {row['facts']['ref']: {
            'facts': row['facts'], 'identity': row['identity'], 'argv': row['facts']['argv'],
            'streams': set(), 'status_task': None} for row in rows}
        self.counter = max((int(key[1:]) for key in self.terms), default=0)

    def save(self):
        self.path.write_text(json.dumps([{'facts': term['facts'], 'identity': term['identity']}
                                        for term in self.terms.values()]))

    async def spawn(self, effect, args):
        self.counter += 1
        ref = 'f' + str(self.counter)
        argv = args['argv']
        env = {'HOME': str(ROOT / 'home'), 'PATH': str(ROOT / 'empty'),
               'LANG': 'C.UTF-8', 'TERM': 'xterm-256color', **args.get('env', {})}
        assert not any(key.startswith('HERDR_') for key in env)
        with (ROOT / ('bridge-' + ref + '.stderr')).open('ab') as stderr:
            child = subprocess.Popen(argv, cwd=args.get('cwd') or ROOT / 'work', env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr, start_new_session=True)
        facts = {'ref': ref, 'incarnation': 'native-' + ref, 'kind': 'terminal', 'state': 'live',
                 'name': args.get('name'), 'cwd': args.get('cwd'), 'argv': argv, 'exit': None}
        self.terms[ref] = {'facts': facts, 'identity': identity(child.pid), 'argv': argv,
                          'streams': set(), 'status_task': None}
        self.save()
        event('spawn', ref=ref, identity=self.terms[ref]['identity'])
        await self.provider.upsert(facts)
        return {'outcome': 'observed', 'data': {'facts': facts}}


async def main():
    provider = Provider('herdr', 'restore-reconnect-private', CAPABILITIES,
                        software={'name': 'restore-exec-fake', 'version': '1'})
    backend = Backend(provider)
    try:
        await provider.connect()
        event('registered', pid=os.getpid())
        if not (ROOT / 'inventory-ready').exists():
            await provider.sync([], final=False)
            event('partial_inventory')
        # Requests stay responsive between non-final and authoritative inventory.
        while not (ROOT / 'inventory-ready').exists():
            await asyncio.sleep(.02)
        await provider.full_sync([term['facts'] for term in backend.terms.values()])
        event('synced')
        await provider.wait_closed()
    finally:
        await backend.close()
        await provider.close()


asyncio.run(main())
