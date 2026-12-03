"""Powerless controls for the bundled-default Integration coverage oracle."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import e2e_testing_integration as integration


class BundledDefaultsSmoke(unittest.TestCase):
    def receipt(self, views=None):
        names = ('agent-integrations', 'session-observer')
        rows = [{'id': prefix + '/' + name, 'status': 'pass', 'evidence': 'ready'}
                for name in names for prefix in ('start', 'commands', 'views')]
        for row in rows:
            if views and row['id'] in views:
                row.update(views[row['id']])
        return {'baseline': {'rows': rows}, 'rows': copy.deepcopy(rows)}

    def check_rows(self, receipt, manifests=None):
        names = ('agent-integrations', 'session-observer')
        checks = integration.Checks()
        integration.check_bundled_rows(checks, receipt, names, manifests or {name: {} for name in names})
        return [row for row in checks.results if not row['ok']]

    def test_missing_two_declared_views_are_precise_failures(self):
        missing = {'views/agent-integrations': {'status': 'fail', 'evidence': {'missing': ['agent-integrations.preview']}},
                   'views/session-observer': {'status': 'fail', 'evidence': {'missing': ['agent-integrations-status']}}}
        failures = self.check_rows(self.receipt(missing))
        self.assertEqual([row['check'] for row in failures], [
            'bundled: views/agent-integrations', 'bundled: views/session-observer',
            'bundled: no failed smoke/recovery rows'])
        self.assertEqual(failures[0]['actual'][0]['evidence']['missing'], ['agent-integrations.preview'])
        self.assertEqual(failures[1]['actual'][0]['evidence']['missing'], ['agent-integrations-status'])
        self.assertEqual(self.check_rows(self.receipt()), [])

    def test_unverified_is_allowed_only_for_declared_resource_view_families(self):
        receipt = self.receipt({'views/agent-integrations': {'status': 'unverified'}})
        self.assertEqual(len(self.check_rows(receipt)), 1)
        manifests = {'agent-integrations': {'provides': ['view/agents-*']}, 'session-observer': {}}
        self.assertEqual(self.check_rows(receipt, manifests), [])
        # Even a declared family cannot excuse an actually missing concrete view.
        receipt['baseline']['rows'][2]['status'] = 'fail'
        self.assertTrue(self.check_rows(receipt, manifests))

    def test_missing_smoke_row_cannot_pass_via_an_overall_pass_verdict(self):
        receipt = self.receipt()
        receipt['verdict'] = 'pass'
        receipt['baseline']['rows'] = [row for row in receipt['baseline']['rows'] if row['id'] != 'start/session-observer']
        failures = self.check_rows(receipt)
        self.assertEqual([row['check'] for row in failures], ['bundled: start/session-observer'])

    def test_source_restores_real_defaults_not_control_only_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            ext = Path(directory)
            def control_source(instance, *args):
                instance.ext = ext
                (ext / 'defaults.json').write_text('{"extensions": [{"name": "control", "enabled": false}]}')
            with patch.object(integration.Source, '__init__', control_source):
                source = integration.BundledSource(None, None, None)
            real = json.loads((integration.REPO / 'extensions/defaults.json').read_text())
            self.assertEqual(json.loads((source.ext / 'defaults.json').read_text()), real)
            self.assertTrue(any(spec.get('enabled', True) for spec in real['extensions']))


if __name__ == '__main__':
    unittest.main()
