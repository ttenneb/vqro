# First funded-task interference measurement: FAIL

**Live opt-in remains blocked.** Frozen budgets were not relaxed. This is a measurement result, not native
UI/model/second-runtime/Windows qualification, nor a literal maximum-file claim.

## Provenance and boundary

- Driver `35a87a2a`, private release core `d6969703` (SHA256
  `6fdf062e1db881fb5d7bd3b5edf018807a5a8348365caf84f1299b3368fa923a`), same binary for both profiles.
- Planner-seeded synthetic fixture v2: 1,100 retained tasks, 512 markers, 32 verified archives, 1,877 rows;
  actual serialized C1 file **9,655,165 bytes**, declared allocation 16,777,216 bytes. Fixture SHA256
  `d38b26bcb31cc0bde2930cb2aa68ffce79170a7c5adf6463ea6f45ea809ddee8`.
- V1 failed native startup because its header revision was below row versions. No workload qualification
  followed. V2 passed separate exact native read-only recovery; all original/copied C1 bytes remained unchanged.
- Exclusive full-and-quick window: **2 Dec 2026, 10:43:27–10:46:43 EST**, 8 CPUs, nice10. Both profile/paired
  boot-and-clock checks valid within recorded sampling uncertainty; no suspend detected. Baseline 86.89 s,
  loaded 108.66 s, both under 180 s. No live endpoint, installed binary or credentials used.

## Frozen failures

1. All-call maximum 3,000 ms: startup `tasking.status` took **5,732.93 ms baseline / 5,681.98 ms loaded**.
   Startup calls are not removed after observation. These were the only recorded calls over three seconds.
2. Loaded post-cycle RSS grew **111,443,968 bytes (106.28 MiB)**, exceeding 32 MiB. Cycle RSS bytes:
   306,929,664; 329,494,528; 372,400,128; 417,161,216; 418,373,632.
   This is a failed growth budget, not a diagnosed leak.

The diagnostic-enabled core emitted **no `slow_commit` lines** in either profile. Consequently fsync-versus-task
code attribution is **UNKNOWN**, not zero/false, not task-code proof and not a waiver. Global I/O PSI full avg60
was about 81.64% before baseline and 73.86% after loaded. Btrfs discardable bytes were about 2.68–2.70 GB.
Raw before/during/after PSI, Btrfs/device discard/stat/inflight evidence and core logs are retained privately;
ambient pressure is not proof of causality or grounds to move thresholds.

## Other observed criteria

- All 160 unique original-op mutations confirmed with exact generation increments; 40 layout, interrupt and
  answer samples plus five snapshot/slow-reader cycles per profile. Errors0, classified overload0, no missing or
  duplicate adopted-write flag. Fake native counters are functional assertions, not model execution.
- Loaded task p95 467.49 ms (max668.11); layout17.48 ms vs baseline4.28; interrupt0.518 ms vs0.495;
  answer0.500 ms vs0.421; snapshot93.27 ms vs99.05. P95 and baseline-delta limits passed.
- Recorded peak/sum-HWM: baseline409,022,464 bytes, loaded445,026,304; steady324,399,104/389,648,384.
  These passed 1 GiB/512 MiB. Baseline cycle growth31,649,792 bytes passed32 MiB.

Raw receipt, per-profile measurements, summary and core logs were sent to the coordinator; failed v1 evidence
is retained separately. Owned processes ended and exclusive slots were released before analysis. Standard full
is a separate functional gate and cannot turn this failed pre-live check into live readiness. Any optimization,
new fixture/profile or rerun needs its own explicit scope/clearance; no automatic retry was performed.
