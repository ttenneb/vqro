"""Thin CLI/Pi clients never mint identity, retry mutations or infer task truth."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "extensions"))
from tasking_cli import invoke
from tasking_tools import COMMANDS


class ClientTests(unittest.TestCase):
    def runner(self, *, result=None, code=0, stderr="", error=None):
        self.calls = []
        def run(argv, **kwargs):
            self.calls.append((argv, kwargs))
            if error is not None:
                raise error
            return types.SimpleNamespace(returncode=code, stdout=json.dumps(result), stderr=stderr)
        return run

    def test_single_public_cli_call_preserves_exact_mutation_and_original_op(self):
        args = {"op": "tw:original:claim", "id": "work", "expect": 42, "project": "p", "generation": 3}
        result, code = invoke("claim", args, executable="private-vqro", runner=self.runner(result={"state": "active"}), env={})
        argv, options = self.calls[0]
        self.assertEqual(argv[:3], ["private-vqro", "run", "tasking.claim"])
        self.assertEqual(json.loads(argv[3]), args)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(options["check"])
        self.assertEqual(result["operation"], args["op"])
        self.assertEqual(code, 0)

    def test_body_identity_cannot_replace_cli_caller_and_secrets_are_not_forwarded(self):
        env = {"VQRO_PRINCIPAL": "p:worker", "VQRO_HOST_CONTEXT": "opaque-host-context",
               "VQRO_SOCKET": "explicit-endpoint", "VQRO_SOCKET_SOURCE": "terminal", "VQRO_STATE_DIR": "explicit-state",
               "VQRO_EXTENSION_TOKEN": "do-not-forward", "VQRO_BRIDGE_TOKEN": "do-not-forward", "HERDR_SOCKET": "do-not-forward",
               "HOME": "private-home", "PATH": "private-path", "LOCALAPPDATA": "platform-selector"}
        invoke("get", {"id": "work", "principal": "p:owner"}, runner=self.runner(result={"entry": None}), env=env)
        actual = self.calls[0][1]["env"]
        self.assertEqual(actual, {key: value for key, value in env.items() if key not in ("VQRO_EXTENSION_TOKEN", "VQRO_BRIDGE_TOKEN", "HERDR_SOCKET")})
        self.assertNotIn("--principal", self.calls[0][0])

    def test_timeout_and_decode_errors_never_retry_or_claim_not_sent(self):
        for error in (subprocess.TimeoutExpired("vqro", 65), UnicodeDecodeError("utf8", b"\xff", 0, 1, "invalid")):
            with self.subTest(error=error):
                result, code = invoke("submit", {"op": "tw:original", "id": "work"}, runner=self.runner(error=error), env={})
                self.assertEqual(len(self.calls), 1)
                self.assertNotEqual(code, 0)
                self.assertEqual(result["wrapper_confirmation"], "absent")
                self.assertEqual(result["inspect"], {"command": "op", "args": {"op": "tw:original"}})
                self.assertNotIn("sent", result)

    def test_reported_cli_failure_retains_diagnostic_and_original_identity(self):
        result, code = invoke("decide", {"op": "tw:original"}, runner=self.runner(code=1, stderr="core: no_grant"), env={})
        self.assertEqual(code, 3)
        self.assertEqual(result["diagnostic"], "core: no_grant")
        self.assertEqual(result["operation"], "tw:original")
        self.assertEqual(len(self.calls), 1)

    def test_invalid_command_missing_op_and_nonfinite_json_fail_before_execution(self):
        for command, args in (("resource.invoke", {}), ("claim", {}), ("create", {"op": "x", "value": float("nan")}), ("get", [])):
            with self.subTest(command=command):
                result, code = invoke(command, args, runner=self.runner(), env={})
                self.assertFalse(result["sent"])
                self.assertEqual(self.calls, [])
                self.assertEqual(code, 2)

    def test_empty_filtered_page_and_unavailable_status_are_not_all_clear(self):
        for data in ({"items": [], "next": "task:more", "revision": 4}, {"available": False, "occupancy": None}):
            result, code = invoke("list" if "items" in data else "status", {}, runner=self.runner(result=data), env={})
            self.assertEqual(result["result"], data)
            self.assertEqual(code, 0)
            self.assertNotIn("complete", result)

    def test_export_inspection_is_read_only_but_other_phases_need_explicit_op(self):
        invoke("export", {"action": "inspect", "plan": "p"}, runner=self.runner(result={"plan": None}), env={})
        self.assertEqual(len(self.calls), 1)
        result, _ = invoke("export", {"action": "free", "plan": "p"}, runner=self.runner(), env={})
        self.assertFalse(result["sent"])
        self.assertEqual(self.calls, [])

    def test_installer_inventory_contains_native_pi_asset_and_shared_commands(self):
        from vqro_packages import package_files
        files = package_files(ROOT / "extensions", "tasking_tools")
        self.assertEqual({item.name for item in files}, {"__init__.py", "index.mjs", "commands.json"})

    @unittest.skipUnless(shutil.which("node"), "Node unavailable for native Pi API stub")
    def test_native_pi_registration_execution_bounds_and_cancellation(self):
        script = r'''
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
const {default:register} = await import(pathToFileURL(process.argv[1]));
let tool, calls=[], answer={stdout:'{"ok":true,"result":{"items":[],"next":"more"}}',stderr:'',code:0,killed:false};
const flags=new Map();
const pi={registerFlag:(name,value)=>flags.set(name,value.default),getFlag:name=>flags.get(name),
  registerTool:value=>tool=value,exec:async(...args)=>{calls.push(args);return answer;}};
register(pi); assert.equal(calls.length,0); assert.equal(tool.name,'vqro_task');
const signal=new AbortController().signal;
let result=await tool.execute('id',{command:'list',args:{}},signal);
assert.equal(calls.length,1); assert.deepEqual(JSON.parse(calls[0][1].at(-1)),{limit:3});
assert.equal(calls[0][2].signal,signal); assert.ok(result.content[0].text.includes('"next":"more"'));
const args={op:'tw:original',id:'work',expect:42};
await tool.execute('id',{command:'claim',args},signal);
assert.deepEqual(JSON.parse(calls[1][1].at(-1)),args);
await assert.rejects(tool.execute('id',{command:'claim',args:{op:'x',bad:NaN}},signal));
assert.equal(calls.length,2);
answer={stdout:'',stderr:'',code:130,killed:true};
result=await tool.execute('id',{command:'submit',args},signal);
assert.equal(calls.length,3); assert.equal(result.isError,true); assert.equal(result.details.operation,'tw:original');
answer={stdout:'x'.repeat(48001),stderr:'',code:0,killed:false};
result=await tool.execute('id',{command:'list',args:{limit:64}},signal);
assert.equal(result.isError,true); assert.ok(result.content[0].text.includes('No all-clear'));
answer={stdout:'not a client envelope',stderr:'',code:0,killed:false};
result=await tool.execute('id',{command:'submit',args},signal);
assert.equal(result.isError,true); assert.ok(result.content[0].text.includes('Inspect ORIGINAL'));
console.log('native Pi public API stub PASS; no live Pi/model session');
'''
        env = {"HOME": os.environ["HOME"], "PATH": os.environ["PATH"]}
        output = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script,
                                 str(ROOT / "extensions/tasking_tools/index.mjs")], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(output.returncode, 0, output.stdout + output.stderr)
        self.assertIn("PASS", output.stdout)
        self.assertEqual(len(COMMANDS), 15)


if __name__ == "__main__":
    unittest.main()
