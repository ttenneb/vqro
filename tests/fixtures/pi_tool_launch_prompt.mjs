// Observe only the provider's actual normalized system messages; never log their text.
import {createHash} from 'node:crypto';

export function promptFacts(value) {
  const text = typeof value === 'string' ? value : '';
  const lower = text.toLowerCase();
  const markers = ['setup-testing','vqro-testing','current authoritative testing policy'].filter(word => lower.includes(word));
  return {system_prompt_bytes:Buffer.byteLength(text), system_prompt_sha256:createHash('sha256').update(text).digest('hex'),
    setup_testing_markers:markers, setup_testing_free:text.length > 0 && markers.length === 0};
}

export function requestPromptFacts(context, renderSystemMessage) {
  const messages = (context.messages ?? []).filter(message => message.role === 'system');
  return {...promptFacts(messages.map(message => renderSystemMessage(message)).join('\n')),
    system_prompt_source:'normalized_system_messages', system_messages:messages.length};
}
