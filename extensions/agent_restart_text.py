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


def compact_panel(job, items, *, confirmation=False):
    """One visible headline/action; existing controls and evidence stay in Details."""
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
            if primary and name and single.get('path') not in (EXTERNAL_PATH, LEGACY_PATH):
                primary = dict(primary, text='Restart with ' + str(name))
        else:
            headline = 'Restart ' + str(len(waiting)) + ' agents?'
            weak = sum(row.get('path') in (EXTERNAL_PATH, LEGACY_PATH) for row in waiting)
            if weak:
                headline += ' Concurrent input may be lost (' + str(weak) + ' without a native guard).'
                style = 'warn'
    elif single:
        rid, state = single['resource'], single.get('state', 'unknown')
        if single.get('reconnection_unconfirmed'):
            headline, style = rid + ' restarted and running; pane reconnection unconfirmed.', 'warn'
        elif single.get('startup_terminal'):
            headline, style = rid + ' restart needs attention.', 'warn'
        elif single.get('finish_host') or single.get('finish_reservation'):
            headline, style = rid + ' restart not finished.', 'warn'
        elif state == 'restarted':
            headline, style = rid + ' restarted.', 'ok'
        elif state == 'waiting':
            headline = 'Waiting for ' + rid + ' to become idle.'
            if single.get('path') == LEGACY_PATH:
                headline, style = rid + ' has no native idle guard; concurrent input may be cut off.', 'warn'
        elif state == 'restarting':
            headline = 'Restarting ' + rid + '.'
        elif state == 'cancelled' or 'cancelled' in single.get('reason', '').lower():
            headline = rid + ' restart cancelled.'
        else:
            reason = single.get('reason', '')
            if unverified_account:
                short = "its account can't be confirmed."
            elif 'pane' in reason.lower():
                short = 'check the selected pane.'
            elif 'already restarting' in reason.lower():
                short = 'another restart is active.'
            elif single.get('stopped'):
                short = 'old agent stopped; inspect recovery.'
            elif single.get('stop_requested'):
                short = 'outcome unconfirmed; not retried.'
            else:
                short = 'check current session details.'
            headline, style = "Can't restart " + rid + ' — ' + short, 'warn'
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
    details = []
    if unverified_account:
        launch = single.get('launch_account_name')
        original = 'the account it was started with' + (' (' + label(launch, 64) + ')' if launch else '')
        details.append({'type': 'text', 'text': 'You can keep using this agent. To restart it, switch the agent back to '
                        + original + ', then choose Restart again. Restart will still check the account; '
                        + "if it can't be confirmed, nothing will be stopped."})
    for row in items:
        if unverified_account and row.get('command') != 'agents.restart.report' and row.get('command'):
            continue
        if primary and row.get('command') == primary.get('command') and row.get('args') == primary.get('args'):
            continue
        if row.get('text') == 'Details':
            row = dict(row, text='Full diagnostics')
        details.append(row)
    result = [{'type': 'text', 'style': style, 'text': headline}]
    if primary:
        result.append(primary)
    result.append({'id': 'restart-details-' + str(job.get('job', 'current')), 'text': 'Details',
                   'expanded': False, 'children': details})
    return {'title': 'Restart', 'items': result}
