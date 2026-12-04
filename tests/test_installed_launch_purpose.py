"""Sealed launch-purpose emission only; not a caller or native launch approval."""
import json
from pathlib import Path
import tempfile
import unittest
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from tier1_assets import stage_bundle
from tier1_run import verify_bundle


class Purpose(unittest.TestCase):
    def test_v3_seals_purpose_and_identity_restore_entry_rejects_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = root / 'source.py'; source.write_bytes(b'private not executed')
            bundle = stage_bundle(root, 'launch', {'guard.py': source},
                                  metadata={'plugin_contract': 1}, purpose='installed-launch')
            value = json.loads(bundle['manifest'].read_bytes())
            self.assertEqual((value['v'], value['purpose']), (3, 'installed-launch'))
            with self.assertRaises(ValueError): verify_bundle(str(bundle['manifest']), bundle['manifest_sha256'], 'launch')

    def test_caller_metadata_cannot_override_purpose_or_choose_unknown_lane(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for metadata, purpose in (({'purpose': 'installed-launch'}, None), ({}, 'unknown'), (None, 'installed-launch')):
                with self.assertRaises(ValueError): stage_bundle(root, 'bad', {'guard.py': b'bytes'}, metadata=metadata, purpose=purpose)
            self.assertEqual(list(root.iterdir()), [])


if __name__ == '__main__': unittest.main()
