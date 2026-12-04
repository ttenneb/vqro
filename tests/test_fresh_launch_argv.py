"""Fresh policy source cases; no native parser execution/qualification."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from plugin_launch_selection import fresh_argv


class FreshArgv(unittest.TestCase):
    def test_pi_native_session_loader_and_mode_tokens_refuse(self):
        for runtime in ('pi', 'pi1'):
            for flag in ('--session', '--session-id', '--session-dir', '--resume', '-r', '--continue', '-c', '--fork',
                         '--no-session', '--extension', '-e', '--no-extensions', '-ne', '--mode', '--print', '-p'):
                for spelling in (flag, flag + '=private'):
                    with self.subTest(runtime=runtime, spelling=spelling):
                        self.assertFalse(fresh_argv(runtime, ['/private/native', spelling, 'private']))

    def test_claude_native_session_settings_plugin_and_headless_tokens_refuse(self):
        for flag in ('--resume', '-r', '-rprivate', '--continue', '-c', '--settings', '--setting-sources', '--managed-settings',
                     '--plugin-dir', '--plugin-url=private', '--plugin-future', '--session-id', '--fork-session', '--print', '-p',
                     '--input-format', '--output-format', '--resume-session-at', '--resume-drops-turn', '--no-session-persistence'):
            with self.subTest(flag=flag): self.assertFalse(fresh_argv('claude', ['/private/native', flag]))

    def test_other_arguments_are_allowed_and_codex_full_is_not_offered(self):
        for runtime in ('pi', 'pi1', 'claude'):
            self.assertTrue(fresh_argv(runtime, ['/private/native', '--model', 'private-model', 'ordinary prompt']))
        self.assertFalse(fresh_argv('codex', ['/private/codex']))
        self.assertFalse(fresh_argv('codex', ['/private/codex', 'resume', '--profile=private']))


if __name__ == '__main__': unittest.main()
