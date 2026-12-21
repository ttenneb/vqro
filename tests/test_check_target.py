"""Actual build-step checkout guard; fake Cargo only, private targets."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if sys.platform == 'win32':
    raise unittest.SkipTest('check.sh build-step controls require POSIX shell')

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'scripts/check.sh').read_text()
START = SOURCE.index('no_warnings() {')
BUILD = SOURCE[START:SOURCE.index('\n}', START) + 2]


class TargetCheckout(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='target-guard-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / 'bin'; self.bin.mkdir()
        self.target = self.root / 'target'; self.target.mkdir()
        self.trace = self.root / 'cargo.jsonl'
        cargo = self.bin / 'cargo'
        cargo.write_text('#!' + sys.executable + '\n' + '''import json,os,sys
with open(os.environ['TRACE'],'a') as f: f.write(json.dumps(sys.argv[1:])+'\\n')
if sys.argv[1] in ('metadata','clean') and os.environ.get('CARGO_TARGET_DIR') != os.environ['EXPECT_TARGET']: sys.exit(12)
if sys.argv[1]=='metadata':
 print(json.dumps({'workspace_members':['vqro-id','helper-id'],'packages':[{'id':'vqro-id','name':'vqro'},{'id':'helper-id','name':'helper'},{'id':'dep-id','name':'dependency'}]}))
if sys.argv[1]=='clean' and os.environ.get('FAIL_CLEAN'): sys.exit(9)
''')
        cargo.chmod(0o755)
        self.env = {'HOME': os.environ['HOME'], 'PATH': str(self.bin) + ':/usr/bin:/bin', 'TRACE': str(self.trace), 'EXPECT_TARGET': str(self.target)}

    def build(self, checkout=ROOT, **env):
        # Extract and exercise the actual existing build function, never a gate.
        script = BUILD + '\nno_warnings\n'
        prefix = 'REPO="$1"; TARGET="$2"; VQRO_PYTHON="$3"; CARGO=(env);\n'
        return subprocess.run(['bash', '-c', prefix + script, 'fixture', str(checkout), str(self.target), sys.executable],
                              env=dict(self.env, **env), text=True, capture_output=True, timeout=10)

    def commands(self):
        return [json.loads(line) for line in self.trace.read_text().splitlines()]

    def test_missing_marker_cleans_all_workspace_packages_before_build(self):
        result = self.build(); self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        self.assertIn(['clean', '-p', 'vqro', '-p', 'helper'], commands)
        self.assertIn(['clean', '-p', 'vqro', '-p', 'helper', '--release'], commands)
        self.assertLess(next(i for i, row in enumerate(commands) if row[0] == 'clean'),
                        next(i for i, row in enumerate(commands) if row[0] == 'build'))
        self.assertNotIn('dependency', commands[1])

    def test_same_checkout_keeps_warm_artifacts_even_if_head_changes(self):
        self.assertEqual(self.build().returncode, 0)
        marker = self.target / '.vqro-check-source.json'
        value = json.loads(marker.read_text()); value['head'] = '0' * 40
        marker.write_text(json.dumps(value))
        self.trace.write_text('')
        result = self.build(); self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(row[0] == 'clean' for row in self.commands()))
        self.assertEqual(json.loads(marker.read_text())['checkout'], str(ROOT.resolve()))
        self.assertNotEqual(json.loads(marker.read_text())['head'], '0' * 40)

    def test_checkout_switch_cleans(self):
        self.assertEqual(self.build().returncode, 0)
        marker = self.target / '.vqro-check-source.json'
        value = json.loads(marker.read_text()); value['checkout'] = str(self.root / 'other')
        marker.write_text(json.dumps(value)); self.trace.write_text('')
        self.assertEqual(self.build().returncode, 0)
        self.assertTrue(any(row[0] == 'clean' for row in self.commands()))

    def test_corrupt_marker_cleans(self):
        for invalid in ('{broken', '{}', '[]', '{"version":1,"checkout":"relative","head":"bad"}', 'x' * 20000,
                        json.dumps({'version': True, 'checkout': str(ROOT.resolve()), 'head': '0'*40}),
                        json.dumps({'version': 1.0, 'checkout': str(ROOT.resolve()), 'head': '0'*40})):
            with self.subTest(invalid=invalid[:60]):
                (self.target / '.vqro-check-source.json').write_text(invalid)
                self.trace.write_text('')
                result = self.build(); self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(any(row[0] == 'clean' for row in self.commands()))

    def test_two_actual_checkouts_sharing_target_clean_on_switch_only(self):
        self.assertEqual(self.build().returncode, 0)
        other = self.root / 'checkout'; (other / 'scripts').mkdir(parents=True)
        (other / 'scripts/check_target.py').symlink_to(ROOT / 'scripts/check_target.py')
        env = dict(self.env, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null')
        subprocess.run(['git', 'init', str(other)], env=env, check=True, capture_output=True)
        subprocess.run(['git', '-C', str(other), '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                        '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', 'commit', '--allow-empty', '-m', 'fixture'],
                       env=env, check=True, capture_output=True)
        self.trace.write_text('')
        result = self.build(other); self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(row[0] == 'clean' for row in self.commands()))
        marker = json.loads((self.target / '.vqro-check-source.json').read_text())
        self.assertEqual(marker['checkout'], str(other.resolve()))
        self.trace.write_text('')
        self.assertEqual(self.build(other).returncode, 0)
        self.assertFalse(any(row[0] == 'clean' for row in self.commands()))

    def test_failed_marker_publication_stops_build(self):
        (self.target / '.vqro-check-source.json').mkdir()
        result = self.build()
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(any(row[0] == 'clean' for row in self.commands()))
        self.assertFalse(any(row[0] == 'build' for row in self.commands()))

    def test_failed_clean_does_not_claim_target_or_build(self):
        result = self.build(FAIL_CLEAN='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.target / '.vqro-check-source.json').exists())
        self.assertFalse(any(row[0] == 'build' for row in self.commands()))


if __name__ == '__main__': unittest.main()
