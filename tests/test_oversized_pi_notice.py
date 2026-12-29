"""Oversized native output is one collapsed status item, never a trailing reply warning."""
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from agent_transcript import Names, rows, tool_row, group_row, tools_table, view_settings


class OversizedPiNotice(unittest.TestCase):
    def test_published_agent_panel_does_not_promote_status_item_to_essential(self):
        from agents import Agents
        from agent_fixture import FakeCore
        core = FakeCore(); service = Agents(core); core.add_agent()
        resource = core.resources['r2']
        resource['data'] = {'agent': {'v': 0, 'state': 'idle', 'lifecycle': 'live', 'caps': {'rev': 1}, 'requests': []}}
        chip = {'id': 'agents:r2:oversized-record', 'text': '1 item too large · Details', 'style': 'warn',
                'display_hint': 'status', 'children': [{'text': 'Details', 'style': 'dim'}], 'expanded': False}
        with mock.patch.object(service, 'conversation_rows', return_value=[chip]):
            panel = service.panel(resource)
        published = next(row for row in panel['items'] if row.get('display_hint') == 'status')
        self.assertNotIn('essential', published)
        self.assertNotIn('compact', published)
        self.assertNotIn('group', published)

    def test_oversized_tool_retains_its_row_and_structured_size(self):
        value = {'title': 'read', 'status': 'unknown', 'input': {'path': 'fixture'},
                 'content': [{'type': 'text', 'text': 'Kept beginning\n… more in Pi'}],
                 'native': {'toolCallId': 'call-7', 'record_bytes': 1067552}, 'incomplete': ['content', 'result_status']}
        row = tool_row('t7', value)
        self.assertEqual(row['id'], 't:t7')
        self.assertIn('read', row['text'])
        self.assertFalse(any('record' in badge['text'] for badge in row.get('badges', [])))
        self.assertEqual(group_row([('t7', value)])['children'][1]['columns'][-1], '1.0 MB')
        self.assertIn('full output in Pi', str(row.get('children')))
        self.assertIn('Kept beginning', str(row.get('children')))

    def test_short_size_status_preserves_the_actual_record_count(self):
        from agent_transcript import oversized_status_item
        item = oversized_status_item({'native': {'count': 7}}, 'r2')
        self.assertEqual(item['short'], '7 large records')
        self.assertLessEqual(len(item['short']), 16)

    def test_short_size_status_count_boundaries_fit_the_public_limit(self):
        from agent_transcript import oversized_status_item
        for count, expected in ((1, '1 large record'), (2, '2 large records'), (7, '7 large records'),
                                (99, '99 large records'), (100, '100 large recs'), (999, '999 large recs'),
                                (1000, 'Many large recs'), (2**64 - 1, 'Many large recs')):
            with self.subTest(count=count):
                item = oversized_status_item({'native': {'count': count}}, 'r2')
                self.assertEqual(item['short'], expected)
                self.assertLessEqual(len(item['short']), 16)
                noun = 'record' if count == 1 else 'records'
                self.assertEqual(item['text'], f'{count} large {noun} · Details')
        for count in (None, True, 0, -1, 1.5, '7'):
            with self.subTest(invalid=count):
                item = oversized_status_item({'native': {'count': count}}, 'r2')
                self.assertEqual(item['short'], '1 large record')

    def test_size_notice_is_one_top_status_item_with_collapsed_dim_details(self):
        resource = {'id': 'r2', 'kind': 'agent', 'name': 'Pi', 'data': {'agent': {'v': 0, 'state': 'idle'}}}
        names = Names({'r2': resource}, 'r2', 'owner')
        entities = {
            ('message', 'm1'): (1, {'position': 1, 'role': 'assistant', 'content': [{'type': 'text', 'text': 'Reply body'}], 'final': True}),
            ('notice', 'native-record-size'): (2, {'position': 99, 'display_hint': 'status', 'severity': 'warn',
                'text': 'Native record omitted', 'native': {'kind': 'oversized_record', 'count': 2,
                    'bytes': 1067552, 'limit': 1048576, 'record_type': 'tool_execution_end'}}),
        }
        result = rows(entities, names, 'tail', presentation=True)
        status = [row for row in result if row.get('display_hint') == 'status']
        self.assertEqual(len(status), 1)
        item = status[0]
        self.assertEqual(result[0], item)
        self.assertEqual(item['id'], 'agents:r2:oversized-record')
        self.assertEqual(item['text'], '2 large records · Details')
        self.assertLessEqual(len(item['text']), 60)
        self.assertLessEqual(len(item['short']), 16)
        self.assertFalse(item['expanded'])
        self.assertTrue(item['children'])
        self.assertTrue(all(child.get('style') == 'dim' for child in item['children']))
        self.assertNotIn('essential', item)
        self.assertNotIn('compact', item)
        self.assertNotIn('group', item)
        self.assertFalse(any('notice:' in row.get('text', '') for row in result))
        self.assertTrue(any('Reply body' in str(row) for row in result[1:]))


class RecordPlacement(unittest.TestCase):
    def render(self, entries, tools='summary', presentation=True):
        names = Names({'r2': {'id': 'r2', 'kind': 'agent', 'name': 'Pi',
                             'data': {'agent': {'v': 0, 'state': 'idle'}}}}, 'r2', 'owner')
        return rows(entries, names, 'tail', view=view_settings({'tools': tools}), presentation=presentation)

    def test_tool_record_note_is_only_in_tool_use_output_cells(self):
        legacy = '1127 KB in Pi (oversized native record)'
        value = {'position': 1, 'title': 'read', 'status': 'completed',
                 'content': [{'type': 'text', 'text': 'Kept output'},
                             {'type': 'text', '_display_note': True, 'text': legacy}],
                 'native': {'toolCallId': 'large', 'record_bytes': 1153433}, 'incomplete': ['content']}
        for mode in ('show', 'summary', 'hide'):
            with self.subTest(mode=mode):
                rendered = self.render({('tool', 't1'): (1, value)}, mode)
                self.assertNotIn(legacy, str(rendered))
        for row, output in ((group_row([('t1', value)])['children'][1], -1),
                            (tools_table([('t1', value)], 'Tool Use')['items'][0], 4)):
            self.assertEqual(row['columns'][output], '1.1 MB')
            self.assertEqual(row['column_styles'][output], 'warn')
            self.assertNotIn('badges', row)

    def test_oversized_output_auto_column_and_details_keep_size_and_location_separate(self):
        value = {'title': 'read', 'status': 'unknown', 'content': [{'type': 'text', 'text': 'Kept output'}],
                 'native': {'record_bytes': 1153433}, 'incomplete': ['content']}
        group = group_row([('large', value)])
        time_column = group['child_table']['columns'][4]
        self.assertNotIn('width', time_column)
        self.assertEqual(time_column['min_width'], 5)
        self.assertNotIn('priority', time_column)
        self.assertEqual(group['child_table']['columns'][2]['min_width'], 16)
        popup = tools_table([('large', value)], 'Tool Use')
        for column in (group['child_table']['columns'][-1], next(c for c in popup['columns'] if c['label'] == 'Output')):
            self.assertNotIn('width', column)
            self.assertEqual(column['min_width'], 6)
            self.assertEqual(column['priority'], 4)
        tool = group['children'][1]
        self.assertEqual(tool['columns'][-1], '1.1 MB')
        self.assertEqual(tool['column_styles'][-1], 'warn')
        self.assertEqual(tool['children'][0]['text'], '1.1 MB · full output in Pi')
        self.assertEqual(tool['children'][0]['style'], 'dim')
        self.assertNotIn('full output in Pi', tool['text'])
        self.assertEqual(tool['copy'], 'Kept output')

    def test_show_tool_keeps_size_inside_own_output_block_in_both_presentations(self):
        note = '1.1 MB · full output in Pi'
        value = {'position': 1, 'title': 'read', 'status': 'completed',
                 'content': [{'type': 'text', 'text': 'Kept output'}],
                 'native': {'toolCallId': 'large', 'record_bytes': 1153433}, 'incomplete': ['content']}
        def descendants(row):
            yield row
            for child in row.get('children', []):
                yield from descendants(child)
        for presentation in (True, False):
            with self.subTest(presentation=presentation):
                rendered = self.render({('tool', 't1'): (1, value)}, 'show', presentation)
                tool = next(row for row in rendered if row.get('id') == 't:t1')
                notes = [row for row in descendants(tool) if row.get('text') == note]
                self.assertEqual(len(notes), 1)
                self.assertEqual(notes[0]['style'], 'dim')
                self.assertFalse(tool['expanded'], 'normal tool rows never auto-open technical record-size details')
                self.assertEqual(tool.get('copy'), 'Kept output')
                self.assertNotIn(note, tool.get('copy', ''))
                self.assertNotIn(note, [row.get('text') for row in rendered])

    def test_assistant_native_record_marker_is_dim_inside_its_reply(self):
        note = 'Reply continues in Pi'
        value = {'position': 1, 'role': 'assistant', 'final': True,
                 'native': {'native_record_bytes': 1153433}, 'incomplete': ['content'],
                 'content': [{'type': 'text', 'text': 'Kept assistant prefix'},
                             {'type': 'text', '_display_note': True, 'text': note}]}
        rendered = self.render({('message', 'm1'): (1, value)})
        self.assertFalse(any(row.get('text') == note for row in rendered))
        reply = next(row for row in rendered if row.get('id') == 'm:m1')
        notes = [row for row in reply.get('children', []) if row.get('text') == note]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0].get('style'), 'dim')
        self.assertEqual(reply['children'][-1]['text'], note)
        self.assertIn('Kept assistant prefix', str(reply['children']))

    def test_assistant_empty_prefix_still_keeps_marker_inside_message(self):
        value = {'position': 1, 'role': 'assistant', 'final': True,
                 'native': {'native_record_bytes': 1153433}, 'incomplete': ['content'],
                 'content': [{'type': 'text', '_display_note': True, 'text': 'Reply continues in Pi'}]}
        rendered = self.render({('message', 'm1'): (1, value)})
        reply = next(row for row in rendered if row.get('id') == 'm:m1')
        self.assertEqual(reply['children'][-1]['text'], 'Reply continues in Pi')
        self.assertNotIn('Reply continues in Pi', [row.get('text') for row in rendered])

    def test_other_native_message_roles_do_not_leak_generated_cut_notes(self):
        for role in ('user', 'system', 'thought', 'custom'):
            value = {'position': 1, 'role': role, 'final': True,
                     'native': {'native_record_bytes': 1153433}, 'incomplete': ['content'],
                     'content': [{'type': 'text', 'text': 'Kept prefix'},
                                 {'type': 'text', '_display_note': True, 'text': 'LEGACY-GENERATED-NOTE'}]}
            rendered = self.render({('message', 'm1'): (1, value)})
            self.assertNotIn('LEGACY-GENERATED-NOTE', [row.get('text') for row in rendered], role)

    def test_invalid_record_sizes_do_not_create_a_native_output_note(self):
        for size in (None, True, -1, 0, [], {}, 'large'):
            value = {'title': 'read', 'status': 'completed', 'content': [], 'native': {'record_bytes': size}}
            row = group_row([('t1', value)])['children'][1]
            self.assertNotIn('full output in Pi', row['columns'][-1])

    def test_legacy_aggregate_notice_is_not_a_conversation_or_status_note(self):
        notice = {'position': 1, 'display_hint': 'status', 'severity': 'warn', 'text': 'Old aggregate notice',
                  'native': {'kind': 'oversized_record', 'count': 1, 'bytes': 1203630,
                             'limit': 1048576, 'record_type': 'agent_end'}}
        rendered = self.render({('notice', 'native-record-size'): (1, notice)})
        self.assertFalse(any(row.get('display_hint') == 'status' for row in rendered))
        self.assertNotIn('Old aggregate notice', str(rendered))

    def test_status_chip_counts_records_not_unique_items(self):
        notice = {'position': 1, 'display_hint': 'status', 'severity': 'warn',
                  'native': {'kind': 'oversized_record', 'count': 2, 'bytes': 1153433,
                             'limit': 1048576, 'record_type': 'tool_execution_end'}}
        rendered = self.render({('notice', 'native-record-size'): (1, notice)})
        chip = next(row for row in rendered if row.get('display_hint') == 'status')
        self.assertEqual(chip['text'], '2 large records · Details')
        self.assertFalse(chip['expanded'])
        self.assertTrue(all(child.get('style') == 'dim' for child in chip['children']))


if __name__ == '__main__':
    unittest.main()
