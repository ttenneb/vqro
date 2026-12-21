"""Close popups need declared panel views in both rendering clients, not only live content."""
import unittest

from test_resource_views import load


class CloseConfirm(unittest.TestCase):
    def test_every_close_popup_is_declared_before_publication(self):
        for name, command, context in (
            ('tabs', 'close_tab', {'layout': 'main', 'tab_path': [], 'tab_index': 0}),
            ('panes', 'close', {'layout': 'main', 'path': [0], 'view': 'term-r1'}),
        ):
            with self.subTest(extension=name):
                module, core = load(name)
                view = name + '.close-confirm'
                self.assertEqual(core.value('view/' + view), {
                    'kind': 'panel', 'owner': name, 'title': 'Close?', 'items': []})
                core.resources.pop('r2')  # ordinary program, not a known agent bridge
                core.resources['r1']['argv'] = ['cargo', 'test']
                core.apply([
                    {'op': 'set', 'key': 'view/term-r1', 'value': {'kind': 'terminal', 'resource': 'r1'}},
                    {'op': 'set', 'key': 'layout/main', 'value': {'tabs': [
                        {'title': 'build', 'node': {'view': 'term-r1'}},
                        {'title': 'other', 'node': {'view': 'other'}}], 'active': 0}},
                ], 'fixture')
                reply = module[command]({'context': context})
                self.assertEqual(reply['client']['popup']['view'], view)
                self.assertTrue(core.live[view]['items'])
                declaration = core.value('view/' + view)
                module[command]({'context': context})
                self.assertEqual(core.value('view/' + view), declaration,
                                 'changing confirmation text is live content, not a transaction')


if __name__ == '__main__':
    unittest.main()
