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
    def capture(self):
        return {'provenance': menu.PROVENANCE, 'request': menu.refusal_request('real-fixture-resource', menu.full_body()),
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
