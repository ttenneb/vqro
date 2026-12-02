// Execute the ACTUAL staged Pi pull plugin with synthetic native hooks; no runtime/model/login.
import {pathToFileURL} from 'node:url';
const [plugin, id, file, cwd] = process.argv.slice(2);
const {createPlugin} = await import(pathToFileURL(plugin).href);
const handlers = new Map();
createPlugin()({on: (event, callback) => handlers.set(event, callback)});
const ctx = {cwd, isIdle: () => false,
  sessionManager: {getSessionId: () => id, getSessionFile: () => file, getEntries: () => []}};
await handlers.get('session_start')({}, ctx);
await handlers.get('session_shutdown')({}, ctx);
