"""Generic text hint disclosure: pure client state, no socket or core."""
import copy
import json
import unittest
from test_text_client_panels import client, ROOT
import text

OPTIONS = [dict(label='Auto',value='auto',hint='send now or after work'),
           dict(label='Steer',value='steer',hint='after current tool'),
           dict(label='Queue',value='queue',hint='after it finishes')]


def fixture(item=None):
    c=client({'items':[item or {'id':'choice','type':'select','text':'When to send','command':'fixture.pick',
                              'args':{'keep':'yes'},'options':copy.deepcopy(OPTIONS)}]})
    c.ws.commands.update({'fixture.pick':{'available':True},'fixture.inspect':{'available':True}})
    c.view_lines('p');calls=[]
    c.invoke=lambda *args:calls.append(args) or ['picked']
    return c,calls


class HintChip(unittest.TestCase):
    def test_text_options_start_hidden_toggle_without_invoking_and_preserve_value(self):
        c,calls=fixture()
        hidden='\n'.join(c.handle('do 1'))
        self.assertIn('?  hints',hidden);self.assertNotIn('after current tool',hidden)
        shown='\n'.join(c.handle('?'))
        for option in OPTIONS:self.assertIn(option['hint'],shown)
        self.assertNotIn('after current tool','\n'.join(c.handle('?')))
        self.assertEqual(calls,[])
        self.assertEqual(c.handle('do 1 2'),['picked'])
        self.assertEqual(calls[0][0:2],('fixture.pick',{'keep':'yes','value':'steer'}))

    def test_literal_question_option_value_still_selects_instead_of_toggling(self):
        c,calls=fixture({'id':'choice','type':'select','command':'fixture.pick',
                         'options':[{'label':'Question','value':'?','hint':'literal question choice'}]})
        c.handle('do 1')
        self.assertEqual(c.handle('do 1 ?'),['picked'])
        self.assertEqual(calls[0][1],{'value':'?'})

    def test_no_hints_preserves_old_choice_line_and_question_help(self):
        c,calls=fixture({'id':'choice','type':'select','command':'fixture.pick',
                         'options':[{'label':'A','value':'a'},{'label':'B','value':'b','hint':None}]})
        self.assertEqual(c.handle('do 1'),['choose one (number, label or value): 1) A; 2) B'])
        self.assertEqual(c.handle('?'),text.HELP.split('\n'))
        self.assertEqual(calls,[])

    def test_chip_options_use_the_same_disclosure(self):
        c,calls=fixture({'type':'chips','chips':[{'text':'Pick','command':'fixture.pick','options':copy.deepcopy(OPTIONS)}]})
        c.handle('do 1.1');self.assertIn('after current tool','\n'.join(c.handle('?')))
        self.assertEqual(calls,[])
        c.handle('do 1.1 queue');self.assertEqual(calls[0][1],{'value':'queue'})

    def test_contributed_menu_entry_hints_are_read_only(self):
        c,calls=fixture()
        c.ws.entries['menu/one']={'where':'pane','label':'Inspect','command':'fixture.inspect',
                                  'args':{'target':'one'},'hint':'read the current result'}
        hidden='\n'.join(c.handle('menu pane'))
        self.assertIn('Inspect',hidden);self.assertNotIn('read the current result',hidden)
        self.assertIn('read the current result','\n'.join(c.handle('?')))
        self.assertEqual(calls,[])
        c.handle('menu pane 1');self.assertEqual(calls[0][0:2],('fixture.inspect',{'target':'one'}))

    def test_menu_entry_options_share_choice_disclosure_without_extra_args(self):
        c,calls=fixture()
        c.ws.entries['menu/choose']={'where':'pane','label':'Pick','command':'fixture.pick','options':copy.deepcopy(OPTIONS)}
        c.handle('menu pane 1');self.assertIn('after it finishes','\n'.join(c.handle('?')))
        self.assertEqual(calls,[])
        c.handle('menu pane 1 3');self.assertEqual(calls[0][1],{'value':'queue'})

    def test_composer_control_listing_does_not_select_or_send(self):
        item={'id':'c','type':'composer','command':'fixture.send','controls':[{'type':'select','arg':'mode',
              'value':'auto','options':copy.deepcopy(OPTIONS)}]}
        c,calls=fixture(item)
        self.assertIn('?  hints','\n'.join(c.handle('set 1 mode')))
        self.assertIn('after current tool','\n'.join(c.handle('?')))
        self.assertEqual(calls,[])
        c.handle('set 1 mode steer');self.assertEqual(c.composer(c.listed[0])['values']['mode'],'steer')
        self.assertEqual(calls,[])

    def test_panel_badge_hint_wins_row_and_opens_only_on_question(self):
        c = client({'items': [{'id': 'saved', 'text': 'Saved value', 'hint': 'Row loses',
                              'badges': [{'text': 'Model', 'hint': 'Model not observed'}]}]})
        calls = []
        c.invoke = lambda *args: calls.append(args)
        hidden = '\n'.join(c.view_lines('p'))
        self.assertIn('[Model ?]', hidden)
        self.assertNotIn('Model not observed', hidden)
        self.assertNotIn('Row loses', hidden)
        shown = '\n'.join(c.handle('?'))
        self.assertIn('Model not observed', shown)
        self.assertNotIn('Row loses', shown)
        self.assertEqual(calls, [])

    def test_column_hint_text_client_takes_older_column_capable_fallback(self):
        with open(ROOT + '/tests/fixtures/client/column-hints.json', encoding='utf-8') as stream:
            panel = json.load(stream)['panel']
        c = client(panel)
        shown = '\n'.join(c.view_lines('p'))
        self.assertIn('vqro-lead?', shown)
        self.assertNotIn('Claim not matched', shown)
        self.assertNotIn('columns', c.listed[0]['item'])
        self.assertEqual(c.listed[0]['item']['args'], {'value': {'hint': 'literal value'}})

    def test_chips_text_and_row_mark_remain_visible(self):
        c = client({'items': [{'type': 'chips', 'text': 'Restored after restart',
                              'hint': 'Subagents unpause separately',
                              'chips': [{'text': 'Unpause', 'command': 'fixture.unpause'}]}]})
        shown = '\n'.join(c.view_lines('p'))
        self.assertIn('Restored after restart ?', shown)
        self.assertIn('Unpause', shown)
        self.assertNotIn('Subagents unpause separately', shown)
        self.assertIn('Subagents unpause separately', '\n'.join(c.handle('?')))

    def test_individual_chip_hint_is_ignored(self):
        c = client({'items': [{'type': 'chips', 'text': 'Control strip',
                              'chips': [{'text': 'Open', 'hint': 'Not part of this item',
                                         'command': 'fixture.open'}]}]})
        shown = '\n'.join(c.view_lines('p'))
        self.assertNotIn('?  hints', shown)
        self.assertNotIn('Not part of this item', shown)

    def test_message_literal_mark_does_not_gain_a_row_hint(self):
        c = client({'items': [{'type': 'message', 'text': 'alice?', 'body': 'hello',
                              'hint': 'Never a message row hint'}]})
        shown = '\n'.join(c.view_lines('p'))
        self.assertIn('alice?', shown)
        self.assertNotIn('?  hints', shown)
        self.assertNotIn('Never a message row hint', shown)

    def test_long_multiline_hint_is_one_clipped_line(self):
        c,calls=fixture({'id':'choice','type':'select','command':'fixture.pick','options':[
            {'label':'Long','value':'long','hint':'line one\n'+'long words '*40}]})
        c.handle('do 1');lines=c.handle('?')
        hints=[line for line in lines if line.startswith('    ')]
        self.assertEqual(len(hints),1);self.assertTrue(hints[0].endswith('…'))
        self.assertLessEqual(text.model._width(hints[0]),text.WIDTH)
        self.assertEqual(calls,[])


if __name__=='__main__':unittest.main()
