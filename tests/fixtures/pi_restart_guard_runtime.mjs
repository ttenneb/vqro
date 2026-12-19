// Private fake native CLI: load the actual shipped extension registration only.
// No native Pi library, credentials, model call, network, or user profile.
import {pathToFileURL} from 'node:url';
const argv = process.argv.slice(2);
const commands = new Map();
const events = new Map();
for (let at = 0; at < argv.length; at++) {
  if (argv[at] !== '-e' && argv[at] !== '--extension') continue;
  const extension = (await import(pathToFileURL(argv[++at]).href)).default;
  extension({registerFlag() {}, getFlag() {return undefined;},
    on(name, handler) {events.set(name, handler);},
    registerCommand(name, command) {commands.set(name, command);}});
}
// The normal/shared-login initialization uses no model/auth APIs.
if (events.has('session_start')) await events.get('session_start')({}, {});
console.log(JSON.stringify({argv, commands:[...commands.keys()], testing:argv.includes('--testing-plugin')}));
