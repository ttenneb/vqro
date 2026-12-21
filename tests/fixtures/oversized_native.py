"""Offline Pi reproduction: bounded messages, oversized aggregate agent_end.

Based on the reported reproduction; replies and settlement are event barriers,
not sleeps. Additional commands cover other native frame shapes without Pi/auth.
"""
import json
import sys


def emit(record):
    print(json.dumps(record), flush=True)


if '--version' in sys.argv:
    print('offline-oversized-fixture')
    sys.exit(0)

for line in sys.stdin:
    command = json.loads(line)
    if '--trace-file' in sys.argv:
        with open(sys.argv[sys.argv.index('--trace-file') + 1], 'a', encoding='utf-8') as trace:
            trace.write(json.dumps({'type': command.get('type'), 'id': command.get('id')}) + '\n')
    kind = command['type']
    data = {}
    if kind == 'get_state':
        data = {'sessionId': 'offline-fixture', 'isStreaming': False, 'isCompacting': False}
    elif kind == 'get_commands':
        emit({'type': 'agent_start'})
        messages = []
        for index in range(3):
            message = {'role': 'assistant', 'content': [{'type': 'text', 'text': 'x' * 400000}], 'stopReason': 'stop'}
            messages.append(message)
            emit({'type': 'message_end', 'message': message})
        emit({'type': 'agent_end', 'messages': messages, 'willRetry': False})
        if '--repeat-tool-message' in sys.argv:
            emit({'type': 'tool_execution_start', 'toolCallId': 'repeated-tool', 'toolName': 'read', 'args': {}})
            emit({'type': 'tool_execution_end', 'toolCallId': 'repeated-tool', 'toolName': 'read', 'isError': False,
                  'result': {'content': [{'type': 'text', 'text': 'Already complete output'}]}})
            emit({'type': 'message_end', 'message': {'role': 'toolResult', 'toolCallId': 'repeated-tool', 'toolName': 'read',
                  'content': [{'type': 'text', 'text': 'repeated-' * 200000}], 'isError': False}})
        emit({'type': 'agent_settled', 'aborted': False})
        data = {'commands': []}
    elif kind == 'prompt' and command.get('message') == 'oversized-ack':
        data = {'text': 'x' * 5000000}
    elif kind == 'boundary':
        record = {'type': 'boundary_event', 'text': ''}
        record['text'] = 'x' * (command['bytes'] - len(json.dumps(record).encode()) - 1)
        emit(record)
    elif kind.startswith('oversized_'):
        frame = kind.removeprefix('oversized_')
        if frame == 'message_end':
            emit({'type': frame, 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'x' * 5000000}], 'stopReason': 'stop'}})
        elif frame == 'tool_message':
            emit({'type': 'message_end', 'message': {'role': 'toolResult', 'toolCallId': 'fixture-tool',
                  'content': [{'type': 'text', 'text': 'x' * 5000000}]}})
        elif frame == 'tool_execution_end':
            emit({'type': frame, 'toolCallId': 'fixture-tool', 'toolName': 'read', 'isError': False,
                  'result': {'content': [{'type': 'text', 'text': 'x' * 5000000}]}})
        elif frame == 'unclassified_response':
            # The type is after an unretainable value: do not guess which reply id was lost.
            emit({'data': {'text': 'x' * 5000000}, 'type': 'response', 'id': command['id'],
                  'command': kind, 'success': True})
        elif frame == 'response':
            data = {'text': 'x' * 5000000}
        else:
            emit({'type': frame, 'text': 'x' * 5000000})
    if kind == 'get_commands' and '--exit-after-inventory' in sys.argv:
        # EOF while this metadata request is outstanding is the exit barrier. An ACK
        # followed by immediate exit races the bridge's optional follow-up writes.
        sys.exit(0)
    emit({'type': 'response', 'id': command['id'], 'command': kind, 'success': True, 'data': data})
