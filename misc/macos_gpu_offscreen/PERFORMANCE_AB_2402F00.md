# macOS GPU Offscreen performance comparison at `2402f00`

Status: the optimization substantially lowers normal per-process thread peaks,
but it does not stabilize the N=12/N=16 startup tail. The audited scheduler
recommendation therefore remains **8 full-speed processes by default**, with
9-16 admitted only as bounded adaptive bursts. N=24 was not run.

This is an additive comparison. It does not replace or rewrite the original
[baseline report](PERFORMANCE_BASELINE.md) or its
[machine-readable summary](PERFORMANCE_BASELINE.json). The machine-readable
companion for this comparison is
[PERFORMANCE_AB_2402F00.json](PERFORMANCE_AB_2402F00.json).

## Exact inputs

- Baseline: `4.7.1.stable.custom_build.b3e7880a3`, revision `b3e7880a3`,
  SHA-256
  `fe3a55f6a249b3f35085b82ef85e5b4a8f15a97e16a5adbde2ca26902d210564`.
- Optimized: `4.7.1.stable.custom_build.2402f00bc`, revision `2402f00bc`,
  SHA-256
  `cd876a9be41bc2908ddf31ba1752efa2ede10f590092a6d27293bd0a041684bf`.
- Optimized build: macOS arm64 `target=template_debug tests=no
  disable_path_overrides=no metal=yes vulkan=no angle=no accesskit=no`.
- Host: Apple M5 (Apple9), 10 logical CPUs, 24 GiB unified memory, macOS
  26.5.2.
- Fixture: the same deterministic 320x240 Metal Forward+ scene, shaders, GPU
  particles, post-processing, final compositor readback, and main-
  `RenderingDevice` compute test.

Every valid performance case returned the exact final RGBA8 SHA-256
`869cd1d8f3db143e5553354b85fbd6a97ccffec67117296e28fb53c34c8d192c`
and the expected compute result. Both builds used the same runner, 50 ms public
`libproc` sampling, one cold seed followed by cache cloning, and two shared plus
two isolated warm rounds per level. Native-window and Metal diagnostic probes
were kept out of the timed batches and run separately as a correctness gate.

Valid optimized raw results are preserved at:

- `/private/tmp/godot-offscreen-perf-opt-2402f00-low-v1/performance_result.json`
  for N=1/4/8;
- `/private/tmp/godot-offscreen-perf-opt-2402f00-high-v2/performance_result.json`
  for N=12/16; and
- `/private/tmp/godot-offscreen-perf-opt-2402f00-correctness-v2/concurrency_result.json`
  for the strict four-process gate.

`/private/tmp/godot-offscreen-perf-opt-2402f00-high-v1` is deliberately
invalidated: it overlapped an unrelated active windowed Godot workload and saw
a load average near 78. None of its timings enter this comparison.

## Warm A/B result

Ranges cover all four warm rounds at each level. RSS and lifetime-max physical
footprint are per-process medians. CPU is consumed CPU time per process. The
N=1 optimized range includes the preserved outlier described below.

| N | Batch wall, baseline -> optimized | First-frame median, baseline -> optimized | CPU, baseline -> optimized | Peak RSS, baseline -> optimized | Physical footprint, baseline -> optimized | Peak threads, baseline -> optimized |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 0.435-0.542 -> 0.437-6.469 s | 0.241-0.249 -> 0.211-6.211 s | 5.25-5.52 -> 4.62-8.89 ms | 185.7-186.3 -> 185.7-190.7 MiB | 222.2-222.6 -> 221.8-227.0 MiB | 17-18 -> 9-19 |
| 4 | 0.605-0.709 -> 0.571-0.587 s | 0.354-0.375 -> 0.324-0.326 s | 5.64-6.12 -> 5.34-5.51 ms | 186.6-186.9 -> 186.1-186.7 MiB | 222.7-223.2 -> 222.3-222.5 MiB | 18-19 -> 10-11 |
| 8 | 0.741-0.820 -> 0.748-0.825 s | 0.482-0.501 -> 0.482-0.510 s | 6.33-6.45 -> 6.24-6.52 ms | 187.0-187.2 -> 186.4-186.9 MiB | 223.1-223.4 -> 222.6-223.1 MiB | 18-19 -> 10 |
| 12 | 1.003-7.972 -> 0.987-7.909 s | 0.672-3.132 -> 0.677-2.298 s | 6.82-8.21 -> 6.90-7.32 ms | 186.4-187.1 -> 186.0-187.1 MiB | 222.7-223.3 -> 222.3-223.8 MiB | 19-28 -> 10-21 |
| 16 | 1.181-21.594 -> 1.171-28.760 s | 0.867-9.563 -> 0.840-7.957 s | 6.85-8.69 -> 6.76-8.10 ms | 186.3-187.0 -> 185.7-186.2 MiB | 222.7-223.9 -> 222.2-223.0 MiB | 18-28 -> 10-21 |

Normal N=4 latency improved and N=8 performance is effectively unchanged.
The strongest repeatable optimization signal is the typical thread peak: N=4
fell from 18-19 to 10-11 and all four N=8 rounds peaked at 10, roughly a
42-47% reduction. Warm memory moved by only about 0-1 MiB per process, while
consumed CPU remained in the same narrow millisecond range.

One N=1 shared warm round took 6.469 seconds, with a 6.211-second first frame,
despite only 8.89 ms of consumed CPU. The other three optimized N=1 rounds took
0.437-0.556 seconds and first-framed in 0.211-0.228 seconds. The outlier is
preserved rather than silently discarded; it is another wait-time observation,
not evidence of extra CPU work.

## N=12/N=16 tail decision

At N=12, three optimized rounds stayed near one second; isolated round 2 took
7.909 seconds with a 7.572-second worst first frame. The baseline likewise had
two near-one-second rounds and two tails at 5.34 and 7.97 seconds. The observed
optimized tail frequency improved in this small sample, but the tail itself did
not disappear.

At N=16, three optimized rounds took 1.171-1.210 seconds. Shared round 1 took
28.760 seconds and its worst first frame took 28.404 seconds. The baseline had
three near-1.2-second rounds and one 21.594-second tail. Because the optimized
worst batch is longer, N=16 cannot be called stable or promoted to the default.

Memory and consumed CPU again do not explain these long walls: the optimized
tail rounds remained near 223 MiB physical footprint per process and 8.10 ms
median consumed CPU. The evidence supports system/GPU/scheduling wait, but this
campaign does not attribute it to a single subsystem.

N=24 was skipped. The required condition for considering it—stable N=12/N=16
load and tail latency—was not met, and running it would add user impact without
changing the scheduler decision.

## Cache observation

Shared and isolated cache paths were both tested. The runner verifies a
nonempty cache before each warm batch and records a stable manifest; Godot has
no direct shader-cache hit counter, so no inferred number is reported as a hit
count. On N=1/4/8 controls, warm-cache consumed CPU was 81-88% lower than the
cold seed and ordinary startup also improved materially. At high concurrency,
one tail occurred in shared mode and one in isolated mode, so this sample shows
no systematic warm-path advantage for either topology.

The optimized strict gate emitted the same 71 shader-cache files totaling
1,785,192 bytes. The current Metal backend still exposes no persistent pipeline
cache for this test.

## Declared external idle exclusion

PID 90577 was an orphaned windowed baseline process in sibling worktree
`/Users/cat/Code/godot/godot-off-screen-rending-2`, started at 2026-08-09
14:03:41 +08:00. It had PPID 1, its own PGID 90577, and executable
`bin/godot.macos.editor.dev.arm64`. The orchestrator explicitly prohibited
terminating it.

It was accepted only as a declared idle exclusion: state stayed `Ss`, RSS stayed
12,206,080 bytes, thread count stayed 2, and exact `libproc` user plus system CPU
remained 2,330,030 ns before and after the valid N=12/N=16 campaign, a measured
delta of zero. Any activity or any additional Godot process would have
invalidated the retry.

## Separate strict gate and activation-probe qualification

The final optimized strict gate passed one round of four concurrent processes
in 2.791 seconds. Across all four cases:

- `NSWindow`/`NSPanel` initializer calls were zero;
- all-list and onscreen `CGWindowList` counts were zero;
- the documented activation-policy set was exactly `Prohibited` (`2`), and the
  process was never active or frontmost;
- Surface, swapchain, drawable, `nextDrawable`, and Present counters were zero;
- each process made 24 Metal command-queue submissions; and
- Forward+, GPU compute, and the exact final hash passed.

An earlier probe run observed raw activation policy `-1` before the same process
settled at `Prohibited` (`2`). The macOS SDK documents only `Regular` (`0`),
`Accessory` (`1`), and `Prohibited` (`2`). Probe schema 2 therefore records the
transient unavailable `-1` sample separately from documented policies. The gate
still requires the complete documented-policy set to be exactly `[2]`, fails on
`0` or `1`, fails on every other undocumented value, and fails if no valid
`Prohibited` sample is seen. Synthetic tests cover each branch. The final gate
saw zero transient or unexpected values.

## Recommendation

Keep the host policy from the original baseline:

1. Default to 8 simultaneous full-speed Metal Offscreen processes.
2. Use 9-16 only as bounded adaptive bursts guarded by load, memory, and recent
   first-frame tail latency.
3. Populate cold shader caches serially; do not launch a cold compiler storm.
4. Keep strict zero-window probes as a release/periodic gate outside performance
   timing.
5. Do not infer GPU memory from RSS or physical footprint. No supported public
   per-process Metal allocation counter was available to this runner.
