import copy
import json
from pathlib import Path
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from vqro_ext import Extension, Vqro, VqroError


class SharedFilesTests(unittest.TestCase):
    def setUp(self):
        self.ext = Extension.__new__(Extension)
        self.ext.epoch = 'current-core'
        self.ext.seq = 4
        self.ext.snapshot_header = {'epoch': 'current-core', 'seq': 4}
        self.ext.event_types = None
        self.ext.cache_lock = threading.RLock()
        self.ext._degraded = None
        self.ext.info = {'state_dir': '/private/state'}
        self.providers = {'backend': {'connected': True, 'generation': 7}}
        self.resource = {'id': 'r1', 'available': True, 'provider': 'backend', 'provider_generation': 7,
                         'machine': {'id': 'a' * 64, 'os_family': 'posix'},
                         'files_shared': {'state': 'yes', 'epoch': 'current-core',
                                          'connection': 'fresh-connection', 'source': 'probe',
                                          'root': '/private/state'}}
        self.ext.resources = {'r1': copy.deepcopy(self.resource)}
        self.ext.providers = copy.deepcopy(self.providers)
        self.hello = {'epoch': 'current-core', 'state_dir': '/private/state'}
        self.ext.vqro = SimpleNamespace(snapshot_once=Mock(side_effect=self.authority))

    def authority(self):
        return copy.deepcopy(self.hello), {'epoch': 'current-core', 'seq': 9,
            'resources': [copy.deepcopy(self.resource)], 'providers': copy.deepcopy(self.providers)}

    def test_only_fresh_shared_path_and_posix_evidence_gives_yes(self):
        self.assertEqual(self.ext.files_shared_posix('r1'), 'yes')
        self.resource['machine']['id'] = None
        self.assertEqual(self.ext.files_shared_posix('r1'), 'yes')
        self.assertEqual(self.ext.vqro.snapshot_once.call_count, 2)

    def test_cached_positive_cannot_authorize_when_authoritative_read_fails(self):
        self.ext.vqro.snapshot_once.side_effect = VqroError('deadline', 'timeout')
        self.assertEqual(self.ext.files_shared_posix(self.ext.resources['r1']), 'unknown')
        self.ext.vqro.snapshot_once.assert_called_once()

    def test_constructor_mutable_subscription_and_queued_gap_cannot_replace_read(self):
        self.providers['backend']['connected'] = False
        for types in (['entries'], None):
            self.ext.event_types = types
            self.assertEqual(self.ext.files_shared_posix(self.ext.resources['r1']), 'unknown')
        self.ext.vqro.note_gap = {'reason': 'notification_backlog'}
        self.assertEqual(self.ext.files_shared_posix(self.ext.resources['r1']), 'unknown')

    def test_fresh_response_can_establish_facts_independent_of_degraded_cache(self):
        self.ext._degraded = 'missed events'
        self.ext.providers['backend']['connected'] = False
        self.ext.event_types = ['entries']
        self.assertEqual(self.ext.files_shared_posix('r1'), 'yes')

    def test_passed_resource_facts_are_not_trusted(self):
        cached = copy.deepcopy(self.resource)
        self.resource['available'] = False
        self.assertEqual(self.ext.files_shared_posix(cached), 'unknown')

    def test_equal_machine_ids_are_not_shared_file_proof(self):
        self.resource.pop('files_shared')
        self.assertEqual(self.ext.files_shared_posix('r1'), 'unknown')

    def test_stale_previous_or_unavailable_evidence_never_gives_yes(self):
        for field, value in [('epoch', 'old-core'), ('connection', ''), ('root', '/other/root'), ('root', '/private/state/../state')]:
            before = copy.deepcopy(self.resource['files_shared'])
            self.resource['files_shared'][field] = value
            self.assertEqual(self.ext.files_shared_posix('r1'), 'unknown')
            self.resource['files_shared'] = before
        self.resource['available'] = False
        self.assertEqual(self.ext.files_shared_posix('r1'), 'unknown')

    def test_absent_or_invalid_generation_is_not_a_matching_fence(self):
        for value in (None, False, 0, -1, 7.0, '7'):
            self.providers['backend']['generation'] = value
            self.resource['provider_generation'] = value
            self.assertEqual(self.ext.files_shared_posix('r1'), 'unknown')
        self.providers['backend'].pop('generation')
        self.resource.pop('provider_generation')
        self.assertEqual(self.ext.files_shared_posix('r1'), 'unknown')
        self.providers['backend']['generation'] = 7
        self.assertEqual(self.ext.files_shared_posix('r1'), 'unknown')
        self.providers['backend'].pop('generation')
        self.resource['provider_generation'] = 7
        self.assertEqual(self.ext.files_shared_posix('r1'), 'unknown')

    def test_old_provider_connection_never_reuses_previous_match(self):
        self.providers['backend']['generation'] = 8
        self.assertEqual(self.ext.files_shared_posix('r1'), 'unknown')
        self.resource['provider_generation'] = 8
        self.assertEqual(self.ext.files_shared_posix('r1'), 'yes')
        self.providers['backend']['connected'] = False
        self.assertEqual(self.ext.files_shared_posix('r1'), 'unknown')

    def test_negative_windows_unknown_and_epoch_mismatch_fail_closed(self):
        self.resource['files_shared']['state'] = 'no'
        self.assertEqual(self.ext.files_shared_posix('r1'), 'no')
        self.resource['files_shared']['state'] = 'yes'
        self.resource['machine']['os_family'] = 'windows'
        self.assertEqual(self.ext.files_shared_posix('r1'), 'no')
        self.resource['machine']['os_family'] = 'future-os'
        self.assertEqual(self.ext.files_shared_posix('r1'), 'unknown')
        self.hello['epoch'] = 'other-core'
        self.assertEqual(self.ext.files_shared_posix('r1'), 'unknown')

    def test_ids_only_never_names_or_paths(self):
        self.assertEqual(self.ext.files_shared_posix('/private/state'), 'unknown')
        self.assertEqual(self.ext.files_shared_posix('localhost'), 'unknown')


class ReadSocket:
    def __init__(self, timeout=False, oversize=False):
        self.requests, self.timeouts = [], []
        self.buffer = b''
        self.timeout, self.oversize, self.closed = timeout, oversize, False
    def settimeout(self, value): self.timeouts.append(value)
    def sendall(self, wire):
        request = json.loads(wire)
        self.requests.append(request)
        result = {'epoch': 'e', 'state_dir': '/private'} if request['method'] == 'hello' else {'epoch': 'e', 'resources': [], 'providers': {}}
        self.buffer = json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}).encode() + b'\n'
        if self.oversize: self.buffer = b'x' * (4 * 1024 * 1024 + 1)
    def recv(self, size):
        if self.timeout: raise TimeoutError('read timed out')
        data, self.buffer = self.buffer[:size], self.buffer[size:]
        return data
    def close(self): self.closed = True


class AuthoritativeReadTests(unittest.TestCase):
    def client(self):
        client = Vqro.__new__(Vqro)
        client.endpoint = 'opaque-fixture-endpoint'
        return client
    def test_one_snapshot_read_without_subscription_or_cache(self):
        sock = ReadSocket()
        with patch('vqro_ext.connect_endpoint', return_value=sock):
            hello, snap = self.client().snapshot_once()
        self.assertEqual([r['method'] for r in sock.requests], ['hello', 'workspace.snapshot'])
        self.assertEqual(hello['epoch'], snap['epoch'])
        self.assertTrue(all(0 < t <= 2 for t in sock.timeouts))
        self.assertTrue(sock.closed)
    def test_timeout_and_size_refusal_close_without_retry(self):
        for sock in (ReadSocket(timeout=True), ReadSocket(oversize=True)):
            with patch('vqro_ext.connect_endpoint', return_value=sock):
                with self.assertRaises((OSError, VqroError)):
                    self.client().snapshot_once()
            self.assertEqual(len(sock.requests), 1)
            self.assertTrue(sock.closed)


if __name__ == '__main__':
    unittest.main()
