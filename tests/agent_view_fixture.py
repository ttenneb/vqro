"""Generate the shared clients' real Python producer cases, without a core/process."""
import itertools
import json
from pathlib import Path

from test_relay107_view_modes import UpgradedOrdinaryPane
import test_agent_pane as source


def selected_ids(tools, thinking):
    result = []
    if thinking == 'summary':
        result.append('thinking:thought')
    if tools == 'summary':
        result.append('g:0')
    if thinking == 'show':
        result.append('th:thought')
    if tools == 'show':
        result.extend(('t:0', 't:1'))
    return result


def cases():
    out = []
    for placement in ('ordinary', 'stack'):
        tools = ('show', 'summary', 'hide') if placement == 'ordinary' else ('summary', 'show')
        for tool_mode, thought_mode in itertools.product(tools, ('show', 'summary', 'hide')):
            fixture = UpgradedOrdinaryPane()
            try:
                core, app, _ = fixture.start()
                fixture.modes(core, placement, tools=tool_mode, thinking=thought_mode)
                panel = app.panel(core.resources['r2'])
                out.append({'name': f'{placement}-{tool_mode}-{thought_mode}', 'panel': panel,
                            'expected': selected_ids(tool_mode, thought_mode)})
            finally:
                fixture.doCleanups()
    from test_thinking_chunks import entities
    for placement in ('ordinary', 'stack'):
        fixture = UpgradedOrdinaryPane()
        try:
            core, app, _ = fixture.start()
            fixture.modes(core, placement, thinking='show')
            values = {key: record[1] for key, record in entities('Upgrade retained reasoning').items()}
            stream = app.conversations['r2'].stream
            core.sinks[stream].data(source.snapshot(values))
            app.flush_conversations()
            panel = app.panel(core.resources['r2'])
            out.append({'name': placement + '-lazy-thinking-admission', 'panel': panel,
                        'expected': ['th:m'], 'lazy': 'th:m'})
        finally:
            fixture.doCleanups()
    fixture = UpgradedOrdinaryPane()
    try:
        core, app, panel = fixture.start(many_tools=True)
        group = next(row for row in panel['items'] if row.get('id') == 'g:0')
        pager = next(row for row in group['children'] if row.get('id', '').startswith('pager:'))
        out.append({'name': 'ordinary-paged-summary', 'panel': panel, 'expected': ['thinking:thought', 'g:0'],
                    'open': {'g:0': True}, 'pager': pager['id'], 'reply': 'm:reply'})
    finally:
        fixture.doCleanups()
    return out + queue_cases()


def queue_cases():
    """Real publications for the unified waiting table and unpinned feedback."""
    from test_agent_history_context import HistoryContext
    from unittest.mock import patch
    from uuid import UUID
    out = []
    for name in ('native-and-settled-command', 'native-and-local', 'unobserved-local-only'):
        fixture = HistoryContext()
        try:
            fixture.setUp()
            fixture.working_panel()
            app, resource = fixture.app, fixture.resource
            resource['data']['agent']['queue'] = (None if name == 'unobserved-local-only' else
                [{'mode': 'settle', 'preview': 'Message from kernel\n\nOwned follow-up'}])
            command = name == 'native-and-settled-command'
            with patch('agent_send_queue.uuid.uuid4', return_value=UUID(int=1)):
                record = app.send_queue.admit(resource, '/compact' if command else 'Owned local draft', 'auto')
            record['created_ms'] = 0  # deterministic fixture: no reported local clock
            if command:
                record['command'] = 'compact'
            app.send_queue.update(record, 'handled' if command else 'choosing')
            out.append({'name': 'queue-' + name, 'panel': app.panel(resource), 'expected': ['t:running']})
        finally:
            fixture.doCleanups()
    return out


def quiet_time_caption():
    """Real originless publication with a fixed display clock, shared by render guards."""
    from test_plan14_attribution import TranscriptAttribution
    from unittest.mock import patch
    fixture = TranscriptAttribution()
    try:
        fixture.setUp()
        fixture.prepare()
        value = fixture.message('Unattributed native message', at=110000)
        value.pop('origin')
        original_when = source.agent_transcript.when
        with patch.object(source.agent_transcript, 'when',
                          side_effect=lambda at: '18:38' if at == 110000 else original_when(at)):
            rows = fixture.show({('message', 'm1'): value})
            return {'items': [row for row in rows if row.get('id') in ('m:m1', 'sender:m1')]}
    finally:
        fixture.doCleanups()


def write_fixtures():
    from test_agent_adaptive import AdaptiveAgent
    fixture = AdaptiveAgent()
    try:
        fixture.setUp()
        panel = fixture.panel()
    finally:
        fixture.doCleanups()
    from test_agent_history_context import HistoryContext
    working = HistoryContext()
    try:
        working.setUp()
        working_panel = working.working_panel()
    finally:
        working.doCleanups()
    root = Path(__file__).parent / 'fixtures/client'
    (root / 'agent-quiet-time.json').write_text(json.dumps(quiet_time_caption(), ensure_ascii=False, indent=2) + '\n')
    (root / 'agent-adaptive.json').write_text(json.dumps(panel, ensure_ascii=False, indent=2) + '\n')
    (root / 'agent-working.json').write_text(json.dumps(working_panel, ensure_ascii=False, indent=2) + '\n')
    (root / 'agent-view-modes.json').write_text(json.dumps({'cases': cases()}, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    write_fixtures()
