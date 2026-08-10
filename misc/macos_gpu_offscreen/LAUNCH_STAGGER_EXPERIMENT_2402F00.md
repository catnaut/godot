# macOS GPU Offscreen launch-stagger experiment at `2402f00`

Status: **stopped by the active-load hard guard**. A fixed 100 ms launch
interval is not a general solution to the observed startup/compiler herd. The
runner achieved the requested spacing, but the first N=12 warm round pushed the
one-minute load average to 15.87 on a 10-logical-CPU host, above the configured
15.00 limit. It terminated the exact live process groups and did not start the
second round, N=16, 250 ms, or N=24.

The machine-readable companion is
[LAUNCH_STAGGER_EXPERIMENT_2402F00.json](LAUNCH_STAGGER_EXPERIMENT_2402F00.json).
This is an additive negative-result report; it does not alter the original
[performance baseline](PERFORMANCE_BASELINE.md) or the previous
[optimization A/B](PERFORMANCE_AB_2402F00.md).

## Exact build and method

- Godot: `4.7.1.stable.custom_build.2402f00bc`, revision `2402f00bc`.
- Binary SHA-256:
  `cd876a9be41bc2908ddf31ba1752efa2ede10f590092a6d27293bd0a041684bf`.
- Fixture: deterministic 320x240 Metal Forward+ scene, shaders, GPU particles,
  post-processing, final compositor readback, and main-`RenderingDevice`
  compute.
- Cache: shared warm cache, populated by one sequential cold seed process.
- Timed path: no native-window probe and no Metal diagnostics.
- Sampling: public macOS `libproc` every 50 ms; 90-second process timeout;
  70% aggregate physical-footprint limit; 3 GiB minimum reclaimable-memory
  estimate; one-minute load hard limit 15.00.

Raw artifacts are preserved at:

- `/private/tmp/godot-offscreen-perf-stagger-2402f00-n8-0ms-v1/performance_result.json`;
- `/private/tmp/godot-offscreen-perf-stagger-2402f00-n12-100ms-v1/performance_result.json`;
- `/private/tmp/godot-offscreen-perf-opt-2402f00-low-v1/performance_result.json`
  for the prior N=8 reference; and
- `/private/tmp/godot-offscreen-perf-opt-2402f00-high-v2/performance_result.json`
  for the prior N=12 reference.

## Runner qualification

`--launch-stagger-ms` defaults to zero. A positive value sets the minimum
target interval between the actual successive `Popen` calls. It is not a
one-time sleep before a burst. While waiting, the runner continues sampling all
already-launched PIDs, so early processes do not disappear before their thread,
CPU, footprint, and I/O measurements are collected.

Every batch now records:

- scheduled and actual monotonic launch offsets;
- wall-clock launch timestamps in nanoseconds;
- every actual adjacent-launch interval and the complete launch span;
- per-process launch sequence and timing; and
- peak active-batch load alongside the existing footprint hard guard.

The default `0 ms` and `--launch-gate=none` path still launches immediately.
Synthetic tests cover that default, minimum-interval scheduling, the active
load stop, partial first-frame markers, and the fail-closed first-frame gate
described below.

The fixed-delay form is explicit:

```sh
python3 misc/macos_gpu_offscreen/run_performance_baseline.py \
  --godot /path/to/exact/godot.arm64 \
  --output-dir /private/tmp/godot-offscreen-perf-stagger \
  --levels 12 \
  --rounds 2 \
  --cache-modes shared \
  --launch-stagger-ms 100
```

The designed gate adds `--launch-gate first-frame
--launch-gate-timeout 30`; it was not executed for this report.

## N=8 immediate sanity

The fresh no-stagger run passed both eight-process warm rounds, with the exact
RGBA8 hash
`869cd1d8f3db143e5553354b85fbd6a97ccffec67117296e28fb53c34c8d192c`
and exact compute output in all cases. It also reproduced the stochastic first
warm-round tail:

| Round | Launch span | Batch wall | First-frame median / max | Process wall median / max | Threads | Disk read median / sum | Disk write median / sum | Peak load |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| warm 1 | 14.7 ms | 6.402 s | 1.924 / 6.115 s | 2.553 / 6.396 s | 19 | 11.36 / 71.77 MB | 1.00 / 18.48 MB | 3.28 |
| warm 2 | 15.7 ms | 0.824 s | 0.494 / 0.504 s | 0.701 / 0.812 s | 10 | 0 / 0.008 MB | 1.00 / 7.93 MB | 3.28 |

The four earlier optimized N=8 warm rounds were 0.748-0.825 seconds, with
0.482-0.510-second first-frame medians and a thread peak of 10. The new second
round matches that envelope, while the new first round does not. Its much
higher process disk-read totals correlate with the tail, but `proc_pid_rusage`
cannot identify those bytes specifically as Metal compiler I/O, so the report
does not claim causation.

## N=12 at 100 ms: guard stop

The sequential cold seed passed. In warm round 1, all twelve launch calls were
spaced by 102.9-162.3 ms, giving a 1.406-second launch span. The requested
spacing therefore worked mechanically.

It did not solve admission contention. Process 1 completed normally in 0.959
seconds, first-framed in 0.266 seconds, passed compute, and produced the exact
hash. Processes 2-12 still had no valid first-frame marker 4.705-6.003 seconds
after their respective launches. Their observed thread peaks reached 16. At
the stop point, aggregate process disk reads were 3,465,216 bytes and writes
were 12,201,984 bytes.

The one-minute load rose from 5.54 before the warm batch to 15.865. The runner
immediately marked the batch failed, sent TERM only to the eleven live process
groups, observed exit `-15`, wrote the atomic result/checkpoint, and verified no
task-owned Godot or runner remained. The declared sibling PID 90577 stayed
sleeping, with exact user-plus-system CPU unchanged at 2,330,030 ns.

The reported 6.112-second batch duration is time-to-guard, not a completed
performance result. There is no valid first-frame median or completed batch
wall for N=12/100 ms, and none is invented. For comparison, the prior
no-stagger N=12 sample had three near-one-second rounds and one 7.909-second
tail. This stopped batch does not demonstrate an improvement over that sample.

## Stop decision

The active-load threshold was the experiment's user-impact boundary, not a
retry condition. Consequently:

- N=12 warm round 2 was not started;
- N=12 at 250 ms was not started;
- N=16 at either 100 or 250 ms was not started; and
- N=24 remained prohibited.

A 250 ms delay might behave differently, but it was not measured and is not
assumed to work. The defensible conclusion is narrower and negative: a fixed
100 ms spacing is insufficient, and fixed delays alone do not provide a
readiness signal.

## Designed, not run: first-frame admission gate

The runner also implements `--launch-gate=first-frame`, defaulting to `none`.
Under this mode, process `i+1` launches only after process `i` has written a
complete one-line marker with the expected fixture schema. A configured fixed
stagger remains a second lower bound, so both conditions must be satisfied.

`--launch-gate-timeout` defaults to 30 seconds and may not exceed the process
timeout. The gate fails closed when:

- the marker remains missing or partial until timeout;
- the marker JSON has the wrong schema;
- the predecessor exits without a valid marker; or
- the active load or footprint guard fires.

On failure, no later process is launched and all currently live task process
groups are cleaned up. This mode was deliberately not run in this campaign.

### Expected batch cost

The planning model is approximately the sum of the first `N-1` predecessor
first-frame times plus the final process drain time. Using 0.21-0.50 seconds as
the ordinary warm marker range and 0.55 seconds for final drain gives:

| N | Estimated warm batch wall |
| ---: | ---: |
| 8 | 2.0-4.1 s |
| 12 | 2.9-6.1 s |
| 16 | 3.7-8.1 s |

These are admission-planning estimates, not measurements. A single stuck
predecessor adds at most the configured gate timeout before the batch stops;
the runner does not continue and accumulate one timeout per remaining slot.

### Generality boundary

The first-frame gate is a targeted experiment, not a universal scheduler:

- it requires the fixture marker or equivalent explicit application
  instrumentation;
- first frame does not prove that lazily compiled later shaders, particles, or
  later compute pipelines are quiescent;
- it deliberately serializes startup and reduces throughput;
- long-running projects can overlap after first frame and may require a
  stronger readiness definition; and
- a crashing or hung predecessor blocks later admission until fail-closed
  cleanup.

## Correctness boundary

All normally completed experiment cases preserved the exact hash and compute
result. A new strict post-experiment gate was not started because the active
load threshold required the task to remain idle. The latest separate strict
four-process result before this experiment remains
`/private/tmp/godot-offscreen-perf-opt-2402f00-correctness-v2/concurrency_result.json`
and passed zero-window, zero-present, Metal submission, compute, and hash checks.
