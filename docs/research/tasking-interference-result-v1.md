# Tasking interference: post-rework paired result

2 December 2026, exclusive window **15:14:07–15:16:58 EST**. Result **PASS** under the unchanged, predeclared traffic and grading. This follows, and does not replace, the failed result in `tasking-interference-result-v0.md`.

**Startup qualification: with buffered SDK reads (c767 line), not yet shipped.** This is not installed-SDK startup qualification or approval to ship that SDK. RSS and the measured latency-under-load results are the outcomes of this private composition; no native UI, real model, second runtime/backend or Windows/macOS performance qualification is inferred.

## Exact inputs and authority

- Core `7c8a19c7fd379df58c7e8b1db6d1f46df8d9c57f`: cached immutable operational entries serialized without another full Value tree. Three source reviews and the one standard full passed (56 PASS, one optional dependency skip).
- Same private optimized release for both profiles: SHA256 `d8f508bfd677dc34cf041c290bb490b65c57d91436f7f78e85a3c715ec0e6960`. Provenance is caller-attested, not revision-bound.
- Driver/extensions `a85651a995c4326d3324eeecaad5070599152f44`. **That commit changes only the measurement driver/harness and its tests, not shipped vqro client/SDK product code.** The buffered SDK change is its earlier `8594a1d7` ancestor / standalone c767 line. Completed wire/decoded/chunk references are released at the cycle boundary; no forced GC, allocator tuning or trimming.
- Unchanged fixture-v2 SHA256 `d38b26bcb31cc0bde2930cb2aa68ffce79170a7c5adf6463ea6f45ea809ddee8`: 1,100 tasks, 512 markers, 32 archives, 1,877 records, revision329. **9,655,165 actual bytes**, declared16,777,216; not literal16MiB serialization.
- Fresh exact-source/core/fixture read-only native recovery preflight passed before admission. Lead explicitly released the merge-gate hold; duplicate START/RELEASE instructions were acted on once. Both gate pools drained, eight allowed CPUs, nice10, owned private core/endpoints. START and lock RELEASE were reported immediately.

## Observed latency and completion

All limits remained frozen. Times below are milliseconds, p95 with the predeclared nearest-rank calculation.

| Series | Baseline p95 | Loaded p95 | Loaded−baseline | Frozen limit |
|---|---:|---:|---:|---:|
| task (160 writes) | n/a | 206.460 | n/a | 750 |
| layout (40/profile) | 21.428 | 4.743 | −16.685 | 250; delta≤150 |
| fake interrupt (40/profile) | 0.522 | 0.475 | −0.047 | 250; delta≤150 |
| fake answer (40/profile) | 0.461 | 0.509 | 0.047 | 250; delta≤150 |
| timed snapshot (5/profile) | 33.732 | 35.458 | n/a | 1500 |

All-call maxima (including startup and the deliberate paused reader): baseline **1,024.248ms**, loaded **1,024.458ms**, below3,000ms. Baseline244 / loaded891 recorded calls. Loaded160 confirmed unique writes; all predeclared control counts and five cycles completed. Errors0, overload0. Baseline81.317s / loaded89.071s, both below180s. No call exceeded3s; no fsync/task-code causal attribution is claimed from absent slow-commit records.

## Memory and clock/environment evidence

Memory is owned core/descendants plus driver, not only extension heap. Peak includes the conservative sum of VmHWM and is **not a simultaneous physical peak**.

| Memory (MiB) | Baseline | Loaded | Frozen limit |
|---|---:|---:|---:|
| steady RSS | 231.859 | 258.305 | 512 |
| conservative peak including summed HWM | 273.762 | 313.695 | 1024 |
| final cycle minus first cycle RSS | 17.613 | 21.957 | 32 |

The existing frozen growth rule is **last cycle minus first**, not maximum transient rise: `scripts/probes/tasking_interference.py:172–183`. All cycle values still enter the peak bound. Loaded raw cycle RSS bytes were `[265809920, 299102208, 301985792, 306704384, 288833536]`; maximum transient rise above cycle1 was **39.000MiB**, not≤32MiB. This is disclosed rather than relabelled as bounded maximum growth; the rule/budgets were not changed after results. Continuous peak sampling and conservative HWM remained active.

Both profiles and the pair passed boot/realtime/bracketed-monotonic/BOOTTIME checks; no suspend beyond recorded sampling uncertainty was detected (paired uncertainty3,277ns). No discard. PSI/device/Btrfs observations were retained before/during/after: baseline1/80/1, loaded1/88/1 environment samples,28 files/sample. System-wide IO full avg60 was47.65→55.20% then55.20→50.55%; discardable bytes990,236,672→946,446,336→791,879,680. These are ambient observations, not causal attribution or a budget waiver.

## Evidence and limits

Evidence set `measure-core7c-clienta856-v1`: immutable original `receipt.json`, both `measurements.json` files/core logs, and read-only derived `summary.json`; exact preflight receipt SHA256 `69cc043c6feb441c864b0a52e8ba44aafe8a2a1bf718f61524a3413b15571dc4`. The full series, handles, clocks, raw environment and diagnostic absence are retained. No uncertain mutation was replayed and no further run was started.

Exclusive occupancy2m51s versus4min forecast. These short private profiles do not prove long-session leak absence, current-Main composition, shipped-SDK startup, native frame latency or real model/runtime/backend behavior. Final slice6 functional release gating and any live opt-in remain separately required.
