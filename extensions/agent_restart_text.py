"""Shared restart disclosures; presentation never supplies lifecycle authority."""
from vqro_display import label
NOTICE = ('Protected launch-notice links follow only an attested same-session successor; Off and pause still win. '
          'Notice and ordinary inbox outcomes are reported separately. Earlier input is never replayed.')
EXTERNAL_PATH = 'external idle check'
LEGACY_PATH = 'bridge publication wait'
LEGACY_NOTICE = ("This older agent has no native idle guard. Wait until the agent's bridge reports its turn finished "
                 'with nothing queued, or give a separate per-agent human confirmation. This coalesced bridge report '
                 'is not a native event-bound queue or quiescence proof; sends made directly through resource.invoke are not held.')
HUMAN_CONFIRM = 'Restart now (I can see it is idle)'
EXTERNAL_RISK = ('This agent is missing the safe restart check; vqro checks native status after draining local input, '
              'but a message sent to it by some other route at the same moment could be cut off.')
CAPABILITY_REFUSAL = ('This older or custom bridge is missing a native restart guard and a fresh idle check. '
                      'Waiting until idle will not add those capabilities. Nothing restarted.')
FRESH_REFUSAL = ('This agent cannot prove it is idle right now; restart it after it finishes, or stop it yourself.')
CUSTOM_GUARD_NOTE = 'A custom bridge_argv must load the restart guard itself to get the safe path.'


def restart_impact(resources):
    """Observed selection scope, not a promise that native restart checks will admit every target."""
    ids = ', '.join(label(row['id'], 64) for row in sorted(resources, key=lambda row: row['id'])[:8])
    if len(resources) > 8:
        ids += ', …'
    return (f'agents.restart: would request guarded stop/resume for {len(resources)} selected agent(s)'
            + (f' ({ids})' if ids else '') + '; all their panes follow; no earlier input is replayed')


def refusal_text(reason):
    """Plain presentation for known refusals; never echo arbitrary diagnostic prose."""
    if not isinstance(reason, str):
        return None
    reason = reason.lower()
    groups = (
        (('unexpected or missing semantic fields', 'command payload/context', 'accepts only its prepared ticket',
          'accepts only this prepared agent ticket'), "the restart request wasn't understood."),
        (('restart ticket is absent', 'confirmation is stale', 'already used'), 'its restart confirmation expired.'),
        (('configuration or pane changed',), 'its settings or pane changed.'),
        (('native session/account/model or endpoint changed',), 'its conversation or settings changed.'),
        (('workspace owner changed',), 'the workspace owner changed.'),
        (('live owner callback',), 'the restart needs confirmation from the workspace owner.'),
        (('verified admitted pi launcher',), "the restart launcher couldn't be confirmed."),
        (('source principal is not evidenced',), "its work identity couldn't be confirmed."),
        (('source changed from the owner-confirmed',), 'its conversation or settings changed.'),
        (('authenticated workspace owner', 'only the workspace owner'), 'only the workspace owner can confirm it.'),
        (('already restarting',), 'another restart is active.'),
        (('native restart for this runtime', 'notice restart continuity supports pi first'), "this type of agent doesn't support restart."),
        (('reported idle',), "it hasn't been reported idle."),
        (('owned send admission is unconfirmed',), "messages couldn't be held for a safe restart."),
        (('more than 128 agents',), 'too many agents were selected.'),
        (('missing-safe-restart-check risk',), 'the missing safety check needs your confirmation.'),
        (('recorded account binding', 'recorded credential reference'), "its account can't be confirmed."),
        (('recorded pi configuration unavailable',), 'its saved launch setup is missing.'),
        (('fresh work refuses resume, prompt-bearing or unrecognized native argv',),
         'its launcher has a fixed session or unsupported startup arguments.'),
        (('recorded backend cannot spawn',), "its terminal backend can't restart this agent."),
        (('missing a native restart guard', 'missing the safe restart check'), 'its bridge has no safe restart check.'),
        (('cannot prove it is idle', 'busy, queued or native idle is unknown'), "it hasn't confirmed an empty queue."),
        (('exact pi runtime/account/model/session/pane restart evidence',), "its restart information couldn't be verified."),
        (('recorded execution backend changed',), 'its terminal backend changed.'),
        (('no longer observable', 'host ended', 'host unavailable', 'not live'), 'the original agent is no longer connected.'),
        (('did not report back', 'unresolved native', 'outcome is unknown'), 'an earlier send has no confirmed outcome.'),
        (('input is still settling', 'input is still draining'), 'an earlier message is still settling.'),
        (('capacity reached',), 'too many restart requests are already open.'),
        (('native restart admission refused',), 'its safety check refused the restart.'),
        (('restart authorization', 'protected reservation', 'restart notice continuity', 'prior-core restart'),
         "its restart permission couldn't be confirmed."),
        (('current account binding could not be verified',), "its account can't be confirmed."),
        (('model metadata', 'thinking level', 'observed model'), "its current model details aren't available."),
        (('session', 'conversation'), "its conversation couldn't be confirmed."),
        (('pane', 'view binding'), "its original pane couldn't be confirmed."),
        (('cancelled',), 'the restart was cancelled.'),
    )
    return next((text for patterns, text in groups if any(value in reason for value in patterns)), None)


def confirmation_details(rows, items, job):
    """Short safety/placement facts; protocol diagnostics remain in the full report."""
    result = [{'type':'text','text':'No earlier input is resent.'}]
    if any(row.get('state') == 'waiting' for row in rows):
        result += [{'type':'text','text':'Busy agents wait. You can cancel before they stop.'},
                   {'type':'text','text':"Messages sent outside the agent controls aren't held."}]
    else:
        result.append({'type':'text','text':'Nothing can be restarted from this selection.'})
    for row in rows:
        rid, choice = row['resource'], row.get('pane_choice', '')
        if row.get('state') == 'skipped':
            plain = ('Restart is not supported yet for this type of agent.'
                     if 'Native restart for this runtime' in row.get('reason', '') else refusal_text(row.get('reason', '')))
            result.append({'type':'text','text':rid + ': ' + (plain or 'Restart is unavailable.')})
        elif any(value in choice for value in ('not placed', 'not shown', 'placed panes', 'All its panes')):
            result.append({'type':'text','text':choice})  # retain explicit alias/unplaced-pane disclosure
        elif row.get('open_pane'):
            result.append({'type':'text','text':rid + ': reopens its saved pane.'})
        else:
            result.append({'type':'text','text':rid + ': all its panes follow the restarted agent.'})
        if row.get('launcher_notice'):
            result.append({'type':'text','text':'Custom launchers must include their own restart check.'})
        if row.get('path') in (EXTERNAL_PATH, LEGACY_PATH):
            result.append({'type':'text','text':'Missing safe restart check: messages sent another way could be interrupted.'})
            if row['path'] == LEGACY_PATH:
                result.append({'type':'text','text':'Waits for a new idle report or your own idle confirmation.'})
    result.append({'text':'Full diagnostics','command':'agents.restart.report',
                   'args':{'job':job,'details':True}})
    result.extend(row for row in items if row.get('command') == 'agents.restart.cancel')
    return result


def compact_panel(job, items, *, confirmation=False):
    """One headline; unknown-idle confirmation exposes safe Cancel before Restart."""
    rows = job['agents']
    waiting = [row for row in rows if row.get('state') == 'waiting']
    single = rows[0] if len(rows) == 1 else None
    unverified_account = bool(single and single.get('reason_code') == 'account_changed')
    actions = [row for row in items if row.get('command') and row.get('text') != 'Details']
    primary = None
    style = 'dim'
    if confirmation and waiting:
        primary = next((row for row in actions if row.get('command') == 'agents.restart.confirm'), None)
        if single:
            model = single.get('current_model') or {}
            raw_name = model.get('label') or model.get('id')
            name = label(raw_name, 64) if raw_name else None
            suffix = (' with ' + str(name) + ' (' + str(model.get('effort', '')) + ')') if name else ''
            headline = 'Restart ' + single['resource'] + suffix + '?'
            if single.get('path') in (EXTERNAL_PATH, LEGACY_PATH):
                headline = 'Restart ' + single['resource'] + ' without a native idle guard? Concurrent input may be cut off.'
                style = 'warn'
            elif single.get('values_changed'):
                style = 'warn'
            if primary and single.get('restart_account'):
                account = label(single['restart_account']['label'], 64)
                primary = dict(primary, text='Restart with account ' + account)
                headline = 'Restart ' + single['resource'] + ' with account ' + account + suffix + '?'
                style = 'warn'
            elif primary and name and single.get('path') not in (EXTERNAL_PATH, LEGACY_PATH):
                primary = dict(primary, text='Restart with ' + str(name))
        else:
            headline = 'Restart ' + str(len(waiting)) + ' agents?'
            weak = sum(row.get('path') in (EXTERNAL_PATH, LEGACY_PATH) for row in waiting)
            if weak:
                headline += ' Concurrent input may be lost (' + str(weak) + ' without a native guard).'
                style = 'warn'
    elif single:
        rid, state = single['resource'], single.get('state', 'unknown')
        if single.get('remaining_views'):
            headline, style = single['binding_notice'], 'warn'
        elif single.get('reconnection_unconfirmed'):
            headline, style = rid + ' restarted and running; pane reconnection unconfirmed.', 'warn'
        elif single.get('startup_terminal'):
            headline, style = rid + ' restart needs attention.', 'warn'
        elif single.get('finish_host') or single.get('finish_reservation'):
            headline, style = rid + ' restart not finished.', 'warn'
        elif state == 'restarted':
            if single.get('forced_stop'):
                headline, style = rid + ' was stopped forcibly; its saved session was kept.', 'warn'
            else:
                headline, style = rid + ' restarted.', 'ok'
        elif state == 'waiting':
            headline = 'Waiting for ' + rid + ' to become idle.'
            if single.get('human_available'):
                headline, style = "vqro can't confirm " + rid + ' is idle.', 'warn'
            elif single.get('path') == LEGACY_PATH:
                headline, style = rid + ' has no native idle guard; concurrent input may be cut off.', 'warn'
        elif state == 'restarting':
            headline = 'Restarting ' + rid + '.'
        elif state == 'cancelled':
            headline = rid + ' restart cancelled.'
        else:
            reason = single.get('reason', '')
            if unverified_account:
                short = "its account can't be confirmed."
            elif single.get('stopped'):
                short = 'old agent stopped; inspect recovery.'
            elif single.get('stop_requested'):
                short = 'outcome unconfirmed; not retried.'
            else:
                short = refusal_text(reason) or 'check current session details.'
            headline, style = "Can't restart " + rid + ' — ' + short, 'warn'
            plain = reason.removeprefix('Not restarted: ')
            known = (rid + ' is busy; nothing stopped.',
                     'vqro could not confirm ' + rid + ' stopped; nothing started. Check it before trying again.',
                     'vqro lost track of ' + rid + ' after your confirmation; nothing stopped. Confirm again.')
            headline = next((text for text in known if plain.startswith(text)), headline)
            if primary is None and state == 'skipped' and not unverified_account:
                primary = {'text': 'Open agent', 'command': 'agents.show', 'args': {'resource': rid}}
    else:
        restarted = sum(row.get('state') == 'restarted' for row in rows)
        headline = str(restarted) + ' restarted; ' + str(len(waiting)) + ' waiting.'
        if any(row.get('state') in ('skipped', 'failed') for row in rows):
            headline += ' Some need attention.'
            style = 'warn'
    if primary is None and not unverified_account:
        priority = ('agents.restart.finish', 'agents.show', 'agents.restart.confirm_idle',
                    'agents.restart.move_inbox', 'agents.restart.cancel')
        primary = next((row for command in priority for row in actions if row.get('command') == command), None)
    secondary = None
    if not confirmation:
        cancel = next((row for row in actions if row.get('command') == 'agents.restart.cancel'), None)
        human = next((row for row in actions if row.get('command') == 'agents.restart.confirm_idle'
                      and cancel and row.get('args', {}).get('resource') == cancel.get('args', {}).get('resource')), None)
        if cancel and human:
            primary, secondary = cancel, human
    if confirmation:
        cancel = next((row for row in actions if row.get('command') == 'agents.restart.cancel'), None)
        if cancel:
            secondary = primary if primary and primary.get('command') != 'agents.restart.cancel' else None
            primary = dict(cancel, id='agents-restart-cancel')
    details = []
    if unverified_account:
        launch = single.get('launch_account_name')
        original = 'the account it was started with' + (' (' + label(launch, 64) + ')' if launch else '')
        details.append({'type': 'text', 'text': 'You can keep using this agent. To restart it, switch the agent back to '
                        + original + ', then choose Restart again. Restart will still check the account; '
                        + "if it can't be confirmed, nothing will be stopped."})
    for row in confirmation_details(rows, items, job.get('job')) if confirmation else items:
        if unverified_account and row.get('command') != 'agents.restart.report' and row.get('command'):
            continue
        if any(action and row.get('command') == action.get('command') and row.get('args') == action.get('args')
               for action in (primary, secondary)):
            continue
        if row.get('text') == 'Details':
            row = dict(row, text='Full diagnostics')
        details.append(row)
    if (not confirmation and single and not single.get('reconnection_unconfirmed') and not single.get('startup_terminal')
            and not (single.get('resumed') and single.get('bound'))
            and (single.get('finish_host') or single.get('finish_reservation') or
                 single.get('state') in ('failed', 'skipped') and (single.get('stopped') or single.get('stop_requested')))):
        # A lost reply cannot establish that the old process exited or a replacement is running.
        stopped = single.get('stopped') is True
        headline = ('Pane reconnection unconfirmed' if single.get('resumed') else
                    'Restart unfinished — stopped' if stopped else 'Restart not confirmed')
        unknown_stop = ('vqro could not confirm ' + single['resource']
                        + ' stopped; nothing started. Check it before trying again.')
        if not stopped and not single.get('resumed') and single.get('reason', '').startswith(unknown_stop):
            headline = unknown_stop
        plain_details = [
            {'type': 'text', 'style': 'dim', 'text': 'Old agent: stopped.' if stopped else 'Old agent: stop not confirmed.'},
            {'type': 'text', 'style': 'dim', 'text': 'Replacement: running.' if single.get('resumed') else 'Replacement: not confirmed.'},
            {'type': 'text', 'style': 'dim', 'text': 'Original pane: reconnected.' if single.get('bound') else 'Original pane: reconnection not confirmed.'}]
        if single.get('finish_host'):
            plain_details.append({'type': 'text', 'style': 'dim', 'wrap': True,
                                  'text': 'Finish checks the existing launch; it does not start another copy.'})
        controls = [row for row in details if row.get('command')]
        if not any(row.get('command') == 'agents.restart.report' for row in controls):
            controls.append({'text': 'Full diagnostics', 'command': 'agents.restart.report',
                             'args': {'job': job.get('job'), 'details': True}})
        item = {'id': 'agents:' + single['resource'] + ':restart', 'type': 'text', 'focusable': True, 'display_hint': 'status',
                'text': headline, 'short': 'Pane unconfirmed' if single.get('resumed') else
                                         'Restart stopped' if stopped else 'Restart unconf.',
                'style': 'error' if stopped and not single.get('resumed') else 'warn',
                'expanded': False, 'children': plain_details + controls}
        if primary:
            action = dict(primary, label=primary['text'], style='control')
            item.update(command=action['command'], args=action.get('args', {}), actions=[action])
            item['children'].append({'type': 'chips', 'chips': [dict(action)]})
        return {'title': 'Restart', 'items': [item]}
    if confirmation and job.get('impact'):
        headline = job['impact'] + '. ' + headline
    result = [{'type': 'text', 'style': style, 'text': headline}]
    if confirmation and single and single.get('state') == 'waiting' and single.get('account_choices'):
        result.append({'type':'select','text':'Account (same current model/provider)',
            'value':(single.get('restart_account') or {}).get('id','_current'),
            'options':[{'label':'Keep current account','value':'_current'}, *single['account_choices']],
            'command':'agents.restart.account','args':{'job':job['job'],'_account_revision':single['account_revision']}})
    if primary:
        result.append(primary)
    if secondary:
        result.append(secondary)
    result.append({'id': 'restart-details-' + str(job.get('job', 'current')), 'text': 'Details',
                   'expanded': False, 'children': details})
    return {'title': 'Restart', 'items': result}
