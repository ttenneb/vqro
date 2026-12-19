"""Real SDK/core admission probe, launched privately by qa_limits.rs (no runtime/bridge)."""
import copy
import json
import pathlib
import sys
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions'))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import agent_transcript as transcript
from agent_fixture import FakeCore
from agents import Agents
from vqro_ext import Extension, MAX_REQUEST_BYTES, VqroError


def encoded(value, *, compact=False):
    options = {'separators': (',', ':')} if compact else {}
    return len(json.dumps(value, ensure_ascii=False, **options).encode())


def fill(items, remaining, *, compact=False):
    """Spend an exact JSON byte remainder on legal plain rows, never a giant row."""
    overhead = encoded({'type': 'text', 'text': ''}, compact=compact) + (1 if compact else 2)
    while remaining:
        assert remaining >= overhead, remaining
        size = min(4000, remaining - overhead)
        if 0 < remaining - overhead - size < overhead:
            size -= overhead
        items.append({'type': 'text', 'text': 'x' * size})
        remaining -= overhead + size


def maximal_panel():
    """Real transcript projection plus the panel wrapper's entire 32 KiB allowance."""
    core = FakeCore()
    resource = {'id': 'r2', 'kind': 'agent', 'name': 'Fixture', 'available': True, 'data': {}}
    core.resources['r2'] = resource
    agents = Agents(core)
    entities = {('message', f'm{i}'): (1, {'position': i, 'role': 'user' if i % 2 == 0 else 'assistant', 'final': True,
                'content': [{'type': 'text', **({'format': 'markdown'} if i == 399 else {}),
                             'text': f'MESSAGE-{i:04d} ' + 'x' * 3000}]})
                for i in range(400)}
    conversation = transcript.rows(entities, transcript.Names(core.resources, 'r2'), 'tail')
    assert transcript.BUDGET - 16 * 1024 < encoded(conversation) <= transcript.BUDGET, (encoded(conversation), transcript.BUDGET)
    rendered = json.dumps(conversation, ensure_ascii=False)
    assert 'earlier conversation not shown here (pane limit)' in rendered, rendered[:500]
    assert 'Showing the recent history this agent reported' in rendered
    assert 'MESSAGE-0399' in rendered and 'MESSAGE-0000' not in rendered
    bottom = []
    with patch.object(agents, 'conversation_rows', return_value=conversation), \
            patch.object(agents, 'bottom_rows', return_value=bottom):
        panel = agents.panel(resource)
        bound = transcript.BUDGET + 32 * 1024
        fill(bottom, bound - encoded(panel))
        panel = copy.deepcopy(agents.panel(resource))
        assert encoded(panel) == bound
        # The wrapper's current over-budget handling drops old rows with its own warning.
        bottom[-1]['text'] += 'x'
        trimmed = agents.panel(resource)
        assert encoded(trimmed) <= bound
        assert trimmed['items'][0]['text'] == 'Bounded agent panel: some provider output omitted.'
        assert any(row.get('id') == 'send-history-gap' for row in trimmed['items'])
        assert 'Showing the recent history this agent reported' in json.dumps(trimmed, ensure_ascii=False)
    # Binding notices are appended after panel budgeting. The public bind primitive allows 4 KiB.
    notices = [{'type': 'text', 'text': ''}]
    notices[0]['text'] = 'n' * (4096 - encoded(notices))
    assert encoded(notices) == 4096
    bound_panel = Agents.binding_content(panel, {'agent_notice': notices})
    assert encoded(bound_panel) <= transcript.BUDGET + 36 * 1024
    def check_rows(value):
        if isinstance(value, dict):
            if isinstance(value.get('text'), str):
                limit = transcript.MARKDOWN_ROW_BYTES if value.get('format') == 'markdown' else transcript.LINE_BYTES
                assert len(value['text'].encode()) <= limit
            for child in value.values():
                check_rows(child)
        elif isinstance(value, list):
            for child in value:
                check_rows(child)
    check_rows(bound_panel)
    return bound_panel


def rejected(ext, view, panel, *, size, limit):
    before = ext.vqro.call('workspace.snapshot', {})
    try:
        ext.publish(view, panel)
    except VqroError as error:
        assert error.kind == 'too_large', error
        assert error.data['outcome'] == 'rejected', error.data
        assert error.data['bytes'] == size, error.data
        assert error.data['limit'] == limit, error.data
    else:
        raise AssertionError('oversized publication admitted')
    after = ext.vqro.call('workspace.snapshot', {})
    assert after['live'] == before['live'] and after['seq'] == before['seq']


def main():
    ext = Extension('qa-pane-limit')
    mib = 1024 * 1024
    panel = maximal_panel()
    assert encoded({'jsonrpc': '2.0', 'id': 1, 'method': 'view.publish',
                    'params': {'view': 'agents-r2', 'content': panel}}, compact=True) < MAX_REQUEST_BYTES
    # This call is deliberately first: a too-large product budget must fail at real admission.
    assert ext.publish('agents-r2', panel)['outcome'] == 'accepted'
    assert transcript.BUDGET == 960 * 1024
    for i in range(3):
        assert ext.publish(f'pane-{i}', panel)['outcome'] == 'accepted'
    live = ext.vqro.call('workspace.snapshot', {})['live']
    assert live['agents-r2'] == panel
    assert sum(encoded([view, content], compact=True) for view, content in live.items()) < 8 * mib
    for view in live:
        ext.publish(view, None)

    # Core admission counts encoded [view,content], not just the content or SDK request.
    exact = copy.deepcopy(panel)
    fill(exact['items'], mib - encoded(['cap-0', exact], compact=True), compact=True)
    assert encoded(['cap-0', exact], compact=True) == mib
    assert ext.publish('cap-0', exact)['outcome'] == 'accepted'
    over = copy.deepcopy(exact)
    over['items'][-1]['text'] += 'x'
    rejected(ext, 'cap-0', over, size=mib + 1, limit=mib)
    # Eight exact-cap items fit globally; another byte of growth does not.
    for i in range(1, 8):
        assert ext.publish(f'cap-{i}', exact)['outcome'] == 'accepted'
    extra = {'items': [{'text': 'x'}]}
    rejected(ext, 'extra', extra, size=8 * mib + encoded(['extra', extra], compact=True), limit=8 * mib)
    for i in range(8):
        ext.publish(f'cap-{i}', None)
    assert ext.vqro.call('workspace.snapshot', {})['live'] == {}
    print('ok')


if __name__ == '__main__':
    main()
