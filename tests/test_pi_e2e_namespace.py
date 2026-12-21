"""Private Pi namespace owns even a detached child when its launcher exits.

No backend or core. The probe is a separate subreaper process; its private pipe
also makes the child exit if the probe is interrupted. Every child is reaped.
"""
import ast
import ctypes
import inspect
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import unittest

import pi_provider_e2e
import codex_launcher_e2e


def namespace_prefix(module):
    for node in ast.walk(ast.parse(inspect.getsource(module.main))):
        if isinstance(node, ast.List) and node.elts and isinstance(node.elts[0], ast.Constant) \
                and node.elts[0].value == '/usr/bin/unshare':
            prefix = []
            for value in node.elts:
                if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
                    break
                prefix.append(value.value)
            return prefix
    raise AssertionError('namespace launcher not found')


def detached_probe(prefix):
    # linux/prctl.h: PR_SET_CHILD_SUBREAPER=36. Isolated probe, never the test
    # runner: adopt/reap the old-launcher orphan instead of relying on host PID1.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), 'could not become private subreaper')
    reader, writer = os.pipe()
    process = pidfd = child = None
    report = {}
    program = '''import json,os,subprocess,sys
fd=int(sys.argv[1])
child=subprocess.Popen([sys.executable,'-c','import sys;sys.stdin.buffer.read()'],
    stdin=fd,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
os.close(fd)
print(json.dumps({'pid':os.getpid(),'child':child.pid}),flush=True)
sys.stdin.buffer.read(1)
os._exit(0)
'''
    try:
        process = subprocess.Popen([*prefix, sys.executable, '-c', program, str(reader)],
                                   pass_fds=(reader,), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        os.close(reader)
        reader = None
        if not select.select([process.stdout], [], [], 5)[0]:
            raise AssertionError('private namespace readiness timed out')
        line = process.stdout.readline()
        if not line:
            process.wait(timeout=5)
            report['unsupported'] = process.stderr.read()
            return report
        observed = json.loads(line)
        if observed['pid'] == process.pid:  # old exec-only namespace
            child = observed['child']
        else:  # forked PID namespace: obtain host PIDs only from our own tree
            def children(pid):
                return (Path('/proc') / str(pid) / 'task' / str(pid) / 'children').read_text().split()
            init = children(process.pid)
            assert len(init) == 1, init
            descendants = children(init[0])
            assert len(descendants) == 1, descendants
            child = int(descendants[0])
        pidfd = os.pidfd_open(child)
        process.stdin.write('x')
        process.stdin.flush()
        process.wait(timeout=5)
        report['detached_child_survived'] = not bool(select.select([pidfd], [], [], 0)[0])
    finally:
        if reader is not None:
            os.close(reader)
        os.close(writer)  # private EOF is the fixture's independent cleanup path
        if process is not None:
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            process.stdout.close()
            process.stderr.close()
        if pidfd is not None:
            if not select.select([pidfd], [], [], 5)[0]:
                signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                assert select.select([pidfd], [], [], 5)[0], 'private child did not exit'
            try:
                os.waitpid(child, 0)
            except ChildProcessError:
                pass  # PID namespace init/kernel already reaped it
            os.close(pidfd)
        report['reaped'] = True
    return report


class PiNamespace(unittest.TestCase):
    def test_pi_matches_existing_codex_pid_namespace_custody(self):
        self.assertEqual(namespace_prefix(pi_provider_e2e), namespace_prefix(codex_launcher_e2e))

    @unittest.skipUnless(sys.platform == 'linux' and hasattr(os, 'pidfd_open'), 'Linux namespace/pidfd control')
    def test_detached_child_cannot_outlive_private_pi_launcher(self):
        with tempfile.TemporaryDirectory(prefix='pi-ns-') as directory:
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), '--probe',
                                     json.dumps(namespace_prefix(pi_provider_e2e))], cwd=directory,
                                    env={'HOME': directory, 'PATH': os.defpath, 'PYTHONDONTWRITEBYTECODE': '1'},
                                    capture_output=True, text=True, timeout=25)
        if result.returncode == 77:
            self.skipTest('private namespaces unavailable: ' + result.stdout.strip())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report['reaped'], report)
        self.assertFalse(report['detached_child_survived'], report)


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--probe':
        report = detached_probe(json.loads(sys.argv[2]))
        print(json.dumps(report))
        raise SystemExit(77 if 'unsupported' in report else 0)
    unittest.main()
