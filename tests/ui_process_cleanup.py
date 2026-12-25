"""Linux test-only custody and bounded shutdown of explicitly owned UI process groups.

No process-name matching. Callers supply private tmux pane PIDs, or an exact Bun
executable plus private HOME/socket markers. A live birth/group/executable witness
is checked before every real signal. Unknown custody and survivors are failures.
"""
import os
from pathlib import Path
import signal
import time


def process_identity(pid):
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    except FileNotFoundError:
        return None
    return {'pid': pid, 'birth': fields[19], 'state': fields[0], 'group': int(fields[2])}


def process_environment(pid):
    try:
        raw = Path(f'/proc/{pid}/environ').read_bytes()
    except FileNotFoundError:
        return None
    return dict(part.split(b'=', 1) for part in raw.split(b'\0') if b'=' in part)


def live_members(group):
    members = []
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        info = process_identity(int(name))
        if info and info['group'] == group and info['state'] != 'Z':
            try:
                info['exe'] = os.path.realpath(os.readlink(f'/proc/{name}/exe'))
            except FileNotFoundError:
                # exec/environment files can disappear before the live stat row.
                # Missing metadata removes signal authority, never exit evidence.
                info['exe'] = None
            members.append(info)
    return members


def _private_members(members, home):
    owned = []
    for info in members:
        env = process_environment(info['pid'])
        if env is None or info['exe'] is None or b'HOME' not in env:
            raise AssertionError('UI group ownership metadata is unavailable')
        if env.get(b'HOME') != os.fsencode(home):
            raise AssertionError('refusing UI group with a foreign or unverifiable HOME')
        owned.append(info)
    return owned


def capture_ui_groups(pids, env):
    """PIDs come from this fixture's explicitly addressed private tmux socket, never a name scan."""
    home = env.get('HOME')
    if not isinstance(home, str) or not os.path.isabs(home):
        raise AssertionError('UI cleanup requires an absolute private HOME')
    groups = {}
    for pid in pids:
        info = process_identity(int(pid))
        if not info or info['state'] == 'Z':
            continue
        group = info['group']
        if group <= 1 or group == os.getpgrp():
            raise AssertionError('refusing caller or invalid UI process group')
        members = _private_members(live_members(group), home)
        if members:
            groups[group] = {'group': group, 'home': home, 'witnesses': members}
    return list(groups.values())


def capture_bun_groups(bun, env):
    """Standalone smoke: exact resolved executable AND both private fixture markers."""
    executable = os.path.realpath(bun)
    pids = []
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            info = process_identity(pid)
            if not info or info['state'] == 'Z':
                continue
            if os.path.realpath(os.readlink(f'/proc/{pid}/exe')) != executable:
                continue
            values = process_environment(pid)
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            # Global discovery includes other users' processes and exit races.
            # Without the exact executable AND private markers this PID is not
            # ours. Known-owned capture/signaling below stays strict.
            continue
        if values and all(values.get(os.fsencode(key)) == os.fsencode(env[key]) for key in ('HOME', 'VQRO_SOCKET')):
            pids.append(pid)
    return capture_ui_groups(pids, env)


def stop_ui_groups(groups, *, grace=1.0, forced=4.0):
    """TERM -> bounded grace -> KILL -> bounded exit proof; never hide a surviving child."""
    errors = []
    for captured in groups:
        group = captured['group']
        try:
            if group <= 1 or group == os.getpgrp():
                raise AssertionError('refusing caller or invalid UI process group')
            witnesses = list(captured['witnesses'])

            def observe():
                # Only native stat absence/Z proves exit. exe/environ availability
                # is separately required for signaling, never used as a live filter.
                return live_members(group)

            def send(sig, deadline):
                nonlocal witnesses
                while True:
                    current = observe()
                    if not current:
                        return False
                    if not any(any((now['pid'], now['birth'], now['group']) ==
                                       (old['pid'], old['birth'], old['group'])
                                       for old in witnesses) for now in current):
                        raise AssertionError('refusing reused or unwitnessed UI process group')
                    ready = True
                    for now in current:
                        env = process_environment(now['pid'])
                        if env is not None and b'HOME' in env and env[b'HOME'] != os.fsencode(captured['home']):
                            raise AssertionError('refusing UI group with a foreign HOME')
                        if env is None or b'HOME' not in env or now['exe'] is None:
                            ready = False
                    if ready:
                        if not any(any((now['pid'], now['birth'], now['group'], now['exe']) ==
                                           (old['pid'], old['birth'], old['group'], old['exe'])
                                           for old in witnesses) for now in current):
                            raise AssertionError('refusing reused or unwitnessed UI process group')
                        witnesses = current
                        try:
                            os.killpg(group, sig)
                        except ProcessLookupError:
                            return False
                        return True
                    # A dying member can temporarily lose exe/environ before Z.
                    # Wait within this phase's existing budget; never signal an
                    # unknown identity or call a vanished link a successful exit.
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise AssertionError('live UI group ownership metadata stayed unavailable')
                    time.sleep(min(.02, remaining))

            def gone_by(deadline):
                while observe():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    time.sleep(min(.02, remaining))
                return True

            deadline = time.monotonic() + grace
            if send(signal.SIGTERM, deadline) and not gone_by(deadline):
                deadline = time.monotonic() + forced
                send(signal.SIGKILL, deadline)
                if not gone_by(deadline):
                    raise AssertionError('owned UI process group survived bounded SIGKILL wait')
        except BaseException as error:
            errors.append({'group': group, 'error': repr(error)})
    if errors:
        raise AssertionError('owned UI group teardown failed: ' + repr(errors))
