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
        base.core.resources['r2']['data']['agent'] = {'epoch': 'e1'}
        value = dict(self.value(), position=1)
        base.feed(pane.snapshot({('tool', 'tool-fixture'): value}))
        row = transcript.tool_row('tool-fixture', value, resource='r2', epoch='e1')
        view = next(item for item in row['actions'] if item.get('text') == 'View')
        self.assertEqual(view['command'], 'agents.tool_output')
        self.assertEqual(view['args'], {'resource': 'r2', 'selected_resource': 'r2',
                                        'tool': 'tool-fixture', 'epoch': 'e1'})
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


class PopupIdentity(unittest.TestCase):
    def setUp(self):
        import test_agent_pane as pane
        self.pane = pane
        self.base = pane.AgentPane()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.app, self.core = self.base.agents, self.base.core
        self.core.resources['r2']['data']['agent'] = {'epoch': 'e1'}
        self.value = {'title': 'bash', 'input': {'command': 'ORIGINAL_COMMAND'},
                      'content': [{'type': 'text', 'text': 'ORIGINAL_OUTPUT'}]}
        self.base.feed(pane.snapshot({('tool', 'same-tool'): self.value}))
        row = transcript.tool_row('same-tool', self.value, resource='r2', epoch='e1')
        self.args = next(item['args'] for item in row['actions'] if item.get('text') == 'View')

    def test_reported_current_epoch_hides_retained_old_session(self):
        self.core.resources['r2']['data']['agent']['epoch'] = 'e2'
        self.assertEqual(self.app.conversations['r2'].view.epoch, 'e1')
        answer = self.app.tool_output(self.args)
        shown = self.core.live[answer['client']['popup']['view']]
        self.assertNotIn('ORIGINAL_COMMAND', str(shown))
        self.assertNotIn('ORIGINAL_OUTPUT', str(shown))
        self.assertIn('earlier session', str(shown))
        self.core.resources['r2']['data']['agent'] = {}
        unknown = self.app.tool_output(self.args)
        unavailable = self.core.live[unknown['client']['popup']['view']]
        self.assertNotIn('ORIGINAL_OUTPUT', str(unavailable))
        self.assertNotIn('ORIGINAL_COMMAND', str(unavailable))
        self.assertIn('unavailable', str(unavailable))

    def test_rebound_pane_refuses_instead_of_disclosing_either_resource(self):
        import copy
        from vqro_ext import VqroError
        other = copy.deepcopy(self.core.resources['r2'])
        other['id'] = 'r3'
        self.core.resources['r3'] = other
        self.app.sync_conversations()
        self.app.flush_conversations()
        value = {'title': 'bash', 'input': {'command': 'OTHER_COMMAND'},
                 'content': [{'type': 'text', 'text': 'OTHER_OUTPUT'}]}
        conversation = self.app.conversations['r3']
        self.core.sinks[conversation.stream].data(self.pane.snapshot({('tool', 'same-tool'): value}))
        binding = {'kind': 'panel', 'owner': 'agents', 'agent_binding': True, 'resource': 'r2'}
        self.core.apply([{'op': 'set', 'key': 'view/rebound-pane', 'value': binding}], 'fixture binding')
        args = dict(self.args, context={'view': 'rebound-pane'})
        good = self.app.tool_output(args)
        self.assertIn('ORIGINAL_OUTPUT', str(self.core.live[good['client']['popup']['view']]))
        self.core.apply([{'op': 'set', 'key': 'view/rebound-pane', 'value': dict(binding, resource='r3')}],
                        'fixture rebind')
        before = sum(method == 'resource.invoke' for method, _ in self.core.calls)
        with self.assertRaises(VqroError):
            self.app.tool_output(args)
        self.assertEqual(before, sum(method == 'resource.invoke' for method, _ in self.core.calls))
        self.assertEqual(self.args['selected_resource'], 'r2')

    def test_caption_and_title_are_single_line_control_safe_and_bounded(self):
        for separator in ('\n', '\t', '\r\n', '\x85', '\u2028', '\u2029'):
            with self.subTest(separator=repr(separator)):
                panel = transcript.tool_payload(dict(self.value, title='bash' + separator + 'metadata'))
                caption = panel['items'][0]['text']
                self.assertEqual(caption, 'bash metadata transcript')
                self.assertEqual(len(caption.splitlines()), 1)
                self.assertEqual(len(panel['title'].splitlines()), 1)
        panel = transcript.tool_payload(dict(self.value, title='long title ' * 1000))
        self.assertLessEqual(len(panel['items'][0]['text']), 80)


if __name__ == '__main__':
    unittest.main()
