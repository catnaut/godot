# macOS GPU offscreen validation tools

For build, launch, GDScript final-output readback, resize, supported scope, and
troubleshooting, start with the implemented-mode
[user guide](../../platform/macos/GPU_OFFSCREEN_MODE.md). This directory
contains the deeper validation and historical evidence used by that guide.

The offscreen-only worker-pool and frame-pacing defaults, including project and
command-line overrides, can be checked against a built binary with:

```sh
python3 misc/macos_gpu_offscreen/test_runtime_defaults.py \
  --godot /path/to/godot.macos.editor.dev.arm64
```

The matrix exercises both `--gpu-offscreen` and the equivalent explicit
`--display-driver macos-offscreen` entry point. Every Godot child has a
30-second hard timeout and isolated process-group TERM/KILL cleanup; adjust the
per-case limit with `--timeout SECONDS`.

Add `--include-window-control` to create a short-lived ordinary macOS window
and confirm that normal mode retains its unlimited frame-rate default.

## Current runtime policy

The integration defaults are deliberately narrow:

- GPU offscreen uses two worker-pool threads only when
  `threading/worker_pool/max_threads < 0` (the automatic default). Any
  nonnegative project value and every ordinary macOS run are unchanged.
- With no CLI override, a positive `application/run/max_fps` is retained. If
  that project setting is `0`, GPU offscreen falls back to 240 FPS. An explicit
  positive `--max-fps` overrides the project, while explicit `--max-fps 0`
  opts out and restores unlimited throughput. Ordinary window mode is
  unchanged.
- The startup gate is disabled unless both an offscreen entry point and
  `--gpu-offscreen-startup-gate <absolute-path>` are supplied. Optional
  `--gpu-offscreen-startup-gate-timeout <seconds>` accepts 1 through 3600 and
  defaults to 60 seconds.

The gate accepts either `--gpu-offscreen` or
`--display-driver macos-offscreen`. It fails closed if it cannot validate or
acquire the private POSIX lock or start its watchdog. The timeout bounds both
acquisition and the holder lease; lease expiry releases the lock without
terminating the holder. The lock is normally released after the first real
post-draw boundary and completion of every Metal source-library compile
submitted in that wave. Use a current-user `0700` directory and one shared
absolute path, for example:

```sh
install -d -m 700 /private/tmp/godot-offscreen-gate-$UID
/path/to/godot --gpu-offscreen \
  --gpu-offscreen-startup-gate \
    /private/tmp/godot-offscreen-gate-$UID/startup.lock \
  --gpu-offscreen-startup-gate-timeout 60 \
  --path /absolute/path/to/project
```

On the audited Apple M5 host, schedule at most **8 simultaneous full-speed
workers** by default. A historical scheduler-side first-frame admission run
(broader than the current engine POSIX source-wave gate) reached correct N=12
steady state with 12/12 passes, 8.596-second batch wall, 5.793-second maximum
first frame, and a remaining single-PID compiler tail. N=16 was not stable in
the no-gate campaign, and N=16/N=24 were not run with admission. These results
support bounded, monitored N=12 deployment experiments, not a higher default
or an N=16/N=24 claim.

The deterministic Metal/Forward+ scene, main-`RenderingDevice` compute test,
pre-final root-viewport diagnostic, offscreen logical-screen final-output
readback, and comparison runner are documented in
[GPU_FIXTURE.md](GPU_FIXTURE.md). The tools below provide the independent
native-window probes used alongside that GPU fixture.

The four/eight-process shared-cache, isolated-cache, WindowServer, activation,
Metal-diagnostic, and deterministic-output stress gate is documented in
[CONCURRENCY_STRESS.md](CONCURRENCY_STRESS.md).

The low-disturbance 1/2/4/8/12/16-process capacity runner, public macOS process
resource metrics, cache-seeding strategy, safety thresholds, audited results,
and scheduler recommendation are documented in
[PERFORMANCE_BASELINE.md](PERFORMANCE_BASELINE.md). Run it separately from the
strict probes so WindowServer polling does not contaminate timing. Metal
diagnostics are also disabled by default; `--metal-diagnostics` enables only
the exit-time aggregate report for a focused diagnostic campaign.

The additive optimization A/B at revision `2402f00`, including exact warm
N=1/4/8/12/16 results, the declared external idle-process exclusion, the
N=12/N=16 tail decision, and the final strict four-process gate, is in
[PERFORMANCE_AB_2402F00.md](PERFORMANCE_AB_2402F00.md) with a
[machine-readable companion](PERFORMANCE_AB_2402F00.json). The original
baseline files remain unchanged.

The follow-up launch-admission experiment, its active-load guard stop, the
negative 100 ms fixed-stagger result, and the first-frame gate that was only
designed (not run) during that campaign are documented in
[LAUNCH_STAGGER_EXPERIMENT_2402F00.md](LAUNCH_STAGGER_EXPERIMENT_2402F00.md)
with its
[machine-readable companion](LAUNCH_STAGGER_EXPERIMENT_2402F00.json).

The later, single authorized N=12 execution of that scheduler-side first-frame
gate, including every launch dependency, per-process timing/resource result,
the localized compiler tail, and its throughput/scope boundary, is in
[ADMISSION_GATE_EXPERIMENT_2402F00.md](ADMISSION_GATE_EXPERIMENT_2402F00.md)
with its
[machine-readable companion](ADMISSION_GATE_EXPERIMENT_2402F00.json).

The independent tail analysis and opt-in MTLLibrary/pipeline aggregate probe
are documented in [TAIL_LATENCY_DIAGNOSTICS.md](TAIL_LATENCY_DIAGNOSTICS.md).

Example capacity run:

```sh
python3 misc/macos_gpu_offscreen/run_performance_baseline.py \
  --godot /path/to/exact/godot.arm64 \
  --output-dir /private/tmp/godot-offscreen-perf \
  --levels 1,2,4,8,12,16 \
  --rounds 2 \
  --cache-modes shared,isolated \
  --cache-seed-strategy single_then_clone
```

The runner records an atomic checkpoint after every bounded batch. It defaults
to one cold cache-population process and byte-for-byte clones for identical
isolated-cache controls; full-concurrency cold compilation is an explicit
stress option, not the default. A partial first-frame marker is retried on the
next sample because file creation can become visible before its one-line JSON
write completes.

The final compositor output readback boundary, normal-window reference capture,
and resize/parity validation contract are documented in
[READBACK_PARITY_AUDIT.md](READBACK_PARITY_AUDIT.md). The runner's strict
`CAMetalDrawable` manifest, frame-matching, BGRA normalization, and comparison
rules are in
[FINAL_OUTPUT_PARITY_CONTRACT.md](FINAL_OUTPUT_PARITY_CONTRACT.md).

The warm-cache Metal shader startup path, its exact 311 source-library request
accounting, immediate-versus-lazy N=1/N=4 results, and safer optimization
candidates are documented in
[METAL_SHADER_STARTUP_AUDIT.md](METAL_SHADER_STARTUP_AUDIT.md).

No experimental shader-startup shortcut is enabled by default. Whole-driver
lazy loading reduced source calls to 179 but regressed cold startup and produced
one incomplete first settled N=4 frame. `MTLBinaryArchive` cannot by itself
remove the preceding `newLibrary(source)` work. A per-process compile limiter
has only inconclusive N=1 evidence (cap 1 was much slower; cap 2/3 never
waited). Fixed 100 ms staggering crossed the load guard, and larger stagger or
N=16/N=24 cases were not run. The maintained opt-in mechanism is the startup
gate above.

Export shader baking (`shader_baker/enabled=true` in the macOS export preset)
remains a candidate, not a deployment default. A binary container requires
full Xcode tools (`xcrun -sdk macosx metal` and `metal-dsymutil`). This host had
Command Line Tools only; its bounded negative control reached 14% of 339 bake
steps, crossed the load guard, reported SPIR-V-only fallback, and produced no
final PCK. It therefore supplied no `library_size > 0`, runtime binary-load,
or parity evidence.

## Native-window probes

These development-only tools provide two independent checks for the strict
macOS GPU offscreen invariant: the target process must not initialize an
`NSWindow`/`NSPanel`, and WindowServer must never publish a window owned by its
PID. They do not change Godot engine behavior and do not hide or minimize any
window.

The probes are intended for unsigned local DEV/integration binaries. They use
only the macOS SDK, system Clang, CoreGraphics, AppKit, Foundation, and the
Python standard library. PyObjC, a virtual display, and GUI automation are not
required.

## Build

```sh
GODOT_WINDOW_PROBE_BUILD_DIR=/private/tmp/godot-window-probe \
  misc/macos_gpu_offscreen/build_window_probe.sh
```

The explicit build directory must be an absolute, empty, non-symlink path.
Concurrent builders cannot share it. Without
`GODOT_WINDOW_PROBE_BUILD_DIR`, the script uses a private `mktemp` directory
and removes the diagnostic artifacts on exit; use an explicit directory when
the binaries must survive for a later runner invocation.

This creates:

- `libgodot_nswindow_probe.dylib`, a `DYLD_INSERT_LIBRARIES` probe installed
  before `main()`;
- `cg_window_probe`, a PID-filtered `CGWindowListCopyWindowInfo` poller.

The injected library hooks `NSWindow` and `NSPanel` initializers (`init`,
`initWithCoder:`, both public content-rectangle variants, and
`initWithWindowRef:` when present). Nested initializer delegation is counted
once. It writes JSON Lines immediately and supports two modes:

- `count`: record calls and continue, used to prove that the positive control
  is observable;
- `abort`: write the event, print a backtrace, and call `_exit(86)` before the
  initializer proceeds.

The CoreGraphics poller makes separate `kCGWindowListOptionAll` and
`kCGWindowListOptionOnScreenOnly` queries. Its one-line JSON result reports
maximum counts and every observed WindowServer window ID for the PID. It also
samples the target's AppKit activation policy and active state plus the
workspace's frontmost PID without mutating any of them. Probe schema 2 keeps
the early-registration unavailable value `-1` separate from the three
documented activation policies, while preserving its sample count. The strict
assertion uses the `all` count, so hidden, minimized, and off-screen entries are
failures
too. `--expect any` accepts any all-list entry, while `--expect onscreen` waits
for an entry in the onscreen query.

## Run one command

The runner starts the child in its own process group, runs both probes, emits a
single machine-readable JSON result, and guarantees TERM/KILL cleanup on an
observation or execution timeout. A tested project should normally exit by
itself before `--timeout`; a runner-terminated child is reported as a failure.

```sh
python3 misc/macos_gpu_offscreen/run_window_probe.py \
  --dylib /private/tmp/godot-window-probe/libgodot_nswindow_probe.dylib \
  --cg-probe /private/tmp/godot-window-probe/cg_window_probe \
  --guard-mode abort \
  --initializer-expectation zero \
  --window-expectation none \
  --cwd /path/to/self-terminating-project \
  --timeout 10 \
  -- /path/to/godot --gpu-offscreen
```

For diagnostics, use `--guard-mode count`. Either check can be used by itself
with `--initializer-expectation ignore`/no `--dylib` or
`--window-expectation ignore`/no `--cg-probe`.

The low-level external poller is independently usable:

```sh
/private/tmp/godot-window-probe/cg_window_probe \
  --pid 12345 --expect none --timeout-ms 5000 --interval-ms 20
```

## Positive and negative controls

Run all controls against an existing local Godot DEV/template binary:

```sh
python3 misc/macos_gpu_offscreen/run_controls.py \
  --godot /path/to/godot.macos.template_debug.arm64 \
  --build-dir /private/tmp/godot-window-probe
```

The suite requires all of the following:

1. `--version` initializes zero windows and owns zero WindowServer entries.
2. `--help` initializes zero windows and owns zero WindowServer entries.
3. The included ordinary project initializes at least one window and is seen
   by both the all and onscreen WindowServer polls.
4. The same ordinary project exits with code 86 when the abort guard is used.

The fixture creates a normal visible Godot window and exits after 1.5 seconds.
It is a probe positive control, not an implementation technique for offscreen
mode. Export templates compiled with path overrides disabled can prefer a
project/PCK beside the executable over the fixture working directory. Such a
binary is still a valid native-window positive control, but use an editor/DEV
binary that honors the working directory when the exact included fixture must
be exercised.

## Platform limitations

- macOS can strip or reject `DYLD_INSERT_LIBRARIES` for platform binaries,
  hardened-runtime binaries, or binaries enforcing library validation. The
  runner requires a `probe_ready` record and fails clearly when injection did
  not occur. Use an unsigned/local integration build or a test signing setup
  that permits injection; do not weaken production signing.
- Method replacement is installed before Godot's `main()`, but it cannot
  observe an `NSWindow` created by an earlier image initializer. The independent
  WindowServer poller reduces this blind spot. The base-class hooks also cannot
  force a third-party subclass override to call `super`; its resulting native
  window is still visible to the external poller.
- `CGWindowListCopyWindowInfo` is intentionally used because the contract
  requires all WindowServer entries, not pixels. On macOS versions that limit
  this API, a null query is an error rather than a zero-window result. Window
  titles are not read, and Screen Recording permission is normally unnecessary
  for PID/window-number metadata. Some command sandboxes block WindowServer
  access entirely; run this integration check in the logged-in macOS session.
- Polling cannot prove the absence of an entry whose entire lifetime falls
  between samples. The in-process guard covers Godot/AppKit initializer paths;
  reduce `--poll-interval-ms` for stress runs.
- The tools prove native-window absence only. Metal Surface, swapchain,
  drawable, and present counters are separate engine instrumentation gates.

## Metal Surface/drawable/present diagnostics

Development and integration runs can opt in to one process-exit JSON report:

```sh
GODOT_MTL_DIAGNOSTICS=1 /path/to/godot --version
```

The stable `godot_metal_runtime_diagnostics_v1` object is written to stderr.
It includes an explicit Metal context status plus thread-safe cumulative counts
for context window and Surface creation, layer-backed Surface kinds, swapchain
creation/acquisition, `CAMetalLayer::nextDrawable()`, both Metal present API
paths, actual drawable-presented callbacks, total command-queue submissions,
and swapchain-bearing execute-and-present calls. The counter names describe API
events rather than inferring whether a process is in GPU offscreen mode.
Multiple logical windows accumulate in the same report.

For an actual offscreen project, use:

```sh
GODOT_MTL_DIAGNOSTICS=1 \
  /path/to/godot --gpu-offscreen --path /absolute/path/to/project
```

The additive resource and shader fields include current/peak Metal allocation,
command buffers in flight, logical screen bytes, process RSS/physical
footprint/virtual bytes/threads/file descriptors/CPU time, source compile and
binary load counts and timings, in-memory library hits/misses, unique/reused
source hashes and their 64-bit fingerprint, and render/compute pipeline counts
and timings. Use the exact `*_peak` fields for sizing; teardown can make a
`current` field zero.

The capacity runner can attach the same exit record to each case without
enabling any per-event log stream:

```sh
python3 misc/macos_gpu_offscreen/run_performance_baseline.py \
  --godot /path/to/godot \
  --output-dir /new/diagnostic/directory \
  --levels 1,4 --rounds 2 --cache-modes shared \
  --max-processes 4 --metal-diagnostics
```

Diagnostics are disabled unless `GODOT_MTL_DIAGNOSTICS` is exactly `1`; the
default path emits nothing and does not attach drawable callbacks. The report
uses `atexit`, so it covers ordinary exits and handled initialization failures,
but not crashes, `_exit()`, `std::_Exit()`, or forced termination.

Run the supplied negative and positive controls against a Metal-enabled DEV or
editor binary:

```sh
python3 misc/macos_gpu_offscreen/run_metal_diagnostics.py \
  --godot /path/to/godot.macos.editor.dev.arm64
```

The script requires default `--version` to remain silent, diagnostic `--help`
and `--version` to report `not_initialized` with all-zero counters, and the
ordinary Forward+ window fixture to exercise a layer-backed Surface,
`nextDrawable`, a present API path, a presented callback, and a swapchain-bearing
execute-and-present call. The same project in strict GPU offscreen mode must
initialize Metal and submit command buffers while every Surface, drawable,
swapchain, and presentation counter remains zero. The ordinary visible project
is only a positive control for observability.

On macOS 26 or newer, prefix the command with
`GODOT_MTL_FORCE_BARRIERS=1` to exercise the alternative path where
`MTL::Drawable::present*()` is called from a command-buffer completion handler.
