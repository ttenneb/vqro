"""Private generic client fixture; never installed, no provider or native/model operation."""
import json
from pathlib import Path
import sys


def panels():
    from agent_transcript import TablePager
    from agent_view_settings import PROFILE_DEFAULTS
    from agents import Agents, COMPOSER_COMMAND_HELP
    from test_relay132_ui import QueueUI
    fixture = QueueUI()
    fixture.setUp()  # In-memory producer only, Agents.__new__, no conversation worker.
    fixture.agents.conversations = {}
    fixture.agents.has_settings = lambda resource: False
    fixture.agents.can_stop = lambda resource: False
    help_row = next(row for row in fixture.agents.gear_panel(fixture.resource)['items']
                    if row.get('text') == COMPOSER_COMMAND_HELP)
    sender = next(row for row in Agents.view_rows(None, 'synthetic',
                  dict(PROFILE_DEFAULTS, system='show', hidden_senders=[], summary=[]), {'sender': 'Sender'})
                  if row.get('args', {}).get('set') == 'sender')
    result = {}
    for width in (80, 40):
        def action(scope):
            return {'text': 'Inspect the original header action', 'command': 'polish.record',
                    'args': {'scope': scope, 'width': width, 'token': 'exact'},
                    'input': 'Confirm record', 'prefill': 'approved'}
        for scope in ('header', 'popup'):
            result[f'view/polish-{scope}-{width}'] = {'kind': 'panel',
                'title': 'Polish title ' + 'long title ' * 18, 'title_right': 'idle',
                'title_actions': [action(scope)], 'items': [{'type': 'text', 'text': scope.capitalize() + ' fixture'}]}
        result[f'view/polish-open-{width}'] = {'kind': 'panel', 'title': 'Launcher', 'items': [
            {'text': 'Open popup', 'command': 'polish.open', 'args': {'width': width}}]}
        pager = TablePager('synthetic', f'polish-meta-{width}').footer('fixture', 0, 1, 5, 'items', False, True)
        result[f'view/polish-meta-{width}'] = {'kind': 'panel', 'title': 'Shared metadata', 'list_footer': False,
            'items': [sender, {'type': 'text', 'text': 'Queue', 'expanded': True,
                              'children': [{'type': 'text', 'text': 'First item'}, pager]}, help_row]}
        for scope in ('above', 'below', 'small'):
            items = [{'id': f'history-{index}', 'type': 'text', 'text': f'History {index:02}'} for index in range(30)]
            items[29 if scope == 'below' else 0] = {'id': 'required', 'type': 'text', 'essential': True, 'wrap': True,
                'text': 'Required line\n' * 80 if scope == 'small' else 'Essential context'}
            items.append({'id': 'draft', 'type': 'composer', 'essential': True, 'pin': 'bottom',
                          'autofocus': True, 'text': 'Draft stays', 'prefill': 'keep',
                          'command': 'polish.record', 'args': {'scope': 'MUST-NOT-SEND'}, 'send_button': False})
            result[f'view/polish-{scope}-{width}'] = {'kind': 'panel', 'title': 'Context fixture',
                'follow': True, 'list_footer': False, 'items': items}
    return result


def main():
    source, tests, evidence = map(Path, sys.argv[1:4])
    sys.path[:0] = [str(source), str(tests)]
    from vqro_ext import Extension
    ext = Extension('polish')
    @ext.command('polish.record', 'Record one private fixture action, never execute a native operation')
    def record(args):
        with (evidence/'records.jsonl').open('a') as output:
            output.write(json.dumps(args) + '\n')
        return {'state': 'recorded', 'client': {'close': True}}
    @ext.command('polish.open', 'Open the private generic fixture popup')
    def popup(args):
        return {'client': {'popup': {'view': 'polish-popup-' + str(args['width']), 'width': 78}}}
    def ready():
        ext.contribute(panels(), exclusive=True)
    ext.run(on_ready=ready)


if __name__ == '__main__':
    main()
