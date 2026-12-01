// Synthetic public Pi hooks and a private wire peer: no Pi runtime, models or logins.
import assert from 'node:assert/strict';
import net from 'node:net';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'vqro-pull-'));
process.env.VQRO_SOCKET = process.platform === 'win32'
  ? `\\\\.\\pipe\\${path.basename(root)}` : path.join(root, 'p.sock');
process.env.VQRO_AGENT = 'r1';
process.env.VQRO_PRINCIPAL = 'p:synthetic';
const {createPlugin} = await import('../integrations/pi/vqro-pull.ts');
const declaration = {pull: {points: {}}, launch: 'nonce', app: 'pi', extra: 'preserved'};
let entry, failure, requests = [];
const sockets = new Set();
const server = net.createServer(socket => {
  sockets.add(socket);
  socket.on('error', () => {}); // shutdown may race a best-effort status reply
  socket.on('close', () => sockets.delete(socket));
  let buffer = '';
  socket.on('data', chunk => {
    buffer += chunk;
    while (buffer.includes('\n')) {
      const index = buffer.indexOf('\n');
      const request = JSON.parse(buffer.slice(0, index));
      buffer = buffer.slice(index + 1);
      requests.push(request);
      let result = {};
      if (request.method === 'workspace.get') result = entry;
      if (request.method === 'workspace.apply') {
        if (failure === 'lost') { socket.destroy(); continue; }
        if (failure) {
          socket.write(JSON.stringify({id: request.id, error: {message: failure}}) + '\n');
          continue;
        }
        assert.equal(request.params.ops[0].expect, entry.version);
        entry = {version: entry.version + 1, value: request.params.ops[0].value};
      }
      if (request.method === 'command.invoke') result = {state: 'reconciled', epoch: 'test'};
      socket.write(JSON.stringify({id: request.id, result}) + '\n');
    }
  });
});
await new Promise(resolve => server.listen(process.env.VQRO_SOCKET, resolve));
const context = (id, file) => ({cwd: '/native/project', isIdle: () => false,
  sessionManager: {getSessionId: () => id, getSessionFile: () => file, getEntries: () => []}});
const applies = () => requests.filter(r => r.method === 'workspace.apply');
try {
  for (const scenario of ['normal', 'missing', 'conflict', 'lost', 'ephemeral', 'unknown']) {
    entry = scenario === 'missing' ? null : {version: 7, value: {...declaration}};
    failure = ['conflict', 'lost'].includes(scenario) ? scenario : undefined;
    requests = [];
    const handlers = new Map();
    createPlugin()({on: (event, handler) => handlers.set(event, handler)});
    const emit = (event, ctx) => handlers.get(event)({}, ctx);
    try {
      await emit('session_start', context(scenario === 'unknown' ? undefined : 'native-1',
        scenario === 'ephemeral' ? undefined : '/native/session-1.jsonl'));
      assert.equal(requests[0].method, 'hello');
      assert.deepEqual(requests[0].params.identity, {kind: 'principal', principal: 'p:synthetic'});
      assert.equal(applies().length, ['missing', 'unknown'].includes(scenario) ? 0 : 1);
      if (['normal', 'ephemeral'].includes(scenario)) {
        assert.deepEqual(entry.value, {...declaration, session: {id: 'native-1', cwd: '/native/project',
          ...(scenario === 'ephemeral' ? {} : {file: '/native/session-1.jsonl'})}});
        await emit('session_start', context('native-2', '/native/session-2.jsonl'));
        assert.equal(applies().length, 2);
        assert.deepEqual(entry.value.session, {id: 'native-2', cwd: '/native/project', file: '/native/session-2.jsonl'});
        assert.equal(applies()[1].params.ops[0].expect, 8);
      }
      if (scenario === 'conflict' || scenario === 'lost') assert.deepEqual(entry.value, declaration);
    } finally {
      const closed = [...sockets].map(socket => new Promise(resolve => socket.once('close', resolve)));
      await emit('session_shutdown');
      await Promise.all(closed);
    }
  }
  console.log('PASS Pi native session observations (startup, switch, CAS, missing, conflict, lost, ephemeral, unknown)');
} finally {
  for (const socket of sockets) socket.destroy();
  await new Promise(resolve => server.close(resolve));
  fs.rmSync(root, {recursive: true});
}
