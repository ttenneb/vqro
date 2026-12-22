"""Read-only workspace Git observations must never take the optional index lock."""
import ctypes
import os
import sys
import types
import unittest
from unittest import mock

import test_workspace_tree as tree


class WorkspaceGitLocks(unittest.TestCase):
    setUp = tree.WorkspaceTree.setUp
    git = tree.WorkspaceTree.git
    scan = tree.WorkspaceTree.scan

    def test_git_helper_disables_optional_locks_and_preserves_other_environment(self):
        reply = types.SimpleNamespace(returncode=0, stdout="clean\n")
        with mock.patch.dict(os.environ, {"GIT_OPTIONAL_LOCKS": "1", "VQRO_LOCK_TEST": "keep"}), \
                mock.patch("subprocess.run", return_value=reply) as run:
            self.assertEqual(self.ws["git"](str(self.repo), "status", "--porcelain"), "clean\n")
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["git", "-C", str(self.repo), "status", "--porcelain"])
        self.assertEqual(kwargs.get("env", {}).get("GIT_OPTIONAL_LOCKS"), "0")
        self.assertEqual(kwargs["env"]["VQRO_LOCK_TEST"], "keep")
        self.assertEqual(kwargs["timeout"], 10)

    @unittest.skipUnless(sys.platform == "linux", "inotify records transient lock creation on Linux")
    def test_real_scan_never_creates_index_lock_in_repo_or_linked_worktrees(self):
        paths = (self.repo, self.node, self.models)
        for path in paths:
            (path / "tracked").write_text("tracked\n")
            self.git("-C", str(path), "add", "tracked")
            self.git("-C", str(path), "commit", "-q", "-m", "tracked fixture")
        libc = ctypes.CDLL(None, use_errno=True)
        libc.inotify_init1.argtypes, libc.inotify_init1.restype = [ctypes.c_int], ctypes.c_int
        libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        libc.inotify_add_watch.restype = ctypes.c_int
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        self.assertGreaterEqual(fd, 0, ctypes.get_errno())
        self.addCleanup(os.close, fd)
        for path in paths:
            admin = self.git("-C", str(path), "rev-parse", "--absolute-git-dir").strip()
            self.assertGreaterEqual(libc.inotify_add_watch(fd, os.fsencode(admin), 0x100 | 0x80), 0)

        def retouch(delta):
            for path in paths:
                file = path / "tracked"
                stat = file.stat()
                os.utime(file, ns=(stat.st_atime_ns, stat.st_mtime_ns + delta))

        def events():
            data = bytearray()
            while True:
                try:
                    data.extend(os.read(fd, 65536))
                except BlockingIOError:
                    return bytes(data)

        # A positive control proves the watcher sees even immediately removed index.lock files.
        retouch(2_000_000_000)
        with mock.patch.dict(os.environ, {"GIT_OPTIONAL_LOCKS": "1"}):
            self.git("status", "--porcelain")
        self.assertIn(b"index.lock\0", events(), "positive control did not create an optional lock")
        retouch(4_000_000_000)
        with mock.patch.dict(os.environ, {"GIT_OPTIONAL_LOCKS": "1"}):
            data = self.scan(self.repo)
        self.assertNotIn(b"index.lock\0", events(), "read-only scan briefly created an index lock")
        self.assertTrue(data[0]["git"])
        self.assertEqual(len(data[0]["worktrees"]), 2)
        self.assertTrue(all(w["dirty"] == 0 for w in data[0]["worktrees"]))

    def test_explicit_worktree_creation_keeps_its_normal_write_command(self):
        create = self.ws["new_worktree"]
        reply = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        with mock.patch.dict(create.__globals__, {"git": lambda *_: None, "scan": lambda: None}), \
                mock.patch("subprocess.run", return_value=reply) as run:
            create({"repo": str(self.repo), "text": "new-branch"})
        argv = run.call_args.args[0]
        self.assertEqual(argv[:5], ["git", "-C", str(self.repo), "worktree", "add"])
        self.assertNotIn("env", run.call_args.kwargs)
        self.assertNotIn("--no-optional-locks", argv)


if __name__ == "__main__":
    unittest.main()
