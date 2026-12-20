"""Fact-based setup/teardown barriers shared by private e2e harnesses."""
import json
import os
import subprocess
import time


def initial_layout(call, wait):
    """Observe registration, invoke once, then observe the referenced terminal view."""
    reply = None
    snapshot = None
    try:
        if not wait(lambda: any(c.get('name') == 'tabs.open' and c.get('available')
                                for c in call('command.list').get('commands', []))):
            raise TimeoutError('tabs.open unavailable')
        reply = call('command.invoke', {'name': 'tabs.open'})
        # The CLI wrapper returns error for nonzero exit, including RPC errors.
        if 'error' in reply:
            raise RuntimeError('tabs.open rejected or indeterminate')
        expected_view = reply.get('client', {}).get('focus', {}).get('view')
        if not expected_view:
            raise RuntimeError('tabs.open reply missing focus view identity')

        def published():
            nonlocal snapshot
            snapshot = call('workspace.snapshot')
            entries = snapshot.get('entries', {})
            active = entries.get('workspace/active', {}).get('value', {}).get('layout')
            layout = entries.get('layout/' + active, {}).get('value') if active else None

            def terminal(node):
                if isinstance(node, dict):
                    view = entries.get('view/' + str(node.get('view')), {}).get('value', {})
                    if node.get('view') == expected_view and view.get('kind') == 'terminal':
                        return True
                    return any(terminal(v) for v in node.values())
                return isinstance(node, list) and any(terminal(v) for v in node)
            return layout and terminal(layout)

        if not wait(published):
            raise TimeoutError('active layout/terminal view not published')
        return reply
    except Exception as error:
        if snapshot is None:
            snapshot = call('workspace.snapshot')
        raise RuntimeError(f'initial layout: {error}; command_reply={reply!r}; snapshot={snapshot!r}') from error


def held_status_mark(state, inactive, emit, read_status, visible, wait, timeout=10):
    """Release one fixture state only after the inactive-tab publication, then observe native state and frame.

    All three barriers share the caller's existing state budget; no extra grace period or repeated emit.
    """
    deadline = time.monotonic() + timeout
    remaining = lambda: max(0, deadline - time.monotonic())
    report = {'ok': False, 'barrier': 'inactive tab', 'status': None}
    if not wait(inactive, remaining()):
        return report
    emit()
    report['barrier'] = 'native status'

    def published():
        report['status'] = read_status()
        return report['status'].get('state')

    if not wait(lambda: published() == state, remaining()):
        return report
    report['barrier'] = 'warning/finish frame'
    report['ok'] = bool(wait(visible, remaining()))
    return report


def identity(pid):
    """Linux birth identity; zombies no longer execute and are waiting to be reaped."""
    try:
        with open(f'/proc/{pid}/stat') as f:
            fields = f.read().rsplit(')', 1)[1].split()
        if fields[0] == 'Z':
            return None
        return fields[19]
    except (OSError, IndexError):
        return None


def owned_processes(root):
    found = {}
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        try:
            with open(f'/proc/{pid}/environ', 'rb') as f:
                if os.fsencode(root) not in f.read():
                    continue
            birth = identity(pid)
            with open(f'/proc/{pid}/cmdline', 'rb') as f:
                argv = f.read().split(b'\0')
            program = argv[0].rsplit(b'/', 1)[-1]
            kind = ('tmux-control-client' if b'-C' in argv else 'tmux-server') if program.startswith(b'tmux') else 'pane-or-owned-process'
            if birth is not None:
                found[pid] = {'start': birth, 'kind': kind, 'argv': b' '.join(argv).decode(errors='replace')}
        except OSError:
            pass
    return found


def native_stop(root, commands, budget, recorded=None, command_timeout=10):
    """Issue each native stop once; retain status and observe birth identities, not a grace sleep."""
    recorded = dict(recorded or {})
    recorded.update(owned_processes(root))
    statuses = []
    for argv, env in commands:
        try:
            result = subprocess.run(argv, env=env, capture_output=True, text=True,
                                    timeout=command_timeout)
            statuses.append({'argv': argv, 'returncode': result.returncode,
                             'stdout': result.stdout, 'stderr': result.stderr})
        except subprocess.TimeoutExpired as error:
            statuses.append({'argv': argv, 'returncode': None, 'timeout': True,
                             'stdout': repr(error.stdout), 'stderr': repr(error.stderr)})
    # Keep the existing survivor-observation budget AFTER native stop returns.
    end = time.monotonic() + budget
    while True:
        # Include late children as facts, without repeating a stop to turn failure green.
        recorded.update(owned_processes(root))
        left = {pid: row for pid, row in recorded.items() if identity(pid) == row['start']}
        if not left or time.monotonic() >= end:
            break
        time.sleep(min(.05, max(0, end - time.monotonic())))
    report = {'recorded': recorded, 'survivors': left, 'stop': statuses}
    print('NATIVE STOP ' + json.dumps(report, sort_keys=True), flush=True)
    return report
