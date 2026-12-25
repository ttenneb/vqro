"""Linux test-only custody and bounded shutdown of explicitly owned UI process groups.

No process-name matching. Callers supply private tmux pane PIDs, or an exact Bun
executable plus private HOME/socket markers. A live birth/group/executable witness
is checked before every real signal. Unknown custody and survivors are failures.
"""
import os
from pathlib import Path
import signal
import time
import traceback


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
            except (FileNotFoundError, PermissionError) as error:
                # An exiting task can lose metadata access before its native stat row.
                # Inaccessible metadata removes signal authority, never the LIVE observation.
                info['exe'] = None
                if isinstance(error, PermissionError):
                    info['permission_error'] = {'operation': 'readlink exe', 'pid': info['pid'],
                                                'errno': error.errno, 'filename': error.filename, 'error': repr(error)}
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
    """TERM -> grace -> KILL -> native exit proof; return recorded permission/exit notes, never hide survivors."""
    errors, notes = [], []
    for captured in groups:
        group = captured['group']
        denials = {}
        def denied(operation, pid, error, sig=None):
            key = (operation, pid, sig, error.get('error'))
            row = denials.setdefault(key, {'operation': operation, 'pid': pid, 'signal': sig,
                                          **error, 'observations': 0})
            row['observations'] += 1
        try:
            if group <= 1 or group == os.getpgrp():
                raise AssertionError('refusing caller or invalid UI process group')
            witnesses = list(captured['witnesses'])
            known = {(p['pid'], p['birth']): p for p in witnesses}

            def observe():
                # Only native stat absence/Z proves exit. exe/environ availability
                # is separately required for signaling, never used as a live filter.
                current = live_members(group)
                for member in current:
                    if error := member.get('permission_error'):
                        denied(error['operation'], member['pid'], error)
                return current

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
                        try:
                            env = process_environment(now['pid'])
                        except PermissionError as error:
                            denied('read environ', now['pid'], {'errno': error.errno, 'filename': error.filename, 'error': repr(error)})
                            env = None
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
                        known.update(((p['pid'], p['birth']), p) for p in current)
                        try:
                            os.killpg(group, sig)
                        except ProcessLookupError:
                            return False
                        except PermissionError as error:
                            denied('killpg', None, {'errno': error.errno, 'filename': error.filename, 'error': repr(error)}, int(sig))
                            # A denied signal is not replayed. Prove exit within this phase's original budget.
                            if gone_by(deadline):
                                return False
                            raise AssertionError('native UI group exit not proven after denied signal: ' + repr(error)) from error
                        return True
                    # A dying member can temporarily lose exe/environ before Z.
                    # Wait within this phase's existing budget; never signal an
                    # unknown identity or call a vanished link a successful exit.
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise AssertionError('live UI group ownership metadata stayed unavailable: ' + repr(list(denials.values())))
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
            if denials:
                if observe():
                    raise AssertionError('permission race did not establish native UI group exit')
                for old in known.values():
                    now = process_identity(old['pid'])
                    if now and now['birth'] == old['birth'] and now['state'] != 'Z':
                        raise AssertionError('owned UI witness still alive after permission denial: ' + repr(now))
                notes.append({'group': group, 'outcome': 'native exit proven after permission denial',
                              'permission_denials': list(denials.values())})
        except BaseException as error:
            errors.append({'group': group, 'error': repr(error), 'errno': getattr(error, 'errno', None),
                           'filename': getattr(error, 'filename', None), 'permission_denials': list(denials.values()),
                           'traceback': traceback.format_exc()})
    if errors:
        raise AssertionError('owned UI group teardown failed: ' + repr(errors))
    return notes
