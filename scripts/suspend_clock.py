#!/usr/bin/env python3
"""Read-only Linux suspend-request/clock evidence; never change workload budgets.

Counters record kernel request accounting, not hardware residency or an atomic
snapshot. Completion publication can lag process thaw. Clock evidence is independent;
ordinary consistent observations do not guarantee complete freeze/attempt coverage.
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

INVALID_EXIT = 79
MAX_UNCERTAINTY_NS = 10_000_000
SAMPLE_ATTEMPTS = 5
PHASES = ('failed_freeze', 'failed_prepare', 'failed_suspend', 'failed_suspend_late',
          'failed_suspend_noirq', 'failed_resume', 'failed_resume_early', 'failed_resume_noirq')
BOOT_ID = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')


def integer(value):
    return type(value) is int and value >= 0


def read_text(path):
    # Finite named sysfs/proc files only; never wakeup_count (its read may block).
    with path.open(encoding='ascii') as source:
        value = source.read(129)
    if len(value) > 128:
        raise ValueError('oversize kernel field')
    return value.strip()


def read_counters(root=Path('/sys/power/suspend_stats'), boot=Path('/proc/sys/kernel/random/boot_id')):
    result = {'status': 'available', 'values': {}, 'errors': [], 'diagnostic_errors': [],
              'monotonic_before_ns': time.monotonic_ns()}
    for name, path in [('boot_id_before', boot), *((name, root/name) for name in ('success', 'fail', *PHASES)),
                       ('boot_id_after', boot)]:
        try:
            value = read_text(path)
            if name.startswith('boot_id'):
                if not BOOT_ID.fullmatch(value):
                    raise ValueError('invalid boot UUID')
                result[name] = value.lower()
            else:
                if not re.fullmatch(r'[0-9]{1,10}', value) or int(value) > 0xffffffff:
                    raise ValueError('invalid unsigned kernel counter')
                result['values'][name] = int(value)
        except (OSError, ValueError, UnicodeError) as error:
            target = 'diagnostic_errors' if name in PHASES else 'errors'
            result[target].append(f'{name}: {error}')
    result['monotonic_after_ns'] = time.monotonic_ns()
    if result['errors'] or result.get('boot_id_before') != result.get('boot_id_after'):
        result.update(status='uncertain', reason='kernel counter observation incomplete or boot identity changed')
    return result


def sample(system):
    # Non-Linux does not open Linux paths or touch Linux clocks; policy unchanged.
    if system != 'Linux':
        return {'system': system, 'status': 'unavailable', 'reason': 'Linux suspend observation unavailable'}
    snapshots, best = [], None
    for attempt in range(1, SAMPLE_ATTEMPTS + 1):
        snapshots.append(read_counters())
        current = {'system': system, 'source': 'linux-kernel-read-only',
                   'attempts': attempt, 'counter_samples': snapshots}
        try:
            if getattr(time, 'CLOCK_BOOTTIME', None) is None:
                current.update(status='unavailable', reason='CLOCK_BOOTTIME requires Linux stdlib support')
            else:
                before = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
                boot = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
                after = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
                if not all(integer(n) for n in (before, boot, after)) or after < before:
                    raise ValueError('invalid monotonic acquisition bracket')
                current.update(status='available', boottime_ns=boot, monotonic_before_ns=before,
                               monotonic_after_ns=after, boottime_seconds=boot/1e9,
                               monotonic_seconds=(before+after)/2e9, uncertainty_seconds=(after-before)/2e9,
                               max_uncertainty_seconds=MAX_UNCERTAINTY_NS/1e9)
                if after-before > 2*MAX_UNCERTAINTY_NS:
                    current.update(status='uncertain', reason='suspend check uncertain')
        except (OSError, ValueError) as error:
            current.update(status='error', reason=str(error))
        finally:
            snapshots.append(read_counters())
        # Retain EVERY counter snapshot, including retry boundaries and anomalies.
        if current['status'] != 'uncertain':
            return current
        if best is None or current['monotonic_after_ns']-current['monotonic_before_ns'] < best['monotonic_after_ns']-best['monotonic_before_ns']:
            best = current
        best['attempts'] = attempt
    return best


def counter_evidence(start, end):
    evidence = {'status': 'available', 'deltas': {'success': 0, 'fail': 0}, 'phase_deltas': {},
                'problems': [], 'event_recorded': False, 'boundary_ambiguous': False,
                'window': 'outer counter observation window; publication may lag thaw'}
    snapshots = []
    for sample_ in (start, end):
        rows = sample_.get('counter_samples')
        if not isinstance(rows, list) or len(rows) < 2 or len(rows) > 2*SAMPLE_ATTEMPTS or len(rows) % 2:
            evidence['problems'].append('missing or invalid counter sample sequence')
        else:
            snapshots.extend(rows)
            if any(isinstance(a, dict) and isinstance(b, dict) and a.get('values') != b.get('values')
                   for a, b in zip(rows[::2], rows[1::2])):
                evidence['boundary_ambiguous'] = True
    previous, identity, last_values = None, None, {}
    for row in snapshots:
        if not isinstance(row, dict):
            evidence['problems'].append('invalid counter snapshot')
            continue
        boot, after_boot = row.get('boot_id_before'), row.get('boot_id_after')
        if (not isinstance(boot, str) or not BOOT_ID.fullmatch(boot) or boot != after_boot):
            evidence['problems'].append('missing, malformed or changing boot identity')
            continue
        if identity is None:
            identity = boot
        elif identity != boot:
            evidence['problems'].append('boot identity changed across interval')
        before, after = row.get('monotonic_before_ns'), row.get('monotonic_after_ns')
        if not integer(before) or not integer(after) or after < before:
            evidence['problems'].append('invalid counter acquisition order')
        if row.get('status') != 'available':
            evidence['problems'].append('counter observation incomplete')
        values = row.get('values', {})
        if not isinstance(values, dict):
            evidence['problems'].append('invalid counter fields')
            continue
        if any(not integer(values.get(name)) or values[name] > 0xffffffff for name in ('success', 'fail')):
            evidence['problems'].append('missing or invalid required counter')
        for name in PHASES:
            if name in values and (not integer(values[name]) or values[name] > 0xffffffff):
                evidence['problems'].append('invalid counter: '+name)
        if previous is not None and previous['boot_id_before'] == boot:
            if integer(before) and integer(previous.get('monotonic_after_ns')) and before < previous['monotonic_after_ns']:
                evidence['problems'].append('counter acquisition time decreased')
        else:
            last_values = {}
        # A partial read must not erase an earlier valid observation of a field.
        for name in ('success', 'fail', *PHASES):
            old, new = last_values.get(name), values.get(name)
            if not integer(new) or new > 0xffffffff:
                continue
            if old is not None:
                if new < old:
                    evidence['problems'].append('counter reset/decrease: '+name)
                elif new > old:
                    dest = evidence['deltas'] if name in ('success', 'fail') else evidence['phase_deltas']
                    dest[name] = dest.get(name, 0) + new-old
            last_values[name] = new
        previous = row
    evidence['event_recorded'] = bool(any(evidence['deltas'].values()) or evidence['phase_deltas'])
    evidence['boundary_ambiguous'] = bool(evidence['boundary_ambiguous'] or evidence['phase_deltas'] or evidence['problems'])
    if evidence['problems']:
        evidence['status'] = 'uncertain'
    return evidence


def clock_evidence(start, end):
    result = {'status': 'unavailable', 'gap_seconds': None, 'uncertainty_seconds': None}
    if any(row.get('status') == 'unavailable' for row in (start, end)):
        result['reason'] = 'suspend clock unavailable'
        return result
    if any(row.get('status') == 'error' for row in (start, end)):
        result.update(status='error', reason='suspend clock observation failed')
        return result
    if any(row.get('status') not in ('available', 'uncertain') for row in (start, end)):
        result.update(status='error', reason='unknown clock acquisition status')
        return result
    intervals = []
    for row in (start, end):
        boot, before, after = (row.get(key) for key in ('boottime_ns', 'monotonic_before_ns', 'monotonic_after_ns'))
        if not all(integer(n) for n in (boot, before, after)) or after < before:
            result.update(status='error', reason='invalid integer clock acquisition bracket')
            return result
        # Each integer-ns reading has at most one ns of unit quantization. Two
        # readings in each offset bound contribute <=2 ns, not an empirical grace.
        intervals.append((boot-after-2, boot-before+2, 2*boot-before-after, after-before))
    low, high = intervals[1][0]-intervals[0][1], intervals[1][1]-intervals[0][0]
    twice_gap = intervals[1][2]-intervals[0][2]
    uncertainty_twice = intervals[0][3]+intervals[1][3]+8
    result.update(status='available', gap_twice_ns=twice_gap, gap_lower_bound_ns=low, gap_upper_bound_ns=high,
                  quantization_bound_ns_per_offset=2, gap_seconds=twice_gap/2e9,
                  uncertainty_seconds=uncertainty_twice/2e9,
                  gap_lower_bound_seconds=low/1e9, gap_upper_bound_seconds=high/1e9)
    if (any(row['status'] == 'uncertain' for row in (start, end))
            or any(interval[3] > 2*MAX_UNCERTAINTY_NS for interval in intervals)
            or end['monotonic_before_ns'] < start['monotonic_after_ns']
            or low > 0 or high < 0):
        result.update(status='uncertain', reason='clock gap inconsistent or acquisition uncertain')
    return result


def compare(start, end, command_exit_code=None, graded_exit_code=None):
    if not isinstance(start, dict) or not isinstance(end, dict):
        raise ValueError('samples must be objects')
    result = {'status': 'unavailable', 'start': start, 'end': end, 'gap_seconds': None,
              'event_recorded': False, 'invalid': False, 'coverage': 'unavailable',
              'sources': [entry.get('source', 'unspecified') for entry in (start, end)],
              'command_exit_code': command_exit_code, 'graded_exit_code': graded_exit_code}
    if (isinstance(start.get('system'), str) and start['system'] and start['system'] != 'Linux'
            and start['system'] == end.get('system')):
        result['reason'] = 'Linux suspend observation unavailable'
        return result
    counters, clock = counter_evidence(start, end), clock_evidence(start, end)
    if start.get('system') != 'Linux' or end.get('system') != 'Linux':
        counters['problems'].append('missing or inconsistent Linux observation platform')
        counters['status'] = 'uncertain'
    result.update(counters=counters, clock=clock, event_recorded=counters['event_recorded'],
                  gap_seconds=clock['gap_seconds'], uncertainty_seconds=clock['uncertainty_seconds'],
                  coverage='ordinary observation; not complete freeze/attempt coverage')
    for name in ('gap_lower_bound_seconds', 'gap_upper_bound_seconds'):
        if name in clock:
            result[name] = clock[name]
    result['invalid'] = bool(counters['event_recorded'] or counters['status'] != 'available' or clock['status'] != 'available')
    result['status'] = 'error' if clock['status'] == 'error' else 'uncertain' if result['invalid'] else 'available'
    if counters['event_recorded']:
        kinds = [name for key, name in (('success', 'success'), ('fail', 'failure')) if counters['deltas'][key]]
        if counters['phase_deltas']:
            kinds.append('failed phase; completion boundary ambiguous')
        result['reason'] = 'kernel suspend request recorded ('+', '.join(kinds)+')'
    elif result['invalid']:
        result['reason'] = 'suspend clock observation failed' if clock['status'] == 'error' else 'suspend check uncertain'
    return result


def describe(result):
    """One line for shell logs/table; classify from facts, never a float-gap token."""
    text = result.get('reason', 'suspend observation invalid')
    if result.get('gap_seconds') is not None:
        text += f'; observed gap={result["gap_seconds"]:.6f} s'
    if result.get('status') == 'uncertain' and result.get('uncertainty_seconds') is not None:
        text += f'; uncertainty={result["uncertainty_seconds"]:.6f} s'
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    measure = commands.add_parser('sample')
    measure.add_argument('system')
    detail = commands.add_parser('describe')
    detail.add_argument('input', type=Path)
    classify = commands.add_parser('compare')
    classify.add_argument('start', type=Path)
    classify.add_argument('end', type=Path)
    classify.add_argument('output', type=Path)
    classify.add_argument('--command-exit', type=int)
    classify.add_argument('--graded-exit', type=int)
    args = parser.parse_args()
    if args.command == 'sample':
        print(json.dumps(sample(args.system)))
        return 0
    if args.command == 'describe':
        print(describe(json.loads(args.input.read_text())))
        return 0
    try:
        result = compare(json.loads(args.start.read_text()), json.loads(args.end.read_text()),
                         args.command_exit, args.graded_exit)
    except (OSError, ValueError, KeyError, TypeError) as error:
        result = {'status': 'error', 'invalid': True, 'event_recorded': False, 'gap_seconds': None,
                  'reason': 'suspend observation failed: '+str(error),
                  'command_exit_code': args.command_exit, 'graded_exit_code': args.graded_exit}
    args.output.write_text(json.dumps(result, indent=2)+'\n')
    print(f'{result["gap_seconds"]:.6f}' if result['gap_seconds'] is not None else 'unavailable')
    return INVALID_EXIT if result['invalid'] else 0


if __name__ == '__main__':
    sys.exit(main())
