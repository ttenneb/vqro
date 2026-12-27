# Identity writer: isolate the retained allocation before changing maps

F1 moves identity/token persistence off the core mutex while preserving replacement-before-publication
and honest post-rename adoption. Its first release candidate failed the existing provider-scale RSS budget.
The budget was not widened.

## Controlled comparison

Two back-to-back runs of exact `d66c97483` and the F1 candidate on the same machine measured these RSS growths
at 600 runtime providers (1200 resources), before the remaining 2000-lifetime churn:

| Run | Base growth, bytes | F1 growth, bytes | Added growth, bytes |
| --- | ---: | ---: | ---: |
| 1 | 122650624 | 140537856 | 17887232 |
| 2 | 121868288 | 142262272 | 20393984 |

Both base runs passed and both F1 runs failed the unchanged +128 MiB assertion. Only an uncommitted diagnostic
print differed in the scale harness. This established a real F1 regression rather than baseline noise.

## Allocation ownership, not queued snapshots

The bounded writer queue retains closures/facts, not a complete identity map per request. The test
`identity_commit::tests::blocked_writer_burst_keeps_only_committed_candidate_and_transient_checkpoint_generations`
seeds 1200 identities and queues 127 mutations behind a blocked writer. Its per-map-family, test-only counter
measured two live persisted-state generations while blocked, a peak of three during preparation, one at
completion, and 128 complete-state clones over the run. That is allocation churn, but not 127 retained snapshots.
The counter does not claim to measure every index or allocator byte.

The existing `examples/core_rss_probe.rs` Counted/System allocator and glibc `mallinfo2` probe was then used with
matched private provider fixtures. The optional profiling mode pauses at baseline and 600 providers for sampling;
it is not release qualification and leaves the ordinary test workload and assertions unchanged. Both cores had
notification sequence 5404 at the active sample. F1 added 27414943 requested-live Rust allocation bytes and
27838980 requested-peak bytes. Glibc in-use growth increased by 27488512 bytes, while free-retained growth was
6381824 bytes *lower*. The excess was live allocation, not simply spare allocator arenas.

## The large idle task frame

Reading DWARF types from the already-built binaries (no process attachment or execution) showed:

| Future | Base bytes | F1 bytes |
| --- | ---: | ---: |
| `server::connection` | 50448 | 89912 |
| `server::dispatch_identified` | 49984 | 89440 |

The long-lived connection task retained the largest ordered dispatcher future even after registration completed.
Its additional 39464 bytes per connection accounts for about 23.7 MB at 600 providers, most of the added live
allocation. Box the ordered lifecycle/hello dispatcher await at that boundary, **still inline and awaited**:
no spawned handler, changed connection order, detached receipt, altered adoption, or input replay. Temporary
request state can then be released instead of being part of every idle connection's allocation.

`server::operational_read_tests::idle_connection_task_does_not_retain_the_large_ordered_dispatch_frame` guards
the local task frame below 64 KiB; it does not relax the provider RSS limit. After boxing, the frame test
measured **1608 bytes**. The ordinary (non-profiling) scale test passed all 600 providers and 2000 completed
lifetimes with RSS baseline 26120192, active 115728384 (growth 89608192 bytes, below the unchanged
134217728-byte cap), and 134627328 after churn. The two-second identity/token writer cases also passed,
with unrelated RPCs completing below one millisecond. These focused results do not replace the exact quick
receipt or protected diff review required before offering the change.
