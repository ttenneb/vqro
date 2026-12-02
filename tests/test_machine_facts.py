import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from vqro_ext import Extension


class SharedFilesTests(unittest.TestCase):
    def setUp(self):
        self.ext = Extension.__new__(Extension)
        self.ext.epoch = 'current-core'
        self.ext.info = {'state_dir': '/private/state'}
        self.ext.resources = {}
        self.ext.providers = {'backend': {'connected': True, 'generation': 7}}
        self.resource = {'id': 'r1', 'available': True, 'provider': 'backend', 'provider_generation': 7,
                         'machine': {'id': 'a' * 64, 'os_family': 'posix'},
                         'files_shared': {'state': 'yes', 'epoch': 'current-core',
                                          'connection': 'fresh-connection', 'source': 'probe',
                                          'root': '/private/state'}}

    def test_only_current_shared_state_path_and_posix_evidence_gives_yes(self):
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'yes')
        self.resource['machine']['id'] = None
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'yes')

    def test_equal_machine_ids_are_not_shared_file_proof(self):
        self.resource.pop('files_shared')
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'unknown')

    def test_stale_previous_or_unavailable_evidence_never_gives_yes(self):
        for field, value in [('epoch', 'old-core'), ('connection', ''), ('root', '/other/root')]:
            resource = copy.deepcopy(self.resource)
            resource['files_shared'][field] = value
            self.assertEqual(self.ext.files_shared_posix(resource), 'unknown')
        self.resource['available'] = False
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'unknown')

    def test_absent_or_invalid_generation_is_not_a_matching_fence(self):
        for value in (None, False, 0, -1, 7.0, '7'):
            self.ext.providers['backend']['generation'] = value
            self.resource['provider_generation'] = value
            self.assertEqual(self.ext.files_shared_posix(self.resource), 'unknown')
        self.ext.providers['backend'].pop('generation')
        self.resource.pop('provider_generation')
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'unknown')
        self.ext.providers['backend']['generation'] = 7
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'unknown')
        self.ext.providers['backend'].pop('generation')
        self.resource['provider_generation'] = 7
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'unknown')

    def test_old_provider_connection_never_reuses_previous_match(self):
        self.ext.providers['backend']['generation'] = 8
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'unknown')
        self.resource['provider_generation'] = 8
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'yes')
        self.ext.providers['backend']['connected'] = False
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'unknown')

    def test_negative_windows_and_unknown_declarations_fail_closed(self):
        self.resource['files_shared']['state'] = 'no'
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'no')
        self.resource['files_shared']['state'] = 'yes'
        self.resource['machine']['os_family'] = 'windows'
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'no')
        self.resource['machine']['os_family'] = 'future-os'
        self.assertEqual(self.ext.files_shared_posix(self.resource), 'unknown')

    def test_resource_id_uses_only_observed_facts_never_name_or_path(self):
        self.ext.resources['r1'] = self.resource
        self.assertEqual(self.ext.files_shared_posix('r1'), 'yes')
        self.assertEqual(self.ext.files_shared_posix('/private/state'), 'unknown')
        self.assertEqual(self.ext.files_shared_posix('localhost'), 'unknown')


if __name__ == '__main__':
    unittest.main()
