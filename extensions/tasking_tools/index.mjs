// Opt-in native Pi tool; public registerTool/exec only. Never installed into a user session.
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';

const commands = JSON.parse(readFileSync(new URL('./commands.json', import.meta.url), 'utf8'));
const cli = fileURLToPath(new URL('../tasking_cli.py', import.meta.url));
export const parameters = {type: 'object', properties: {
  command: {type: 'string', enum: commands},
  args: {type: 'object', additionalProperties: true},
}, required: ['command', 'args'], additionalProperties: false};

export default function taskingTool(pi) {
  pi.registerFlag('vqro-tasking-python', {description: 'Explicit Python 3.11+ interpreter for tasking CLI', type: 'string', default: 'python3'});
  pi.registerFlag('vqro-tasking-cli', {description: 'Explicit native vqro executable', type: 'string', default: 'vqro'});
  pi.registerTool({
    name: 'vqro_task', label: 'Shared task', parameters,
    description: 'Read or explicitly mutate workspace task authority. Supply original op/submission and exact CAS/claim tokens. Never infer completion from runtime facts, retry automatically, or treat an empty filtered page/inbox as all-clear. Inspect op/get after uncertainty.',
    async execute(_id, params, signal) {
      if (!params || !commands.includes(params.command) || !params.args || typeof params.args !== 'object' || Array.isArray(params.args)) {
        throw new Error('Known command and JSON object required');
      }
      // Bound read output by default, without altering ANY mutation identity/CAS.
      const args = params.command === 'list' && !Object.hasOwn(params.args, 'limit') ? {...params.args, limit: 3} : params.args;
      const wire = JSON.stringify(args, (_key, value) => {
        if (typeof value === 'number' && !Number.isFinite(value) || ['undefined', 'function', 'symbol'].includes(typeof value)) {
          throw new Error('Task arguments must be lossless JSON; nothing sent');
        }
        return value;
      });
      if (Buffer.byteLength(wire, 'utf8') > 16384) throw new Error('Task tool arguments exceed 16 KiB; nothing sent');
      let result;
      try {
        result = await pi.exec(pi.getFlag('vqro-tasking-python') || 'python3',
          [cli, '--vqro', pi.getFlag('vqro-tasking-cli') || 'vqro', params.command, wire], {signal, timeout: 70000});
      } catch (error) {
        return {isError: true, content: [{type: 'text', text: 'Task client interrupted/unavailable; mutation may already be adopted. Inspect ORIGINAL op/get; never retry automatically.'}],
          details: {operation: params.args.op ?? null, confirmation: 'absent', diagnostic: String(error)}};
      }
      if (result.killed || Buffer.byteLength(result.stdout, 'utf8') > 48000) {
        return {isError: true, content: [{type: 'text', text: result.killed
          ? 'Task client interrupted; inspect ORIGINAL op/get before doing anything else. No automatic retry.'
          : 'Result exceeds Pi tool text envelope. Repeat only READS with a smaller limit/use CLI; for a mutation inspect ORIGINAL op/get. No all-clear is implied.'}],
          details: {operation: params.args.op ?? null, code: result.code, killed: result.killed}};
      }
      let envelope;
      try { envelope = JSON.parse(result.stdout); } catch { /* no confirmed client envelope */ }
      if (!envelope || typeof envelope.ok !== 'boolean') {
        return {isError: true, content: [{type: 'text', text: 'No valid task client envelope. Inspect ORIGINAL op/get; do not retry automatically.'}],
          details: {operation: params.args.op ?? null, code: result.code, diagnostic: result.stderr.slice(0, 8192)}};
      }
      return {isError: result.code !== 0 || !envelope.ok, content: [{type: 'text', text: result.stdout}],
        details: {operation: params.args.op ?? null, code: result.code}};
    },
  });
}
