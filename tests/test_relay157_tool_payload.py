"""relay-157 read-only tool payload/fallback: synthetic data, no tool execution."""
import unittest
import agent_transcript as transcript


class ToolPayload(unittest.TestCase):
    def value(self, command=None, output='fixture output'):
        return {'title': 'bash', 'status': 'completed',
                'input': {'command': command if command is not None else 'printf %s ' + 'long-argument-' * 100},
                'content': [{'type': 'text', 'text': output}]}

    def test_expanded_main_is_first_wrapped_and_has_separate_exact_copy(self):
        value = self.value()
        command = value['input']['command']
        row = transcript.tool_row('tool-fixture', value)
        self.assertEqual(row['children'][0]['text'], command)
        self.assertTrue(row['children'][0]['wrap'])
        self.assertEqual(row['children'][0]['style'], 'dim')
        copy = next(item for item in row['menu'] if item.get('label') == 'Copy command')
        self.assertEqual(copy['command'], 'client.copy')
        self.assertEqual(copy['args']['text'], command)
        self.assertEqual(row['copy'], 'fixture output')
        self.assertEqual(row['columns'][1], transcript.primary_argument('bash', value['input'])[0])

    def test_popup_keeps_raw_ansi_and_only_reported_runtime_facts(self):
        value = self.value(output='\x1b[31mfailed\x1b[0m\nend')
        value.update(native={'structuredContent': {'exit_code': 1}}, duration_ms=2300)
        panel = transcript.tool_payload(value)
        self.assertEqual(panel['title'], 'bash · exit 1 · 2.3 s')
        root = panel['items'][0]
        self.assertEqual(set(root), {'id', 'type', 'text', 'transcript'})
        self.assertEqual(root['type'], 'terminal')
        self.assertEqual(root['text'], 'bash transcript')
        self.assertNotIn('command', root, 'root command activates an executable UI action')
        self.assertNotIn('fallback', root)
        terminal = root['transcript']
        self.assertEqual(terminal['command'], value['input']['command'])
        self.assertEqual(terminal['output'], transcript.text_of(value))
        self.assertEqual(terminal['exit'], 1)
        self.assertEqual(terminal['duration_ms'], 2300)
        self.assertTrue(terminal['shell'])
        self.assertNotIn('\x1b', root['text'])
        self.assertNotIn('actions', terminal)  # generic client owns terminal copy, no duplicated output
        self.assertNotIn('cut_bytes', terminal)
        unknown = transcript.tool_payload(self.value())['items'][0]['transcript']
        self.assertNotIn('exit', unknown)
        self.assertNotIn('duration_ms', unknown)

    def test_non_shell_main_keeps_raw_path_without_a_shell_prompt(self):
        value = {'title': 'read', 'input': {'path': '/srv/fixture/' + 'long-path/'*40},
                 'content': [{'type': 'text', 'text': 'read output'}]}
        row = transcript.tool_payload(value)['items'][0]
        terminal = row['transcript']
        self.assertEqual(terminal['command'], value['input']['path'])
        self.assertNotIn('shell', terminal)
        self.assertEqual(row['text'], 'read transcript')

    def test_tools_without_main_do_not_gain_a_fake_command_or_copy(self):
        value = {'title': 'status', 'input': {'verbose': True},
                 'content': [{'type': 'text', 'text': 'status output'}]}
        row = transcript.tool_row('no-main', value)
        terminal = transcript.tool_payload(value)['items'][0]['transcript']
        self.assertNotIn('command', terminal)
        self.assertNotIn('shell', terminal)
        self.assertFalse(any(item.get('label') == 'Copy command' for item in row.get('menu', [])))
        self.assertEqual(row['copy'], 'status output')

    def test_view_action_reads_exact_sdk_tool_and_never_invokes_native_work(self):
        import test_agent_pane as pane
        base = pane.AgentPane()
        base.setUp()
        self.addCleanup(base.doCleanups)
        value = dict(self.value(), position=1)
        base.feed(pane.snapshot({('tool', 'tool-fixture'): value}))
        row = transcript.tool_row('tool-fixture', value, resource='r2', epoch='e1')
        view = next(item for item in row['actions'] if item.get('text') == 'view')
        self.assertEqual(view['command'], 'agents.tool_output')
        self.assertEqual(view['args'], {'resource': 'r2', 'tool': 'tool-fixture', 'epoch': 'e1'})
        effects = len([method for method, _ in base.core.calls if method == 'resource.invoke'])
        reply = base.core.handlers[view['command']](view['args'])
        shown = base.core.live[reply['client']['popup']['view']]['items'][0]['transcript']
        self.assertEqual(shown['command'], value['input']['command'])
        self.assertEqual(shown['output'], 'fixture output')
        self.assertEqual(len([method for method, _ in base.core.calls if method == 'resource.invoke']), effects)
        wrong = base.core.handlers[view['command']](dict(view['args'], epoch='wrong-epoch'))
        stale = base.core.live[wrong['client']['popup']['view']]
        self.assertNotIn(value['input']['command'], str(stale))
        self.assertIn('no longer', str(stale))
        self.assertEqual(len([method for method, _ in base.core.calls if method == 'resource.invoke']), effects)
        table = transcript.tools_table([('tool-fixture', value)], 'Tools', resource='r2', epoch='e1')
        self.assertTrue(any(item.get('command') == 'agents.tool_output' for item in table['items'][0]['menu']))

    def test_native_record_size_is_disclosed_but_not_invented_output_cut_bytes(self):
        value = self.value()
        value['native'] = {'record_bytes': 1024 * 1024}
        panel = transcript.tool_payload(value)
        self.assertIn('1.0 MB', panel['title'])
        self.assertIn('full output in Pi', panel['title'])
        self.assertNotIn('cut_bytes', panel['items'][0]['transcript'])
        self.assertEqual(panel['items'][0]['transcript']['output'], 'fixture output')

    def test_status_text_and_non_integer_exit_do_not_invent_runtime_facts(self):
        value = self.value(output='Command exited with code 9')
        value.update(status='failed', native={'structuredContent': {'exit_code': True}}, duration_ms=-1)
        panel = transcript.tool_payload(value)
        self.assertEqual(panel['title'], 'bash')
        self.assertNotIn('exit', panel['items'][0]['transcript'])
        self.assertNotIn('duration_ms', panel['items'][0]['transcript'])

    def test_both_bounds_are_counted_and_uncopyable_tail_is_never_claimed_full(self):
        value = self.value(command='command-'*2000, output='🙂'*10000)
        terminal = transcript.tool_payload(value)['items'][0]['transcript']
        self.assertEqual(terminal['cut_bytes'], len(transcript.text_of(value).encode()) - len(terminal['output'].encode()))
        self.assertEqual(terminal['command_cut_bytes'], len(value['input']['command'].encode()) - len(terminal['command'].encode()))
        self.assertGreater(terminal['cut_bytes'], 0)
        self.assertGreater(terminal['command_cut_bytes'], 0)
        row = transcript.tool_row('tool-fixture', value)
        self.assertFalse(any(item.get('label') == 'Copy command' for item in row.get('menu', [])))
        self.assertIn('more', row['children'][0]['text'])


if __name__ == '__main__':
    unittest.main()
