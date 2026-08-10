# Metal shader startup audit

This audit explains why a warm-cache macOS Forward+ offscreen process still
issues 311 Metal source-library requests at startup, records an immediate versus
lazy-library experiment, and defines the safe boundary for follow-up work. It is
an audit, not a change to the renderer's default behavior.

Later integration status (`0361525`): eager `IMMEDIATE` loading remains the
default. The engine now has an explicitly requested, macOS-GPU-offscreen-only
POSIX startup gate that holds through the first real frame's source-library
submission wave and releases after its outstanding callbacks drain. It is
disabled by default and is narrower than the historical scheduler-side
first-frame admission experiment. Lazy loading, `MTLBinaryArchive`, the
per-process compile limiter, export baking, and fixed launch staggering remain
disabled or external experiments; none is implied by this report.

## Decision

Keep the macOS Metal `IMMEDIATE` shader-library strategy as the default in both
ordinary window and GPU offscreen modes.

The existing experimental environment override,
`GODOT_MTL_SHADER_LOAD_STRATEGY=lazy`, reduced source compilations actually
performed by the validation fixture from 311 to 179 (42.4%). It did not reduce
the 311 source-backed library objects created by `ShaderRD`, made a fresh-cache
single-process first frame substantially slower, and produced an incorrect
first settled Forward+ frame in a controlled four-process run. The next frame
was correct, which makes the strategy especially unsafe for one-shot offscreen
capture jobs.

This audit initially selected export-time Metal shader baking and bounded
process-start staggering as follow-ups. The later local bake probe could not
produce a binary PCK without the complete Xcode Metal toolchain, and the fixed
100 ms N=12 stagger crossed its load guard. Those bounded results do not reject
baking on a properly provisioned export host, but neither mechanism is enabled
by this integration or should change ordinary window behavior by default.

## Scope and evidence

The measurements used the deterministic 320 x 240 fixture documented in
[GPU_FIXTURE.md](GPU_FIXTURE.md). It exercises Forward+, spatial and canvas
shaders, screen-texture post-processing, deterministic GPU particles, main
`RenderingDevice` compute, final-output readback, and a second-frame
determinism check.

The measured binary reported version
`4.7.1.stable.custom_build.2402f00bc` and had SHA-256
`da193cd60aca7957ac5a602abefbd8b141b99ca3a9967d0d3eee6f33f6159c76`.
It was instrumented with exit-only Metal aggregate counters plus a stable
64-bit fingerprint of the source hashes observed by the driver. Measurements
ran on an Apple M5 GPU. Each strategy used a distinct fresh Godot user cache;
the N=4 batches were launched only after a single-process seed populated the
corresponding cache.

"Cold" below means a fresh Godot shader-cache root for that campaign. It does
not claim that macOS's host-global Metal compiler caches were flushed. Source
compile totals sum possibly overlapping operations, so they identify compiler
pressure but must not be read as process wall time.

Local result artifacts were written to:

- `/private/tmp/godot-metal-library-ab-immediate-n1-v2/performance_result.json`
- `/private/tmp/godot-metal-library-ab-lazy-n1-v2/performance_result.json`
- `/private/tmp/godot-metal-library-ab-immediate-n4-v1/performance_result.json`
- `/private/tmp/godot-metal-library-ab-lazy-n4-v1/performance_result.json`

## Why a warm Godot cache still makes 311 requests

The Godot shader disk cache stores `RenderingDevice` shader bytecode
containers. A cache hit avoids regenerating SPIR-V and MSL, but it is not a
live `MTLLibrary` cache:

1. `ShaderRD::_version_set()` begins every enabled shader group for the
   version.
2. `ShaderRD::_load_from_cache()` reads every enabled cached variant and calls
   `RenderingDevice::shader_create_from_bytecode_with_samplers()` for each one.
3. `RenderingDeviceDriverMetal::shader_create_from_container()` decompresses
   each stage and deduplicates it in the process-local `_shader_cache` by MSL
   source hash.
4. With no embedded `.metallib`, `MDLibrary::create()` selects
   `MDImmediateLibrary` on macOS. Its constructor immediately calls Metal's
   asynchronous `newLibrary(source, options, callback)` API.
5. Pipeline creation later reaches
   `RenderingDeviceDriverMetal::_create_function()`, which waits for the
   library if necessary.

The cache snapshot contained 71 `.metal.cache` files across 69 generated
`ShaderRD` classes. Parsing the serialized enabled-variant tables gave:

| Item | Count |
| --- | ---: |
| Variant slots in the cache files | 298 |
| Disabled/empty slots | 18 |
| Loaded shader containers | 280 |
| Raster stage lookups (122 containers x 2 stages) | 244 |
| Compute stage lookups | 158 |
| Total `ShaderRD` stage lookups | 402 |
| Fixture's direct main-RD compute lookup | 1 |
| Process-local Metal source-cache hits | 92 |
| Process-local Metal source-cache misses | 311 |

The accounting closes exactly: 403 stage lookups equal 92 reused process-local
libraries plus 311 unique source-backed libraries. There were 310 unique
`ShaderRD` stage hashes; the fixture's direct compute shader supplied the 311th.
The one cross-class duplicate was shared by `MotionVectorsShaderRD` and
`SpecularMergeShaderRD`.

The highest-volume generated classes were:

| Generated class | Stage lookups | Unique stage hashes | Same-class reuse |
| --- | ---: | ---: | ---: |
| `SceneForwardClusteredShaderRD` | 80 | 72 | 8 |
| `CanvasShaderRD` | 60 | 26 | 34 |
| `SkyShaderRD` | 24 | 7 | 17 |
| `ParticlesCopyShaderRD` | 21 | 21 | 0 |
| `CopyShaderRD` | 13 | 10 | 3 |
| `SdfgiPreprocessShaderRD` | 9 | 9 | 0 |
| `BlitShaderRD` | 8 | 4 | 4 |
| `CopyToFbShaderRD` | 8 | 7 | 1 |
| `OctmapFilterShaderRD` | 8 | 4 | 4 |
| `SdfgiDebugProbesShaderRD` | 8 | 4 | 4 |
| `SpecularMergeShaderRD` | 8 | 5 | 3 |
| `TexBlitShaderRD` | 8 | 5 | 3 |
| `TonemapShaderRD` | 8 | 5 | 3 |
| `VoxelGiDebugShaderRD` | 8 | 6 | 2 |
| `VoxelGiShaderRD` | 8 | 8 | 0 |
| `SsEffectsDownsampleShaderRD` | 7 | 7 | 0 |
| `CanvasOcclusionShaderRD` | 6 | 6 | 0 |
| `CanvasSdfShaderRD` | 6 | 6 | 0 |
| `BokehDofShaderRD` | 5 | 5 | 0 |
| `GiShaderRD` | 5 | 3 | 2 |

`SkyShaderRD`, `CopyToFbShaderRD`, `SpecularMergeShaderRD`, `TonemapShaderRD`,
and `BokehDofShaderRD` also had 6, 2, 4, 4, and 2 disabled slots respectively;
those slots are included in the 18 empty slots, not in the lookup table.

## Why so many variants are resident at startup

The source-library traffic follows existing renderer initialization rather than
the offscreen presentation path:

- `RendererCompositorRD::RendererCompositorRD()` constructs utilities and all
  major RD storage singletons, including particles and fog, then constructs
  canvas, texture blit, and Forward+ and calls `scene->init()`.
- Scene initialization brings up sky, GI, fog, copy/blit, bokeh, luminance,
  SMAA, tonemap, FSR, and resolve effects. Their `ShaderRD` versions enable and
  load groups eagerly, including variants for features absent from the small
  fixture.
- `RenderForwardClustered::RenderForwardClustered()` initializes the scene
  shader and creates the best-fit-normal and DFG-LUT compute work immediately,
  in addition to temporal/upscaling facilities.
- Many effects call `PipelineDeferredRD::create_compute_pipeline()` during
  construction. `PipelineDeferredRD` starts a `PipelineCompilation` worker task
  immediately; its getter merely waits for that task. This forces most compute
  libraries even under the lazy Metal strategy.
- Raster `PipelineCacheRD` remains more demand-driven because the concrete
  framebuffer and vertex formats are often unknown until use. This is where
  the current all-driver lazy strategy avoids many of the 132 uncompiled
  libraries, but it also moves their completion into first-use paths.

Removing the offscreen Surface and Present path therefore does not remove this
cost. The shaders belong to Forward+, effects, particles, and compute—the
features GPU offscreen mode intentionally preserves.

## Immediate versus lazy results

For all N=1 cases, both strategies created the same 311 source-backed library
objects, observed the same 92 process-local cache hits and 311 misses, loaded
zero binary libraries, and produced the same source-hash fingerprint
`9090373089120431100`. "Calls" in the tables are actual Metal source compiles:
immediate performed all 311; lazy performed 179 after first use.

### Single process

| Strategy/cache | First fixture frame (s) | Process wall (s) | Calls | Source total (s) | Source max (s) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Immediate, fresh | 1.491975 | 1.810755 | 311 | 0.008749 | 0.000663 |
| Lazy, fresh | 10.492270 | 11.187272 | 179 | 16.359051 | 0.450743 |
| Immediate, warm 1 | 0.219821 | 0.443393 | 311 | 0.007222 | 0.000599 |
| Lazy, warm 1 | 0.218460 | 0.529146 | 179 | 0.004750 | 0.000652 |
| Immediate, warm 2 | 0.223780 | 0.534988 | 311 | 0.007169 | 0.000615 |
| Lazy, warm 2 | 0.214928 | 0.432824 | 179 | 0.004710 | 0.000639 |

All six cases passed. Their compute output matched exactly and their final
RGBA8 SHA-256 was
`869cd1d8f3db143e5553354b85fbd6a97ccffec67117296e28fb53c34c8d192c`.
The fresh lazy run saved about 4.2 MiB of peak RSS but only about 0.45 MiB of
peak physical footprint. Warm memory differences were small and inconsistent.

The warm N=1 result shows the intended benefit—132 libraries never reach
Metal—without a meaningful first-frame gain once Metal's compiler caches are
hot. The fresh result shows the cost of replacing broad asynchronous submission
with synchronous first-use compilation.

### Four concurrent processes

Each campaign first ran one seed process, then launched at most four Godot
processes. Every immediate process still performed 311 source compiles and every
lazy process performed 179.

| Strategy/batch | First-frame distribution (s) | Batch wall (s) | Result |
| --- | --- | ---: | --- |
| Immediate, warm 1 | 0.459, 0.480, 0.622, 5.801 | 6.104 | 4/4 pass |
| Immediate, warm 2 | 0.331, 0.332, 0.334, 0.335 | 0.556 | 4/4 pass |
| Lazy, warm 1 | 0.303, 11.044, 11.046, 11.099 | 12.060 | 3/4 pass |

In immediate warm batch 1, one process accumulated 318.885 seconds of
overlapping asynchronous source-compile time, with a 3.864-second maximum
operation; the other three accumulated only 9-11 milliseconds each. In lazy
warm batch 1, three processes accumulated 22.450-22.800 seconds each, with
maximum operations of 0.598-0.635 seconds; the fourth accumulated 5.9
milliseconds. This confirms severe host-level Metal compiler contention under
simultaneous startup. The different totals also show why aggregate compiler
time cannot be compared directly with wall time across the two APIs.

The lazy campaign stopped after its first failing warm batch, as required by
the no-retry rule. No second lazy batch was run.

## Lazy first-frame correctness failure

The failing lazy process initialized Metal, submitted the expected command
buffers, and passed main-RD compute. Its first supposedly settled capture was
missing the fixture's right-hand Forward+ object:

- Expected right-object sample: `[27, 93, 207, 255]`
- First capture: `[4, 5, 16, 255]`
- First-capture hash:
  `e8bcfa4718504ad59d51afdd95c243c9a160bc1a9606c241b4e7b9e2975f5ce2`
- Repeat capture: expected sample and canonical `869cd1d8...` hash restored

The fixture therefore failed with `final logical-screen output changed across
two settled frames`. The pre-final viewport capture had the same missing object,
so the final offscreen blit/readback was not the source of the difference.

The timing and next-frame recovery are consistent with a first-use library or
pipeline readiness problem under compiler contention. That mechanism is an
inference, not yet a proven causal trace. Regardless of the exact race, the
observed result is enough to reject whole-driver lazy loading: GPU offscreen
jobs commonly capture a bounded early frame and require it to match ordinary
Metal rendering.

The environment override is also global to
`RenderingDeviceDriverMetal::RenderingDeviceDriverMetal()`; it does not inspect
the display server. Making lazy the macOS default would change editor and
ordinary window startup too. Restricting it to offscreen mode would avoid that
window regression but would not avoid the demonstrated offscreen correctness
failure.

## Why `MTLBinaryArchive` is not the primary fix

The Metal driver's `pipeline_cache_create()` currently returns `false`; its
`MTLBinaryArchive` creation and serialization code is disabled pending a
metal-cpp conversion. The render and compute paths can attach an archive to a
pipeline descriptor, but only after `_create_function()` obtains an
`MTLFunction` from an `MTLLibrary`.

Consequently, re-enabling `MTLBinaryArchive` may reduce render/compute pipeline
state compilation, but by itself it does not eliminate the 311
`newLibrary(source)` calls that precede pipeline creation. It is a separate
project requiring archive versioning, GPU/OS compatibility, atomic persistence,
multi-process cache ownership, and fail-on-miss coverage. It should not be used
as a substitute for measuring library-source elimination.

## Safer candidates

### 1. Export-time Metal shader baking

The existing export preset option `shader_baker/enabled` is off by default.
For Metal exports, `ShaderBakerExportPluginPlatformMetal` creates an export-mode
`RenderingShaderContainerMetal`; the baker invokes `xcrun metal` for the
preset's minimum macOS/GPU profile and embeds a `.metallib` beside the MSL
source. At runtime, `shader_create_from_container()` selects the binary-library
constructor when `StageData::library_size` is nonzero.

This attacks the measured cost directly while retaining synchronous correctness
at pipeline use. The current fixture reported `binary_loads=0`, so it did not
exercise this path. The next bounded experiment should export the fixture with
the baker enabled and require:

- source compiles to fall and binary loads to rise by the same covered stages;
- identical first and repeat output hashes for Forward+, post-processing, and
  particles;
- identical main-RD compute output;
- compatible fallback to runtime source for shaders the target profile cannot
  bake;
- N=1 and N=4 fresh/warm measurements, plus an ordinary-window control.

Coverage is the main risk: project and built-in variants not seen by the export
customization pass may still compile from source, and baked libraries are tied
to the selected minimum OS, MSL version, and Apple GPU family. The source
fallback must remain intact.

#### Live export-agent probe: no binary bake produced

A subsequent bounded probe tested whether the current macOS agent could
actually produce the binary-bearing PCK required by the experiment above. It
used a fresh copy of the validation fixture, an ARM64 macOS export preset with
`shader_baker/enabled=true`, Forward+ and Metal, and a normal logged-in macOS
display session. The export was pack-only; it did not use GPU offscreen or
headless mode. The editor command was launched outside the command sandbox in
its own process group with a 180-second hard timeout and once-per-second load,
available-memory, and child-count guards.

The export reached the real shader-baker path:

- `savepack` reported 102 packing steps;
- `baking_shaders` reported 339 shader-bake steps;
- progress reached 14% before the resource gate stopped the process group;
- at 27.988 seconds, one-minute load rose from 12.053 to 16.453 and crossed
  the fixed limit of 15;
- free-memory percentage stayed at 79%; and
- the process-group population peaked at 27.

The guard sent `SIGTERM` to the whole process group. Godot exited with `-15`,
no final PCK was published, and no runtime N=1 or N=4 measurement was allowed.
The only pack output was the incomplete 28 KiB temporary file
`gpu_validation_baked.pck-14268A`; it is not a consumable export and must not
be used to infer runtime cache coverage.

Two independent prerequisites failed before runtime validation:

1. The editor logged `WorkerThreadPool: 10 threads, 7 max low-priority` even
   though the temporary project's `threading/worker_pool/max_threads` was set
   to 2. This matches `Main::setup()`: editor and project-manager processes
   initialize the worker pool with the automatic count, while the project
   setting and the GPU-offscreen automatic cap apply only to non-editor game
   processes. The project setting is therefore not an effective concurrency
   control for command-line shader-baker export. The observed process-group
   peak and load-gate trip are the practical consequence.
2. The baker emitted `Metal shader baking limited to SPIR-V: Unable to
   determine toolchain properties to compile .metallib`. The agent has
   `/Library/Developer/CommandLineTools`, but no `/Applications/Xcode.app`,
   and neither `metal` nor `metal-dsymutil` exists in the command-line-tools
   installation. `RenderingShaderContainerMetal` probes the toolchain through
   `xcrun -sdk macosx metal`. If that probe fails, it retains MSL source in the
   container but never assigns a nonzero `StageData::library_size`.

Consequently, this agent cannot currently generate the `library_size > 0`
containers needed to reduce runtime `newLibrary(source)` calls. Letting this
particular export finish would at best produce the documented source/SPIR-V
fallback, not a binary-library A/B candidate. A future binary-bake campaign
requires a complete Xcode/Metal toolchain and a real export-time concurrency
limit before re-running the same hard gates. Successful process exit alone is
not sufficient: the gate must require a final PCK, nonzero binary-container
coverage, positive runtime binary-library loads, reduced source-library calls,
and unchanged fixture compute and output hashes before N=4 is attempted.

The preserved negative-result artifacts are:

- `/private/tmp/godot-metal-shader-baker-live-2402f00-v2/results/export_guard.json`
- `/private/tmp/godot-metal-shader-baker-live-2402f00-v2/logs/export.stdout`
- `/private/tmp/godot-metal-shader-baker-live-2402f00-v2/logs/export.stderr`

An earlier sandboxed 45-second control did not reach an observable export
result and produced no PCK. Its artifacts are under
`/private/tmp/godot-metal-shader-baker-live-2402f00-v1`; it was not retried or
combined with the logged-in-session result.

### 2. Optional launch staggering for process farms

The N=4 data shows a host-wide compiler tail even after a sequential seed.
An orchestrator can optionally stagger process starts or gate only the startup
phase with a small host-local token count. This preserves Godot's renderer and
does not introduce a window, Surface, or Present path.

This does not belong in Godot's default path: it increases the time at which
the last job starts and cannot reduce total compile work. The later integration
therefore keeps independent startup as the default and exposes only an
explicit, path-scoped POSIX gate around the narrower first-frame source-compile
wave. Fixed-delay or scheduler-side whole-process policies remain deployment
choices and require a hard upper bound with no retries.

### 3. Feature-family staging, only with an explicit readiness contract

If baking is insufficient, stage entire optional renderer families rather than
switching every `MDLibrary` to synchronous first use. Candidates are debug GI,
unused screen-space effects, bokeh, or upscalers that project settings and the
loaded scene prove are disabled. Forward+ scene shaders, copy/final blit,
tonemap, particles, and requested compute must remain in the critical set.

Before the renderer reports a capturable frame, every pipeline reachable by
that frame must have a completion barrier. Dynamically enabling a deferred
family must wait before its first draw/dispatch. The first/repeat-frame failure
above is the regression test for that contract.

A bounded asynchronous warm-up is another possible implementation: keep
immediate asynchronous Metal compilation, submit critical families first, and
launch optional families in small batches. It needs profiling to choose batch
width and must not silently omit a family that the first frame uses.

## Required gates for any follow-up

Do not change the default strategy unless all of these pass:

1. N=1 fresh and warm, followed by a bounded N=4 run with load/memory guards.
2. Exact first and repeat RGBA8 hashes, including pre-final viewport output.
3. Forward+, canvas, shader, GPU-particle, post-processing, and main-RD compute
   fixture checks.
4. Zero `NSWindow`, Surface, swapchain, drawable, and Present events in
   offscreen mode.
5. An ordinary Metal-window control with unchanged output and no startup
   regression.
6. Source-call, binary-load, pipeline-create, first-frame, wall, RSS, physical
   footprint, and compiler-tail reporting.
7. No retry after a timeout, resource-guard trip, hash mismatch, or first-frame
   mismatch; the first failure is evidence.
