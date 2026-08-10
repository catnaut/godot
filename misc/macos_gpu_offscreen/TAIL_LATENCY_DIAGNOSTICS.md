# macOS GPU Offscreen tail-latency diagnosis

This note analyzes the clean optimized performance artifacts at
`/private/tmp/godot-offscreen-perf-opt-2402f00-high-v2` and
`/private/tmp/godot-offscreen-perf-opt-2402f00-low-v1`. The contaminated
`high-v1` campaign is excluded. The unrelated idle Godot process recorded by
the campaign had zero CPU delta and was not touched.

## Existing-artifact evidence

Two warm batches contain the material tails:

| Cache and batch | Batch wall | First-frame median | First-frame max |
| --- | ---: | ---: | ---: |
| isolated N12 warm 2 | 7.909 s | 2.298 s | 7.572 s |
| shared N16 warm 1 | 28.760 s | 7.957 s | 28.404 s |

The 112 warm N12/N16 processes split into three observable groups. A
`compiler-like` process has either at least 18 observed threads or at least
4 MB of writes. A `delayed waiter` takes more than two seconds to reach the
first fixture frame without either signal.

| Group | Count | First-frame median | Disk read median | Disk write median | Thread peak median | CPU median | RSS peak median | Footprint median |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| normal | 84 | 0.775 s | 0 B | 995,328 B | 10 | 0.007 s | 195,117,056 B | 233,210,780 B |
| delayed waiter | 17 | 7.065 s | 0 B | 995,328 B | 10 | 0.008 s | 195,182,592 B | 233,604,008 B |
| compiler-like | 7 | 28.283 s | 4,886,528 B | 11,333,632 B | 20 | 0.009 s | 195,264,512 B | 235,602,808 B |

The normal write count is accounted for by the fixture's raw and PNG output.
The compiler-like group performs roughly 10 MB of additional writes and adds
about ten threads. The delayed-waiter group retains the normal I/O, threads,
CPU, RSS, and footprint profile, so its wall time is waiting on a shared
dependency rather than doing equivalent local work.

Across all warm N12/N16 processes, first-frame time has Pearson correlation
0.858 with disk reads, 0.861 with disk writes, 0.829 with thread count, and
only 0.019 with RSS. Absolute Godot CPU time stays under 10 ms for the median
process in every group, consistent with blocking on work performed by the
Metal stack or an external compiler service.

Host scheduling pressure does not explain the two tails. Their pre-launch
one-minute loads were 2.15 and 3.45. Later fast batches launched at loads from
12.72 to 14.85. The tail batches also had 12.7 GiB or more reclaimable memory.

## Cache evidence

The configured Godot shader caches are byte-for-byte unchanged across both
tail batches:

- isolated N12 warm 2: 852 files and 21,422,304 bytes before and after;
- shared N16 warm 1: 71 files and 1,785,192 bytes before and after.

The low-concurrency campaign exposes two distinct warm-up layers. Shared N1
cold seed creates the 71-file Godot shader cache and reaches its first frame in
8.780 s. Shared N1 warm 1 leaves that cache unchanged but still takes 6.211 s,
writes 11,661,312 bytes, and reaches 19 threads. Warm 2 again leaves the cache
unchanged, writes only the expected 995,328 fixture bytes, uses nine threads,
and reaches its first frame in 0.228 s.

This single-process reproduction rules out high GPU queue depth as a necessary
condition. It also shows that a populated Godot shader cache is not sufficient
to make the next process warm.

## Metal pipeline-cache audit

The Metal driver loads cached MTLLibrary binary data from Godot shader
containers, but `RenderingDeviceDriverMetal::pipeline_cache_create()` returns
`false`; the MTLBinaryArchive creation and serialization code is disabled.
Render and compute pipeline states therefore call
`newRenderPipelineState()`/`newComputePipelineState()` without a Godot-owned
persistent binary archive. Existing OS signposts cover shader and pipeline
creation, but the normal performance runner intentionally does not capture a
signpost stream.

The leading hypothesis is therefore Metal pipeline-state compilation or its
driver/compiler cache, with a small number of compiler-like clients causing a
larger set of clients to wait. Project shader-cache misses, GPU command-queue
saturation, application CPU saturation, memory pressure, and general host
scheduling are inconsistent with the evidence above.

## Maximum-four-process aggregate reproduction

An instrumented build based on `2402f00` reproduced both profiles with the
low-disturbance performance runner, `--metal-diagnostics`, shared cache, and
levels 1 and 4. The machine result is
`/private/tmp/godot-offscreen-tail-diag-live-2402f00-v1/performance_result.json`.
The N4 launch snapshot had a 0.87 one-minute load and 12.2 GiB of reclaimable
memory.

All processes created 311 source MTLLibraries, 23 render pipeline states, and
193 compute pipeline states. None loaded a binary MTLLibrary. Each process also
had 92 in-memory library-map hits and 311 misses. The aggregate source time is
the sum of overlapping asynchronous call-to-callback intervals, so it can
exceed process wall time; it measures wait inflation, not CPU time or serialized
elapsed time. Under the default immediate strategy the begin timestamp is
recorded on the engine thread immediately before asynchronous `newLibrary`, and
the end timestamp is recorded in its Metal-managed completion callback. Many
intervals are therefore live across different callback threads at once; the
19--20-thread peaks in compiler-like processes are consistent with that fan-out.
The lazy strategy instead times the synchronous `newLibrary` call on the thread
which first requests each library.

| Sample | First frame | Source-library total / max | Render-PSO total / max | Compute-PSO total / max | Godot CPU | Threads | Disk read / write |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| N1 warm 1 | 0.221 s | 0.007 s / 0.620 ms | 1.75 ms / 0.215 ms | 6.07 ms / 0.119 ms | 4.5 ms | 10 | 0.04 / 0.30 MiB |
| N1 warm 2 | 0.225 s | 0.007 s / 0.609 ms | 1.75 ms / 0.213 ms | 5.78 ms / 0.094 ms | 4.4 ms | 9 | 0 / 0.004 MiB |
| N4 tail P1 | 17.425 s | 727.186 s / 8.335 s | 216 ms / 133 ms | 399 ms / 84 ms | 8.7 ms | 19 | 3.73 / 10.61 MiB |
| N4 tail P2 | 17.015 s | 760.366 s / 8.009 s | 190 ms / 92 ms | 808 ms / 97 ms | 9.2 ms | 20 | 3.89 / 10.65 MiB |
| N4 waiter P3 | 2.003 s | 0.073 s / 0.038 s | 2.56 ms / 0.263 ms | 76 ms / 50 ms | 7.1 ms | 9 | 0 / 0.96 MiB |
| N4 tail P4 | 17.332 s | 746.060 s / 8.282 s | 400 ms / 115 ms | 264 ms / 96 ms | 8.8 ms | 19 | 4.00 / 10.53 MiB |

The N1 cold seed independently reached its first frame in 8.984 s. Its 311
source-library intervals totaled 53.391 s and had a 0.861 s maximum, proving
that high process count is not required for this path to produce a tail.

The three N4 compiler-like processes spent roughly three orders of magnitude
more aggregate time in source-library creation than in either pipeline-state
creation category. Their low Godot CPU time is consistent with work or waiting
inside the Metal compiler stack rather than local engine computation. The
fourth process has the delayed-waiter signature again.

GPU evidence moves in the opposite direction from a queue-saturation theory.
Every normal and tail process had a command-buffer in-flight peak of two and
submitted 27 buffers. Peak Metal allocated bytes were 23.80 MiB in the normal
N1 samples and 23.94--24.23 MiB in the three N4 tails. The configured Godot
cache was byte-for-byte unchanged across N4 warm: 71 files and 1,785,192 bytes
before and after.

The measurement runner stopped after this diagnostic batch because the four
otherwise-passing fixtures produced two exact final-output hashes. P1, P3, and
P4 produced `869cd1d8...`; P2 produced `875a3247...`. The mismatch was already
present in the root-viewport pre-final capture and was copied unchanged to the
final logical screen. Each process's primary and repeat captures were exact.
The two images differ at only 12 of 76,800 pixels and 17 channels, with mean
absolute error 0.000101, maximum channel error 8, and a bounding box from
(177,109) to (238,152). That box intersects the right-hand 3D sphere, not the
frozen particle region centered at (160,52), so this was neither particle
nondeterminism nor a final-blit/Present error.

A separate four-process mixed control used the same warm project and binary:
P1/P2 enabled diagnostics, while P3/P4 left diagnostics disabled. All four
passed Forward+, compute, frozen-particle, pre-final, final-logical, and
primary/repeat checks, with exact hash `869cd1d8...`. Their first-frame marker
times were 11.048 s and 1.834 s with diagnostics, versus 1.716 s and 11.240 s
without diagnostics. A compiler tail occurred in both groups, so the aggregate
probe is not a necessary cause of either tail timing or the earlier 12-pixel
variation.

The two instrumented mixed-control processes each observed 311 distinct
truncated 64-bit source hashes, zero source-hash reuses, the same XOR
fingerprint `9090373089120431100`, 92 in-memory hits, 311 misses, and zero
binary-library loads. The 11.048 s tail accumulated 509.934 s of overlapping
source-library intervals with a 7.560 s maximum; the 1.834 s peer accumulated
0.059 s with a 0.012 s maximum. This shows the same shader set taking radically
different time inside the Metal compiler path.

## Immediate versus lazy source-library loading

The same diagnostic binary was then tested with the default immediate strategy
and with `GODOT_MTL_SHADER_LOAD_STRATEGY=lazy`. Results are at:

- `/private/tmp/godot-metal-library-ab-immediate-n1-v2/performance_result.json`;
- `/private/tmp/godot-metal-library-ab-lazy-n1-v2/performance_result.json`;
- `/private/tmp/godot-metal-library-ab-immediate-n4-v1/performance_result.json`;
- `/private/tmp/godot-metal-library-ab-lazy-n4-v1/performance_result.json`.

Lazy loading reduced executed source-library calls from 311 to 179, because it
does not compile variants whose `MTLFunction` is never requested. The source
hash observer runs when source-backed container entries are created, so both
strategies still report the same 311 distinct source hashes, zero reuses,
fingerprint `9090373089120431100`, 92 map hits, and 311 misses. Binary-library
loads remain zero.

| Strategy and sample | First frame | Source calls | Source total / max | Result |
| --- | ---: | ---: | ---: | --- |
| immediate N1 cold | 1.492 s | 311 | 0.009 s / 0.663 ms | pass |
| lazy N1 cold | 10.492 s | 179 | 16.359 s / 0.451 s | pass |
| immediate N1 warm median | 0.222 s | 311 | 0.007 s / 0.607 ms | pass |
| lazy N1 warm median | 0.217 s | 179 | 0.005 s / 0.645 ms | pass |
| immediate N4 warm-1 worst | 5.801 s | 311 | 318.885 s / 3.864 s | pass |
| lazy N4 warm-1 compiler clients | 11.044--11.099 s | 179 | 22.450--22.800 s / 0.598--0.635 s | 2 pass, 1 fail |

Immediate N4 warm 2 recovered to 0.331--0.335 s for all four processes. Lazy
N4 warm 1 had three roughly 11 s clients and one 0.303 s client. One slow lazy
client's first settled capture was missing the right-hand object and had hash
`e8bcfa4718504ad59d51afdd95c243c9a160bc1a9606c241b4e7b9e2975f5ce2`;
its next capture restored the object and canonical `869cd1d8...` hash. Compute
still passed, but the fixture correctly failed because final logical output
changed across two settled frames. The runner stopped and no extra retry was
used.

Lazy loading therefore is not a safe tail fix for this workload. It reduces
call count by 42%, but moves source compilation onto first-use threads, makes
cold N1 much slower, worsens the N4 tail, and can expose an incomplete first
settled frame. Warm single-process steady startup is effectively unchanged.

This reproduction narrows the leading cause from generic pipeline compilation
to `MTLDevice::newLibrary(source)` and the system compiler/cache path. Render
and compute pipeline creation also slow under the same event, but are a small
secondary component. An MTLBinaryArchive by itself would not eliminate the 311
source-library calls observed here.

## Opt-in aggregate probe

`GODOT_MTL_DIAGNOSTICS=1` additionally reports, once at process exit:

- in-process MTLLibrary cache hits and misses;
- source MTLLibrary compilation and binary MTLLibrary loading calls, total
  nanoseconds, and maximum nanoseconds;
- distinct and repeated truncated 64-bit source hashes plus an
  order-independent process fingerprint, allowing equal shader sets to be
  separated from equal call counts;
- render and compute pipeline creation calls, total nanoseconds, and maximum
  nanoseconds; and
- the existing GPU allocated-byte and command-buffer in-flight peaks plus
  process CPU, RSS, footprint, thread, and FD peaks.

The probe wraps existing calls. It adds no waits, changes no ordering, emits no
per-frame records, and performs no clock reads while diagnostics are disabled.
The performance runner keeps diagnostics disabled unless
`--metal-diagnostics` is explicitly supplied, then attaches the one exit report
to each case result.

## Optimization seams

1. Treat shader-library and pipeline-state warming as separate readiness
   stages. A deployment can run one bounded canary through the representative
   scene before fanning out workers.
2. Stagger cold worker launches or cap simultaneous compiler-like startups.
   The 17 delayed waiters show that launching more clients does not increase
   useful compilation throughput during a tail.
3. Validate Godot's existing macOS export shader-baking path for deployments
   that can use exported content. It can populate `library_size` with a
   precompiled metallib, and the runtime already has `newLibrary(data)`. The
   acceptance target for this fixture is roughly 310 binary loads with only its
   dynamically created compute shader left on the source path.
4. If source-project/template `--path` execution must remain supported, assess
   an offline cache-bake and read-only publication workflow rather than making
   every worker call `newLibrary(source)`.
5. Evaluate a separately reviewed MTLBinaryArchive implementation keyed by OS,
   GPU family, Metal version, shader/pipeline identity, and render formats, but
   measure it separately from source-library loading. Archive load must fail
   open to normal pipeline creation and publication must be atomic across
   processes.
6. If a bounded asynchronous compiler fan-out is prototyped, keep it distinct
   from the rejected lazy strategy. Four clients each launched hundreds of
   asynchronous compiles; a conservative cap may reduce compiler-service
   overload, but must not block first-use rendering or publish incomplete
   frames.
7. Keep the existing two-worker default and 240 FPS pacing. They reduce steady
   resource pressure but do not replace pipeline prewarming.

No archive or scheduling behavior is changed by this diagnostic work.
