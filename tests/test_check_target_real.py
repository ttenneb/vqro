"""Real Cargo freshness regression: tiny private workspace, two git worktrees.

No vqro repository builds, registry access or shared development target. The
fixture intentionally makes changed second-checkout sources older than cached
artifacts, then checks executable identity rather than Cargo's exit code.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CARGO = shutil.which('cargo')


@unittest.skipUnless(CARGO, 'real Cargo unavailable on PATH; mtime regression not verified')
@unittest.skipIf(sys.platform == 'win32', 'check.sh provenance regression is POSIX-only')
class RealTargetCheckout(unittest.TestCase):
    def test_two_worktrees_reproduce_stale_debug_release_and_bridge_then_guard_rebuilds(self):
        with tempfile.TemporaryDirectory(prefix='cargo-provenance-') as directory:
            root = Path(directory)
            first, second, target = (root / name for name in ('first', 'second', 'target'))
            first.mkdir(); (first/'src/bin').mkdir(parents=True); (first/'helper/src').mkdir(parents=True)
            env = {'HOME': os.environ['HOME'], 'PATH': os.environ['PATH'], 'CARGO_TARGET_DIR': str(target),
                   'CARGO_BUILD_JOBS': '2', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null'}
            def command(argv, cwd=first):
                result = subprocess.run(argv, cwd=cwd, env=env, text=True, capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 0, (argv, result.stdout, result.stderr))
                return result.stdout.strip()
            def git(*args):
                return command(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                                '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', *args])
            (first/'Cargo.toml').write_text('[package]\nname="vqro"\nversion="0.0.1"\nedition="2021"\n'
                                           '[workspace]\nmembers=["helper"]\n'
                                           '[dependencies]\nhelper={path="helper"}\n')
            (first/'helper/Cargo.toml').write_text('[package]\nname="helper"\nversion="0.0.1"\nedition="2021"\n')
            def sources(checkout, value):
                (checkout/'src/main.rs').write_text('fn main(){println!("'+value+':{}",helper::value());}\n')
                (checkout/'src/bin/bridge.rs').write_text('fn main(){println!("'+value+'-bridge");}\n')
                (checkout/'helper/src/lib.rs').write_text('pub fn value()->&\'static str{"'+value+'"}\n')
            sources(first, 'one')
            git('init', '.')
            command([CARGO, 'generate-lockfile', '--offline'])
            git('add', '.'); git('commit', '-m', 'private fixture one')
            git('worktree', 'add', '-b', 'second', str(second))
            sources(second, 'two')
            command(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                     '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', 'commit', '-am', 'private fixture two'], second)
            def prepare(checkout):
                command([sys.executable, str(ROOT/'scripts/check_target.py'), str(checkout), str(target)], checkout)
            def build(checkout):
                for profile in ([], ['--release']):
                    command([CARGO, 'build', '--offline', '--locked', '--bins', *profile], checkout)
            def outputs():
                return {profile: [command([str(target/profile/binary)]) for binary in ('vqro', 'bridge')]
                        for profile in ('debug', 'release')}
            prepare(first); build(first)
            expected_one = {profile: ['one:one', 'one-bridge'] for profile in ('debug', 'release')}
            expected_two = {profile: ['two:two', 'two-bridge'] for profile in ('debug', 'release')}
            self.assertEqual(outputs(), expected_one)
            # Deterministic freshness trap, not a scheduler timing race.
            for path in second.rglob('*'):
                if path.is_file() and path.name != '.git':
                    os.utime(path, ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))
            build(second)
            stale = outputs()
            self.assertEqual(stale, expected_one, 'real Cargo did not reproduce the stale-artifact control')
            print('EXPECTED RED real Cargo: second checkout reused', json.dumps(stale), flush=True)
            prepare(second)
            self.assertEqual(json.loads((target/'.vqro-check-source.json').read_text())['checkout'], str(second.resolve()))
            build(second)
            fresh = outputs()
            self.assertEqual(fresh, expected_two)
            print('GREEN real Cargo after guard:', json.dumps(fresh), flush=True)


if __name__ == '__main__': unittest.main()
