#!/usr/bin/env python3
"""PREPARED ONLY: separately cleared, exact-pin private task interference harness.

No workload runs by default. --template emits missing-budget/approval placeholders.
Execution additionally needs an approved populated fixture, matching binary/source
hashes, numeric budgets and --execute-approved. This is NOT part of standard full.
"""
import argparse
import hashlib
import json
import math
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from tasking_storage import Client, PrivateCore
from operational_oracle import Refusal

BUDGETS = ('task_p95_ms', 'layout_p95_ms', 'interrupt_p95_ms', 'answer_p95_ms', 'snapshot_p95_ms',
           'peak_rss_bytes', 'steady_rss_bytes', 'growth_rss_bytes', 'max_overload',
           'call_max_ms', 'interference_delta_p95_ms')
FROZEN = dict(task_p95_ms=750, layout_p95_ms=250, interrupt_p95_ms=250, answer_p95_ms=250,
              snapshot_p95_ms=1500, peak_rss_bytes=1073741824, steady_rss_bytes=536870912,
              growth_rss_bytes=33554432, max_overload=0, call_max_ms=3000, interference_delta_p95_ms=150)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def template(source):
    return {'version': 0, 'source': source, 'core_sha256': None, 'fixture_sha256': None,
      'approval': {'coordinator': None, 'independent_reviewer': None, 'lead_clearance': None},
      'principal': 'p:private-measurement', 'project': 'measurement',
      'fixture': {'retained_tasks': 1100, 'archive_markers': 512, 'declared_bytes': 16777216,
                  'minimum_serialized_bytes': None, 'task_ids': []},
      'traffic': {'writers': 4, 'writes_per_writer': 40, 'control_ops': 40, 'snapshot_cycles': 5,
                  'interval_ms': 2000, 'snapshot_interval_ms': 16000, 'slow_reader_pause_ms': 1000, 'sample_ms': 100, 'max_run_s': 180},
      'budgets': dict.fromkeys(BUDGETS),
      'coverage': 'task command + layout RPC + fake interrupt/respond RPC + snapshots; NOT native UI frame latency'}


def validate(plan, *, approved):
    if not isinstance(plan, dict) or type(plan.get('version')) is not int or plan.get('version') != 0:
        raise ValueError('Versioned measurement plan required')
    if not isinstance(plan.get('source'), str) or len(plan['source']) != 40:
        raise ValueError('Exact source pin required')
    traffic = plan['traffic']
    caps = {'writers': (1, 8), 'writes_per_writer': (1, 64), 'control_ops': (1, 1000), 'snapshot_cycles': (3, 20),
            'interval_ms': (1, 10000), 'snapshot_interval_ms': (1, 60000), 'slow_reader_pause_ms': (1, 10000), 'sample_ms': (10, 1000), 'max_run_s': (1, 180)}
    for key, (low, high) in caps.items():
        if type(traffic.get(key)) is not int or not low <= traffic[key] <= high:
            raise ValueError('Invalid bounded traffic field: ' + key)
    if traffic['writers'] * traffic['writes_per_writer'] + traffic['writers'] > 512:
        raise ValueError('Keep every observed original-op receipt inside one bounded window')
    minimum_ms = max(traffic['control_ops'] * traffic['interval_ms'],
                     traffic['writes_per_writer'] * traffic['interval_ms'],
                     (traffic['snapshot_cycles'] - 1) * traffic['snapshot_interval_ms'] + traffic['slow_reader_pause_ms'])
    if minimum_ms >= traffic['max_run_s'] * 1000:
        raise ValueError('Predeclared pacing/cycles exceed bounded run duration')
    f = plan['fixture']
    if (f['retained_tasks'], f['archive_markers'], f['declared_bytes']) != (1100, 512, 16777216):
        raise ValueError('Hard-funded 1100/512 declaration required; no silently smaller profile')
    if approved:
        for key in ('coordinator', 'independent_reviewer', 'lead_clearance'):
            if not isinstance(plan['approval'].get(key), str) or not plan['approval'][key].strip():
                raise ValueError('Missing explicit approval: ' + key)
        for key in BUDGETS:
            value = plan['budgets'].get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0 or key not in ('growth_rss_bytes', 'max_overload') and value == 0:
                raise ValueError('Missing/predeclared numeric budget: ' + key)
        for key in ('core_sha256', 'fixture_sha256'):
            if not isinstance(plan.get(key), str) or len(plan[key]) != 64:
                raise ValueError('Missing exact artifact hash: ' + key)
        if type(f.get('minimum_serialized_bytes')) is not int or not 1 <= f['minimum_serialized_bytes'] <= 20 * 1024 * 1024:
            raise ValueError('Declare actual fixture bytes, distinct from 16 MiB reservation')
        if len(f['task_ids']) < traffic['writers'] or len(set(f['task_ids'])) != len(f['task_ids']):
            raise ValueError('Distinct approved mutable task IDs required')
    return plan


def clock_sample():
    try:
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        before = time.monotonic_ns()
        boottime = time.clock_gettime_ns(time.CLOCK_BOOTTIME)  # includes suspend; monotonic excludes it
        realtime = time.time_ns()
        after = time.monotonic_ns()
        return {'boot_id': boot, 'monotonic_before_ns': before, 'monotonic_after_ns': after,
                'boottime_ns': boottime, 'realtime_ns': realtime}
    except (OSError, AttributeError) as error:
        return {'unavailable': type(error).__name__}


def suspend_check(start, end):
    try:
        keys = ('monotonic_before_ns', 'monotonic_after_ns', 'boottime_ns', 'realtime_ns')
        if any(type(row.get(key)) is not int or row[key] < 0 for row in (start, end) for key in keys):
            raise ValueError('clock sample unavailable/invalid')
        if not start.get('boot_id') or start['boot_id'] != end.get('boot_id'):
            raise ValueError('boot identity missing/changed')
        if any(row['monotonic_before_ns'] > row['monotonic_after_ns'] for row in (start, end)):
            raise ValueError('invalid clock bracket')
        if end['monotonic_before_ns'] < start['monotonic_after_ns'] or end['boottime_ns'] < start['boottime_ns']:
            raise ValueError('clock moved backwards')
        # Widest monotonic bracket: scheduling delay cannot become suspend.
        # Realtime is retained, never trusted against NTP adjustments.
        gap = end['boottime_ns'] - start['boottime_ns'] - (end['monotonic_after_ns'] - start['monotonic_before_ns'])
        return {'valid': gap <= 0, 'suspend_ns_lower_bound': max(0, gap),
                'sampling_uncertainty_ns': sum(row['monotonic_after_ns'] - row['monotonic_before_ns'] for row in (start, end)),
                'reason': 'suspend detected' if gap > 0 else 'no suspend beyond recorded sampling uncertainty'}
    except (KeyError, TypeError, ValueError) as error:
        return {'valid': False, 'reason': str(error)}


def finish_clocks(result):
    result['clock_end'] = clock_sample()
    result['suspend_check'] = suspend_check(result['clock_start'], result['clock_end'])
    result['discarded'] = not result['suspend_check']['valid']


def percentile(values):
    if not values:
        raise ValueError('Missing samples are never a pass')
    values = sorted(values)
    return values[max(0, math.ceil(.95 * len(values)) - 1)]


def grade(plan, result):
    validate(plan, approved=True)
    failures = list(result.get('errors', []))
    if result.get('suspend_check', {}).get('valid') is not True:
        failures.append('DISCARD: suspend/boot change or clock evidence unavailable')
    if type(result.get('loaded')) is not bool:
        return failures + ['profile kind missing/invalid']

    def series(value, label, count=None):
        if not isinstance(value, list) or (count is not None and len(value) != count) or (count is None and not value):
            failures.append(label + ' progress/count incomplete')
            return False
        if any(type(item) not in (int, float) or not math.isfinite(item) or item < 0 for item in value):
            failures.append(label + ' measured values invalid')
            return False
        return True

    expected = plan['traffic']
    counts = {key: expected['control_ops'] for key in ('layout', 'interrupt', 'answer')}
    counts.update(snapshot=expected['snapshot_cycles'],
                  task=expected['writers'] * expected['writes_per_writer'] if result['loaded'] else 0)
    latencies = result.get('latencies', {})
    for kind, count in counts.items():
        values = latencies.get(kind, [])
        if series(values, kind, count) and count and percentile(values) > plan['budgets'][kind + '_p95_ms']:
            failures.append(kind + ' p95 budget')
    calls = result.get('all_calls', [])
    if series(calls, 'all RPC calls') and max(calls) > plan['budgets']['call_max_ms']:
        failures.append('per-call maximum budget')
    for kind, count in counts.items():
        if count and isinstance(latencies.get(kind), list) and all(type(x) in (int, float) and math.isfinite(x) for x in latencies[kind]):
            if latencies[kind] and max(latencies[kind]) > plan['budgets']['call_max_ms']:
                failures.append(kind + ' per-call maximum budget')
    operations = result.get('operations', [])
    if (not isinstance(operations, list) or any(not isinstance(op, str) or not op for op in operations) or
            len(operations) != counts['task'] or len(set(operations)) != len(operations)):
        failures.append('task adoption/count incomplete or duplicate')
    samples, high_water, cycles = (result.get(key, []) for key in ('rss', 'high_water', 'cycle_rss'))
    valid = [series(samples, 'RSS'), series(high_water, 'high-water'),
             series(cycles, 'snapshot/slow-reader RSS', expected['snapshot_cycles'])]
    if all(valid):
        # Every recorded owned-memory observation participates, including the
        # cycle samples that can fall between background sampler ticks.
        if max(samples + high_water + cycles) > plan['budgets']['peak_rss_bytes']:
            failures.append('peak RSS budget')
        if samples[-1] > plan['budgets']['steady_rss_bytes']:
            failures.append('steady RSS budget')
        if cycles[-1] - cycles[0] > plan['budgets']['growth_rss_bytes']:
            failures.append('post-cycle memory growth budget')
    overload = result.get('overload')
    if type(overload) is not int or overload < 0 or overload > plan['budgets']['max_overload']:
        failures.append('explicit overload count budget')
    phases = {row.get('phase') for row in result.get('environment', [])}
    if not {'before', 'during', 'after'} <= phases:
        failures.append('environment before/during/after incomplete')
    elapsed = result.get('elapsed_s')
    if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or not 0 <= elapsed <= plan['traffic']['max_run_s']:
        failures.append('hard total profile duration missing/exceeded')
    return failures


def compare(plan, baseline, loaded):
    failures = []
    for kind in ('layout', 'interrupt', 'answer'):
        try:
            before, after = (profile['latencies'][kind] for profile in (baseline, loaded))
            if (not before or not after or any(type(x) not in (int, float) or not math.isfinite(x) or x < 0 for x in before + after)):
                raise ValueError('invalid baseline/load sample')
            if percentile(after) - percentile(before) > plan['budgets']['interference_delta_p95_ms']:
                failures.append(kind + ' loaded-minus-baseline p95 budget')
        except (KeyError, ValueError):
            failures.append(kind + ' comparison missing/invalid')
    return failures


def record_error(result, scope, error):
    result['errors'].append(scope + ': ' + str(error))
    if isinstance(error, Refusal) and isinstance(error.kind, str):
        if error.kind == 'overloaded':
            result['classified_overload'] += 1
    else:
        # Transport/parse/internal failures do not establish an overload count.
        # Retain any classified observations separately, never report zero.
        result['overload_unknown'] = True


def validate_c1(document, file_bytes):
    if (type(document.get('format')) is not int or document.get('format') != 1 or document.get('domain') != 'tasking' or
            document.get('owner') != 'tasking' or document.get('max_bytes') != 16777216):
        raise ValueError('Invalid tasking C1 header')
    revision, entries = document.get('revision'), document.get('entries')
    if type(revision) is not int or not 1 <= revision <= 2**64 - 1 or not isinstance(entries, dict) or len(entries) > 8192:
        raise ValueError('Invalid C1 revision/entries')
    encode = lambda value: json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()
    for key, row in entries.items():
        if (not isinstance(key, str) or not key.startswith('operational/tasking/') or
                len(key.encode()) > 512 or key == 'operational/tasking/' or not isinstance(row, dict) or
                'value' not in row or type(row.get('version')) is not int or not 1 <= row['version'] <= revision):
            raise ValueError('C1 entry version must be positive and no greater than domain revision')
        if len(encode([key, row])) > 256 * 1024 - 4096:
            raise ValueError('C1 record allocation exceeded')
    if len(encode(entries)) + 65536 > document['max_bytes'] or file_bytes > document['max_bytes'] + 65536:
        raise ValueError('C1 complete allocation exceeded')
    # This generator emits no final transaction. Non-null audit records require
    # exact native validation rather than a second Python transaction schema.
    if document.get('last') is not None:
        last = document['last']
        if not isinstance(last, dict) or last.get('id') != revision or len(encode(last)) >= 65536 - 4096:
            raise ValueError('Invalid C1 audit metadata')
    return document


def fixture_check(plan, fixture, repo):
    for item in fixture.rglob('*'):
        if item.is_symlink() or item.is_socket() or item.name in ('auth.json', 'credentials.json'):
            raise ValueError('Private fixture must not follow live links/sockets or copy credentials')
    path = fixture / 'operational/tasking.json'
    if sha(path) != plan['fixture_sha256'] or path.stat().st_size < plan['fixture']['minimum_serialized_bytes']:
        raise ValueError('Fixture hash/actual serialized bytes mismatch; not max-file evidence')
    doc = validate_c1(json.loads(path.read_text()), path.stat().st_size)
    if doc['max_bytes'] != 16777216 or doc['owner'] != 'tasking':
        raise ValueError('Wrong protected declaration')
    rows = {key.removeprefix('operational/tasking/'): row for key, row in doc['entries'].items()}
    sys.path.insert(0, str(repo / 'extensions'))
    from tasking_authority import TaskAuthority, marker
    from tasking_model import Tasks
    TaskAuthority._validate(None, rows)
    Tasks.validate_records(rows)
    full = [row['value'] for key, row in rows.items() if key.startswith('task/') and not marker(row['value'])]
    markers = [row for key, row in rows.items() if key.startswith('task/') and marker(row['value'])]
    if (len(full), len(markers)) != (1100, 512):
        raise ValueError('Fixture occupancy is not hard-funded maximum')
    lookup = {task['id']: task for task in full}
    for identifier in plan['fixture']['task_ids']:
        task = lookup[identifier]
        if task['owner'] != plan['principal'] or task['project'] != plan['project'] or task['state'] not in ('open', 'active'):
            raise ValueError('Mutable fixture target is not explicitly assigned open/active work')
    return path.stat().st_size


def rss_family(pid, *, high_water=False):
    # Only the owned core/descendants and this bounded snapshot client. An
    # unreadable owned process is a missing metric, never silently zero RSS.
    pending, seen, total = [pid, os.getpid()], set(), 0
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        path = Path('/proc') / str(current)
        try:
            fields = (path / 'stat').read_text().rsplit(')', 1)[1].split()
            if high_water:
                status = (path / 'status').read_text().splitlines()
                total += int(next(line.split()[1] for line in status if line.startswith('VmHWM:'))) * 1024
            else:
                total += int(fields[21]) * os.sysconf('SC_PAGE_SIZE')
            for children in (path / 'task').glob('*/children'):
                try:
                    pending.extend(map(int, children.read_text().split()))
                except FileNotFoundError:
                    pass  # a thread ended during this sample
        except FileNotFoundError as error:
            # Once enumerated, even a naturally exited child has an unknown
            # high-water mark. A partial family sum cannot qualify the peak.
            raise ValueError('Enumerated owned process RSS/HWM unavailable: ' + str(current)) from error
    return total


def environment(phase):
    paths = [Path('/proc/pressure/io'), Path('/proc/diskstats')]
    for device in Path('/sys/block').glob('*'):
        paths.extend([device / 'stat', device / 'inflight', *sorted((device / 'queue').glob('discard_*'))])
    paths.extend(sorted(Path('/sys/fs/btrfs').glob('*/discard/*')))
    values = {}
    for path in paths:
        try:
            values[str(path)] = {'raw': path.read_text()[:16384]}
        except OSError as error:
            values[str(path)] = {'unavailable': type(error).__name__}
    return {'phase': phase, 'at_monotonic_ns': time.monotonic_ns(), 'files': values,
            'discard_backlog': 'raw btrfs discardable_bytes/extents where exposed; device queue/stat/inflight are not a zero-backlog claim'}


def commit_diagnostics(root):
    records = []
    for path in sorted(root.glob('core-*.log')):
        # Bounded best-effort diagnostic channel, no payload/request identity.
        with path.open('rb') as stream:
            stream.seek(max(0, path.stat().st_size - 1048576))
            text = stream.read(1048576).decode('utf8', 'replace')
        for line in text.splitlines():
            if 'vqro: slow_commit ' in line:
                records.append(dict(re.findall(r'([a-z_]+)=([a-z_0-9]+)', line)))
    return records[-256:]


def record_call(result, method, elapsed, maximum, *, command=None, kind='rpc'):
    result['all_calls'].append(elapsed)
    if elapsed > maximum:
        result['slow_calls'].append({'method': method, 'command': command, 'kind': kind,
                                    'elapsed_ms': elapsed, 'at_monotonic_ns': time.monotonic_ns()})


def attach_commit_evidence(result, root):
    result['commit_diagnostics'] = commit_diagnostics(root)
    for call in result['slow_calls']:
        call['commit_stage_evidence'] = result['commit_diagnostics']
        call['attribution'] = 'UNKNOWN per-call attribution: bounded best-effort core logs have no request identity'
        evidence = result['commit_diagnostics']
        complete = [row for row in evidence if all(str(row.get(key, '')).isdigit() for key in ('temp_sync_ms', 'dir_sync_ms'))]
        positive = any(int(row['temp_sync_ms']) + int(row['dir_sync_ms']) > 0 for row in complete)
        call['fsync_observed'] = True if positive else (False if evidence and len(complete) == len(evidence) else None)
        call['slowest_commit_stages'] = [row.get('slow', 'unknown') for row in result['commit_diagnostics']]
        call['task_code_proven'] = False


def profile(plan, core, repo, fixture, root, loaded):
    clocks = clock_sample()
    started = time.monotonic()
    deadline = started + plan['traffic']['max_run_s'] - 15  # owned teardown reserve within total180s
    root.mkdir()
    for name in ('home', 'run', 'ext'):
        (root / name).mkdir()
    shutil.copytree(fixture, root / 'state')
    for source in (repo / 'extensions').glob('*.py'):
        shutil.copy2(source, root / 'ext' / source.name)
    from vqro_packages import copy_packages
    copy_packages(repo / 'extensions', root / 'ext')
    workspace_path = root / 'state/workspace.json'
    workspace = json.loads(workspace_path.read_text())
    entries = workspace['entries']
    for key in list(entries):
        if key.startswith('extension/'):
            del entries[key]
    entries['doc/principals/owner'] = {'version': 1, 'value': plan['principal']}
    for name, argv in (('tasking', [sys.executable, str(root / 'ext/tasking.py')]),
                       ('measurement-control', [sys.executable, str(repo / 'tests/fixtures/tasking_control_runtime.py')])):
        entries['extension/' + name] = {'version': 1, 'value': {'enabled': True, 'argv': argv}}
    for suffix in ('a', 'b'):
        entries['view/measurement-' + suffix] = {'version': 1, 'value': {'kind': 'panel', 'items': []}}
    workspace_path.write_text(json.dumps(workspace))
    result = {'clock_start': clocks, 'loaded': loaded, 'latencies': {key: [] for key in ('task', 'layout', 'interrupt', 'answer', 'snapshot')},
              'rss': [], 'high_water': [], 'cycle_rss': [], 'errors': [], 'overload': None,
              'classified_overload': 0, 'overload_unknown': False, 'operations': [],
              'all_calls': [], 'slow_calls': [], 'environment': [environment('before')],
              'memory_metric': 'owned core/descendants plus driver RSS; sum VmHWM is conservative startup/peak bound'}
    lock, stop = threading.Lock(), threading.Event()
    def fail(scope, error):
        with lock:
            record_error(result, scope, error)
    with tempfile.TemporaryDirectory(prefix='task-measure-', dir='/tmp') as short:
        endpoint = Path(short) / 'p'
        class ObservedClient(Client):
            def call(self, method, params=None):
                before = time.monotonic()
                remaining = deadline - before
                if remaining <= 0:
                    raise TimeoutError('hard profile deadline exceeded; never replay')
                self.s.settimeout(min(30, remaining))
                try:
                    return super().call(method, params)
                finally:
                    elapsed = (time.monotonic() - before) * 1000
                    with lock:
                        record_call(result, method, elapsed, plan['budgets']['call_max_ms'], command=(params or {}).get('name'))
        try:
            instance = PrivateCore(core, root, endpoint, client_factory=ObservedClient)
        except Exception as error:
            fail('startup', error)
            result['environment'].append(environment('after'))
            result['elapsed_s'] = time.monotonic() - started
            attach_commit_evidence(result, root)
            result['overload'] = None if result['overload_unknown'] else result['classified_overload']
            finish_clocks(result)
            result['failures'] = grade(plan, result)
            (root / 'measurements.json').write_text(json.dumps(result, indent=2))
            return result
        def client():
            return ObservedClient(endpoint, plan['principal'])
        def timed(peer, kind, method, params):
            start = time.monotonic()
            try:
                return peer.call(method, params)
            finally:
                with lock:
                    result['latencies'][kind].append((time.monotonic() - start) * 1000)
        def command(peer, name, args):
            return peer.run(name, args)
        def sample():
            try:
                next_environment = 0
                while not stop.wait(plan['traffic']['sample_ms'] / 1000):
                    if time.monotonic() >= next_environment:
                        result['environment'].append(environment('during'))
                        next_environment = time.monotonic() + 1
                    if instance.process.poll() is not None:
                        raise ValueError('Owned core exited during sampling')
                    result['rss'].append(rss_family(instance.process.pid))
                    result['high_water'].append(rss_family(instance.process.pid, high_water=True))
            except Exception as error:
                fail('RSS', error)
        def writer(index):
            peer = None
            try:
                peer = client()
                identifier = plan['fixture']['task_ids'][index]
                epoch = command(peer, 'status', {})['epoch']
                for number in range(plan['traffic']['writes_per_writer']):
                    row = command(peer, 'get', {'id': identifier})['entry']; task = row['value']
                    op = epoch + ':measurement:' + str(index) + ':' + str(number)
                    action = 'claim' if task['state'] == 'open' else 'release'
                    args = {'op': op, 'id': identifier, 'project': plan['project'], 'expect': row['version']}
                    if task['claim']:
                        claim = task['claim']; args.update(generation=claim['generation'], incarnation=claim['incarnation'])
                        if claim['binding']:
                            args['binding'] = claim['binding']['value']
                    value = timed(peer, 'task', 'command.invoke', {'name': 'tasking.' + action, 'args': args})
                    receipt = command(peer, 'op', {'op': op})
                    after = command(peer, 'get', {'id': identifier})['entry']['value']
                    if receipt.get('outcome') != {'result': value} or after['attempt_generation'] != task['attempt_generation'] + 1:
                        raise ValueError('lost/duplicate/unconfirmed task adoption; never resend')
                    result['operations'].append(op)
                    time.sleep(plan['traffic']['interval_ms'] / 1000)
            except Exception as error:
                # Unknown outcomes block the proof. Do not turn a timeout into
                # absence or retry a mutation under another operation id.
                fail('task', error)
            finally:
                if peer is not None:
                    peer.close()
        def snapshots():
            peer = None
            try:
                peer = client()
                cycle_start = time.monotonic()
                for cycle in range(plan['traffic']['snapshot_cycles']):
                    delay = cycle_start + cycle * plan['traffic']['snapshot_interval_ms'] / 1000 - time.monotonic()
                    if delay > 0 and stop.wait(min(delay, max(0, deadline - time.monotonic()))):
                        raise TimeoutError('profile stopped before snapshot cycle')
                    if time.monotonic() >= deadline:
                        raise TimeoutError('hard snapshot deadline exceeded')
                    timed(peer, 'snapshot', 'operational.snapshot', {'domain': 'tasking'})
                    slow = client()
                    slow_started = time.monotonic()
                    try:
                        slow.s.sendall((json.dumps({'jsonrpc': '2.0', 'id': 9000 + cycle, 'method': 'operational.snapshot', 'params': {'domain': 'tasking'}}) + '\n').encode())
                        time.sleep(plan['traffic']['slow_reader_pause_ms'] / 1000)
                        data = bytearray()
                        while not data.endswith(b'\n'):
                            part = slow.s.recv(4096)
                            if not part or len(data) + len(part) > 64 * 1024 * 1024:
                                raise ValueError('slow snapshot missing/oversized')
                            data.extend(part)
                        reply = json.loads(data)
                        if 'error' in reply:
                            raise Refusal(reply['error'])
                        if 'result' not in reply:
                            raise ValueError('slow reader did not receive a snapshot')
                    finally:
                        elapsed = (time.monotonic() - slow_started) * 1000
                        with lock:
                            record_call(result, 'operational.snapshot', elapsed, plan['budgets']['call_max_ms'], kind='paused_reader_including_deliberate_pause')
                        slow.close()
                    # The completed reply is not cycle state. Release both wire and decoded
                    # frames before sampling/spacing the next cycle; continuous peaks stay recorded.
                    del data, reply, part
                    result['cycle_rss'].append(rss_family(instance.process.pid))
            except Exception as error:
                fail('snapshot', error)
            finally:
                if peer is not None:
                    peer.close()
        threads = []
        try:
            owner = client()
            try:
                status = command(owner, 'status', {})
                if status['occupancy'] != {'retained_tasks': 1100, 'archive_markers': 512}:
                    raise ValueError('Loaded authority occupancy changed/quarantined; not max-funded evidence')
                result['actual_serialized_bytes'] = (root / 'state/operational/tasking.json').stat().st_size
                if result['actual_serialized_bytes'] < plan['fixture']['minimum_serialized_bytes']:
                    raise ValueError('Loaded file is below predeclared byte coverage')
                # Warm up/reconcile only explicitly approved private targets.
                for index, identifier in enumerate(plan['fixture']['task_ids'][:plan['traffic']['writers']]):
                    row = command(owner, 'get', {'id': identifier})['entry']; claim = row['value']['claim']
                    if claim:
                        command(owner, 'reconcile', {'op': command(owner, 'status', {})['epoch'] + ':warmup:' + str(index),
                          'id': identifier, 'project': plan['project'], 'expect': row['version'], 'action': 'confirm',
                          'generation': claim['generation'], 'incarnation': claim['incarnation']})
                until = time.monotonic() + 20
                while True:
                    agents = [r for r in owner.call('workspace.snapshot')['resources'] if r.get('provider') == 'tasking-control-fixture' and r.get('available')]
                    if agents:
                        break
                    if time.monotonic() > until:
                        raise ValueError('control fixture unavailable')
                    time.sleep(.05)
                sampler = threading.Thread(target=sample); sampler.start()
                threads = [threading.Thread(target=snapshots)]
                if loaded:
                    threads += [threading.Thread(target=writer, args=(index,)) for index in range(plan['traffic']['writers'])]
                for thread in threads:
                    thread.start()
                for number in range(plan['traffic']['control_ops']):
                    if time.monotonic() >= deadline:
                        raise ValueError('bounded control duration exceeded')
                    owner.s.settimeout(min(30, max(.01, deadline - time.monotonic())))
                    entry = owner.call('workspace.get', {'key': 'layout/measurement'})
                    timed(owner, 'layout', 'workspace.apply', {'ops': [{'op': 'set', 'key': 'layout/measurement',
                          'expect': entry['version'] if entry else 0, 'value': {'view': 'measurement-' + ('a' if number % 2 else 'b')}}]})
                    resource = next(r for r in owner.call('workspace.snapshot')['resources'] if r.get('provider') == 'tasking-control-fixture' and r.get('available'))
                    interrupt = timed(owner, 'interrupt', 'resource.invoke', {'resource': resource['id'], 'op': 'agent.interrupt', 'args': {'v': 0}})
                    if interrupt.get('outcome') != 'observed' or interrupt.get('data', {}).get('interrupts') != number + 1:
                        raise ValueError('native interrupt not exactly confirmed')
                    request = resource['data']['agent']['requests'][0]
                    answer = timed(owner, 'answer', 'resource.invoke', {'resource': resource['id'], 'op': 'agent.respond', 'args': {
                             'v': 0, 'epoch': resource['data']['agent']['epoch'], 'request': request['request'], 'revision': request['revision'], 'response': True}})
                    if answer.get('outcome') != 'observed' or answer.get('data', {}).get('answered_revision') != request['revision']:
                        raise ValueError('native answer not exactly confirmed')
                    time.sleep(plan['traffic']['interval_ms'] / 1000)
                for thread in threads:
                    thread.join(max(0, deadline - time.monotonic()))
                if any(thread.is_alive() for thread in threads):
                    fail('workers', TimeoutError('bounded worker duration exceeded'))
            finally:
                owner.close()
        except Exception as error:
            fail('control', error)
        finally:
            stop.set()
            if 'sampler' in locals():
                sampler.join(2)
            try:
                instance.close()
            except Exception as error:
                fail('shutdown', error)
            for thread in threads:
                thread.join(max(0, started + plan['traffic']['max_run_s'] - time.monotonic()))
            if any(thread.is_alive() for thread in threads):
                fail('workers', TimeoutError('owned worker did not drain within total profile bound'))
    result['environment'].append(environment('after'))
    result['elapsed_s'] = time.monotonic() - started
    attach_commit_evidence(result, root)
    if result['elapsed_s'] > plan['traffic']['max_run_s']:
        fail('profile', TimeoutError('hard total profile duration exceeded'))
    result['overload'] = None if result['overload_unknown'] else result['classified_overload']
    finish_clocks(result)
    result['failures'] = grade(plan, result)
    (root / 'measurements.json').write_text(json.dumps(result, indent=2))
    return result


def verify_preflight(plan):
    proof = plan.get('recovery_preflight', {})
    path = Path(proof.get('path', ''))
    if not path.is_file() or sha(path) != proof.get('sha256'):
        raise ValueError('Missing exact native recovery preflight receipt; run OUTSIDE the window')
    record = json.loads(path.read_text())
    if (record.get('kind') != 'tasking.native-recovery-preflight' or record.get('result') != 'pass' or
            record.get('read_only') is not True or any(record.get(key) != plan.get(key)
                for key in ('source', 'core_sha256', 'fixture_sha256'))):
        raise ValueError('Native recovery preflight does not match exact source/core/fixture')
    return record


def recovery_preflight(plan, core, repo, fixture, out):
    # Explicit separate CLI, quick pool BEFORE exclusive admission. Native
    # Domain::load is authoritative, not this probe's Python approximation.
    size = fixture_check(plan, fixture, repo)
    source = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
    if sha(core) != plan.get('core_sha256') or source != plan.get('source'):
        raise ValueError('Preflight exact core/source mismatch')
    out.mkdir(parents=True, exist_ok=False)
    for name in ('home', 'run', 'ext', 'state/operational'):
        (out / name).mkdir(parents=True, exist_ok=True)
    original = fixture / 'operational/tasking.json'
    copied = out / 'state/operational/tasking.json'
    shutil.copy2(original, copied)
    (out / 'state/workspace.json').write_text(json.dumps({'rev': 1, 'next_txn': 2, 'history': [], 'entries': {
        'doc/principals/owner': {'version': 1, 'value': plan['principal']}}}))
    result = {'kind': 'tasking.native-recovery-preflight', 'result': 'fail', 'source': source,
              'core_sha256': sha(core), 'fixture_sha256': sha(original), 'actual_bytes': size,
              'read_only': False, 'scope': 'native recovery/read only; NO extensions, registration, task mutation or timing proof'}
    with tempfile.TemporaryDirectory(prefix='task-load-', dir='/tmp') as short:
        endpoint = Path(short) / 'p'
        env = {'HOME': str(out / 'home'), 'PATH': '/usr/bin:/bin', 'VQRO_SOCKET': str(endpoint),
               'VQRO_STATE_DIR': str(out / 'state'), 'VQRO_EXTENSIONS_DIR': str(out / 'ext'),
               'XDG_RUNTIME_DIR': str(out / 'run'), 'HC_SOCKET': str(out / 'h'),
               'HC_SESSION': 'tasking-recovery-only', 'VQRO_HERDR': '["/bin/false"]'}
        peer = None
        with (out / 'core.log').open('wb') as log:
            process = subprocess.Popen([str(core), 'serve', '--fake'], env=env,
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            try:
                until = time.monotonic() + 20
                while peer is None:
                    if process.poll() is not None:
                        raise ValueError('Recovery core exited; inspect core.log')
                    try:
                        peer = Client(endpoint, plan['principal'])
                    except (OSError, ConnectionError):
                        if time.monotonic() >= until:
                            raise TimeoutError('Recovery core connection unavailable')
                        time.sleep(.02)
                workspace = peer.call('workspace.snapshot', {})
                if any(key.startswith('extension/') and row.get('value', {}).get('enabled')
                       for key, row in workspace.get('entries', {}).items()):
                    raise ValueError('Recovery preflight must have no enabled extensions')
                snapshot = peer.call('operational.snapshot', {'domain': 'tasking'})
                expected = json.loads(original.read_text())
                if (snapshot.get('available') is not True or snapshot.get('entries') != expected['entries'] or
                        snapshot.get('revision') != expected['revision'] or snapshot.get('owner') != 'tasking'):
                    raise ValueError('Native recovery did not return exact fixture entries/revision/owner')
                result.update(native_records=len(snapshot['entries']), native_revision=snapshot['revision'])
            except Exception as error:
                result['error'] = str(error)
            finally:
                if peer is not None:
                    try:
                        peer.call('core.shutdown', {})
                    except Exception as error:
                        result['shutdown_error'] = str(error)
                    try:
                        peer.close()
                    except OSError as error:
                        result['shutdown_error'] = str(error)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill(); process.wait(timeout=10)
                    result['shutdown_error'] = 'owned core required stop'
    result['read_only'] = sha(copied) == result['fixture_sha256'] == sha(original)
    if result['read_only'] and 'error' not in result and 'shutdown_error' not in result:
        result['result'] = 'pass'
    (out / 'receipt.json').write_text(json.dumps(result, indent=2))
    return result


def execute(plan, core, repo, fixture, out):
    validate(plan, approved=True)
    if plan['budgets'] != FROZEN or plan['traffic'] != template(plan['source'])['traffic']:
        raise ValueError('Lead-approved frozen budgets/traffic must match exactly; no loosening')
    if not Path('/proc').is_dir() or sys.platform != 'linux':
        raise ValueError('Linux private measurement harness; no native portability claim')
    verify_preflight(plan)
    window_start = clock_sample()
    source = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
    dirty = subprocess.check_output(['git', '-C', str(repo), 'status', '--porcelain'], text=True)
    if source != plan['source'] or dirty or sha(core) != plan['core_sha256']:
        raise ValueError('Approved exact clean source/binary mismatch')
    size = fixture_check(plan, fixture, repo)
    out.mkdir(parents=True, exist_ok=False)
    baseline = profile(plan, core, repo, fixture, out / 'baseline', False)
    loaded = profile(plan, core, repo, fixture, out / 'loaded', True)
    comparison = compare(plan, baseline, loaded)
    window_end = clock_sample()
    window_check = suspend_check(window_start, window_end)
    discard = not window_check['valid'] or baseline.get('discarded', True) or loaded.get('discarded', True)
    result = {'result': 'discard' if discard else ('fail' if baseline['failures'] or loaded['failures'] or comparison else 'pass'),
              'clock_start': window_start, 'clock_end': window_end, 'suspend_check': window_check,
              'discarded': discard, 'rerun_requires_fresh_root': discard,
              'declared_bytes': 16777216, 'actual_fixture_file_bytes': size, 'plan': plan,
              'baseline_failures': baseline['failures'], 'loaded_failures': loaded['failures'], 'comparison_failures': comparison,
              'coverage': plan['coverage'], 'not_a_native_ui_or_second_runtime_qualification': True}
    (out / 'receipt.json').write_text(json.dumps(result, indent=2))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--template', action='store_true')
    parser.add_argument('--source', default='0' * 40)
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--execute-approved', action='store_true')
    parser.add_argument('--preflight-only', action='store_true', help='Native read-only recovery, OUTSIDE exclusive window')
    for name in ('core', 'repo', 'fixture', 'out'):
        parser.add_argument('--' + name, type=Path)
    args = parser.parse_args()
    if args.template:
        print(json.dumps(template(args.source), indent=2))
    elif args.preflight_only or args.execute_approved:
        if not args.plan or any(getattr(args, name) is None for name in ('core', 'repo', 'fixture', 'out')):
            parser.error('Explicit approved plan/core/repo/fixture/new output required')
        run = recovery_preflight if args.preflight_only else execute
        result = run(json.loads(args.plan.read_text()), args.core.resolve(), args.repo.resolve(), args.fixture.resolve(), args.out.resolve())
        print(json.dumps(result))
        sys.exit(0 if result['result'] == 'pass' else 1)
    else:
        parser.error('No workload by default. Use --template; execution requires separately approved exact plan')
