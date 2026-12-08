"""Owned process-group teardown controls, never a backend, user session or core."""
import contextlib
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from herdr_core_peer import stop_owned_group, suite_arena, checked_socket_path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == 'posix' and sys.version_info >= (3, 11), 'requires POSIX Popen process_group fixtures')
class GroupCleanup(unittest.TestCase):
    @contextlib.contextmanager
    def owned_group(self, leader_exits):
        with tempfile.TemporaryDirectory(prefix='vqro-group-') as home:
            env = {'HOME': home, 'PATH': os.defpath}
            # A separate GROUP in our session lets us directly reap both children;
            # no orphan/zombie dependence on the machine's init/subreaper policy.
            leader = subprocess.Popen([sys.executable, '-c', 'import sys;sys.stdin.buffer.read(1)'],
                env=env, cwd=home, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, process_group=0)
            child = None
            reaper = None
            try:
                child = subprocess.Popen([sys.executable, '-c',
                    'import signal,sys;signal.signal(signal.SIGTERM,signal.SIG_IGN);print("ready",flush=True);sys.stdin.buffer.read()'],
                    env=env, cwd=home, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, process_group=leader.pid)
                self.assertTrue(select.select([child.stdout], [], [], 20)[0], 'private child readiness hang guard')
                self.assertEqual(child.stdout.readline(), b'ready\n')
                self.assertEqual(os.getpgid(child.pid), leader.pid)
                if leader_exits:
                    leader.stdin.close()
                    leader.wait(timeout=20)
                    self.assertEqual(leader.returncode, 0)
                    self.assertIsNone(child.poll(), 'child must outlive the leader for this control')
                # Reap the direct child as soon as teardown kills it, so group ESRCH
                # is an observable event rather than a zombie lingering for PID1.
                reaper = threading.Thread(target=child.wait, daemon=True)
                reaper.start()
                yield leader, child
            finally:
                # These known fixture programs exit on their private stdin EOF.
                # Release those retained pipes BEFORE waiting, with no numeric
                # group signal: the helper may already have reaped the whole group.
                if leader.stdin is not None:
                    leader.stdin.close()
                if child is not None:
                    child.stdin.close()
                leader.wait(timeout=20)
                if child is not None:
                    child.wait(timeout=20)
                    child.stdout.close()
                if reaper is not None:
                    reaper.join(timeout=20)
                    self.assertFalse(reaper.is_alive(), 'private fixture reaper did not finish')

    def assert_empty(self, leader, child):
        with self.assertRaises(ProcessLookupError, msg='owned group survived cleanup after leader exit'):
            os.killpg(leader.pid, 0)
        child.wait(timeout=20)
        leader.wait(timeout=20)
        self.assertIsNotNone(child.poll(), 'owned child was not reaped')
        self.assertEqual(child.returncode, -signal.SIGKILL, 'TERM-immune child must exercise forced teardown')
        self.assertIsNotNone(leader.poll(), 'leader was not reaped')

    def test_leader_exits_first_term_immune_child_is_killed_and_group_is_empty(self):
        with self.owned_group(leader_exits=True) as (leader, child):
            stop_owned_group(leader, grace=0.05, forced=10)
            self.assert_empty(leader, child)

    def test_fixture_finally_sends_no_group_signal_after_reap(self):
        fixture = self.owned_group(leader_exits=True)
        leader, child = fixture.__enter__()
        try:
            stop_owned_group(leader, grace=0.05, forced=10)
            self.assert_empty(leader, child)
        finally:
            # The group is already gone on success. Record, but NEVER forward,
            # any stale numeric signal attempted by the fixture's own finally.
            with patch('test_herdr_cleanup.os.killpg') as signals:
                fixture.__exit__(*sys.exc_info())
            signals.assert_not_called()

    def test_fixture_finally_uses_owned_pipe_eof_when_the_workload_fails(self):
        with patch('test_herdr_cleanup.os.killpg') as signals:
            with self.assertRaisesRegex(RuntimeError, 'private workload failure'):
                with self.owned_group(leader_exits=True) as (leader, child):
                    # Deliberately do not call the helper under test: fixture
                    # emergency cleanup must be independent and signal-free too.
                    raise RuntimeError('private workload failure')
            signals.assert_not_called()
        self.assertEqual(child.returncode, 0, 'owned stdin EOF must end the fixture child')
        with self.assertRaises(ProcessLookupError):
            os.killpg(leader.pid, 0)

    def test_timeout_failure_cleanup_also_escalates_past_prompt_leader_exit(self):
        with self.owned_group(leader_exits=False) as (leader, child):
            with self.assertRaises(subprocess.TimeoutExpired):
                try:
                    raise subprocess.TimeoutExpired('private control workload', 1)
                finally:
                    stop_owned_group(leader, grace=0.05, forced=10)
            self.assert_empty(leader, child)


@unittest.skipUnless(os.name == 'posix', 'POSIX group signal ordering')
class SignalCustody(unittest.TestCase):
    def test_no_real_group_signal_is_sent_after_leader_reap(self):
        events, present = [], [True]
        def signal_group(group, sig):
            events.append(('signal', sig))
            if sig == signal.SIGKILL:
                present[0] = False
            if sig == 0 and not present[0]:
                raise ProcessLookupError
        def wait(*, timeout):
            self.assertIn(('signal', signal.SIGKILL), events)
            events.append(('reap', None))
        process = SimpleNamespace(pid=os.getpgrp()+10000000, stdin=None, wait=wait)
        with patch('herdr_core_peer.os.killpg', side_effect=signal_group):
            stop_owned_group(process, grace=0, forced=0)
        reaped = next(i for i, event in enumerate(events) if event[0] == 'reap')
        self.assertTrue(all(event == ('signal', 0) for event in events[reaped+1:]))


class ArenaCustody(unittest.TestCase):
    def test_arena_is_under_unit_home_and_invalid_home_has_no_fallback(self):
        with tempfile.TemporaryDirectory(prefix='unit-owned-') as home, patch.dict(os.environ, {'HOME': home}):
            with suite_arena() as arena:
                self.assertEqual(Path(arena).parent, Path(home))
            self.assertFalse(Path(arena).exists())
        with patch.dict(os.environ, {'HOME': 'relative-not-owned'}):
            with self.assertRaisesRegex(ValueError, 'Unit-owned HOME'):
                suite_arena()

    @unittest.skipUnless(os.name == 'posix', 'Unix socket byte bound')
    def test_socket_bound_uses_bytes_and_never_relocates_outside_owned_root(self):
        allowed = checked_socket_path(Path('/')/('a'*99), 'v')
        self.assertEqual(len(os.fsencode(allowed)), 102)
        for root in (Path('/')/('a'*100), Path('/')/('é'*50)):
            with self.assertRaisesRegex(ValueError, 'under 103 bytes'):
                checked_socket_path(root, 'v')
        with self.assertRaisesRegex(ValueError, 'owned absolute arena'):
            checked_socket_path(Path('/private'), '../escape')

    @unittest.skipUnless(os.name == 'posix', 'private Unix socket timeout control')
    def test_real_outer_unit_timeout_removes_home_arena_and_socket(self):
        sys.path.insert(0, str(ROOT/'extensions'))
        import testing_unit as unit
        with tempfile.TemporaryDirectory(prefix='unit-controller-') as temporary:
            controller = Path(temporary)
            extensions = controller/'extensions'
            suite = extensions/'tests/owned'
            suite.mkdir(parents=True)
            ready = controller/'ready.json'
            script = ('import json,os,socket,sys,threading,unittest\nfrom pathlib import Path\n'
                      + 'sys.path.insert(0,' + repr(str(ROOT/'tests')) + ')\n'
                      + 'from herdr_core_peer import suite_arena,checked_socket_path\n'
                      + 'class Hang(unittest.TestCase):\n def test_owns_arena(self):\n'
                      + '  self.arena=suite_arena(); root=Path(self.arena.name)\n'
                      + '  self.socket=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)\n'
                      + '  endpoint=checked_socket_path(root,"v"); self.socket.bind(str(endpoint))\n'
                      + '  ready=Path(' + repr(str(ready)) + ')\n'
                      + '  temporary=ready.with_suffix(".new")\n'
                      + '  temporary.write_text(json.dumps({"home":os.environ["HOME"],"arena":str(root),"socket":str(endpoint)}))\n'
                      + '  temporary.replace(ready)\n'
                      + '  threading.Event().wait(60)\n')
            (suite/'test_timeout.py').write_text(script)
            actual_popen = subprocess.Popen
            def started(*args, **kwargs):
                child = actual_popen(*args, **kwargs)
                deadline = time.monotonic()+20
                while not ready.exists():
                    if child.poll() is not None or time.monotonic() >= deadline:
                        child.kill()
                        child.wait(timeout=20)
                        raise AssertionError('private timeout child did not publish readiness')
                    time.sleep(0.005)
                return child
            # Readiness is observed BEFORE subprocess.run starts communicate's timeout;
            # actual stdlib run/kill and actual Unit HOME context cleanup still execute.
            with patch.object(unit.subprocess, 'Popen', side_effect=started):
                result = unit.tests_row('owned', extensions, timeout=0.05)
            self.assertEqual(result['status'], 'fail', result)
            self.assertIn('timeout after', result['evidence'])
            paths = json.loads(ready.read_text())
            home, arena, endpoint = (Path(paths[key]) for key in ('home', 'arena', 'socket'))
            self.assertTrue(arena.is_relative_to(home))
            self.assertTrue(endpoint.is_relative_to(arena))
            self.assertLess(len(os.fsencode(endpoint)), 103)
            self.assertFalse(home.exists(), 'surviving Unit parent did not remove its HOME')
            self.assertFalse(arena.exists(), 'timed-out unittest left its arena outside parent custody')
            self.assertFalse(endpoint.exists())


if __name__ == '__main__':
    unittest.main()
