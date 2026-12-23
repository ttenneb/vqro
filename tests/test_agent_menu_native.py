"""Pure safety/oracle controls for the opt-in menu proof; no runtime starts."""
import copy
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import e2e_agent_menu as menu


class MenuNativeSafety(unittest.TestCase):
    def test_client_readiness_precedes_keys_and_palette_uses_declared_title_not_echo(self):
        proof = object.__new__(menu.MenuProof)
        proof.env, proof.tracked, proof.rid = {}, [], 'r2'
        events = []
        def ui(*args):
            events.append(('ui', args))
            return '123' if args[0] == 'display-message' else ''
        proof.ui = ui
        proof.frame = lambda *args, **kwargs: events.append(('frame', args, kwargs)) or 'rendered'
        proof.call = lambda *_: {'commands': [{'name': 'agents.pane', 'title': "The agent pane's settings"}]}
        with mock.patch.object(menu, 'identity', side_effect=lambda pid: {'pid': pid}):
            proof.start_client('ui', ['/private/frozen/vqro', 'tui'], 80)
            proof.open_command('agents.pane')
        ready = next(index for index, event in enumerate(events)
                     if event[0] == 'frame' and event[1][0] == 'ui-client-ready')
        first_input = next(index for index, event in enumerate(events)
                           if event[0] == 'ui' and event[1][0] == 'send-keys')
        self.assertLess(ready, first_input)
        self.assertEqual(events[ready][1][1:], ('vqro', 'r2'))
        filtered = next(event for event in events
                        if event[0] == 'frame' and event[1][0] == 'ui-palette-agents.pane')
        self.assertEqual(filtered[1][1], 'The agent')

    def test_disclosure_click_targets_only_one_rendered_caret_not_passive_body(self):
        screen = '│ ▸ Failed · R132A body │'
        self.assertEqual(menu.locate_disclosure(screen, 'R132A'), (2, 0))
        self.assertGreater(menu.locate(screen, 'R132A')[0], 2)
        for invalid in ('│ Failed · R132A │', '│ ▸ A ▸ R132A │', '│ ▸ R132A │\n│ ▸ R132A │'):
            with self.subTest(frame=invalid), self.assertRaises(ValueError):
                menu.locate_disclosure(invalid, 'R132A')
        proof = object.__new__(menu.MenuProof)
        proof.screen = lambda *_: screen
        proof.wait = lambda function, *_: function()
        sent = []
        proof.keys = lambda *args, **kwargs: sent.append((args, kwargs))
        proof.open_disclosure('R132A')
        self.assertEqual(sent[0][0][0], '\x1b[<0;3;1M\x1b[<0;3;1m')
        self.assertTrue(sent[0][1]['literal'])

    def test_narrow_palette_uses_a_visible_prefix_and_timeout_saves_actual_target(self):
        proof = object.__new__(menu.MenuProof)
        events = []
        proof.keys = lambda *args, **kwargs: None
        proof.frame = lambda *args, **kwargs: events.append(args)
        proof.call = lambda *_: {'commands': [{'name': 'agents.send_queue',
            'title': 'Show retained message submissions and their current outcomes'}]}
        proof.open_command('agents.send_queue', target='ui40')
        filtered = next(args for args in events if args[0] == 'ui40-palette-agents.send_queue')
        self.assertEqual(filtered[1], 'Show retained')
        self.assertIn(filtered[1], '│agents.send_queue  Show retained m…│')
        proof.open_command('agents.send_queue', target='opentui')
        opened = next(args for args in events if args[0] == 'opentui-palette-open-agents.send_queue')
        self.assertEqual(opened[1], 'commands:')
        with tempfile.TemporaryDirectory() as temp:
            proof = object.__new__(menu.MenuProof)
            proof.root, proof.log = Path(temp), []
            proof.screen = lambda target: target + ' actual target frame'
            def timed_out(function, *args, **kwargs):
                function()
                raise AssertionError('forced pure timeout')
            proof.wait = timed_out
            with self.assertRaises(AssertionError):
                proof.frame('forty', 'missing', target='ui40')
            self.assertEqual((proof.root / 'forty-timeout.txt').read_text(), 'ui40 actual target frame')
            self.assertEqual(proof.log[-1]['target'], 'ui40')

    def test_open_picker_rows_cannot_be_background_gear_values(self):
        background = '│ Thinking: Hide     │\n│ Tools: Summary     │\n│ System: Show       │'
        self.assertFalse(menu.menu_options_visible(background, ('Show', 'Summary', 'Hide')))
        opened = '│ behind │ Show    │\n│ behind │ Summary │\n│ behind │ Hide    │'
        self.assertTrue(menu.menu_options_visible(opened, ('Show', 'Summary', 'Hide')))

    def test_message_focus_clicks_exact_public_action_and_never_script_popup(self):
        proof = object.__new__(menu.MenuProof)
        proof.rid, proof.log = 'r2', []
        action = {'text': 'Full message…', 'command': 'agents.send_queue',
                  'args': {'resource': 'r2', 'selected_resource': 'r2', 'delivery': 'd:a'}}
        proof.snapshot = lambda: {'live': {'agents-send-queue-r2': {'items': [action]}}}
        proof.open_disclosure, proof.frame, proof.click_label = mock.Mock(), mock.Mock(), mock.Mock()
        proof.effect = mock.Mock(side_effect=AssertionError('script popup invocation forbidden'))
        proof.focus_message_from_row('d:a', 'R132A')
        proof.open_disclosure.assert_called_once_with('R132A', target='ui')
        proof.click_label.assert_called_once_with('Full message…', target='ui')
        proof.effect.assert_not_called()
        self.assertEqual(proof.log[-1]['focused_via_public_row_action']['args']['delivery'], 'd:a')
        proof.click_label.reset_mock()
        with self.assertRaises(AssertionError):
            proof.focus_message_from_row('missing', 'R132A')
        proof.click_label.assert_not_called()

    def test_visible_tail_marker_may_wrap_but_never_invents_missing_cells(self):
        screen = '││   XXXXXX R132-TAIL-655│ ││\n││   36                 │ ││'
        self.assertNotIn(menu.TAIL, screen)
        self.assertTrue(menu.wrapped_marker_visible(screen, menu.TAIL))
        self.assertFalse(menu.wrapped_marker_visible(screen.splitlines()[0], menu.TAIL))
        self.assertFalse(menu.wrapped_marker_visible(screen.replace('36 ', '35 '), menu.TAIL))
        interrupted = screen.replace('\n', '\n││ other visible text ││\n')
        self.assertFalse(menu.wrapped_marker_visible(interrupted, menu.TAIL))

    def capture(self):
        return {'provenance': menu.PROVENANCE, 'ledger_before': [], 'ledger_after': [],
                'request': menu.refusal_request('real-fixture-resource', menu.full_body()),
                'error': {'message': menu.probe_contract.REVISION_REFUSAL,
                          'data': {'kind': 'invalid', 'outcome': 'rejected'}}}

    def test_capture_keeps_actual_body_kind_and_outcome_without_mutation(self):
        value = self.capture()
        before = copy.deepcopy(value)
        request, error = menu.probe_contract.validate_capture(value)
        self.assertEqual(request['text'], menu.full_body())
        self.assertEqual(error['data'], {'kind': 'invalid', 'outcome': 'rejected'})
        self.assertEqual(value, before)

    def test_unknown_or_runtime_shaped_errors_cannot_be_replayed_as_this_refusal(self):
        for field, replacement in (('outcome', 'indeterminate'), ('outcome', 'accepted'), ('kind', 'busy')):
            value = self.capture()
            value['error']['data'][field] = replacement
            with self.subTest(field=field, value=replacement), self.assertRaises(ValueError):
                menu.probe_contract.validate_capture(value)
        for replacement in (None, {}, 'unstructured'):
            value = self.capture()
            value['error']['data'] = replacement
            with self.assertRaises(ValueError):
                menu.probe_contract.validate_capture(value)

    def test_provenance_message_and_safe_arguments_are_required(self):
        mutations = [lambda value: value.pop('provenance'),
                     lambda value: value['error'].update(message='endpoint is not evidenced idle'),
                     lambda value: value['request'].update(caps_rev=0),
                     lambda value: value['request'].update(caps_rev=True),
                     lambda value: value['request'].update(mode='auto'),
                     lambda value: value['request'].update(text=''),
                     lambda value: value['request'].update(text='x' * 65537)]
        for change in mutations:
            value = self.capture()
            change(value)
            with self.assertRaises(ValueError):
                menu.probe_contract.validate_capture(value)

    def test_a_live_refusal_that_admits_or_replaces_a_row_cannot_be_replayed(self):
        for before, after in (([], ['new-row']), (['old-row'], ['replacement']), (['old-row'], [])):
            value = self.capture()
            value.update(ledger_before=before, ledger_after=after)
            with self.subTest(before=before, after=after), self.assertRaises(ValueError):
                menu.probe_contract.validate_capture(value)
        value = self.capture()
        value.pop('ledger_before')
        with self.assertRaises(ValueError):
            menu.probe_contract.validate_capture(value)

    def test_fixture_commands_are_not_in_the_staged_product_manifests(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifests = root / 'manifests'
            manifests.mkdir()
            with self.assertRaises(ValueError):
                menu.product_manifest_guard(root)
            (manifests / 'agents.json').write_text('{"commands": ["agents.send"]}')
            self.assertIn('agents.json', menu.product_manifest_guard(root))
            (manifests / 'agents.json').write_text('{"commands": ["agents.fixture_replay_rejection"]}')
            with self.assertRaises(ValueError):
                menu.product_manifest_guard(root)
        self.assertTrue(menu.product_manifest_guard(menu.REPO / 'extensions'))

    def test_private_probe_is_absent_from_the_default_install_map(self):
        text = (menu.REPO / 'scripts/extension-install-map.json').read_text()
        self.assertNotIn('agent_menu_probe', text)
        self.assertNotIn('agents.fixture_', text)

    def test_full_body_has_exact_byte_boundary_and_non_preview_tail(self):
        body = menu.full_body()
        self.assertEqual(len(body.encode()), 65536)
        self.assertTrue(body.startswith('R132A'))
        self.assertTrue(body.endswith(menu.TAIL))
        self.assertNotIn(menu.TAIL, body[:300])
        self.assertEqual(menu.refusal_request('r', body)['caps_rev'], -1)
        for text in ('', 'x' * 65537):
            with self.assertRaises(ValueError):
                menu.refusal_request('r', text)

    def test_guard_must_load_once_and_forbid_model_start_and_provider_request(self):
        menu.validate_guard([{'type': 'guard_loaded'}])
        for events in ([], [{}], [None], [{'type': 'guard_loaded'}] * 2,
                       [{'type': 'guard_loaded'}, {'type': 'agent_start'}],
                       [{'type': 'guard_loaded'}, {'type': 'before_provider_request'}]):
            with self.subTest(events=events), self.assertRaises(ValueError):
                menu.validate_guard(events)
        source = menu.guard_source(Path('/private-model-free-log'))
        self.assertIn("['agent_start','before_provider_request']", source)
        self.assertIn('throw new Error', source)
        self.assertIn("JSON.stringify({...x,pid:process.pid})+'\\n'", source)
        menu.validate_guard([{'type': 'guard_loaded', 'pid': 10}], native_pid=10)
        for events in ([{'type': 'guard_loaded'}], [{'type': 'guard_loaded', 'pid': 11}]):
            with self.assertRaises(ValueError):
                menu.validate_guard(events, native_pid=10)
        with mock.patch.object(menu, 'python', return_value=sys.executable):
            self.assertNotIn('--no-extensions', menu.native_argv('wrapper', 'sessions'))

    def test_ui_target_must_be_unique_not_a_first_substring_fallback(self):
        self.assertEqual(menu.locate('first\n  Dismiss\nlast', 'Dismiss'), (2, 1))
        for screen in ('not present', 'Dismiss\nDismiss'):
            with self.assertRaises(ValueError):
                menu.locate(screen, 'Dismiss')

    @unittest.skipUnless(sys.platform == 'linux', 'private namespace root guard is Linux-only')
    def test_private_probe_cannot_connect_to_live_or_inherited_endpoints(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.chmod(0o700)
            env = {key: str(root / child) for key, child in
                   [('HOME', 'home'), ('VQRO_STATE_DIR', 'vqro'), ('VQRO_SOCKET', 'p.sock'), ('HC_SOCKET', 'h.sock')]}
            with self.assertRaises(ValueError):
                menu.probe_contract.private_root(root, env)
            (root / '.private-e2e').touch()
            self.assertEqual(menu.probe_contract.private_root(root, env), root)
            for key in env:
                changed = dict(env, **{key: '/not-this-fixture'})
                with self.assertRaises(ValueError):
                    menu.probe_contract.private_root(root, changed)
            with self.assertRaises(ValueError):
                menu.probe_contract.private_root(root, dict(env, HERDR_ENV='1'))
            root.chmod(0o755)
            with self.assertRaises(ValueError):
                menu.probe_contract.private_root(root, env)

    def test_one_rpc_boot_is_matched_to_the_real_bridge_child_not_a_version_probe(self):
        rpc = {'pid': 10, 'argv': ['/usr/bin/node', 'cli.js', '--mode', 'rpc']}
        probe = {'pid': 11, 'argv': ['/usr/bin/node', 'cli.js', '--version']}
        self.assertEqual(menu.native_boot([probe, rpc], ['10', '11']), (rpc, [probe]))
        for boots, children in (([probe], ['11']), ([rpc, rpc], ['10']), ([rpc], ['11']),
                                ([{'pid': 10, 'argv': ['unknown']}], ['10'])):
            with self.subTest(boots=boots), self.assertRaises(AssertionError):
                menu.native_boot(boots, children)

    def test_module_import_starts_no_worker_socket_or_process(self):
        path = Path(menu.__file__)
        spec = importlib.util.spec_from_file_location('agent_menu_import_probe', path)
        module = importlib.util.module_from_spec(spec)
        with (mock.patch('subprocess.Popen', side_effect=AssertionError('no process')),
              mock.patch('threading.Thread.start', side_effect=AssertionError('no worker')),
              mock.patch('socket.socket', side_effect=AssertionError('no socket'))):
            spec.loader.exec_module(module)
        self.assertEqual(module.PROVENANCE, menu.PROVENANCE)


if __name__ == '__main__':
    unittest.main()
