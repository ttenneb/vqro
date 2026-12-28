"""The approved extraction line, without touching any core or native runtime."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

from agent_context import HELP, body_text


class InboxTextCLI(unittest.TestCase):
    def test_exact_help_line_extracts_text_from_json(self):
        if shutil.which('jq') is None:
            self.skipTest('jq unavailable; missing-jq path has its own check')
        text = '2 waiting\n  1  in Pi  steer  "message"'
        data = json.dumps({'text': text, 'version': 1})
        # Test shell syntax/extraction ONLY; this function is not a vqro runtime fixture.
        import shlex
        script = 'vqro() { printf "%s\\n" ' + shlex.quote(data) + '; }; ' + HELP.removeprefix('✉ inbox: ')
        result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', script],
                                env={'HOME': os.environ['HOME'], 'PATH': os.environ['PATH']},
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, text + '\n')

    def test_missing_jq_fails_readably_without_a_new_wrapper(self):
        with tempfile.TemporaryDirectory(prefix='inbox-cli-') as directory:
            script = 'vqro() { printf "%s\\n" \'{"text":"message"}\'; }; ' + HELP.removeprefix('✉ inbox: ')
            result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', script],
                                    env={'HOME': directory, 'PATH': directory},
                                    capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('jq', result.stderr)
        self.assertIn('command not found', result.stderr)

    def test_body_display_is_control_safe_but_preserves_line_breaks(self):
        raw = 'one\n\x1b]52;c;secret\x07\u202e'
        displayed = body_text(raw)
        self.assertIn('\n', displayed)
        self.assertNotIn('\x1b', displayed)
        self.assertNotIn('\x07', displayed)
        self.assertNotIn('\u202e', displayed)
        self.assertIn('secret', displayed)
