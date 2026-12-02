"""Private declared interrupt/respond target for an APPROVED measurement only."""
import asyncio
import os
import sys
sys.path.insert(0, os.environ['VQRO_EXTENSIONS_DIR'])
from vqro_provider import Provider, ProviderError


async def main():
    p = Provider('tasking-control-fixture', 'control-fixture-v1', {'agent': {}, 'agent.interrupt': {}, 'agent.respond': {}}, role='backend')
    revision, interrupts = 1, 0
    def facts():
        return {'ref': 'control', 'incarnation': 'control-i1', 'kind': 'agent', 'state': 'live', 'name': 'Private control fixture',
                'status': {'state': 'idle', 'app': 'fake'}, 'data': {'agent': {'v': 0, 'state': 'idle', 'lifecycle': 'live',
                'epoch': 'control-e1', 'session': {'id': 'control-s1'}, 'caps': {'rev': 1,
                'agent.interrupt': {'pending': 'unknown', 'scope': 'foreground', 'waits': 'idle'},
                'agent.respond': {'methods': ['confirm'], 'scopes': ['session']}},
                'requests': [{'request': 'control-q', 'revision': revision, 'method': 'confirm', 'title': 'Private fixture only',
                              'params': {}, 'scope': {'session': 'control-s1'}, 'status': 'pending'}]}}}
    @p.effect('agent.interrupt')
    async def interrupt(effect, args):
        nonlocal interrupts
        interrupts += 1
        return {'outcome': 'observed', 'data': {'interrupts': interrupts}}
    @p.effect('agent.respond')
    async def respond(effect, args):
        nonlocal revision
        if (args.get('epoch'), args.get('request'), args.get('revision')) != ('control-e1', 'control-q', revision):
            raise ProviderError('stale', 'Question changed; never replay response')
        revision += 1
        await p.upsert(facts())
        return {'outcome': 'observed', 'data': {'answered_revision': revision - 1}}
    await p.connect(os.environ['VQRO_SOCKET'])
    await p.full_sync([facts()])
    await p.wait_closed()


asyncio.run(main())
