"""Relay-41 extension-only View settings; private rows/FakeCore, no runtime or UI process."""
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'extensions')]
import agent_transcript as transcript
import agents
import test_agent_pane as source


class ViewModes(unittest.TestCase):
    def setUp(self):
        self.names = transcript.Names({'r2': {'name': 'Agent', 'kind': 'agent'}}, 'r2', owner='human-owner')
        self.values = {
            ('message', 'before'): {'position': 1, 'role': 'assistant', 'content': source.text('BEFORE'), 'final': True},
            ('tool', 'first'): {'position': 2, 'title': 'read', 'status': 'completed', 'input': {'path': '/work/a'},
                                'started_ms': 1000, 'ended_ms': 1200, 'content': source.text('OUTPUT')},
            ('message', 'step'): {'position': 3, 'role': 'assistant', 'final': True,
                                  'content': [{'type': 'thought', 'text': 'BETWEEN'}], 'at_ms': 1_763_600_000_000},
            ('tool', 'second'): {'position': 4, 'title': 'bash', 'status': 'failed', 'input': {'command': 'false'},
                                 'started_ms': 1200, 'ended_ms': 1400, 'content': source.text('FAILED')},
            ('message', 'after'): {'position': 5, 'role': 'assistant', 'content': source.text('AFTER'), 'final': True},
        }

    def rows(self, values=None, **settings):
        values = self.values if values is None else values
        return source.base(transcript.rows({key: (1, value) for key, value in values.items()}, self.names,
                                           view=transcript.view_settings(settings), cwd='/work'), features=('fold',))

    def test_human_default_summary_and_saved_show_remain_distinct_on_read(self):
        self.assertEqual(transcript.DEFAULT_VIEW['tools'], 'summary')
        default = self.rows()
        self.assertTrue(any(row.get('id') == 'g:first' and row.get('expanded') is False for row in default))
        saved = {'tools': 'show', 'density': 'detailed'}
        before = copy.deepcopy(saved)
        explicit = self.rows(**saved)
        self.assertEqual([row['id'] for row in explicit if row.get('id', '').startswith('t:')], ['t:first', 't:second'])
        self.assertFalse(any(row.get('id', '').startswith('g:') for row in explicit))
        self.assertEqual(saved, before)

    def test_actual_pane_uses_summary_default_but_keeps_its_saved_show(self):
        fixture = source.AgentPane(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        core, app = fixture.core, fixture.agents
        fixture.feed(source.snapshot(self.values))
        rows = app.conversation_rows(core.resources['r2'])
        self.assertTrue(any(row.get('id') == 'g:first' and row.get('expanded') is False for row in rows))
        saved = {'tools': 'show', 'density': 'compact'}
        core.entries[agents.VIEW_PANE + 'r2'] = {'version': 9, 'value': copy.deepcopy(saved)}
        count = len(core.transactions)
        rows = app.conversation_rows(core.resources['r2'])
        self.assertEqual([row['id'] for row in rows if row.get('id', '').startswith('t:')], ['t:first', 't:second'])
        self.assertEqual(core.value(agents.VIEW_PANE + 'r2'), saved)
        self.assertEqual(len(core.transactions), count)

    def test_summary_failure_count_is_a_fact_not_an_optional_summary_field(self):
        for count in (1, 2):
            values = copy.deepcopy(self.values)
            if count == 2:
                values['tool', 'first']['status'] = 'failed'
            for fields in ([], ['time'], ['tools'], ['words']):
                rows = self.rows(values, tools='summary', summary=fields)
                group = next(row for row in rows if row.get('id') == 'g:first')
                self.assertTrue(group['text'].endswith(f' · {count} failed'), (fields, group['text']))
                self.assertEqual(group['style'], 'dim')
                self.assertFalse(group['expanded'])

    def test_show_inlines_each_tool_and_thinking_between_messages(self):
        rows = self.rows(tools='show', thinking='show')
        texts = [row.get('text', '') for row in rows]
        self.assertFalse(any(row.get('id', '').startswith('g:') for row in rows))
        self.assertLess(texts.index('BEFORE'), next(i for i, row in enumerate(rows) if row.get('id') == 't:first'))
        first = next(i for i, row in enumerate(rows) if row.get('id') == 't:first')
        second = next(i for i, row in enumerate(rows) if row.get('id') == 't:second')
        thought = next(row for row in rows if row.get('id') == 'th:step')
        self.assertIn('BETWEEN', thought['text'])
        self.assertLess(first, rows.index(thought))
        self.assertLess(rows.index(thought), second)
        self.assertLess(second, texts.index('AFTER'))
        for index, eid in ((first, 'first'), (second, 'second')):
            expected = transcript.tool_row(eid, self.values['tool', eid], '/work')
            for key in ('id', 'columns', 'children', 'copy', 'style'):
                self.assertEqual(rows[index].get(key), expected.get(key))
            self.assertTrue(rows[index]['text'].startswith('Step '))

    def test_inline_order_uses_positions_not_dictionary_insertion_order(self):
        rows = self.rows(dict(reversed(list(self.values.items()))), tools='show')
        self.assertEqual([row['id'] for row in rows if row.get('id', '').startswith('t:')], ['t:first', 't:second'])

    def test_inline_thinking_summary_obeys_its_own_fields_and_position(self):
        rows = self.rows(tools='show', thinking='summary', summary=['time'])
        thought = next(row for row in rows if row.get('text', '').startswith('Thinking ·'))
        self.assertEqual(thought['text'], 'Thinking · ' + transcript.when(1_763_600_000_000))
        self.assertFalse(thought['expanded'])
        self.assertIn('BETWEEN', json.dumps(thought['children']))
        self.assertLess(rows.index(thought), next(i for i, row in enumerate(rows) if row.get('id') == 't:first'))
        self.assertLess(rows.index(thought), next(i for i, row in enumerate(rows) if row.get('id') == 't:second'))

    def test_thinking_hide_does_not_hide_inline_tools(self):
        rows = self.rows(tools='show', thinking='hide')
        self.assertNotIn('BETWEEN', json.dumps(rows))
        self.assertEqual([row['id'] for row in rows if row.get('id', '').startswith('t:')], ['t:first', 't:second'])

    def test_summary_keeps_existing_activity_children_chips_and_table(self):
        rows = self.rows(tools='summary', thinking='show')
        group = next(row for row in rows if row.get('id') == 'g:first')
        _, runs, available = transcript.table_context({key: (1, value) for key, value in self.values.items()}, 'r2', '/work')
        old = transcript.group_row(runs['first'], '/work', 'r2', available)
        self.assertEqual({k: v for k, v in group.items() if k not in ('text', 'style')},
                         {k: v for k, v in old.items() if k not in ('text', 'style')})
        self.assertEqual(group['text'], transcript.summary_text('Activity',
                         [self.values['tool', 'first'], self.values['tool', 'second']], transcript.DEFAULT_VIEW['summary'], 2) + ' · 1 failed')
        self.assertFalse(group['expanded'])
        self.assertEqual(group['actions'][0]['command'], 'agents.tools')

    def test_tools_hide_still_preserves_visible_thinking(self):
        rows = self.rows(tools='hide', thinking='show')
        self.assertIn('BETWEEN', json.dumps(rows))
        self.assertFalse(any(row.get('id', '').startswith(('t:', 'g:')) for row in rows))
        self.assertIn('· hidden: 2 tools', [row.get('text') for row in rows])

    def test_repeated_sender_messages_always_keep_reported_time(self):
        at = 1_763_600_000_000
        values = {('message', str(i)): {'position': i, 'role': 'assistant', 'content': source.text('short'), 'at_ms': at}
                  for i in range(2)}
        for density in ('compact', 'detailed'):
            headers = [row for row in self.rows(values, density=density) if row.get('id', '').startswith('turn:')]
            self.assertEqual(len(headers), 1)
            self.assertTrue(all(transcript.when(at) in row['text'] for row in headers))

    def test_long_plain_messages_use_reply_disclosure_or_existing_fold(self):
        body = '\n'.join('line ' + str(i) for i in range(transcript.FOLD_LINES + 3))
        for role in ('assistant', 'user', 'system'):
            value = {'position': 1, 'role': role, 'content': source.text(body), 'origin': {'principal': 'human-owner'}}
            for density in (None, 'detailed', 'compact'):
                rows = self.rows({('message', 'long'): value}, **({'density': density} if density else {}))
                if role == 'assistant':
                    reply = next(row for row in rows if row.get('id') == 'm:long')
                    self.assertTrue(reply['expanded'])
                    self.assertEqual(reply['text'], body)
                    self.assertEqual((reply['fold'], reply['fold_style']), (1, 'inline'))
                else:
                    fold = next(row for row in source.all_rows(rows) if row.get('id') == 'f:long')
                    self.assertEqual(len(fold['children']), 3)
                    self.assertFalse(fold['expanded'])

    def test_long_markdown_reply_disclosure_retains_whole_rich_body(self):
        body = '\n'.join('paragraph ' + str(i) for i in range(transcript.FOLD_LINES + 3))
        rows = self.rows({('message', 'markdown'): {'position': 1, 'role': 'assistant',
                                                  'content': source.text(body, format='markdown')}})
        reply = next(row for row in rows if row.get('id') == 'm:markdown')
        self.assertTrue(reply['expanded'])
        self.assertEqual(reply['text'], body)
        self.assertEqual(reply['format'], 'markdown')

    def test_markdown_blocks_retain_source_within_one_reply_disclosure(self):
        first = '\n'.join('first ' + str(i) for i in range(20))
        second = '\n'.join('second ' + str(i) for i in range(30))
        tail = '\n'.join('TAIL' + str(i) for i in range(3))
        rows = self.rows({('message', 'mixed'): {'position': 1, 'role': 'assistant', 'content': [
            *source.text(first, format='markdown'), *source.text(second, format='markdown'), *source.text(tail)]}})
        reply = next(row for row in rows if row.get('id') == 'm:mixed')
        markdown = [row for row in reply['children'] if row.get('format') == 'markdown']
        self.assertEqual([markdown[0]['text'], markdown[1]['text']], [first, second], 'context-sensitive Markdown keeps its whole source below the preview')
        self.assertNotIn('fold', markdown[0])
        self.assertNotIn('fold', markdown[1], 'the reply disclosure owns expansion of the complete body')
        self.assertEqual([row['text'] for row in reply['children'][-3:]], ['TAIL0', 'TAIL1', 'TAIL2'])

    def test_inline_output_stays_bounded_and_keeps_newest_tools(self):
        count = transcript.BUDGET // 12000 + 40
        values = {('tool', str(i)): {'position': i, 'title': 'read', 'status': 'completed',
                                     'input': {'path': f'file{i}'}, 'content': source.text(('x' * 1000 + '\n') * 12)}
                  for i in range(count)}
        rows = self.rows(values, tools='show')
        self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), transcript.BUDGET)
        self.assertTrue(any(row.get('id') == f't:{count - 1}' for row in rows))
        self.assertFalse(any(row.get('id', '').startswith('g:') for row in rows))
        self.assertIn('pane limit', json.dumps(rows))
        self.assertTrue(any(row.get('id') == 't:0' for row in rows), 'generic budget keeps oldest and newest')

    def test_large_folded_messages_keep_newest_data_and_every_row_within_budget(self):
        body = '\n\n'.join(f'line{i:04d} ' + ('x' * 1000) for i in range(1000)) + '\n\nLAST-LINE'
        for role in ('assistant', 'user', 'system'):
            for markdown in (False, True):
                with self.subTest(role=role, markdown=markdown):
                    values = {('message', 'large'): {'position': 1, 'role': role,
                              'origin': {'principal': 'human-owner'} if role == 'user' else {},
                              'content': source.text(body, **({'format': 'markdown'} if markdown else {}))}}
                    rows = self.rows(values)
                    encoded = json.dumps(rows, ensure_ascii=False).encode()
                    self.assertLessEqual(len(encoded), transcript.BUDGET)
                    self.assertIn('LAST-LINE', encoded.decode())
                    self.assertIn('line0000', encoded.decode(), 'oversized folds keep oldest prefix and newest tail')
                    tail = next(row for row in source.all_rows(rows) if row.get('id') == ('m:large' if role == 'assistant' else 'f:large'))
                    self.assertEqual(tail['expanded'], role == 'assistant')
                    notices = [row for row in tail['children'] if 'omitted (pane limit)' in row.get('text', '')]
                    self.assertTrue(notices)
                    self.assertTrue(all(row['style'] == 'dim' for row in notices))
                    self.assertIn('LAST-LINE', json.dumps(tail['children'][-1]))
                    self.assertTrue(all(len(json.dumps(row, ensure_ascii=False).encode()) <= transcript.BUDGET for row in rows))

    def test_escaped_markdown_and_system_summary_cannot_make_an_oversized_wrapper(self):
        body = '\n\n'.join('\\\\' * 1000 for _ in range(1000)) + '\n\nLAST-LINE'
        values = {('message', 'large'): {'position': 1, 'role': 'system', 'content': source.text(body, format='markdown')}}
        rows = self.rows(values, system='summary')
        encoded = json.dumps(rows, ensure_ascii=False).encode()
        self.assertLessEqual(len(encoded), transcript.BUDGET)
        self.assertIn('LAST-LINE', encoded.decode())
        self.assertIn('omitted (pane limit)', encoded.decode())
        self.assertTrue(all(len(json.dumps(row, ensure_ascii=False).encode()) <= transcript.BUDGET for row in rows))

    def test_fitting_markdown_keeps_every_source_line_without_inner_fold(self):
        for escaped in (False, True):
            with self.subTest(escaped=escaped):
                body = '\n'.join(('\\' if escaped else 'x') * 700 for _ in range(70)) + '\nLAST-LINE'
                rows = self.rows({('message', 'fit'): {'position': 1, 'role': 'assistant',
                                                     'content': source.text(body, format='markdown')}})
                row = next(row for row in source.all_rows(rows) if row.get('format') == 'markdown')
                self.assertEqual(row['text'], body)
                self.assertEqual((row['fold'], row['fold_style']), (1, 'inline'))
                self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), transcript.BUDGET)
                self.assertNotIn('omitted (pane limit)', json.dumps(rows))

    def test_large_unfolded_chunks_retain_latest_through_existing_outer_budget(self):
        content = [{'type': 'text', 'format': 'markdown',
                    'text': 'x' * 50000 + ('LATEST-CHUNK' if i == 9 else str(i))} for i in range(10)]
        rows = self.rows({('message', 'chunks'): {'position': 1, 'role': 'assistant', 'content': content}})
        encoded = json.dumps(rows, ensure_ascii=False).encode()
        self.assertLessEqual(len(encoded), transcript.BUDGET)
        self.assertIn('LATEST-CHUNK', encoded.decode())
        self.assertFalse(any(row.get('id') == 'f:chunks' for row in rows))

    def test_wrapped_large_chunks_keep_latest_and_panel_bound(self):
        count = transcript.BUDGET // 50000 + 10
        content = [{'type': 'text', 'format': 'markdown',
                    'text': 'x' * 50000 + ('LATEST-CHUNK' if i == count - 1 else str(i))} for i in range(count)]
        for settings, role in (({'system': 'summary'}, 'system'), ({'hidden_senders': ['agent']}, 'assistant')):
            with self.subTest(settings=settings):
                rows = self.rows({('message', 'wrapped'): {'position': 1, 'role': role, 'content': content}}, **settings)
                encoded = json.dumps(rows, ensure_ascii=False).encode()
                self.assertLessEqual(len(encoded), transcript.BUDGET)
                self.assertIn('LATEST-CHUNK', encoded.decode())
                self.assertIn('omitted (pane limit)', encoded.decode())

    def test_generic_recursive_budget_preserves_fitting_rows_and_both_ends(self):
        import copy
        fitting = {'id': 'kept', 'text': 'literal', 'command': {'id': 'opaque', 'args': {'target': 'exact'}}}
        self.assertIs(transcript.budget_row(fitting, 1024), fitting)
        for depth in (1, 3, 8):
            for allocation in (2048, 8192, transcript.BUDGET):
                with self.subTest(depth=depth, allocation=allocation):
                    row = {'id': 'future-parent', 'children': [dict(fitting, text='FIRST'),
                           *[{'format': 'markdown', 'text': 'é\\\\' * 10000} for _ in range(allocation // 50000 + 10)],
                           dict(fitting, text='LAST')]}
                    for index in range(depth):
                        row = {'id': f'future:{index}', 'children': [row]}
                    original = copy.deepcopy(row)
                    bounded = transcript.budget_row(row, allocation)
                    encoded = json.dumps(bounded, ensure_ascii=False).encode()
                    self.assertLessEqual(len(encoded), allocation)
                    self.assertIn('FIRST', encoded.decode())
                    self.assertIn('LAST', encoded.decode())
                    self.assertIn('omitted (pane limit)', encoded.decode())
                    self.assertEqual(row, original)
                    def targets(value):
                        return ([value['command']] if 'command' in value else []) + [target for child in value.get('children', []) for target in targets(child)]
                    self.assertEqual(targets(bounded), [fitting['command'], fitting['command']])

    def test_history_label_defaults_and_hidden_only_changes_header(self):
        value = {('message', 'old'): {'position': 1, 'role': 'user', 'historical': True,
                                    'content': [{'type': 'text', 'text': '**past**', 'format': 'markdown'}]}}
        shown = self.rows(value)
        hidden = self.rows(value, history_label='hidden')
        self.assertIn('history', shown[0]['text'])
        expected = copy.deepcopy(shown)
        expected[0]['text'] = expected[0]['text'].replace(' · history', '')
        self.assertEqual(hidden, expected)
        self.assertIn('User', hidden[0]['text'])
        self.assertEqual(transcript.view_settings({'tools': 'hide'})['history_label'], 'shown')

    def test_history_label_per_pane_and_make_default(self):
        fixture = source.AgentPane(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        core, app = fixture.core, fixture.agents
        app.set_view({'resource': 'r2', 'set': 'history_label', 'value': 'hidden'})
        self.assertEqual(app.view_of('r2')['history_label'], 'hidden')
        self.assertEqual(app.view_of('other')['history_label'], 'shown')
        app.set_view({'resource': 'r2', 'set': 'defaults'})
        self.assertEqual(app.view_of('other')['history_label'], 'hidden')
        app.set_view({'resource': 'r2', 'set': 'history_label', 'value': 'shown'})
        self.assertEqual(app.view_of('r2')['history_label'], 'shown')
        self.assertEqual(app.view_of('other')['history_label'], 'hidden')
        row = next(row for row in app.view_rows('r2', app.view_of('r2'), {})
                   if row.get('args', {}).get('set') == 'history_label')
        self.assertEqual(row['text'], 'History label: shown')
        self.assertEqual(row['options'], [{'label': v, 'value': v} for v in ('shown', 'hidden')])

    def test_saved_density_is_ignored_on_read_without_mutating_input(self):
        for mode in ('show', 'summary', 'hide'):
            saved = {'density': 'compact', 'tools': mode, 'thinking': 'summary', 'summary': ['time'], 'hidden_senders': ['user']}
            before = copy.deepcopy(saved)
            read = transcript.view_settings(saved)
            self.assertNotIn('density', read)
            self.assertEqual(read['tools'], mode)
            self.assertEqual(saved, before)

    def test_gear_removes_only_layout_and_does_not_write_saved_values_on_read(self):
        fixture = source.AgentPane(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        core, app = fixture.core, fixture.agents
        saved = {'density': 'compact', 'tools': 'summary', 'thinking': 'hide'}
        core.entries[agents.VIEW_PANE + 'r2'] = {'version': 7, 'value': copy.deepcopy(saved)}
        count = len(core.transactions)
        rows = app.view_rows('r2', app.view_of('r2'), {})
        self.assertFalse(any(row.get('args', {}).get('set') == 'density' for row in rows))
        self.assertEqual({row.get('args', {}).get('set') for row in rows},
                         {'thinking', 'tools', 'system', 'history_label', 'sender', 'summary', 'defaults'})
        self.assertEqual(core.value(agents.VIEW_PANE + 'r2'), saved)
        self.assertEqual(len(core.transactions), count)
        app.set_view({'resource': 'r2', 'set': 'thinking', 'value': 'show'})
        self.assertEqual(core.value(agents.VIEW_PANE + 'r2')['density'], 'compact', 'unrelated explicit setting preserves old raw data')


if __name__ == '__main__': unittest.main()
