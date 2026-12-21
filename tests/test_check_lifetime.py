"""Owned native job-lifetime regressions: real check.sh bootstrap, no gate suites/backends/builds."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import errno
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

if sys.platform == "win32":
    raise unittest.SkipTest("Linux check.sh lifetime controls require cgroups, /proc, pidfds and Unix signals")

import fcntl

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('check_lifetime', ROOT/'scripts/check_lifetime.py')
lifetime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lifetime)


def collected_or_empty_cgroup(events, deadline=None):
    """After every member pidfd exits, observe final population within the same teardown budget.

    A pidfd can become readable before the cgroup's last population update. Poll the native
    change notification, not a new sleep/retry budget; an actually populated group never passes.
    """
    try:
        # kernfs removal between raw open and TextIOWrapper construction can cache
        # seekable=False and turn ENODEV into UnsupportedOperation(errno=None).
        # Unbuffered binary open + pread preserves the kernel's node-gone errno.
        with events.open('rb', buffering=0) as snapshot:
            poll = select.poll() if deadline is not None else None
            if poll is not None:
                poll.register(snapshot, select.POLLPRI | select.POLLERR)
            while True:
                lines = os.pread(snapshot.fileno(), 4096, 0).splitlines()
                if b'populated 0' in lines:
                    return True
                if b'populated 1' not in lines or deadline is None:
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not poll.poll(math.ceil(remaining * 1000)):
                    return False
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ENODEV):
            return True
        raise


class CgroupObservationTests(unittest.TestCase):
    def test_collected_or_empty_is_accepted(self):
        for content, error in (('populated 0\nfrozen 0\n', None), (None, errno.ENOENT), (None, errno.ENODEV)):
            with self.subTest(content=content, error=error):
                events = Mock()
                snapshot = Mock()
                snapshot.fileno.return_value = 42
                if error: events.open.side_effect = OSError(error, 'fixture collection race')
                else: events.open.return_value = nullcontext(snapshot)
                with patch.object(os, 'pread', return_value=content.encode() if content else b'') as read:
                    self.assertTrue(collected_or_empty_cgroup(events))
                events.open.assert_called_once_with('rb', buffering=0)
                if error: read.assert_not_called()
                else: read.assert_called_once_with(42, 4096, 0)

    def test_populated_or_other_errors_are_not_collected(self):
        for content in (b'populated 1\nfrozen 0\n', b'frozen 0\n', b''):
            snapshot = Mock()
            snapshot.fileno.return_value = 42
            with patch.object(os, 'pread', return_value=content):
                self.assertFalse(collected_or_empty_cgroup(Mock(open=Mock(return_value=nullcontext(snapshot)))))
        for code in (errno.EACCES, errno.EIO, errno.EBADF, errno.ENOTDIR):
            with self.subTest(errno=code):
                with self.assertRaises(OSError) as caught:
                    collected_or_empty_cgroup(Mock(open=Mock(side_effect=OSError(code, 'fixture error'))))
                self.assertEqual(caught.exception.errno, code)

    def test_cached_text_seekability_is_bypassed_on_native_node_collection(self):
        for code in (errno.ENOENT, errno.ENODEV):
            with self.subTest(errno=code):
                snapshot = Mock()
                snapshot.fileno.return_value = 42
                snapshot.seek.side_effect = io.UnsupportedOperation('underlying stream is not seekable')
                events = Mock(open=Mock(return_value=nullcontext(snapshot)))
                with patch.object(os, 'pread', side_effect=OSError(code, 'observed native removal')) as read:
                    self.assertTrue(collected_or_empty_cgroup(events))
                snapshot.seek.assert_not_called()
                read.assert_called_once_with(42, 4096, 0)
                events.open.assert_called_once_with('rb', buffering=0)

    def test_unseekable_wrapper_does_not_make_a_populated_group_collected(self):
        snapshot = Mock()
        snapshot.fileno.return_value = 42
        snapshot.seek.side_effect = io.UnsupportedOperation('underlying stream is not seekable')
        events = Mock(open=Mock(return_value=nullcontext(snapshot)))
        with patch.object(os, 'pread', return_value=b'populated 1\nfrozen 0\n'):
            self.assertFalse(collected_or_empty_cgroup(events))
        snapshot.seek.assert_not_called()

    def test_errno_less_or_unrelated_read_error_is_not_node_collection(self):
        snapshot = Mock()
        snapshot.fileno.return_value = 42
        for error in (io.UnsupportedOperation('fixture unrelated operation'), OSError(errno.EPERM, 'denied'),
                      OSError(errno.EIO, 'I/O failure'), OSError(errno.EBADF, 'bad fd')):
            with self.subTest(error=error):
                events = Mock(open=Mock(return_value=nullcontext(snapshot)))
                with patch.object(os, 'pread', side_effect=error), self.assertRaises(OSError) as caught:
                    collected_or_empty_cgroup(events)
                self.assertIs(caught.exception, error)


@unittest.skipUnless(sys.platform == 'linux' and hasattr(select, 'poll'), 'Linux cgroup notifications')
class CgroupNotificationTests(unittest.TestCase):
    def event_fixture(self, contents):
        snapshot = Mock()
        snapshot.fileno.return_value = 42
        read = Mock(side_effect=[content.encode() if isinstance(content, str) else content for content in contents])
        events = Mock(open=Mock(return_value=nullcontext(snapshot)))
        poll = Mock()
        return events, snapshot, poll, read

    def test_population_change_is_observed_not_assumed_after_a_notification(self):
        events, snapshot, poll, read = self.event_fixture(['populated 1\n', 'populated 0\n'])
        poll.poll.return_value = [(42, select.POLLPRI)]
        with patch.object(select, 'poll', return_value=poll), patch.object(os, 'pread', read), \
             patch.object(time, 'monotonic', return_value=100):
            self.assertTrue(collected_or_empty_cgroup(events, 104.25))
        poll.register.assert_called_once_with(snapshot, select.POLLPRI | select.POLLERR)
        poll.poll.assert_called_once_with(4250)
        snapshot.seek.assert_not_called()
        self.assertEqual(read.call_args_list, [unittest.mock.call(42, 4096, 0), unittest.mock.call(42, 4096, 0)])

    def test_real_population_or_unrelated_notification_never_passes(self):
        events, snapshot, poll, read = self.event_fixture(['populated 1\n', 'populated 1\n'])
        poll.poll.side_effect = [[(42, select.POLLPRI)], []]
        with patch.object(select, 'poll', return_value=poll), patch.object(os, 'pread', read), \
             patch.object(time, 'monotonic', side_effect=[100, 103]):
            self.assertFalse(collected_or_empty_cgroup(events, 104))
        self.assertEqual(poll.poll.call_args_list, [unittest.mock.call(4000), unittest.mock.call(1000)])

    def test_expired_budget_and_missing_marker_fail_without_a_new_wait(self):
        for content in ('populated 1\n', 'frozen 0\n', ''):
            with self.subTest(content=content):
                events, snapshot, poll, read = self.event_fixture([content])
                with patch.object(select, 'poll', return_value=poll), patch.object(os, 'pread', read), \
                     patch.object(time, 'monotonic', return_value=104):
                    self.assertFalse(collected_or_empty_cgroup(events, 104))
                poll.poll.assert_not_called()

    def test_collection_and_unrelated_io_errors_after_notification_remain_distinct(self):
        for code in (errno.ENOENT, errno.ENODEV, errno.EACCES, errno.EIO, errno.EBADF, errno.ENOTDIR):
            with self.subTest(errno=code):
                events, snapshot, poll, read = self.event_fixture(['populated 1\n', OSError(code, 'after event')])
                poll.poll.return_value = [(42, select.POLLERR)]
                with patch.object(select, 'poll', return_value=poll), patch.object(os, 'pread', read), \
                     patch.object(time, 'monotonic', return_value=100):
                    if code in (errno.ENOENT, errno.ENODEV):
                        self.assertTrue(collected_or_empty_cgroup(events, 104))
                    else:
                        with self.assertRaises(OSError) as caught:
                            collected_or_empty_cgroup(events, 104)
                        self.assertEqual(caught.exception.errno, code)


class TeardownBudgetTests(unittest.TestCase):
    def fixture(self, directory):
        case = LifetimeServiceTests('test_normal_exit_tears_down_detached_children')
        case.state = Path(directory)
        case.repo = case.state
        (case.repo/'target').mkdir()
        (case.state/'cgroup').write_text('/fixture.service')
        case.fds = [101, 102, 103]
        case.sentinel = Mock(poll=Mock(return_value=None))
        return case

    def test_member_and_population_checks_share_the_original_ten_second_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self.fixture(directory)
            with patch.object(time, 'monotonic', side_effect=[100, 100, 102, 108]), \
                 patch.object(select, 'select', return_value=([1], [], [])) as ready, \
                 patch(__name__+'.collected_or_empty_cgroup', return_value=True) as empty:
                case.assert_stopped()
            self.assertEqual([call.args[3] for call in ready.call_args_list], [10, 8, 2])
            empty.assert_called_once_with(Path('/sys/fs/cgroup/fixture.service/cgroup.events'), 110)

    def test_even_an_empty_cgroup_cannot_mask_a_surviving_owned_pidfd(self):
        with tempfile.TemporaryDirectory() as directory:
            case = self.fixture(directory)
            with patch.object(select, 'select', return_value=([], [], [])), \
                 patch(__name__+'.collected_or_empty_cgroup', return_value=True) as empty:
                with self.assertRaisesRegex(AssertionError, 'owned job member survived teardown'):
                    case.assert_stopped()
            empty.assert_not_called()


@unittest.skipUnless(sys.platform == 'linux' and hasattr(os, 'pidfd_open'), 'Linux pidfd supervision')
class LifetimeUnitTests(unittest.TestCase):
    def test_wrong_owner_generation_never_launches(self):
        with patch.object(lifetime.subprocess, 'Popen') as spawn:
            self.assertEqual(lifetime.supervise([(os.getpid(), 'wrong-generation')], ['/bin/true']), 143)
            spawn.assert_not_called()

    def test_missing_owner_never_launches(self):
        with patch.object(lifetime.os, 'pidfd_open', side_effect=ProcessLookupError), patch.object(lifetime.subprocess, 'Popen') as spawn:
            self.assertEqual(lifetime.supervise([(os.getpid(), 'gone')], ['/bin/true']), 143)
            spawn.assert_not_called()

    def test_quick_bootstrap_without_systemd_stays_unscoped(self):
        with tempfile.TemporaryDirectory(prefix='gcl-fallback-') as directory:
            root = Path(directory); (root/'scripts').mkdir(); (root/'bin').mkdir()
            fake = root/'bin/systemctl'; fake.write_text('#!/bin/sh\nexit 1\n'); fake.chmod(0o755)
            source = (ROOT/'scripts/check.sh').read_text()
            prefix = source[:source.index('BEFORE=$(snapshot')]
            script = root/'scripts/check.sh'
            shutil.copy2(ROOT/'scripts/check_target.py', root/'scripts/check_target.py')
            shutil.copy2(ROOT/'scripts/test-python.sh', root/'scripts/test-python.sh')
            shutil.copy2(ROOT/'scripts/test_python.py', root/'scripts/test_python.py')
            script.write_text(prefix + '\ntest -z "$CGROUP" || exit 9\nrmdir "$RUN"\necho fixture-unscoped\n')
            script.chmod(0o755)
            env = {'HOME': str(root), 'PATH': str(root/'bin')+':/usr/bin:/bin', 'VQRO_CHECK_SCOPED': '1'}
            result = subprocess.run([str(script), 'quick'], env=env, text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('UNSCOPED', result.stderr)
            self.assertIn('fixture-unscoped', result.stdout)

    def test_failed_service_launch_is_not_replayed_unscoped(self):
        with patch.object(lifetime.subprocess, 'call', return_value=17) as run:
            self.assertEqual(lifetime.launch_job(['/bin/true'], [(123, 'fixture')], 'vqro-check-fixture.service'), 17)
            self.assertEqual(run.call_count, 1)

    def test_controller_spawns_detached_collection_owner_with_the_held_lock_only(self):
        with tempfile.TemporaryDirectory(prefix='collector-launch-') as directory:
            target = Path(directory)/'target'
            env = {'HOME': directory, 'PATH': '/usr/bin:/bin', 'CARGO_TARGET_DIR': str(target),
                   'HERDR_SOCKET': 'not-forwarded', 'API_TOKEN': 'not-forwarded'}
            def spawn(args, **kwargs):
                self.assertTrue(kwargs['start_new_session'])
                self.assertEqual(len(kwargs['pass_fds']), 1)
                self.assertNotIn('HERDR_SOCKET', kwargs['env'])
                self.assertNotIn('API_TOKEN', kwargs['env'])
                self.assertIn('--collect', args)
                with (target/'.vqro-check.lock').open('a+b') as contender:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return Mock(wait=Mock(return_value=0))
            with patch.dict(os.environ, env, clear=True), patch.object(lifetime.subprocess, 'Popen', side_effect=spawn):
                self.assertEqual(lifetime.launch(['/bin/true']), 0)
            with (target/'.vqro-check.lock').open('a+b') as contender:
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_service_uses_native_cleanup_and_does_not_forward_secrets(self):
        with patch.dict(os.environ, {'HOME': '/fixture', 'PATH': '/usr/bin:/bin', 'CHECK_JOBS': '2',
                                     'ZIG': '/fixture/compiler with spaces/zig',
                                     'HERDR_SOCKET': 'do-not-forward', 'API_TOKEN': 'secret'}, clear=True), \
             patch.object(lifetime.subprocess, 'call', return_value=0) as run:
            self.assertEqual(lifetime.launch_job(['/bin/true'], [(123, 'fixture')], 'vqro-check-fixture.service'), 0)
        args = run.call_args.args[0]
        self.assertIn('--property=KillMode=control-group', args)
        self.assertIn('--property=WatchdogSignal=SIGKILL', args)  # no core dump for a stop timeout
        self.assertIn('--property=ExitType=main', args)
        self.assertIn('--expand-environment=no', args)
        self.assertIn('-i', args)
        self.assertIn('CHECK_JOBS=2', args)
        self.assertEqual(args.count('ZIG=/fixture/compiler with spaces/zig'), 1)
        self.assertFalse(any('secret' in arg or 'HERDR_' in arg for arg in args))


@unittest.skipUnless(sys.platform == 'linux' and hasattr(signal, 'pidfd_send_signal'), 'Linux pidfd integration')
class LifetimeServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runtime = f'/run/user/{os.getuid()}'
        cls.control = {'HOME': os.environ['HOME'], 'PATH': '/usr/bin:/bin', 'XDG_RUNTIME_DIR': runtime,
                       'DBUS_SESSION_BUS_ADDRESS': f'unix:path={runtime}/bus'}
        if not Path(runtime+'/bus').is_socket() or not shutil.which('systemd-run'):
            raise unittest.SkipTest('no accessible systemd user manager')
        probe = subprocess.run(['systemctl', '--user', 'show', '--property=Version'], env=cls.control,
                               capture_output=True, timeout=5)
        if probe.returncode:
            raise unittest.SkipTest('systemd user manager unavailable')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='gcl-')
        self.root = Path(self.temp.name)
        self.state = self.root/'state'; self.state.mkdir()
        self.repo = self.root/'repo'; (self.repo/'scripts').mkdir(parents=True)
        self.env = dict(self.control, HOME=str(self.root), PYTHONDONTWRITEBYTECODE='1',
                        CHECK_RECEIPT=str(self.root/'receipt-${literal}'))
        self.log = (self.root/'controller.log').open('w+')
        self.process = self.driver = None
        self.unit = None
        self.fds = []
        self.groups = []  # Private sessions created by this fixture, never the caller's process group.
        self.sentinel = subprocess.Popen(['/bin/sleep', '300'], env=self.env, start_new_session=True)
        os.mkfifo(self.state/'ready-fifo'); os.mkfifo(self.state/'finish-fifo')
        forest = self.root/'forest.py'
        forest.write_text('''import os, pathlib, signal, sys
state = pathlib.Path(sys.argv[1])
child = os.fork()
if child == 0:
    os.setsid()
    if os.fork(): os._exit(0)
    if sys.argv[2] == 'resistant': signal.signal(signal.SIGTERM, signal.SIG_IGN)
    (state/'leaf-pid').write_text(str(os.getpid()))
    with (state/'ready-fifo').open('w') as ready: ready.write(str(os.getpid())+'\\n')
    while True: signal.pause()
os.waitpid(child, 0)
while True: signal.pause()
''')
        self.forest = forest

    def stage(self, resistant=True, close_fds=False):
        self.close_fds = close_fds
        if close_fds:
            leaf = '''import os,signal,sys\nfrom pathlib import Path\nstate=Path(sys.argv[1])\nsignal.signal(signal.SIGTERM,signal.SIG_IGN)\n(state/'leaf-pid').write_text(str(os.getpid()))\nwith (state/'ready-fifo').open('w') as ready: ready.write(str(os.getpid())+'\\n')\nwhile True: signal.pause()\n'''
            self.forest.write_text('import subprocess,sys\nchild=subprocess.Popen([sys.executable,"-c",' + repr(leaf) +
                                   ',sys.argv[1]],close_fds=True,start_new_session=True)\nchild.wait()\n')
        source = (ROOT/'scripts/check.sh').read_text()
        prefix = source[:source.index('BEFORE=$(snapshot')]
        state = shlex.quote(str(self.state))
        body = f'''\nSTATE={state}
printf '%s\\n' "$$" > "$STATE/gate-pid"
printf '%s\\n' "$PPID" > "$STATE/supervisor-pid"
printf '%s\\n' "$RUN" > "$STATE/run-dir"
printf '%s\\n' "$VQRO_CHECK_UNIT" > "$STATE/unit"
printf '%s\\n' "$CGROUP" > "$STATE/cgroup"
printf '%s\\n' "$CHECK_RECEIPT" > "$STATE/forwarded-receipt"
python3 -I {shlex.quote(str(self.forest))} "$STATE" {'resistant' if resistant else 'normal'} &
printf '%s\\n' "$!" > "$STATE/forest-pid"
IFS= read -r leaf < "$STATE/ready-fifo"
scoped_leftovers > "$STATE/leftovers"
printf 'fixture-live-stdout\\n'
printf 'fixture-live-stderr\\n' >&2
touch "$STATE/ready"
IFS= read -r code < "$STATE/finish-fifo"
exit "$code"
'''
        script = self.repo/'scripts/check.sh'
        script.write_text(prefix + body); script.chmod(0o755)
        shutil.copy2(ROOT/'scripts/check_target.py', self.repo/'scripts/check_target.py')
        shutil.copy2(ROOT/'scripts/check_lifetime.py', self.repo/'scripts/check_lifetime.py')
        shutil.copy2(ROOT/'scripts/test-python.sh', self.repo/'scripts/test-python.sh')
        shutil.copy2(ROOT/'scripts/test_python.py', self.repo/'scripts/test_python.py')
        return script

    def ready(self):
        deadline = time.monotonic()+15
        while not (self.state/'ready').exists():
            if self.process and self.process.poll() is not None:
                self.fail((self.root/'controller.log').read_text())
            if time.monotonic() >= deadline:
                self.fail('private service startup timeout: '+(self.root/'controller.log').read_text())
            time.sleep(.01)
        output = (self.root/'controller.log').read_text()
        self.assertIn('fixture-live-stdout', output, 'gate output must stream before job completion')
        self.assertIn('fixture-live-stderr', output, 'gate errors must stream before job completion')
        self.unit = (self.state/'unit').read_text().strip()
        self.assertTrue(self.unit.startswith('vqro-check-') and self.unit.endswith('.service'))
        cgroup = (self.state/'cgroup').read_text().strip()
        self.assertTrue(cgroup.endswith('/'+self.unit), cgroup)
        self.assertEqual((self.state/'forwarded-receipt').read_text().strip(), self.env['CHECK_RECEIPT'])
        # The helper MainPID is an ancestor, not a leak. Only the already-detached leaf is reported.
        leaf = int((self.state/'leaf-pid').read_text())
        found = [int(line.split()[0]) for line in (self.state/'leftovers').read_text().splitlines()]
        self.assertEqual(found, [] if self.close_fds else [leaf])
        with (self.repo/'target/.vqro-check.lock').open('a+b') as contender:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name in ('gate-pid', 'supervisor-pid', 'forest-pid', 'leaf-pid'):
            self.fds.append(os.pidfd_open(int((self.state/name).read_text())))
        owner = json.loads((self.repo/'target/.vqro-check-owner.json').read_text())
        self.assertNotIn('/'+self.unit, Path(f'/proc/{owner["pid"]}/cgroup').read_text(),
                         'collection owner must be outside the job being torn down')
        self.fds.append(os.pidfd_open(owner['pid']))

    def launch(self, resistant=True, wrapped=False, close_fds=False):
        command = [str(self.stage(resistant, close_fds=close_fds)), 'quick']
        if wrapped:
            command = ['flock', str(self.repo/'target')+'.lock', *command]
        self.process = subprocess.Popen(command, cwd=self.repo, env=self.env,
                                        stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log, start_new_session=True)
        self.groups.append(self.process.pid)
        self.ready()

    def assert_stopped(self):
        deadline = time.monotonic() + 10
        for fd in self.fds:
            self.assertTrue(select.select([fd], [], [], max(0, deadline - time.monotonic()))[0], 'owned job member survived teardown')
        events = Path('/sys/fs/cgroup'+(self.state/'cgroup').read_text().strip())/'cgroup.events'
        self.assertTrue(collected_or_empty_cgroup(events, deadline), 'owned cgroup is still populated')
        self.assertIsNone(self.sentinel.poll(), 'unrelated owned sentinel must not be touched')
        with (self.repo/'target/.vqro-check.lock').open('a+b') as contender:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def tearDown(self):
        # Also reap launch shims/controllers if an assertion failed before a unit was created.
        for group in self.groups:
            try: os.killpg(group, signal.SIGKILL)
            except ProcessLookupError: pass
        if not self.unit and (self.state/'unit').exists(): self.unit = (self.state/'unit').read_text().strip()
        if self.unit:
            subprocess.run(['systemctl', '--user', 'stop', self.unit], env=self.control,
                           capture_output=True, timeout=10)  # Only this test's unique unit, never a pattern.
        for process in (self.process, self.driver, self.sentinel):
            if process:
                if process.poll() is None: process.terminate()
                try: process.wait(timeout=5)
                except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)
        for fd in self.fds: os.close(fd)
        self.log.close()
        if (self.state/'run-dir').exists():
            run = Path((self.state/'run-dir').read_text().strip())
            if run.exists(): run.rmdir()  # Only this fixture's empty, recorded mktemp directory.
        self.temp.cleanup()

    def test_normal_exit_tears_down_detached_children(self):
        self.launch(resistant=False)
        (self.state/'finish-fifo').write_text('0\n')
        self.assertEqual(self.process.wait(timeout=10), 0, (self.root/'controller.log').read_text())
        self.assert_stopped()

    @unittest.skipUnless(shutil.which('flock'), 'external flock unavailable')
    def test_external_target_lock_survives_service_bootstrap_without_inner_deadlock(self):
        self.launch(resistant=False, wrapped=True)
        (self.state/'finish-fifo').write_text('0\n')
        self.assertEqual(self.process.wait(timeout=10), 0, (self.root/'controller.log').read_text())
        self.assert_stopped()

    def test_close_fds_resistant_child_keeps_contender_excluded_until_collection(self):
        self.close_fds_teardown_contender(kill_controller=False)

    def test_controller_death_retains_lock_through_close_fds_child_collection(self):
        self.close_fds_teardown_contender(kill_controller=True)

    def close_fds_teardown_contender(self, kill_controller):
        self.launch(close_fds=True)
        lock = self.repo/'target/.vqro-check.lock'
        owner = lock.stat()
        leaf = int((self.state/'leaf-pid').read_text())
        for entry in Path(f'/proc/{leaf}/fd').iterdir():
            value = entry.stat()
            self.assertNotEqual((value.st_dev, value.st_ino), (owner.st_dev, owner.st_ino),
                                'the resistant child must not inherit the lock')
        # Arm the contender before killing the gate, but let it attempt the lock
        # only after gate and forest-parent death. This avoids a startup race
        # consuming systemd's deliberately short forced-kill window.
        code = ('import sys\nsys.path.insert(0,sys.argv[1])\nfrom check_target import target_lock\n'
                'print("armed",flush=True)\nsys.stdin.buffer.read(1)\n'
                'with target_lock(sys.argv[2]): print("entered",flush=True)\n')
        contender = subprocess.Popen([sys.executable, '-c', code, str(ROOT/'scripts'), str(self.repo/'target')],
                                     env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def cleanup():
            if contender.poll() is None: contender.kill()
            contender.communicate(timeout=5)
        self.addCleanup(cleanup)
        self.assertTrue(select.select([contender.stdout], [], [], 5)[0])
        self.assertEqual(contender.stdout.readline(), b'armed\n')
        if kill_controller:
            self.process.kill()
        else:
            signal.pidfd_send_signal(self.fds[0], signal.SIGKILL)
        for fd in (self.fds[0], self.fds[2]):
            self.assertTrue(select.select([fd], [], [], 5)[0])
        self.assertFalse(select.select([self.fds[3]], [], [], 0)[0], 'fixture did not cover the teardown interval')
        contender.stdin.write(b'x'); contender.stdin.flush()
        self.assertTrue(select.select([contender.stdout], [], [], 5)[0])
        self.assertIn(b'waiting for target lock', contender.stdout.readline())
        self.assertFalse(select.select([self.fds[3]], [], [], 0)[0], 'contender did not wait during teardown')
        self.assertFalse(select.select([self.fds[4]], [], [], 0)[0], 'collection owner exited during teardown')
        self.assertTrue(select.select([contender.stdout], [], [], 10)[0])
        self.assertEqual(contender.stdout.readline(), b'entered\n')
        events = Path('/sys/fs/cgroup'+(self.state/'cgroup').read_text().strip())/'cgroup.events'
        self.assertTrue(collected_or_empty_cgroup(events, time.monotonic()), 'contender entered before native collection')
        contender.communicate(timeout=5)
        self.assertEqual(contender.returncode, 0)
        self.process.wait(timeout=10)
        self.assert_stopped()

    def test_native_population_notification_waits_for_job_completion(self):
        self.launch(resistant=False)
        events = Path('/sys/fs/cgroup'+(self.state/'cgroup').read_text().strip())/'cgroup.events'
        deadline = time.monotonic() + 10
        armed = threading.Event()
        native = select.poll()
        class NotifyingPoll:
            def register(self, *args): native.register(*args)
            def poll(self, timeout):
                armed.set()
                return native.poll(timeout)
        with ThreadPoolExecutor(max_workers=1) as executor, patch.object(select, 'poll', return_value=NotifyingPoll()):
            observation = executor.submit(collected_or_empty_cgroup, events, deadline)
            self.assertTrue(armed.wait(max(0, deadline-time.monotonic())), 'must observe populated before stopping')
            (self.state/'finish-fifo').write_text('0\n')
            self.assertEqual(self.process.wait(timeout=max(0, deadline-time.monotonic())), 0)
            self.assertTrue(observation.result(timeout=max(0, deadline-time.monotonic())))
        self.assert_stopped()

    def test_term_int_hup_and_sigkill_of_controller_tears_down_its_job(self):
        # Separate tests are generated below so every case owns/reaps its own fixture.
        self.launch()
        self.process.send_signal(self.interrupt_signal)
        self.assertNotEqual(self.process.wait(timeout=10), 0)
        self.assert_stopped()

    def test_sigkill_of_actual_gate_is_also_native_job_completion(self):
        self.launch()
        signal.pidfd_send_signal(self.fds[0], signal.SIGKILL)
        self.assertNotEqual(self.process.wait(timeout=10), 0)
        self.assert_stopped()

    def test_parent_death_during_service_launch_never_starts_the_gate(self):
        script = self.stage()
        shimdir = self.root/'bin'; shimdir.mkdir()
        os.mkfifo(self.state/'launch-release')
        shim = shimdir/'systemd-run'
        shim.write_text('#!/bin/bash\nSTATE=' + shlex.quote(str(self.state)) + '''
for arg in "$@"; do
    case "$arg" in --unit=*) printf '%s\\n' "${arg#--unit=}" > "$STATE/unit" ;; esac
done
touch "$STATE/launch-paused"
IFS= read -r proceed < "$STATE/launch-release"
exec /usr/bin/systemd-run "$@"
''')
        shim.chmod(0o755)
        driver = self.root/'startup-driver.py'
        driver.write_text('''import pathlib, subprocess, sys
child = subprocess.Popen(sys.argv[1:])
pathlib.Path('controller-pid').write_text(str(child.pid))
raise SystemExit(child.wait())
''')
        self.driver = subprocess.Popen([sys.executable, '-I', str(driver), str(script), 'quick'], cwd=self.repo,
                                      env=dict(self.env, PATH=str(shimdir)+':/usr/bin:/bin'),
                                      stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log, start_new_session=True)
        self.groups.append(self.driver.pid)
        deadline = time.monotonic()+15
        while not (self.state/'launch-paused').exists():
            self.assertLess(time.monotonic(), deadline, (self.root/'controller.log').read_text())
            time.sleep(.01)
        fd = os.pidfd_open(int((self.repo/'controller-pid').read_text())); self.fds.append(fd)
        self.driver.kill(); self.driver.wait(timeout=5)
        (self.state/'launch-release').write_text('continue\n')
        self.assertTrue(select.select([fd], [], [], 10)[0], 'orphaned launcher survived startup rejection')
        self.assertFalse((self.state/'gate-pid').exists(), 'dead owner must be rejected before the gate starts')
        self.assertIsNone(self.sentinel.poll())

    def test_parent_death_stops_an_orphaned_controller_and_job(self):
        script = self.stage()
        driver = self.root/'driver.py'
        driver.write_text('''import pathlib, subprocess, sys
child = subprocess.Popen(sys.argv[1:])
pathlib.Path('controller-pid').write_text(str(child.pid))
raise SystemExit(child.wait())
''')
        self.driver = subprocess.Popen([sys.executable, '-I', str(driver), str(script), 'quick'], cwd=self.repo,
                                      env=self.env, stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log,
                                      start_new_session=True)
        self.groups.append(self.driver.pid)
        self.ready()
        controller = int((self.repo/'controller-pid').read_text())
        fd = os.pidfd_open(controller); self.fds.append(fd)
        self.driver.kill(); self.driver.wait(timeout=5)
        self.assert_stopped()


# Give each interruption a fresh fixture and a visible unittest result.
_interrupt = LifetimeServiceTests.test_term_int_hup_and_sigkill_of_controller_tears_down_its_job
del LifetimeServiceTests.test_term_int_hup_and_sigkill_of_controller_tears_down_its_job
for _name, _sig in (('term', signal.SIGTERM), ('int', signal.SIGINT), ('hup', signal.SIGHUP), ('kill', signal.SIGKILL)):
    def _case(self, sig=_sig):
        self.interrupt_signal = sig
        _interrupt(self)
    setattr(LifetimeServiceTests, 'test_controller_'+_name, _case)


if __name__ == '__main__': unittest.main()
