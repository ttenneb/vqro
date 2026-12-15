#!/usr/bin/env python3
"""tier1 wrapper: the first program in a tier-1 agent's terminal (see tier1.py).

It learns the terminal's own resource id, which a launcher can only know after the spawn, then execs the runtime
with `VQRO_AGENT` set:
1. find this terminal: the resource named `<runtime>-<VQRO_TIER1_LAUNCH>` (the launcher chose that name);
2. wait for `doc/agents/terminals/<rN>` carrying this launch nonce, and for the plugin's receive grant
   (restore only: the declaration suffices for native observations; inbox authority remains default-denied);
3. exec the runtime argv given after `--`.

Everything is bounded (10 s). On any problem the runtime still starts, without `VQRO_AGENT`, so its plugin stays
inert, and one line says why: the human is never blocked. Stdlib only; no state is kept.
Identity-only restore instead verifies the installed global observer and purpose-separated pane binding,
never sets VQRO_AGENT or full-plugin credentials, and refuses native exec on missing proof.
"""
import json
import os
import hashlib
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vqro_transport import connect_endpoint

DEADLINE_S = 10


class Core:
    def __init__(self, path, *, observation_context=None):
        self.sock = connect_endpoint(path, timeout=3)
        self.file = self.sock.makefile("rw", encoding="utf-8")
        self.next = 0
        principal = os.environ.get("VQRO_PRINCIPAL")
        hello = ({'client': 'vqro-identity-run', 'observation_context': observation_context}
                 if observation_context else {"client": "vqro-tier1-run",
                    **({"identity": {"kind": "principal", "principal": principal}} if principal else {})})
        self.hello = self.call("hello", hello)

    def call(self, method, params):
        self.next += 1
        self.file.write(json.dumps({"jsonrpc": "2.0", "id": self.next, "method": method, "params": params}) + "\n")
        self.file.flush()
        while True:
            line = self.file.readline()
            if not line:
                raise OSError("core closed the connection")
            row = json.loads(line)
            if row.get("id") == self.next:
                if "error" in row:
                    raise OSError(row["error"].get("message", "error"))
                return row.get("result")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def resolve(core, nonce, *, require_grant=True):
    """Resolve this new terminal's nonce; restore can report natively without inbox authority."""
    rid = None
    end = time.monotonic() + DEADLINE_S
    while time.monotonic() < end:
        if rid is None:
            rows = core.call("resource.list", {}).get("resources", [])
            rid = next((r["id"] for r in rows if isinstance(r.get("name"), str) and r["name"].endswith("-" + nonce)), None)
        if rid is not None:
            declared = core.call("workspace.get", {"key": "doc/agents/terminals/" + rid})
            granted = not require_grant or core.call("workspace.get", {"key": "doc/agents/grants/tier1-" + rid})
            if declared and (declared.get("value") or {}).get("launch") == nonce and granted:
                return rid
        time.sleep(0.1)
    return None


def verify_bundle(manifest, expected, nonce, *, native_command=None, native_env=None, identity_lane=None, native_cwd=None):
    """Restore entry: NEVER admits a v3 fresh installed launch."""
    return _verify_bundle(manifest, expected, nonce, native_command=native_command, native_env=native_env,
                          identity_lane=identity_lane, native_cwd=native_cwd, purpose='restore')


def verify_installed_launch(manifest, expected, nonce, *, native_command=None, native_env=None, native_cwd=None):
    """Fresh launch entry: NEVER admits v1/v2 restore artifacts."""
    return _verify_bundle(manifest, expected, nonce, native_command=native_command, native_env=native_env,
                          identity_lane=False, native_cwd=native_cwd, purpose='installed-launch')


def _verify_bundle(manifest, expected, nonce, *, native_command, native_env, identity_lane, native_cwd, purpose):
    """Backend-context reads, not an inference that a D23 nonce attests a whole tree."""
    if not isinstance(expected, str) or len(expected) != 64 or any(c not in '0123456789abcdef' for c in expected):
        raise ValueError('missing bundle digest')
    if not isinstance(nonce, str) or not nonce:
        raise ValueError('missing launch nonce')
    source = Path(manifest)
    if source.is_symlink() or source.resolve(strict=True) != source:
        raise ValueError('manifest path is not canonical')
    with source.open('rb') as file:
        wire = file.read(256 * 1024 + 1)
    if len(wire) > 256 * 1024 or hashlib.sha256(wire).hexdigest() != expected:
        raise ValueError('manifest differs')
    value = json.loads(wire)
    entries = value.get('files')
    if (type(value.get('v')) is not int or value['v'] not in ((3,) if purpose == 'installed-launch' else (1, 2))
            or (value.get('purpose') != 'installed-launch' if purpose == 'installed-launch' else 'purpose' in value)
            or value.get('nonce') != nonce
            or not isinstance(entries, list) or not 1 <= len(entries) <= 512):
        raise ValueError('invalid bundle manifest')
    root, total, seen = source.parent, 0, set()
    deadline = time.monotonic() + DEADLINE_S
    for entry in entries:
        name, size, digest = entry.get('path'), entry.get('size'), entry.get('sha256')
        relative = PurePosixPath(name) if isinstance(name, str) else None
        if (not relative or relative.is_absolute() or '..' in relative.parts or '\\' in name or name in seen
                or type(size) is not int or size < 0 or not isinstance(digest, str) or len(digest) != 64):
            raise ValueError('invalid artifact descriptor')
        seen.add(name)
        total += size
        if total > 256 * 1024 * 1024:
            raise ValueError('bundle exceeds byte bound')
        target = root.joinpath(*relative.parts)
        if target.is_symlink() or target.resolve(strict=True) != target or not target.is_relative_to(root):
            raise ValueError('artifact path escapes bundle')
        info = target.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != size or (entry.get('executable') and not os.access(target, os.X_OK)):
            raise ValueError('artifact unavailable')
        actual = hashlib.sha256()
        with target.open('rb') as file:
            remaining = size
            while remaining:
                if time.monotonic() >= deadline:
                    raise ValueError('artifact verification deadline')
                chunk = file.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError('artifact truncated')
                actual.update(chunk)
                remaining -= len(chunk)
            if file.read(1):
                raise ValueError('artifact grew')
        if actual.hexdigest() != digest:
            raise ValueError('artifact differs')
    if value['v'] in (2, 3):
        required = {'tier1_run.py', 'vqro_transport.py', 'vqro_plugin.py', 'vqro_plugin_plan.py',
                    'native_executable_identity.py', 'tier1_assets.py', 'plugin_installed_backend.py',
                    'agent_integrations_files.py', 'identity_saved_file.py', 'identity_restore_runtime.py'}
        if value['v'] == 3:
            required = (required - {'identity_saved_file.py', 'identity_restore_runtime.py'}) | {'plugin_testing_context.py', 'plugin_launch_selection.py'}
        if not required <= seen:
            raise ValueError('package guard closure is incomplete')
        verify_native_guard(value, native_command, native_env, identity_lane, launch=value['v'] == 3)
        package = value.get('installed_package')
        if (not isinstance(package, dict) or package.get('binding') != value['plugin_binding']
                or package.get('executable_prefix') != value['native_guard']['prefix']):
            raise ValueError('package snapshot/binding is missing or changed')
        if value['v'] == 2:
            from identity_saved_file import resume
            resume(value.get('native_saved_file'), package, value.get('native_resume'),
                   native_command, native_env, native_cwd)
        else:
            if any(key in value for key in ('native_saved_file', 'native_resume')):
                raise ValueError('fresh installed launch cannot carry restore proof')
            features = value.get('client_features')
            if (not isinstance(features, dict) or set(features) != {'testing', 'accounts', 'inbox'}
                    or any(type(flag) is not bool for flag in features.values()) or 'testing_context' not in value):
                raise ValueError('installed client feature cut missing')
            if not features['testing'] and value['testing_context'] is not None:
                raise ValueError('inactive testing cannot carry a backend context')
            from plugin_launch_selection import fresh_argv
            sealed_argv = value.get('native_argv')
            if not fresh_argv(package.get('runtime'), sealed_argv):
                raise ValueError('fresh installed native argv is unavailable or overrides session/loading/mode')
            if sealed_argv[:len(value['native_guard']['prefix'])] != value['native_guard']['prefix']:
                raise ValueError('sealed native argv differs from approved prefix')
            if native_command is not None and native_command != sealed_argv:
                raise ValueError('native argv differs from sealed fresh launch')
            if native_command is not None:
                config_env = {'pi': 'PI_CODING_AGENT_DIR', 'pi1': 'PI_CODING_AGENT_DIR', 'claude': 'CLAUDE_CONFIG_DIR'}[package['runtime']]
                if not isinstance(native_env, dict) or native_env.get(config_env) != package.get('config_dir'):
                    raise ValueError('native config root differs from installed package')
            if native_command is not None and features['testing']:
                from plugin_testing_context import verify as verify_testing
                verify_testing(value['testing_context'], source.parents[3], native_env)
        if native_command is not None:
            from plugin_installed_backend import verify
            verify(package, source.parents[3])
    elif any(key in value for key in ('plugin_contract', 'plugin_binding', 'native_guard', 'integration',
                                      'installed_package', 'native_saved_file', 'native_resume')):
        raise ValueError('package-origin artifacts cannot downgrade to legacy')
    result = {'v': 1, 'launch': nonce, 'bundle_sha256': expected}
    if value['v'] in (2, 3):
        result['package_verified'] = native_command is not None
    if value['v'] == 3:
        result['client_features'] = value['client_features']
    return result


def verify_native_guard(manifest, command=None, env=None, identity_lane=None, *, launch=False):
    """Mandatory sealed v2 binding/guard; runtime env/caller omission cannot choose legacy.

    The producer stages this inside the hashed manifest, not an optional marker. Frontend
    verification validates the descriptor only; the backend passes its actual command/env
    and checks its real files before any native execution. No CLI probe is performed.
    """
    from vqro_plugin import parse_binding, PACKAGES
    from native_executable_identity import validate, verify
    if (manifest.get('plugin_contract') != 1 or type(manifest.get('plugin_contract')) is not int
            or manifest.get('integration') != ('vqro-plugin' if launch else 'identity-only')):
        raise ValueError('missing purpose-specific package envelope')
    if launch and (manifest.get('v') != 3 or manifest.get('purpose') != 'installed-launch' or identity_lane is True):
        raise ValueError('installed launch purpose mismatch')
    if not launch and command is not None and identity_lane is not True:
        raise ValueError('identity-only bundle cannot enter the full principal lane')
    binding = parse_binding(manifest.get('plugin_binding'))
    guard = manifest.get('native_guard')
    if (binding['kind'] != 'package' or binding.get('selection') != 'installed'
            or not isinstance(guard, dict) or set(guard) != {'runtime', 'prefix', 'executable_identity'}
            or not isinstance(guard.get('runtime'), str) or guard['runtime'] not in PACKAGES
            or PACKAGES[guard['runtime']][1] != binding['package_id']):
        raise ValueError('invalid package native guard')
    prefix, images = guard['prefix'], guard['executable_identity']
    validate(prefix, images)
    if command is not None:
        if not isinstance(command, list) or command[:len(prefix)] != list(prefix):
            raise ValueError('native command differs from the sealed prefix')
        verify(prefix, images, env=env)


def verify_installed_asset(raw):
    """An actual backend read, not an inference that D23 covers the native config root."""
    if not isinstance(raw, str) or len(raw.encode()) > 8192:
        raise ValueError('installed observer descriptor unavailable')
    value = json.loads(raw)
    if not isinstance(value, dict) or set(value) != {'path', 'sha256', 'size'}:
        raise ValueError('invalid installed observer descriptor')
    path, expected, size = Path(value['path']), value['sha256'], value['size']
    if (not path.is_absolute() or path.name != 'vqro-session.ts' or path.parent.name != 'extensions'
            or type(size) is not int or not 0 < size <= 128 * 1024
            or not isinstance(expected, str) or len(expected) != 64
            or any(char not in '0123456789abcdef' for char in expected)
            or path.is_symlink() or path.resolve(strict=True) != path or not path.is_file()):
        raise ValueError('installed observer path/hash unsupported')
    with path.open('rb') as stream:
        data = stream.read(128 * 1024 + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('installed observer changed or inaccessible in backend context')


def identity_binding(path, proof):
    if not isinstance(proof, str) or not proof or not path:
        raise ValueError('missing explicit observation endpoint/proof')
    core = Core(path, observation_context=proof)
    try:
        hello = core.hello or {}
        binding = hello.get('observation') or {}
        if ('ability/vqro.terminal-observation@1' not in hello.get('provides', [])
                or binding.get('verified') is not True
                or not all(isinstance(binding.get(key), str) and binding[key]
                           for key in ('resource', 'provider', 'terminal_incarnation', 'context_id', 'epoch'))):
            raise ValueError('observation endpoint binding is unverified')
    finally:
        core.close()


def main(argv):
    if "--" not in argv or argv.index("--") == len(argv) - 1:
        print("usage: tier1_run.py -- <runtime argv>", file=sys.stderr)
        return 2
    command = argv[argv.index("--") + 1:]
    env = dict(os.environ)
    env.pop("VQRO_ACCOUNT", None)  # internal nonsecret launch fact is already recorded in the declaration
    env.pop("VQRO_AGENT", None)  # never inherit an old endpoint when a new terminal cannot be resolved
    env.pop('VQRO_TIER1_ARTIFACTS', None)  # only this wrapper's successful reads can produce the report tag
    nonce, path = env.pop("VQRO_TIER1_LAUNCH", None), env.get("VQRO_SOCKET")
    restoring = env.pop('VQRO_TIER1_RESTORE', None) == '1'
    identity = env.pop('VQRO_IDENTITY_RESTORE', None) == '1'
    installed_asset = env.pop('VQRO_IDENTITY_ASSET', None)
    manifest = env.pop('VQRO_TIER1_MANIFEST', None)
    digest = env.pop('VQRO_TIER1_MANIFEST_SHA256', None)
    launch_manifest = env.pop('VQRO_PLUGIN_LAUNCH_MANIFEST', None)
    launch_digest = env.pop('VQRO_PLUGIN_LAUNCH_SHA256', None)
    plain = env.pop('VQRO_PLUGIN_PLAIN', None) == '1'
    launched = None
    if plain and (restoring or identity or manifest is not None or digest is not None
                  or launch_manifest is not None or launch_digest is not None):
        print('tier1: plain launch cannot opt out of sealed verification', file=sys.stderr)
        return 2
    if launch_manifest is not None or launch_digest is not None:
        try:
            if restoring or identity or plain:
                raise ValueError('launch/restore purpose mismatch')
            launched = verify_installed_launch(launch_manifest, launch_digest, nonce,
                native_command=command, native_env=env, native_cwd=os.getcwd())
            if not launched['client_features']['testing']:
                for key in ('VQRO_TESTING_EXTENSIONS_DIR', 'VQRO_TESTING_STATE_DIR', 'VQRO_TESTING_SOCKET'):
                    env.pop(key, None)
        except (OSError, ValueError, TypeError, AttributeError) as error:
            if getattr(error, 'reason', None) == 'testing_helper_set_changed':
                print(f'tier1: {error}; native runtime not started', file=sys.stderr)
            else:
                print('tier1: installed launch backend verification refused; native runtime not started', file=sys.stderr)
            return 2
    if not restoring and not plain and launch_manifest is None:
        try:
            selected = json.loads(env.get('VQRO_PLUGIN_SELECTION', 'null'))
            if isinstance(selected, dict) and selected.get('source') == 'installed':
                raise ValueError('installed source requires its sealed launch guard')
        except (ValueError, TypeError):
            print('tier1: installed launch manifest is missing or invalid; native runtime not started', file=sys.stderr)
            return 2
    if plain:
        for key in ('VQRO_PRINCIPAL', 'VQRO_EXTENSION', 'VQRO_EXTENSION_TOKEN', 'VQRO_HOST_CONTEXT',
                    'VQRO_BRIDGE_TOKEN', 'VQRO_RESUME_TOKEN', 'VQRO_TESTING_EXTENSIONS_DIR',
                    'VQRO_TESTING_STATE_DIR', 'VQRO_TESTING_SOCKET'):
            env.pop(key, None)
    if not restoring and (manifest is not None or digest is not None):
        print('tier1: a staged restore cannot opt into the ordinary launch lane', file=sys.stderr)
        return 2
    if restoring:
        try:
            proof = verify_bundle(manifest, digest, nonce, native_command=command, native_env=env,
                                  identity_lane=identity, native_cwd=os.getcwd())
        except (OSError, ValueError, TypeError, AttributeError) as error:
            if getattr(error, 'reason', None) == 'runtime_changed':
                print('tier1: runtime changed since install, re-verify; native runtime not started', file=sys.stderr)
            else:
                print('tier1: staged artifacts could not be verified; native runtime not started', file=sys.stderr)
            return 2
        env['VQRO_TIER1_ARTIFACTS'] = json.dumps({key: proof[key] for key in ('v', 'launch', 'bundle_sha256')}, separators=(',', ':'))
    if identity:
        try:
            if not restoring or not nonce:
                raise ValueError('identity restore requires its verified bundle')
            if proof.get('package_verified') is not True:
                verify_installed_asset(installed_asset)
            identity_binding(path, env.get('VQRO_OBSERVATION_CONTEXT'))
        except (OSError, ValueError, TypeError, AttributeError):
            print('vqro identity restore: installed observer/backend binding unavailable; native runtime not started', file=sys.stderr)
            return 2
        for key in ('VQRO_PRINCIPAL', 'VQRO_EXTENSION', 'VQRO_EXTENSION_TOKEN', 'VQRO_HOST_CONTEXT',
                    'VQRO_BRIDGE_TOKEN', 'VQRO_RESUME_TOKEN'):
            env.pop(key, None)
    why = None
    if identity or plain:
        pass  # no full Core/principal lane for metadata identity or an explicitly plain launch
    elif not nonce or not path:
        why = "no launch nonce or core endpoint"
    else:
        try:
            core = Core(path)
            try:
                rid = resolve(core, nonce, require_grant=not restoring and (launched is None or launched['client_features']['inbox']))
            finally:
                core.close()
            if rid:
                env["VQRO_AGENT"] = rid
            else:
                why = "this terminal's agent declaration was not recorded within 10 s"
        except (OSError, ValueError) as error:
            why = f"core unavailable ({error})"
    if why:
        if restoring:
            print(f'vqro tier1: restore endpoint not bound; native runtime not started: {why}.', file=sys.stderr, flush=True)
            return 2
        print(f"vqro tier1: starting {command[0]} without its inbox plugin: {why}.", file=sys.stderr, flush=True)
    try:
        # Windows execvpe forwards raw strings to CRT, unlike Popen's argv
        # encoding. Keep the explicit executable and POSIX argv unchanged.
        encoded = [subprocess.list2cmdline([argument]) for argument in command] if os.name == 'nt' else command
        os.execvpe(command[0], encoded, env)
    except OSError as error:
        print(f"vqro tier1: cannot start {command[0]}: {error}", file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
