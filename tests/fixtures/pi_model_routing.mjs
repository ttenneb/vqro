// Actual Pi 1.5.2 public provider API. Private synthetic OAuth; no model/network calls.
import { appendFileSync } from 'node:fs';

export default function routingFixture(pi) {
  const trace = (kind, details = {}) => appendFileSync(process.env.A131_ROUTING_TRACE,
    JSON.stringify({ kind, ...details }) + '\n');
  for (const provider of ['vqro-fixture-p', 'vqro-fixture-q']) {
    pi.registerProvider(provider, {
      name: provider, api: 'openai-completions', baseUrl: process.env.A131_LOOPBACK_URL,
      models: [{ id: 'route-model', name: 'Private routing model', reasoning: true, input: ['text'],
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 8192, maxTokens: 128 }],
      oauth: {
        name: 'Private synthetic OAuth', isSubscription: true,
        async login() { trace('unexpected_login'); throw new Error('fixture must not log in'); },
        async refreshToken() { trace('unexpected_refresh'); throw new Error('fixture must not refresh'); },
        getApiKey(credentials) { return credentials.access; },
      },
      streamSimple() { trace('unexpected_model'); throw new Error('routing qualification must not start a turn'); },
    });
  }
  pi.on('session_start', (_event, ctx) => {
    trace('session_start', { provider: ctx.model?.provider, model: ctx.model?.id, thinking: pi.getThinkingLevel() });
  });
  pi.on('input', () => { trace('unexpected_input'); return { action: 'handled' }; });
}
