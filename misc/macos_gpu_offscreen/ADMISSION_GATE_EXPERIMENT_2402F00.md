# macOS GPU Offscreen first-frame admission gate at `2402f00`

Status: **N=12 passed**, with all twelve processes reaching a valid first frame,
exact compute output, and the same final hash. The gate prevented the earlier
load herd, but it did not remove the underlying single-process startup tail.
The warm batch took 8.596 seconds and its launch span was 8.150 seconds.

The machine-readable companion is
[ADMISSION_GATE_EXPERIMENT_2402F00.json](ADMISSION_GATE_EXPERIMENT_2402F00.json).
This is the one authorized follow-up to the
[fixed-stagger negative result](LAUNCH_STAGGER_EXPERIMENT_2402F00.md). N=16 and
N=24 were not run.

## Exact method

- Godot: `4.7.1.stable.custom_build.2402f00bc`, revision `2402f00bc`.
- Binary SHA-256:
  `cd876a9be41bc2908ddf31ba1752efa2ede10f590092a6d27293bd0a041684bf`.
- Fixture: deterministic 320x240 Metal Forward+ render, shaders, GPU particles,
  post-processing, final compositor readback, and main-`RenderingDevice`
  compute.
- Cache: one sequential cold seed followed by one shared warm round.
- Admission: immediate scheduling with no fixed delay; process `i+1` launched
  only after process `i` emitted a complete marker with the expected schema.
- Gate timeout: 30 seconds per predecessor, fail-closed.
- Guards: 90-second process timeout, active one-minute load limit 15.0, 70%
  aggregate physical-footprint limit, and 3 GiB minimum reclaimable-memory
  estimate.
- Measurement path: public macOS `libproc` at 50 ms, no native-window probe and
  no Metal diagnostic stream.

Before launch there were no other Godot or build processes and load averages
were 1.37/1.45/1.81. The exact binary identity was rechecked. Raw output and the
atomic checkpoint are:

- `/private/tmp/godot-offscreen-perf-gate-2402f00-n12-first-frame-v1/performance_result.json`
- `/private/tmp/godot-offscreen-perf-gate-2402f00-n12-first-frame-v1/performance_checkpoint.json`

## Batch result

The sequential cold seed passed in 9.190 seconds. The warm batch then passed
12/12 cases:

| Metric | Result |
| --- | ---: |
| Batch wall | 8.595973 s |
| Actual launch span | 8.150012 s |
| Adjacent launch interval | 0.225064-5.845496 s |
| Gate-wait sum | 8.135458 s |
| First-frame median / max | 0.2100195 / 5.793018 s |
| Process wall median / max | 0.4571995 / 6.018565 s |
| Peak threads / FDs | 19 / 9 |
| Disk read median / sum | 0 / 573,440 bytes |
| Disk write median / sum | 995,328 / 21,946,368 bytes |
| Lifetime-max physical footprint median | 233,530,304 bytes |
| Peak concurrent physical footprint | 465,094,576 bytes |
| Peak observed aggregate RSS | 390,955,008 bytes |
| Peak one-minute load | 3.478516 of 15.0 |
| Throughput | 1.396002 processes/s |

Every adjacent launch occurred after its named predecessor's valid first-frame
time. Every case exited zero, passed the exact compute comparison, and produced
RGBA8 SHA-256
`869cd1d8f3db143e5553354b85fbd6a97ccffec67117296e28fb53c34c8d192c`.

## Per-process evidence

`Offset` is relative to batch start. `Wait` is time spent behind the
predecessor gate. Hash is abbreviated below; the JSON companion contains the
complete value for every row.

| PID slot | Predecessor | Offset | Gate wait | First frame | Wall | Threads | Read / write bytes | Compute / hash |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | none | 0.000 s | 0 | 0.214 s | 0.473 s | 10 | 0 / 995,328 | pass / `869cd1d8...` |
| 2 | 1 | 0.234 s | 0.232 s | 5.793 s | 6.019 s | 19 | 573,440 / 11,726,848 | pass / `869cd1d8...` |
| 3 | 2 | 6.080 s | 5.844 s | 0.210 s | 0.458 s | 10 | 0 / 995,328 | pass / `869cd1d8...` |
| 4 | 3 | 6.313 s | 0.232 s | 0.207 s | 0.404 s | 9 | 0 / 659,456 | pass / `869cd1d8...` |
| 5 | 4 | 6.538 s | 0.224 s | 0.208 s | 0.404 s | 10 | 0 / 966,656 | pass / `869cd1d8...` |
| 6 | 5 | 6.776 s | 0.237 s | 0.207 s | 0.455 s | 9 | 0 / 995,328 | pass / `869cd1d8...` |
| 7 | 6 | 7.003 s | 0.225 s | 0.215 s | 0.459 s | 9 | 0 / 995,328 | pass / `869cd1d8...` |
| 8 | 7 | 7.232 s | 0.228 s | 0.210 s | 0.456 s | 10 | 0 / 966,656 | pass / `869cd1d8...` |
| 9 | 8 | 7.462 s | 0.229 s | 0.210 s | 0.507 s | 10 | 0 / 995,328 | pass / `869cd1d8...` |
| 10 | 9 | 7.689 s | 0.225 s | 0.209 s | 0.522 s | 9 | 0 / 995,328 | pass / `869cd1d8...` |
| 11 | 10 | 7.916 s | 0.226 s | 0.209 s | 0.405 s | 10 | 0 / 659,456 | pass / `869cd1d8...` |
| 12 | 11 | 8.150 s | 0.233 s | 0.212 s | 0.446 s | 10 | 0 / 995,328 | pass / `869cd1d8...` |

## What the gate changed

Process 2 retained the compiler-shaped tail: 5.793 seconds to first frame,
6.019 seconds wall, 19 peak threads, and 11.7 MB written. The gate did not
admit process 3 during that interval. It waited 5.844 seconds; processes 3-12
then first-framed in 0.207-0.215 seconds with 9-10 peak threads.

This localizes rather than eliminates the tail. In the fixed 100 ms experiment,
eleven processes were admitted before readiness and load reached 15.865, forcing
termination. Here, all twelve completed and peak load stayed at 3.479. Peak
concurrent physical footprint was only about two warmed processes, consistent
with serialized admission plus short drain overlap.

The tradeoff is deliberate throughput loss. Prior no-gate N=12 normal rounds
took 0.987-1.071 seconds, while one prior tail took 7.909 seconds. This gated
round took 8.596 seconds: it is a successful conservative admission policy, not
a latency optimization. The earlier planning estimate of 2.9-6.1 seconds was
exceeded because it did not include a 5.8-second individual tail.

## Scope and decision

For this deterministic fixture, N=12 functional steady state was reachable
without a load spike when admission followed a valid first-frame signal. The
single-PID tail remains, and one round cannot establish a tail distribution.

Use this gate only when avoiding simultaneous startup load is more important
than normal-case throughput. First-frame readiness also does not prove that
lazily compiled shaders, later particle paths, or later compute pipelines are
quiescent. A broader scheduler needs a workload-specific readiness signal.

N=16 and N=24 remain untested and must not be inferred from this result.

## Cleanup and exclusion

After completion there were no task-owned Godot, runner, or scons processes;
load averages were 3.17/1.94/1.97. Declared sibling PID 90577 remained sleeping
with RSS 12,206,080 bytes, two threads, and exact user-plus-system CPU unchanged
at 2,330,030 ns. It was not touched.
