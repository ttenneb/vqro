// Fake native-Pi public API shell: real tool asset/exec chain, no model/session.
import {execFile} from 'node:child_process';
import {pathToFileURL} from 'node:url';
const [asset, python, vqro, command, raw] = process.argv.slice(2);
const {default:register} = await import(pathToFileURL(asset));
let tool;
register({registerFlag(){}, getFlag:name=>name==='vqro-tasking-python'?python:vqro,
  registerTool:value=>tool=value,
  exec:(executable,args,options)=>new Promise(resolve=>execFile(executable,args,{...options,maxBuffer:1024*1024},
    (error,stdout,stderr)=>resolve({stdout,stderr,code:typeof error?.code==='number'?error.code:error?1:0,killed:!!error?.killed}))) });
const result = await tool.execute('private-fake-call', {command,args:JSON.parse(raw)}, new AbortController().signal);
console.log(JSON.stringify(result));
