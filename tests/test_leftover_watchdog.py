"""Blocked diagnostic paths cannot keep the real scoped kill branch waiting.

Disposable subprocess/subreaper only; no gate, cgroup, core or backend. Probe
cleanup owns every created process, including the baseline's blocked opener.
"""
import ctypes
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import test_check as controls


def fifo_probe(mode, directory):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # linux/prctl.h PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), 'private subreaper setup failed')
    root = Path(directory)
    log = root / 'leftovers.log'
    if mode != 'forced-watchdog':
        os.mkfifo(log, 0o600)
    descriptors = []
    if mode in ('blocked-write', 'blocked-fallback'):
        descriptors.append(os.open(log, os.O_RDONLY | os.O_NONBLOCK))
        writer = os.open(log, os.O_WRONLY | os.O_NONBLOCK)
        descriptors.append(writer)
        try:
            while True:
                os.write(writer, b'x' * 4096)
        except BlockingIOError:
            pass  # A reader exists but does not drain; every later write blocks.
    env = {'HOME': directory, 'PATH': os.path.dirname(sys.executable) + ':/usr/bin:/bin',
           'PYTHONDONTWRITEBYTECODE': '1'}
    metadata = root / 'collector.json'
    if mode in ('blocked-fallback', 'forced-watchdog'):
        tools = root / 'tools'
        tools.mkdir()
        fake = tools / 'python3'
        program = 'raise SystemExit(23)\n'
        if mode == 'forced-watchdog':
            program = ('import json,os,signal,time\n'
                       'signal.signal(signal.SIGTERM,signal.SIG_IGN)\n'
                       'with open(' + repr(str(metadata)) + ',"w") as output:\n'
                       ' json.dump({"pid":os.getpid(),"pgid":os.getpgrp()},output)\n'
                       'time.sleep(30)\n')
        fake.write_text('#!' + sys.executable + '\n' + program)
        fake.chmod(0o700)
        env['PATH'] = str(tools) + ':' + env['PATH']
    selected = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'], env=env)
    sibling = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'], env=env)
    shell = None
    report = {}
    known = {selected.pid, sibling.pid}
    def reap_orphans():
        # Only this isolated subreaper's own descendants, never a machine scan.
        path = Path('/proc') / str(os.getpid()) / 'task' / str(os.getpid()) / 'children'
        while True:
            pending = [int(pid) for pid in path.read_text().split() if int(pid) not in known]
            if not pending:
                return
            for pid in pending:
                try:
                    fd = os.pidfd_open(pid)
                except ProcessLookupError:
                    continue
                try:
                    try:
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    assert select.select([fd], [], [], 3)[0], 'private orphan did not exit'
                    try:
                        os.waitpid(pid, 0)
                    except ChildProcessError:
                        pass
                finally:
                    os.close(fd)
    try:
        start = controls.SOURCE.index('  LEFT_LOG="$LOGS/leftovers.log"')
        end = controls.SOURCE.index('\nelif [ -z "$CGROUP" ]', start)
        block = controls.SOURCE[start:end]
        body = ('set -eu\nLOGS=$1; LEFT=$2; CGROUP=private-fixture\n' + block
                + '\necho kill-branch-completed\nprintf "%s\\n" "$LEFT_DETAIL"\n')
        shell = subprocess.Popen([controls.BASH, '-c', body, 'fifo-watchdog', directory, str(selected.pid)],
                                 env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        known.add(shell.pid)
        started = time.monotonic()
        try:
            out, err = shell.communicate(timeout=4.5)
            expired = False
        except subprocess.TimeoutExpired:
            expired = True
            shell.kill()
            shell.wait(timeout=3)
            reap_orphans()
            out, err = shell.communicate(timeout=3)
        report.update(elapsed_seconds=time.monotonic() - started,
                      outer_timeout=expired, selected_still_alive=selected.poll() is None,
                      sibling_still_alive=sibling.poll() is None, stdout=out, stderr=err)
        if not expired:
            report['selected_exit'] = selected.wait(timeout=3)
        if mode == 'forced-watchdog':
            meta = json.loads(metadata.read_text())
            report['worker_group_isolated'] = meta['pgid'] not in (os.getpgrp(), shell.pid)
    finally:
        if shell is not None:
            if shell.poll() is None:
                shell.kill()
            shell.wait(timeout=3)
            shell.stdout.close()
            shell.stderr.close()
        reap_orphans()
        for process in (selected, sibling):
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)
        for descriptor in descriptors:
            os.close(descriptor)
        report['reaped'] = True
    return report


@unittest.skipUnless(sys.platform == 'linux' and hasattr(os, 'pidfd_open'), 'Linux FIFO/pidfd control')
class LeftoverWatchdog(unittest.TestCase):
    def test_all_log_io_is_bounded_and_watchdog_signals_only_its_worker(self):
        for mode in ('blocked-open', 'blocked-write', 'blocked-fallback', 'forced-watchdog'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(prefix='lc-fifo-') as directory:
                result = subprocess.run([sys.executable, str(Path(__file__).resolve()), '--probe', mode, directory],
                                        env={'HOME': directory, 'PATH': os.defpath, 'PYTHONDONTWRITEBYTECODE': '1'},
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                report = json.loads(result.stdout)
                print(json.dumps({'mode': mode, 'elapsed_seconds': report['elapsed_seconds'],
                                  'selected_exit': report.get('selected_exit'), 'reaped': report['reaped'],
                                  'sibling_still_alive': report['sibling_still_alive']}))
                self.assertTrue(report['reaped'], report)
                self.assertFalse(report['outer_timeout'], report)
                self.assertEqual(report['selected_exit'], -signal.SIGKILL, report)
                self.assertTrue(report['sibling_still_alive'], report)
                self.assertIn('kill-branch-completed', report['stdout'])
                self.assertIn('evidence incomplete', report['stdout'])
                if mode == 'forced-watchdog':
                    self.assertTrue(report['worker_group_isolated'], report)


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--probe':
        print(json.dumps(fifo_probe(sys.argv[2], sys.argv[3])))
    else:
        unittest.main()
