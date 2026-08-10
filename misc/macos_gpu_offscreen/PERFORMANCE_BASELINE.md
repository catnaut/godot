# macOS GPU Offscreen concurrency performance baseline

Status: baseline campaign completed on Apple M5 for source revision `b3e7880a3`.
The safe sustained full-speed recommendation from this run is **8 concurrent
processes**. Twelve and sixteen processes remain functionally correct, but
showed large and irregular startup tails under host contention. Twenty-four
was deliberately not run after the user-impact stop threshold fired.

This document is a host-specific capacity baseline, not a portable promise for
all Macs or projects. The fixture is intentionally small and deterministic.
The concise machine-readable companion is
[PERFORMANCE_BASELINE.json](PERFORMANCE_BASELINE.json).

## Tested build and host

- Godot: `4.7.1.stable.custom_build.b3e7880a3`
- exact binary SHA-256:
  `fe3a55f6a249b3f35085b82ef85e5b4a8f15a97e16a5adbde2ca26902d210564`
- renderer: Metal 4.0, Forward+, Apple M5 (Apple9)
- host: Apple Silicon, 10 logical CPUs, 24 GiB unified memory, macOS 26.5.2
- fixture: 320x240 deterministic scene, spatial/canvas shaders, GPU particles,
  final compositor readback, and main-`RenderingDevice` compute

All performance cases produced the same final RGBA8 SHA-256
`869cd1d8f3db143e5553354b85fbd6a97ccffec67117296e28fb53c34c8d192c`
and the exact expected compute output.

## Measurement separation

Pure performance batches do not inject the NSWindow hook, run a WindowServer
poller, or enable the Metal diagnostic stream. They add only a small fixture
marker after the first fixture-observed completed render frame and sample each
PID through public macOS `libproc` APIs every 50 ms.

The zero-window correctness gate is separate. It passed 16 instrumented
processes: three shared-cache rounds of four plus one isolated-cache round of
four. Across every case:

- `NSWindow`/`NSPanel` initializer calls were zero;
- all-window and onscreen `CGWindowList` observations were empty;
- the process stayed inactive, non-frontmost, and activation-prohibited;
- Surface, swapchain, drawable, `nextDrawable`, and every Present counter were
  zero; and
- Metal submissions, Forward+, final readback, and GPU compute passed.

The correctness result is at
`/private/tmp/godot-offscreen-perf-correctness-b3-v1/concurrency_result.json`.

## Warm-cache results

Values below are ranges across the two shared-cache and two isolated-cache
measured rounds unless noted. RSS and physical footprint are per-process
medians. CPU is consumed CPU time per process, not wall time.

| N | Batch wall | First-frame median | Per-process wall median | CPU | Peak RSS | Lifetime max physical footprint | Batch physical peak | Threads / process | Assessment |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | 0.435-0.542 s | 0.241-0.249 s | 0.435-0.542 s | 5.25-5.52 ms | 185.7-186.3 MiB | 222.2-222.6 MiB | 0.217 GiB | 17-18 | stable |
| 2 | 0.521-0.583 s | 0.241-0.258 s | 0.520-0.581 s | 4.94-5.53 ms | 185.9-186.5 MiB | 222.1-222.5 MiB | 0.433-0.434 GiB | 17-18 | stable |
| 4 | 0.605-0.709 s | 0.354-0.375 s | 0.575-0.650 s | 5.64-6.12 ms | 186.6-186.9 MiB | 222.7-223.2 MiB | 0.870 GiB | 18-19 | stable |
| 8 | 0.741-0.820 s | 0.482-0.501 s | 0.708-0.770 s | 6.33-6.45 ms | 187.0-187.2 MiB | 223.1-223.4 MiB | 1.736-1.743 GiB | 18-19 | stable sweet spot |
| 12 | 1.00-7.97 s | 0.672-3.132 s | 0.979-4.394 s | 6.82-8.21 ms | 186.4-187.1 MiB | 222.7-223.3 MiB | 1.99-2.56 GiB | 19-28 | large tail variance |
| 16 | 1.18-21.59 s | 0.867-9.563 s | 1.122-11.126 s | 6.85-8.69 ms | 186.3-187.0 MiB | 222.7-223.9 MiB | 2.06-3.47 GiB | 18-28 | burst only; one severe tail |

The physical-footprint samples stay close to 223 MiB per warmed process and
therefore scale almost linearly. Memory did not explain the 12/16-process
tails: consumed CPU time also remained small. The observed signal is
contention or scheduling wait in the system/GPU path, but this campaign does
not isolate a single causal subsystem.

At N=12, two rounds were near one second while two rounds stretched to 5.34
and 7.97 seconds. At N=16, three rounds stayed near 1.18-1.26 seconds, while a
shared-cache round stretched to 21.59 seconds with a 21.28-second worst first
frame. This variance is why a capacity decision must use tail latency rather
than only median memory or CPU.

## Shader-cache effect

The runner measures one cold population control and at least two warm rounds,
and records complete cache manifests before and after every batch. Godot does
not expose a direct shader-cache hit counter, so cache reuse is proven by the
same nonempty configured cache path and stable file manifest; timing deltas are
observational rather than invented hit counts.

On the low-contention controls:

| N / cache mode | First frame, cold -> warm | CPU, cold -> warm | Peak RSS, cold -> warm | Physical footprint, cold -> warm |
| --- | ---: | ---: | ---: | ---: |
| 1 shared | 1.520 -> 0.245 s (-83.9%) | 46.8 -> 5.26 ms (-88.8%) | 269.0 -> 186.0 MiB (-30.8%) | 305.3 -> 222.4 MiB (-27.2%) |
| 1 isolated | 0.599 -> 0.248 s (-58.6%) | 46.0 -> 5.45 ms (-88.2%) | 262.3 -> 185.9 MiB (-29.1%) | 298.8 -> 222.3 MiB (-25.6%) |
| 4 shared | 1.209 -> 0.372 s (-69.3%) | 48.8 -> 6.05 ms (-87.6%) | 260.2 -> 186.9 MiB (-28.2%) | 294.4 -> 223.2 MiB (-24.2%) |
| 4 isolated | 1.152 -> 0.356 s (-69.1%) | 52.1 -> 5.66 ms (-89.1%) | 255.3 -> 186.7 MiB (-26.9%) | 285.6 -> 222.8 MiB (-22.0%) |

Cold compilation is both expensive and disruptive. The runner therefore
defaults to one cold seed process. For an isolated-cache comparison of the
same project/build/GPU, it clones that validated cache byte-for-byte before
the warm measurement. `--cache-seed-strategy concurrent` remains available as
an explicit stress mode, but is not the low-impact default.

## User-impact stop and 24-process decision

An early cold-concurrent N=12 experiment pushed the one-minute load average to
52.62 on the 10-CPU host, above the configured prelaunch threshold of 15. The
campaign was terminated immediately, all process groups were verified gone,
and the seed strategy was changed. This is useful negative evidence: launching
many cold shader compilers at once is not acceptable merely because memory is
available.

The bounded runner uses:

- a maximum requested process count;
- a 90-second hard batch timeout;
- a 70% of physical RAM aggregate process-footprint limit;
- at least 3 GiB estimated reclaimable memory before launch;
- a one-minute load threshold of 1.5 per logical CPU;
- finite cooldown and cooldown timeout; and
- process-group TERM/KILL cleanup plus an atomic per-batch checkpoint.

Twenty-four processes were skipped. The N=12/16 load and latency evidence had
already crossed the “noticeable user impact” criterion even though the memory
hard limit had not fired.

## Capacity recommendation

For parallel agents on this audited host:

1. Use 8 as the default active Metal Offscreen process cap.
2. Admit 9-16 only as a bounded burst when load, memory, and recent first-frame
   tail latency remain healthy; immediately fall back to 8 after a tail spike.
3. Do not launch cold shader-cache population concurrently. Warm sequentially,
   or reuse a cache only when the exact project/build/device cache identity is
   valid.
4. Keep correctness probes out of the measured hot path. Run them as a
   periodic or release gate.
5. For materially higher density, prefer a persistent worker/process pool or
   engine-level resource sharing over adding processes: the warmed baseline is
   still about 223 MiB physical footprint and roughly 18 threads per process.

These are policy recommendations derived from this fixture. A scheduler should
calibrate independently for larger viewports, heavier scenes, and compute-heavy
agents.

## Resource API and known gap

- RSS, virtual size, thread count: `proc_pidinfo(PROC_PIDTASKINFO)`
- file-descriptor count: `proc_pidinfo(PROC_PIDLISTFDS)`
- current/lifetime-max physical footprint, CPU time, and I/O:
  `proc_pid_rusage(RUSAGE_INFO_V4)`

These are public macOS APIs. The runner does **not** report GPU memory because
it has no supported public per-process Metal allocation counter. RSS and
physical footprint are not relabeled as GPU memory.

## Runner

The machine-readable runner is
`misc/macos_gpu_offscreen/run_performance_baseline.py`. Example:

```sh
python3 misc/macos_gpu_offscreen/run_performance_baseline.py \
  --godot /path/to/exact/godot.arm64 \
  --output-dir /private/tmp/godot-offscreen-perf \
  --levels 1,2,4,8,12,16 \
  --rounds 2 \
  --cache-modes shared,isolated \
  --cache-seed-strategy single_then_clone \
  --sample-interval-ms 50 \
  --timeout 90 \
  --correctness-probe-build-dir /private/tmp/godot-window-probe
```

The output directory contains an atomically replaced
`performance_checkpoint.json`, final `performance_result.json`, generated
`performance_report.md`, complete per-process logs/artifacts, and preserved
cache paths for audit.
