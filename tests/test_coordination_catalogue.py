"""Real packaged-catalogue callback/reader against a private package layout."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import coordination
from coordination import CoordinationService
from test_vqro_plugin import catalogue


class ProductionCatalogueTests(unittest.TestCase):
    def test_callback_reads_packaged_catalogue_without_profile_or_runtime_probe(self):
        expected = catalogue()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'agent-integrations-assets.json').write_text(json.dumps(expected), encoding='utf-8')
            # Only select the deployment directory; neither the callback nor reader is replaced.
            with patch.object(coordination, '__file__', str(root / 'coordination.py')):
                self.assertEqual(CoordinationService.plugin_catalogue(), expected)


if __name__ == '__main__':
    unittest.main()
