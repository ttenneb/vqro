"""Byte-window pagination is extension state, never native work or workspace history."""
import json,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'extensions'))
import agent_transcript as t

class Paging(unittest.TestCase):
    def setUp(self):
        self.pager=t.TablePager('r')
        self.items=[{'id':f't:{i}','text':str(i)+'x'*700} for i in range(9)]
    def window(self, items=None):
        return self.pager.window('g:test',self.items if items is None else items,4000,'tools')
    def ids(self, rows): return [r['id'] for r in rows if r.get('id','').startswith('t:')]
    def test_latest_then_older_then_next_covers_every_row(self):
        rows=self.window(); self.assertEqual(self.ids(rows)[-1],'t:8')
        self.assertEqual(rows[-1]['type'],'chips')
        self.assertLessEqual(len(json.dumps(rows,ensure_ascii=False).encode()),4000)
        found=set(self.ids(rows))
        while self.pager.move('g:test','prev'):
            rows=self.window();found.update(self.ids(rows))
        self.assertEqual(found,{f't:{i}' for i in range(9)})
        while self.pager.move('g:test','next'): rows=self.window()
        self.assertEqual(self.ids(rows)[-1],'t:8')
    def test_appends_do_not_move_an_earlier_page(self):
        self.window();self.pager.move('g:test','prev');before=self.ids(self.window())
        more=self.items+[{'id':'t:9','text':'new'+'x'*700}]
        self.assertEqual(self.ids(self.window(more)),before)
        self.pager.move('g:test','latest')
        self.assertEqual(self.ids(self.window(more))[-1],'t:9')
    def test_small_tables_have_no_footer_and_missing_anchors_are_honest(self):
        self.assertEqual(self.pager.window('tiny',self.items[:1],4000,'tools'),self.items[:1])
        self.window();self.pager.move('g:test','prev');self.window(self.items[-2:])
        self.assertFalse(self.pager.move('missing','prev'))
    def test_controls_that_cannot_fit_degrade_honestly_within_budget(self):
        rows=self.pager.window('g:test',self.items,300,'tools')
        self.assertLessEqual(len(json.dumps(rows,ensure_ascii=False).encode()),300)
        self.assertIn('open Table',rows[0]['text'])
        self.assertFalse(self.pager.move('g:test','prev'))

    def test_activity_and_thinking_keep_shared_numbers_and_popups_unchanged(self):
        entities={('message','u'):(1,{'position':0,'role':'user','content':[{'type':'text','text':'go'}]})}
        for i in range(12):
            entities['message',f'm{i}']=(1,{'position':i*2+1,'role':'thought','content':[{'type':'text','text':('thinking\n'*2000)+str(i)}]})
            entities['tool',f't{i}']=(1,{'position':i*2+2,'title':'bash','status':'completed','content':[{'type':'text','text':('output\n'*1000)+str(i)}]})
        names=t.Names({'r':{'name':'Pi'}},'r')
        old_popup=t.tools_table(t.tool_runs(entities)['t0'],'Tools')
        rows=t.rows(entities,names,view=t.view_settings({'thinking':'summary'}),pager=self.pager)
        groups=[r for r in rows if r.get('id') in ('g:t0','thinking:m0')]
        self.assertEqual(len(groups),2)
        self.assertTrue(all(any(c.get('type')=='chips' for c in r['children']) for r in groups))
        self.assertEqual(next(r for r in groups if r['id']=='g:t0')['children'][-2]['columns'][0],'24')
        self.assertEqual(next(r for r in groups if r['id']=='thinking:m0')['children'][-2]['columns'][0],'23')
        self.assertEqual(t.tools_table(t.tool_runs(entities)['t0'],'Tools'),old_popup)
        self.assertLessEqual(len(json.dumps(rows,ensure_ascii=False).encode()),t.BUDGET)
    def test_startup_can_page_every_validated_entry(self):
        value={'runtime':{'name':'Pi'},'incomplete':['skills'],'skills':[{'name':f'skill{i}','path':f'/skills/{i}','description':'x'*1000} for i in range(100)]}
        popup = t.startup_table(value,'skills')
        self.assertLessEqual(len(json.dumps(popup,ensure_ascii=False).encode()),t.BUDGET,'popup is independently bounded')
        seen=set()
        for _ in range(200):
            rows=t.startup_rows(value,'r',pager=self.pager)
            group=next(r for r in rows if r.get('id')=='startup:skills')
            seen.update(c['id'] for c in group['children'] if c.get('id','').startswith('startup:skills:'))
            self.assertIn('of 100 entries',next(c['text'] for c in group['children'] if c.get('type')=='chips'))
            self.assertIn('Incomplete start-up details',json.dumps(group))
            self.assertLessEqual(len(json.dumps(rows,ensure_ascii=False).encode()),t.STARTUP_INLINE_BYTES)
            if not self.pager.move('startup:skills','prev'): break
        self.assertEqual(len(seen),100)

class PruningAnchors(unittest.TestCase):
    def test_activity_and_thinking_survive_first_item_and_user_prefix_pruning(self):
        for kind in ('tool','thought'):
            with self.subTest(kind=kind):
                pager=t.TablePager('r');names=t.Names({'r':{'name':'Pi'}},'r')
                values={('message','u'):(1,{'position':0,'role':'user','content':[{'type':'text','text':'go'}]})}
                for i in range(100):
                    value={'position':i+1,'content':[{'type':'text','text':'x'*3000}]}
                    if kind=='tool':value.update(title='read',input={'path':str(i)})
                    else:value['role']='thought'
                    values['tool' if kind=='tool' else 'message',f'w{i:03}']=(1,value)
                def draw():
                    rows=t.rows(values,names,view=t.view_settings({'thinking':'summary'}),pager=pager)
                    return next(r for r in rows if r.get('id','').startswith('g:' if kind=='tool' else 'thinking:'))
                group=draw();key=group['children'][-1]['chips'][0]['args']['group']
                self.assertTrue(pager.move(key,'prev'));before=draw()
                data=lambda g:[r['id'] for r in g['children'] if r.get('columns') and not r.get('table_header')]
                values.pop(('tool' if kind=='tool' else 'message','w000'))
                after=draw();self.assertEqual(data(after),data(before));self.assertEqual(after['id'],before['id'])
                values.pop(('message','u'))
                after=draw();self.assertEqual(data(after),data(before),'partial-turn migration keeps the surviving anchor')
                self.assertEqual(after['id'],before['id'])
    def test_startup_surviving_identity_and_actual_loss_are_distinct(self):
        for duplicate_names in (False,True):
            with self.subTest(duplicate_names=duplicate_names):
                pager=t.TablePager('r')
                value={'runtime':{'name':'Pi'},'skills':[{'name':'shared' if duplicate_names else f'skill{i:03}',
                    'path':'/shared' if duplicate_names else f'/skills/{i}', 'description':f'entry {i:03} '+('x'*1000)} for i in range(100)]}
                def draw():return next(r for r in t.startup_rows(value,'r',pager) if r.get('id')=='startup:skills')
                data=lambda g:[(r['id'],r['columns']) for r in g['children'] if r.get('columns') and not r.get('table_header')]
                draw();self.assertTrue(pager.move('startup:skills','prev'));before=draw()
                value['skills'].pop(0)
                after=draw();self.assertEqual(data(before),data(after),'no ordinal rebinding after an earlier entry prunes')
                anchor_columns=data(after)[-1][1]
                # The note contains the unique entry number even when names and paths are duplicates.
                entry_number=int(next(word for word in anchor_columns[2].split() if word.isdigit()))
                value['skills']=[entry for entry in value['skills'] if not entry['description'].startswith(f'entry {entry_number:03} ')]
                self.assertIn('showing latest',json.dumps(draw()))
    def test_identical_duplicate_count_changes_are_explicit_not_guessed(self):
        pager=t.TablePager('r');entry={'name':'same','path':'/same','description':'x'*1000}
        value={'runtime':{'name':'Pi'},'skills':[dict(entry) for _ in range(100)]}
        def draw():return next(r for r in t.startup_rows(value,'r',pager) if r.get('id')=='startup:skills')
        first=draw();ids=[r['id'] for r in first['children'] if r.get('columns') and not r.get('table_header')]
        self.assertEqual(len(ids),len(set(ids)))
        pager.move('startup:skills','prev');draw();value['skills'].pop(0)
        self.assertIn('showing latest',json.dumps(draw()),'indistinguishable duplicate removal cannot silently rebind')

class CommandPaging(unittest.TestCase):
    def test_real_command_republishes_only_and_epoch_reset_restores_latest(self):
        import test_agent_pane as source
        fixture=source.AgentPane();fixture.setUp();self.addCleanup(fixture.doCleanups)
        import agents
        fixture.core.providers['items']['capabilities']['items.stream'].update(entities=128, entity_bytes=512 * 1024)
        fixture.agents.conversations['r2'].view = agents.AgentItemView(max_entities=128, max_entity_bytes=512 * 1024)
        values={('tool',f't{i}'):{'position':i,'title':'bash','status':'completed','content':source.text('output\n'*600)} for i in range(24)}
        fixture.feed(source.snapshot(values))
        def rows(): return list(source.all_rows(fixture.core.live['agents-r2']['items']))
        def ids(): return [r['id'] for r in rows() if r.get('id','').startswith('t:')]
        latest=ids(); footer=next(row for row in rows() if row.get('id') == 'pager:g:t0')
        self.assertEqual(footer['type'],'chips')
        before=len(fixture.core.calls)
        fixture.core.handlers['agents.table_page'](footer['chips'][0]['args'])
        older=ids();self.assertNotEqual(older,latest)
        self.assertFalse(any(method in ('resource.attach','resource.call','terminal.input') for method,args in fixture.core.calls[before:]))
        values['tool','t24']={'position':24,'title':'bash','status':'completed','content':source.text('new\n'*600)}
        fixture.feed(source.snapshot(values,seq=1))
        self.assertEqual(ids(),older,'append leaves earlier stable-ID page anchored')
        fixture.feed(source.snapshot(values).replace(b'"epoch": "e1"',b'"epoch": "e2"'))
        self.assertIn('t:t24',ids(),'new epoch clears old page choice')

if __name__=='__main__':unittest.main()
