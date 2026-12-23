"""Compaction notices use ordinary, bounded status content, not hidden native metadata."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from agent_transcript import entity_rows

class CompactionNoticeTests(unittest.TestCase):
    def test_standalone_failure_keeps_visible_reason_and_real_collapsed_details(self):
        notice = {'text': 'Compaction failed: private fixture reason', 'display_hint': 'status',
            'severity': 'warn', 'content': [{'type': 'text', 'text': 'Pi compaction mode: threshold.'}],
            'native': {'kind': 'compaction', 'type': 'compaction_end', 'errorMessage': 'private fixture reason'}}
        rows = entity_rows('notice', 'native-compaction', notice)
        self.assertEqual(len(rows), 1)
        self.assertIn('private fixture reason', rows[0]['text'])
        self.assertEqual(rows[0]['children'][0]['text'], 'Details')
        self.assertFalse(rows[0]['children'][0]['expanded'])
        self.assertIn('threshold', str(rows[0]['children']))

    def test_status_notice_without_extra_content_does_not_invent_details(self):
        rows = entity_rows('notice', 'plain', {'text': 'Native notice', 'display_hint': 'status'})
        self.assertEqual(len(rows), 1)
        self.assertNotIn('children', rows[0])
