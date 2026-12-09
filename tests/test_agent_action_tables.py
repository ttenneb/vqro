"""Relay-62b: one Step jump surface, without a duplicate Link cell."""
import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'extensions'))
import agent_transcript as t
import test_agent_thinking as source

class ActionTables(unittest.TestCase):
    def projections(self):
        entities={key:(1,value) for key,value in source.fixture().items()}
        thoughts,runs,available=t.table_context(entities,'r2')
        return [(t.tools_table(runs['t1'],'Activity',resource='r2',available=available), 'agents.thinking','th:a'),
                (t.thinking_table(thoughts['a'],'Thinking',resource='r2',available=available), 'agents.tools','t:t1'),
                (t.group_row(runs['t1'],resource='r2',available=available), 'agents.thinking','th:a'),
                (t.thinking_group(thoughts['a'],'r2',t.view_settings({'thinking':'summary'}),available), 'agents.tools','t:t1')]
    def test_all_four_tables_drop_link_and_keep_correct_fenced_actions(self):
        for panel,command,target in self.projections():
            with self.subTest(command=command,inline='children' in panel):
                rows=panel.get('items',panel.get('children'))
                schema=panel.get('columns',panel.get('child_table',{}).get('columns'))
                header=next((r for r in rows if r.get('table_header')),None)
                labels=[c.get('label') for c in schema] if not header else header['columns']
                self.assertNotIn('Link',labels)
                row=next(r for r in rows if r.get('id','').startswith(('t:','th:')))
                self.assertEqual(len(row['columns']),len(schema))
                self.assertNotIn('column_actions',row)
                action=next(a for a in row['actions'] if a.get('args',{}).get('row')==target)
                self.assertEqual(action['command'],command)
                self.assertEqual(action['args']['resource'],'r2')
    def test_actions_have_identical_keyboard_menu_entries(self):
        for panel,command,target in self.projections():
            with self.subTest(command=command,inline='children' in panel):
                rows=panel.get('items',panel.get('children'))
                row=next(r for r in rows if r.get('id','').startswith(('t:','th:')))
                action=next(a for a in row['actions'] if a.get('args',{}).get('row')==target)
                entry=next((m for m in row.get('menu',[]) if m.get('args')==action['args']),None)
                self.assertIsNotNone(entry)
                self.assertEqual((entry['label'],entry['command']),(action['text'],action['command']))

    def test_unknown_targets_never_get_an_action(self):
        row={'columns':['1','message'],'column_styles':['dim','dim']}
        value={'__links__':[{'id':'t:missing','kind':'tools','run':'missing','number':2}]}
        t.link_actions(row,value,'r2','thinking',{})
        self.assertNotIn('actions',row)
        self.assertNotIn('column_actions',row)
        self.assertFalse(any(m.get('label','').startswith('Step ') for m in row.get('menu',[])))

if __name__=='__main__':unittest.main()
