"""Plain presentation alongside exact diagnostics; never delivery policy or authority.

The dictionaries returned here are extension-local, not protocol fields. Callers put
technical rows behind a collapsed disclosure, and keep the original result for scripts.
"""
import time

from vqro_display import label, plain

MODE_NAMES = {'start': 'Prompt', 'boundary': 'Steer', 'settle': 'Queue',
              'admit': 'Admit', 'preempt': 'Interrupt and send'}
COMMAND_HELP = 'Use /command-name to run an agent command when it is ready, with Auto or Prompt selected.'
RECEIPT_TEXT = {'admitted': 'admitted; where it landed is unknown', 'queued': 'held by the runtime',
                'inserted': 'in the conversation', 'handled': 'handled without a model turn'}
AUTO_DESCRIPTION = ('Auto: Prompt when ready, otherwise Queue if available. '
                    'If neither can be used, keep it here for your choice.')
AUTO_TECHNICAL = ('Auto: start when idle; Queue after work when busy. Without native Queue, hold locally and choose inline. '
                  'Steer sends new input; it cannot move a queued message.')
QUEUE_PREVIEW_PREFIX = 'Queue · '
QUEUED_SETTLE_TECHNICAL = ('Queued in the agent for after its current work. '
                           'This row cannot move it to Steer or send it again.')


def status_icon(name):
    """Named icon declaration, never literal semantic-name text (core-protocol icons).

    New-state fallbacks are the approved relay172 dry-render glyphs; existing
    blocked/working/done/error fallbacks match icons/main.py's unicode set.
    """
    glyphs = {'sending': '◷', 'queued': '⋯', 'unconfirmed': '◌', 'paused': '‖',
              'blocked': '⚠', 'working': '◐', 'done': '✓', 'error': '✗'}
    return {'name': name, 'text': glyphs[name]}


def text_row(text):
    return {'type': 'text', 'style': 'dim', 'wrap': True, 'text': text}


def auto_words():
    return {'summary': AUTO_DESCRIPTION + ' Steer sends new guidance; it cannot move a queued message.',
            'technical': [text_row(AUTO_TECHNICAL)]}


def queue_mode_words(mode, descriptor):
    legacy = 'Queue (when work finishes)' if mode == 'settle' else MODE_NAMES.get(mode, str(mode))
    return {'summary': 'Send option: ' + delivery_label(mode, descriptor),
            'technical': [text_row('Send option: ' + label(legacy, 128)),
                          *delivery_words(mode, descriptor)['technical']]}


def delivery_label(mode, descriptor):
    """Short choice labels also fit on the composer's selected-value control line."""
    if mode == 'boundary':
        return 'Steer (after tool calls)' if descriptor.get('point') == 'after_tool_calls' else 'Steer (timing unknown)'
    if mode == 'settle':
        return {'settled': 'Queue (when work finishes)', 'would_stop': 'Queue (before it stops)'}.get(
            descriptor.get('point'), 'Queue (timing unknown)')
    return {'start': 'Prompt', 'admit': 'Let agent choose', 'preempt': 'Stop and send'}.get(mode, 'Timing unknown')


def delivery_option(mode, descriptor):
    """Concise picker copy only; exact policy stays in delivery_words/Technical details."""
    descriptor = descriptor if isinstance(descriptor, dict) else {}
    name = {'auto': 'Auto', 'boundary': 'Steer', 'settle': 'Queue',
            'start': 'Prompt', 'admit': 'Let agent choose', 'preempt': 'Stop and send'}.get(mode, label(str(mode), 40))
    hint = {'auto': 'now, or after current work', 'start': 'starts new work when ready',
            'admit': 'agent decides when to read', 'preempt': 'stops current work first'}.get(mode, 'timing not reported')
    if mode == 'boundary' and descriptor.get('point') == 'after_tool_calls':
        hint = 'after current tool calls'
    elif mode == 'settle':
        point = descriptor.get('point')
        hint = ("when it's about to stop" if point == 'would_stop' else
                'after current work finishes' if point == 'settled' else 'timing not reported')
    if mode == 'start' and descriptor.get('busy') == 'reject':
        hint = 'only if idle now'
    elif mode in ('boundary', 'settle'):
        if descriptor.get('idle') == 'reject':
            hint = 'not sent if idle'
        elif descriptor.get('idle') == 'park':
            hint = 'if idle, waits for work'
    return {'label': name, 'value': mode, 'hint': hint}


def delivery_words(mode, descriptor):
    """Explain only declared boundaries; unfamiliar declarations keep their exact diagnostics."""
    name = MODE_NAMES.get(mode, label(str(mode), 40))
    value = lambda key: label(str(descriptor[key]), 40) if descriptor.get(key) is not None else 'unknown'
    technical = f'{name} ({label(str(mode), 40)}) · trigger={value("point")} · idle={value("idle")}'
    if descriptor.get('busy') is not None:
        technical += ' · busy=' + value('busy')
    if mode == 'start':
        summary = 'Prompt: starts new work when ready.'
        if descriptor.get('busy') == 'reject':
            summary += ' This will not wait if the agent is working or readiness is unknown.'
    elif mode in ('boundary', 'settle'):
        point = descriptor.get('point')
        if mode == 'boundary' and point == 'after_tool_calls':
            summary = 'Steer: joins the current work after tool calls finish.'
        elif mode == 'settle' and point == 'would_stop':
            summary = 'Queue: waits until the agent is about to finish its current work.'
        elif mode == 'settle' and point == 'settled':
            summary = 'Queue: waits until the current work finishes.'
        else:
            summary = name + ': the agent has not reported when it will read this.'
        summary += ' ' + {'start': 'Starts new work when ready.',
                          'reject': 'Not sent when the agent is idle.',
                          'park': 'If idle, waits for later work to start.'}.get(
                              descriptor.get('idle'), 'The agent has not reported what happens when idle.')
    elif mode == 'admit':
        summary = 'Let the agent choose when to read this.'
    elif mode == 'preempt':
        summary = 'Stop current work, then send.'
    else:
        summary = 'The agent has not reported when it will read this.'
    return {'summary': summary, 'technical': [text_row(technical)]}


def usage_words(usage, now_ms=None):
    """Age is as of this render, not a timer or an indication of current activity."""
    if not isinstance(usage, dict) or not usage:
        return None
    now = int(time.time() * 1000) if now_ms is None else now_ms
    stamp = usage.get('at_ms')
    observed, summary = 'unknown (age unknown)', 'Usage update time not reported.'
    if type(stamp) is int and 0 <= stamp <= now:
        try:
            absolute = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(stamp / 1000))
            seconds = (now - stamp) // 1000
            observed = f'{absolute} ({seconds}s ago at render)'
            age = ('just now' if seconds < 60 else f'{seconds // 60} min ago' if seconds < 3600 else
                   f'{seconds // 3600} hr ago' if seconds < 86400 else f'{seconds // 86400} days ago')
            summary = f'Usage updated {age}.'
        except (OverflowError, ValueError, OSError):
            pass
    source = usage.get('source')
    if isinstance(source, str) and source:
        # Preserve the old usage_note prefix + explicit marker (label keeps an unmarked tail).
        wire = plain(source).encode()
        source = wire.decode() if len(wire) <= 256 else wire[:253].decode('utf-8', errors='ignore') + '…'
    else:
        source = 'unknown'
    technical = f'Usage last observed {observed} · source {source}; may update after the turn. Usage is not an activity indicator.'
    return {'summary': summary, 'technical': [text_row(technical)]}


def send_words(record, name='The agent'):
    """A known rejection is not uncertainty; native command failure is not proof of no effect."""
    name = label(plain(str(name)), 120)
    stage = record.get('stage')
    error = record.get('error')
    error = plain(error)[:300] if isinstance(error, str) else ''
    kind, outcome = record.get('error_kind'), record.get('error_outcome')
    technical = [text_row(error)] if error else []
    receipt = RECEIPT_TEXT.get(stage)
    if receipt:
        technical.append(text_row(receipt))
    elif record.get('native_outcome') == 'accepted':
        technical.append(text_row('acceptance is not settlement: watch agent status'))
    elif record.get('native_outcome') == 'dispatched':
        technical.append(text_row('no runtime acknowledgement'))
    fields = ('stage', 'native_outcome', 'error_kind', 'error_outcome', 'command', 'command_phase', 'reporting_deadline')
    technical.append(text_row('; '.join(key + '=' + label(str(record[key]), 128)
                                       for key in fields if record.get(key) is not None)))
    command = record.get('command')
    if not command and stage == 'queued' and record.get('mode') == 'settle':
        technical.append(text_row(QUEUED_SETTLE_TECHNICAL))
    if command:
        if stage == 'rejected' and kind == 'starting':
            summary = name + ' was still starting. Nothing was sent. Send again.'
        elif command == 'compact' and stage == 'rejected' and error in ('Already compacted', 'Nothing to compact (session too small)'):
            summary = 'Nothing new to compact.'
        elif stage == 'handled':
            summary = name + (' compacted the conversation.' if command == 'compact' else ' finished the command.')
        elif stage == 'running':
            summary = ('Waiting for ' + name + ' to confirm the result.' if record.get('command_phase') == 'finishing' else
                       name + (' is compacting the conversation.' if command == 'compact' else ' is running the command.'))
        elif stage == 'unknown':
            summary = name + ' has not confirmed the result. It may still be running. Check the conversation; do not resend.'
        elif stage == 'rejected':
            summary = name + ' reported that the command failed. See Details.'
        else:
            summary = 'Waiting for ' + name + ' to start or report the result.'
    elif stage in ('admitted', 'accepted') or (stage in ('unknown', 'rejected') and record.get('native_outcome') in ('accepted', 'observed')):
        summary = 'Accepted by agent; not yet seen in conversation.'
    elif stage == 'unknown':
        summary = 'Delivery could not be confirmed. It may already have arrived.'
    elif stage == 'rejected':
        # Exact diagnostics, not arbitrary substring matches. `busy` alone also covers unknown readiness.
        summary = ({'endpoint is not evidenced idle': name + ' did not confirm it was ready, so it was not sent.',
                    'native configuration change is unresolved': "The agent's settings were still changing, so it was not sent.",
                    'mode not in current capabilities': "The agent's send options changed. Choose again.",
                    'agents.send: delivery modes changed; inspect the current declaration; nothing sent.':
                        "The agent's send options changed. Choose again.",
                    'target session changed; nothing sent': "The agent's session changed, so it was not sent."}.get(error)
                   or 'The agent could not accept this message. See Details.')
    elif stage == 'queued' and record.get('mode') == 'settle':
        summary = name + ' queued it earlier, for after its current work. This row cannot move it to Steer or send it again.'
    else:
        summary = {'queued': name + ' queued it earlier.',
                   'inserted': 'Delivered; waiting for the conversation to show it.',
                   'read': 'Delivered; waiting for the conversation to show it.',
                   'completed': 'Delivered; waiting for the conversation to show it.',
                   'handled': 'Handled as a command.', 'supplied': 'Provided as context.',
                   'choosing': 'Choose a send option.', 'cancelled': 'Cancelled before sending.',
                   'recorded': 'Waiting to send.',
                   'dispatched': 'Sent for delivery; the agent has not confirmed receipt.'}.get(
                       stage, 'Delivery could not be confirmed. It may already have arrived.')
    value = {'summary': summary, 'technical': technical, 'kind': kind, 'outcome': outcome}
    if command == 'compact' and stage == 'unknown' and record.get('command_phase') in (None, 'dispatched'):
        # No version diagnosis: dispatched is local admission, not reported native progress.
        # Keep the uncertain-result / no-resend disclosure in the collapsed technical details.
        technical.append(text_row(summary))
        value['summary'] = "/compact: no progress — don't resend"
        value['guidance'] = 'Check the conversation first; do not send it again.'
        value['notice'] = "Agents started on an older vqro version can't report it; restarting the agent enables it."
    return value
