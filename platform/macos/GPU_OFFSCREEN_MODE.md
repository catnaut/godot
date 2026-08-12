# macOS GPU Offscreen Mode

Status: implemented in integration revision
`0361525b1086b0b435000cdf02cdac2e4fca3778`. The validation records linked
below identify the exact binary and revision used by each campaign.

GPU Offscreen Mode runs an ordinary Godot project with the real Metal device,
the main `RenderingDevice`, and the Forward+ renderer, but without creating an
`NSWindow`, display `CAMetalLayer`, Metal Surface, swapchain, or
`CAMetalDrawable`. Frames are submitted to the GPU, including the normal final
compositor blit, but are never presented to a display.

This mode is not `--headless`, a dummy renderer, a hidden/minimized window, or
a virtual display. It is selected explicitly and does not change normal macOS
startup when it is absent.

## Architecture

The implemented path is:

```text
--gpu-offscreen (or --display-driver macos-offscreen)
  -> OS_MacOS_Offscreen (manual background run loop; no NSApplication)
  -> DisplayServerMacOSOffscreen (one logical MAIN_WINDOW_ID)
  -> RenderingContextDriverMetal (real MTLDevice)
  -> main RenderingDevice without window_create()/Surface
  -> texture-backed ScreenOutput (BGRA8 SDR texture + framebuffer)
  -> normal Forward+ viewport rendering and final compositor blit
  -> GPU submission without swapchain/drawable/present
  -> DisplayServer.screen_get_image() (synchronized RGBA8 readback)
```

The logical screen is an ordinary tracked RenderingDevice texture, so scene
rendering, shaders, GPU particles, post-processing, and user compute workloads
continue to use the normal renderer and resource lifetime rules. For the first
version, its output contract is SDR `B8G8R8A8_UNORM`, nonlinear Rec.709/sRGB,
with explicit 200-nit SDR luminance metadata. Script readback is normalized to
`Image.FORMAT_RGBA8` without applying another transfer function.

## Build

On Apple Silicon, a development editor build suitable for project-path and
validation workflows can be built from the repository root with:

```sh
scons -j8 \
  platform=macos target=editor dev_build=yes arch=arm64 \
  metal=yes vulkan=no angle=no accesskit=no debug_symbols=no
```

The important requirements are `platform=macos`, `arch=arm64`, `metal=yes`,
and a build containing RenderingDevice support. Vulkan, ANGLE, and AccessKit
are unrelated to this mode and may remain enabled when their dependencies are
available. See the regular
[macOS build documentation](https://docs.godotengine.org/en/latest/engine_details/development/compiling/compiling_for_macos.html)
for SDK and toolchain setup.

Confirm the produced binary before running a project:

```sh
./bin/godot.macos.editor.dev.arm64 --version
```

An editor/DEV binary is convenient for tests because it honors `--path`.
Export templates may be built and used normally, but a template compiled with
project-path overrides disabled can prefer a project or PCK beside the
executable.

## Run a project

The public shorthand is:

```sh
./bin/godot.macos.editor.dev.arm64 \
  --gpu-offscreen \
  --path /absolute/path/to/project \
  --rendering-driver metal \
  --rendering-method forward_plus \
  --resolution 1280x720
```

The standard display-driver spelling selects the same early macOS OS and
DisplayServer path:

```sh
./bin/godot.macos.editor.dev.arm64 \
  --display-driver macos-offscreen \
  --path /absolute/path/to/project \
  --rendering-driver metal \
  --rendering-method forward_plus \
  --resolution 1280x720
```

Large worker batches can explicitly serialize their Metal startup compilation
wave on one machine by passing the same lock path:

```sh
install -d -m 700 /private/tmp/godot-offscreen-gate-$UID
./bin/godot.macos.editor.dev.arm64 \
  --gpu-offscreen \
  --gpu-offscreen-startup-gate /private/tmp/godot-offscreen-gate-$UID/startup.lock \
  --gpu-offscreen-startup-gate-timeout 60 \
  --path /absolute/path/to/project
```

The exact options are
`--gpu-offscreen-startup-gate <absolute-path>` and
`--gpu-offscreen-startup-gate-timeout <seconds>`. The timeout must be an
integer from 1 through 3600; it defaults to 60. The gate can be combined with
either `--gpu-offscreen` or `--display-driver macos-offscreen`, but the timeout
option is invalid without a gate path. The gate is disabled by default.

The macOS entry point performs a deliberately narrow preliminary scan before
the complete engine argument parser runs, because it must choose the
windowless OS implementation before any `NSApplication` can be constructed.
Pass engine options before the `--` or `++` argument delimiter, and pass each
option that takes a value as a separate option/value pair. In particular, do
not use a value beginning with `-`: the preliminary scan treats such a token
as another engine option. Values for the two startup-gate options are skipped
by this scan and are validated authoritatively by `Main::setup()`.

This admission gate is macOS GPU-offscreen-only. The lock's immediate
directory must be owned by the current user with mode `0700`; an existing lock
file must be a single-link regular file owned by that user with mode `0600`.
Godot opens it without following symlinks. Path validation, lock acquisition,
and watchdog creation fail closed before project execution continues. A crash
or normal cleanup closes the descriptor and releases the kernel lock; the
stable lock file itself is intentionally not unlinked.

The first real `frame_post_draw` closes the startup submission wave. Godot
keeps the lock until all asynchronous Metal source-library compilations
submitted before that boundary complete, then releases it once. The timeout is
both the maximum acquisition wait and the maximum holder lease. If the holder
does not drain the wave before its lease expires, the watchdog releases the
lock so other workers cannot be blocked indefinitely; it does not terminate
the holder, and its late completion callbacks remain safe. Shaders compiled
dynamically after the first completed frame are outside this startup-only
coordination window. Runs which omit the option do not execute the gate path,
and processes using different paths do not coordinate.

Do not combine either spelling with `--headless`, `--embedded`, another
`--display-driver`, `--wid`, a non-Metal rendering driver, or a rendering
method other than Forward+. Selection is fail-closed: invalid combinations or
initialization failures terminate instead of falling back to the normal
`macos` display driver and creating a window.

The project must be an ordinary runnable project with a valid main scene. The
editor, project manager, import/export/documentation command-line tools, and
projects configured as dedicated-server headless builds are rejected. Audio
is not disabled by GPU Offscreen Mode; add `--audio-driver Dummy` separately
when a worker does not need audio.

When `threading/worker_pool/max_threads` is negative (the automatic project
default), GPU Offscreen Mode uses two worker-pool threads per process. This
bounds the fixed thread and stack cost of concurrent workers without changing
the Metal render queue or main `RenderingDevice`. A project-configured
nonnegative value is passed through unchanged, and ordinary macOS runs keep
the platform-wide automatic thread selection. Run with `--verbose` to see the
effective `WorkerThreadPool` size.

When `application/run/max_fps` is `0` and the command line does not contain
`--max-fps`, GPU Offscreen Mode applies a 240 FPS fallback. This prevents an
unpresented project from spinning at thousands of frames per second by
default. The precedence is:

| Project setting | Command line | Effective offscreen limit |
| --- | --- | ---: |
| `0` | omitted | 240 FPS fallback |
| positive | omitted | project value |
| any | `--max-fps N`, where `N > 0` | CLI value |
| any | `--max-fps 0` | unlimited (explicit opt-out) |

Ordinary macOS runs do not receive the offscreen fallback and retain their
existing project/CLI behavior.

Without either offscreen spelling, Godot continues to use the regular `macos`
DisplayServer, creates its normal native window and Metal Surface, and presents
as before.

## Read and save the final output

In `macos-offscreen`, `DisplayServer.screen_get_image()` returns the logical
screen after the final compositor blit. It is not the root `ViewportTexture`:
the result includes final scaling, color conversion, screen-format
quantization, and debanding.

Wait for a completed draw before the first readback:

```gdscript
extends Node

func _ready() -> void:
	call_deferred("_capture_final_output")


func _capture_final_output() -> void:
	if DisplayServer.get_name() != "macos-offscreen":
		push_error("This capture path requires macos-offscreen.")
		get_tree().quit(1)
		return

	await RenderingServer.frame_post_draw
	var image := DisplayServer.screen_get_image()
	if image == null or image.is_empty():
		push_error("No completed logical-screen frame is available.")
		get_tree().quit(1)
		return

	if image.get_format() != Image.FORMAT_RGBA8:
		image.convert(Image.FORMAT_RGBA8)
	var error := image.save_png("user://final_screen.png")
	if error != OK:
		push_error("Unable to save final screen: %s" % error_string(error))
		get_tree().quit(1)
		return

	print("Saved ", image.get_size(), " to ",
			ProjectSettings.globalize_path("user://final_screen.png"))
	get_tree().quit()
```

Readback is synchronous: the engine marshals it to the render thread, flushes
and waits for the relevant GPU work, then returns a tightly packed image. Do
not call it every frame in a throughput-sensitive application without
accounting for that stall.

On the regular macOS DisplayServer, `screen_get_image()` is a physical-screen
capture with different semantics. Guard the call with
`DisplayServer.get_name() == "macos-offscreen"`; do not use the regular API as
a final-drawable parity reference.

`screen_get_image_rect()` is not implemented for the first-version offscreen
DisplayServer. Read the final image once and use `Image.get_region()` when a
smaller rectangle is needed.

User compute code remains unchanged. Obtain the main device with
`RenderingServer.get_rendering_device()` and use normal RenderingDevice
buffers, pipelines, dispatch, barriers, and readback APIs.

## Resize the logical output

The logical main window owns the output size. A real size change replaces the
internal texture/framebuffer safely and emits the usual root-viewport size
notification. Dimensions are clamped to a minimum of 2 pixels. A same-size
request is a no-op and does not emit a callback.

Wait for the callback and at least two completed draws before capturing the
new size:

```gdscript
func resize_and_capture(new_size: Vector2i) -> Image:
	if DisplayServer.window_get_size() != new_size:
		var resized: Signal = get_viewport().size_changed
		DisplayServer.window_set_size(new_size)
		await resized

	await RenderingServer.frame_post_draw
	await RenderingServer.frame_post_draw
	var image := DisplayServer.screen_get_image()
	assert(image != null and not image.is_empty())
	assert(image.get_size() == DisplayServer.window_get_size())
	return image
```

No screen texture RID is exposed to scripts, so callers cannot retain an RID
across resize or shutdown accidentally.

## Diagnostics and validation

Set `GODOT_MTL_DIAGNOSTICS=1` for a DEV/integration run to emit one
`godot_metal_runtime_diagnostics_v1` JSON record at normal process exit:

```sh
GODOT_MTL_DIAGNOSTICS=1 \
  /path/to/godot --gpu-offscreen --path /path/to/project
```

A valid offscreen run initializes Metal and submits command buffers while all
window, Surface, layer, swapchain, drawable, and present counters remain zero.
Diagnostics are opt-in and do not change the default path.

The same record includes an additive resource snapshot. The most useful fields
for comparing agent workloads are:

- `metal_device_current_allocated_bytes`,
  `metal_device_peak_allocated_bytes`, and
  `metal_device_recommended_max_working_set_bytes`, sourced from the real
  `MTLDevice`;
- `metal_command_buffers_in_flight` and
  `metal_command_buffers_in_flight_peak`; completion is observed with a Metal
  completion handler and diagnostics never waits for it;
- aggregate MTLLibrary and render/compute pipeline creation counts, total
  nanoseconds, and maximum nanoseconds. Source-library compilation and cached
  binary-library loading are reported separately, and the in-process library
  map has separate hit/miss counters. Source paths also report distinct and
  repeated truncated 64-bit hashes plus an order-independent fingerprint.
  These timers wrap existing Metal calls without adding waits or per-event
  output;
- `offscreen_screen_texture_logical_bytes_peak`, the BGRA8 logical output
  payload (the current value is zero after normal output destruction);
- sampled current/peak process RSS, physical footprint, virtual size, thread
  count, and file-descriptor count, plus cumulative CPU time; and
- `process_activation_policy`, the sampling thread's QoS class, and process
  nice value.

The exact shader-startup fields include
`metal_shader_library_memory_cache_hits_total`,
`metal_shader_library_memory_cache_misses_total`,
`metal_shader_library_source_compiles_total`,
`metal_shader_library_binary_loads_total`,
`metal_shader_library_source_hashes_unique_total`,
`metal_shader_library_source_hash_reuses_total`,
`metal_shader_library_source_hash_fingerprint_64`,
`metal_shader_library_source_compile_nanoseconds_total`,
`metal_shader_library_source_compile_nanoseconds_max`,
`metal_shader_library_binary_load_nanoseconds_total`, and
`metal_shader_library_binary_load_nanoseconds_max`. Render and compute
pipeline creation have separate `metal_render_pipeline_*` and
`metal_compute_pipeline_*` count/timing fields. Resource fields use the
explicit `process_*`, `metal_device_*`,
`metal_command_buffers_in_flight*`, and
`offscreen_screen_texture_logical_bytes*` prefixes; use peak fields for
capacity decisions.

Short runs are sampled after command-buffer submissions 1, 2, 4, 8, 16, 32,
and 64. Longer runs are then sampled every 256 submissions. There is still
only one JSON write at normal process exit. Peaks for RSS and physical
footprint also use the kernel's lifetime peak values; thread and FD peaks are
sampled peaks. Values named `current` may describe teardown and should not be
substituted for the corresponding peak when sizing concurrency.

Offscreen mode does not change nice, QoS, or App Nap policy. Lowering process
nice or thread QoS can reduce foreground interference but also changes render
and compute latency; App Nap can suspend a windowless worker. These remain
explicit deployment choices rather than renderer defaults. The existing
windowless lifecycle and prohibited activation policy are the safe default
user-impact controls.

The repository includes deterministic validation tools under
`misc/macos_gpu_offscreen`:

```sh
# Metal + Forward+ + compute + final readback + resize.
python3 misc/macos_gpu_offscreen/run_gpu_fixture.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --mode offscreen --repeat 2 --validate-resize \
  --output-dir /new/output/directory

# Normal CAMetalDrawable-before-present reference versus offscreen final output.
python3 misc/macos_gpu_offscreen/run_gpu_fixture.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --mode both --repeat 2 \
  --output-dir /new/parity/directory

# Positive/negative Metal diagnostics controls.
python3 misc/macos_gpu_offscreen/run_metal_diagnostics.py \
  --godot /path/to/godot.macos.editor.dev.arm64

# Focused capacity run with one exit-time diagnostic record per case.
python3 misc/macos_gpu_offscreen/run_performance_baseline.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --output-dir /new/diagnostic/directory \
  --levels 1,4 --rounds 2 --cache-modes shared \
  --max-processes 4 --metal-diagnostics

# Pure parity/manifest unit tests.
python3 misc/macos_gpu_offscreen/test_final_output_parity.py
```

`--mode both` intentionally creates a visible native window for its positive
control. Its opt-in DEV hook captures the `CAMetalDrawable` after the final
blit and before present; it never substitutes a desktop screenshot or root
viewport. Run window/probe tests from a logged-in graphical session because
some command sandboxes deny AppKit, Metal device, or WindowServer access.

See [`misc/macos_gpu_offscreen/README.md`](../../misc/macos_gpu_offscreen/README.md)
for the native-window guard, WindowServer poller, detailed capture contract,
and artifact schemas.

## Concurrent workers

Multiple offscreen processes can run concurrently because they create no
native windows, activation/focus state, display layers, drawables, or present
operations. Each process still owns a real Metal device/queue and its own GPU
resources, so memory and command-queue pressure scale with worker count.

Give application outputs a unique directory per process. The integrated
shader-cache path publishes files atomically and is exercised with shared and
isolated caches. Persistent Metal pipeline caching is currently disabled, so
no pipeline-cache file is expected.

Build the native probes, then run the four/eight-process stress gate with a new
output directory:

```sh
GODOT_WINDOW_PROBE_BUILD_DIR=/path/to/probe-build \
  misc/macos_gpu_offscreen/build_window_probe.sh

python3 misc/macos_gpu_offscreen/run_concurrency_stress.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --probe-build-dir /path/to/probe-build \
  --output-dir /new/concurrency/directory \
  --timeout 120
```

The runner treats any native window, activation/focus change, presentation,
output divergence, cache damage, timeout, or residual process as a failure.

On the audited 10-logical-CPU, 24-GiB Apple M5 host, the operational default is
at most **8 simultaneous full-speed workers**. Larger batches require explicit
admission and live load/memory guards. A historical scheduler-side
first-frame admission experiment at revision `2402f00` serialized whole
process startup and demonstrated that N=12 could reach a correct steady state:
12/12 processes passed, batch wall time was 8.596 seconds, and the maximum
first-frame time was 5.793 seconds. One PID still carried the compiler tail.
This experiment was broader than the engine's newer POSIX gate, which only
holds through the first real frame's Metal source-library submission wave; do
not treat the historical timing as a benchmark for the engine gate.

N=16 showed an unstable no-gate startup tail in the performance campaign, and
neither N=16 nor N=24 was run with the admission gate. No N=16/N=24 capacity
claim is made. See the
[performance A/B](../../misc/macos_gpu_offscreen/PERFORMANCE_AB_2402F00.md)
and [admission experiment](../../misc/macos_gpu_offscreen/ADMISSION_GATE_EXPERIMENT_2402F00.md)
for the exact scope and artifacts.

## Experimental startup mitigations not enabled by default

The default renderer remains eager Metal library creation with no binary
archive, compile limiter, export-bake requirement, or launch delay. The
following investigations did not meet the correctness and capacity bar for a
default change:

- Whole-driver lazy loading (`GODOT_MTL_SHADER_LOAD_STRATEGY=lazy`) reduced
  executed source compiles from 311 to 179, but a fresh N=1 first frame grew
  from 1.492 to 10.492 seconds. Under N=4 contention, one first settled frame
  omitted a Forward+ object and only the next capture recovered, so lazy
  loading is not enabled or recommended for deterministic capture.
- `MTLBinaryArchive` is not the primary answer to the measured startup cost.
  The driver pipeline-cache path is currently disabled, and an archive can
  accelerate pipeline-state creation only after an `MTLFunction` has been
  obtained; by itself it does not remove the preceding
  `MTLDevice::newLibrary(source)` calls. Compatibility keys, atomic
  multi-process publication, and miss fallback also require separate work.
- A per-process source-compile in-flight limiter was prototyped but not
  integrated. Its only preserved A/B was N=1: cap 1 stretched first frame to
  32.726 seconds versus 7.616 seconds unlimited, while the cap 2/3 samples did
  not enter the wait path. That does not establish a host-wide concurrency
  benefit or a safe default.
- Export-time Metal shader baking (`shader_baker/enabled=true` in the macOS
  export preset) remains the most direct candidate because a container with
  `library_size > 0` uses `newLibrary(data)`. It requires the complete Xcode
  Metal toolchain (`xcrun -sdk macosx metal` and
  `metal-dsymutil`), not Command Line Tools alone. This host had only
  `/Library/Developer/CommandLineTools`; its bounded negative control reached
  14% of 339 bake steps, crossed the load guard, logged SPIR-V-only fallback,
  and published no PCK. Therefore no binary-load or parity claim was possible.
- A fixed 100 ms N=12 launch stagger crossed the load guard and was stopped.
  The 250 ms, N=16, and N=24 cases were not run. Fixed delays lack a readiness
  signal; the explicit startup gate is the maintained opt-in coordination
  mechanism instead.

The detailed source-library counts, lazy correctness evidence, archive seam,
and shader-baker negative control are in the
[Metal shader startup audit](../../misc/macos_gpu_offscreen/METAL_SHADER_STARTUP_AUDIT.md).
The fixed-stagger boundary is in the
[launch-stagger report](../../misc/macos_gpu_offscreen/LAUNCH_STAGGER_EXPERIMENT_2402F00.md).

## First-version scope

The supported and validated first-version target is:

- macOS on Apple Silicon, using the Metal RenderingDevice driver;
- ordinary project execution with Forward+;
- one logical main output using SDR BGRA8/nonlinear Rec.709-sRGB; and
- final-output readback through `DisplayServer.screen_get_image()`.

The following are outside this first-version contract:

- editor, project-manager, import/export, and other command-line tool modes;
- OpenGL/Compatibility and Mobile rendering methods;
- HDR output/emulation, XR presentation, and additional display outputs;
- native subwindows, native dialogs/menus, clipboard/input-driven UI, and
  nonzero native window handles; and
- Intel macOS, for which this tree does not enable the Metal backend.

GDExtensions and third-party libraries can call AppKit themselves. The engine
mode cannot prevent external code from creating a window; use the supplied
process-wide DEV guard when that boundary matters.

## Troubleshooting

- **Godot opens the project manager or reports that ordinary project execution
  is required:** pass a valid project/PCK and main scene. Do not add `--editor`,
  `--project-manager`, import/export, or documentation-tool arguments.
- **Metal or Forward+ is rejected:** build with `metal=yes` and RD support,
  then pass `--rendering-driver metal --rendering-method forward_plus` or fix
  the corresponding project settings.
- **The display driver fails and Godot exits:** this is intentional fail-closed
  behavior. The mode never falls back to regular `macos`; inspect the preceding
  Metal/RD initialization error.
- **`screen_get_image()` is empty:** verify the active DisplayServer name and
  wait for `RenderingServer.frame_post_draw`. Calls before the first final blit
  or after output teardown return no image.
- **A resize capture has the old dimensions:** wait for `size_changed`, then
  wait for completed draws before reading. Do not await a callback for a
  same-size no-op.
- **A DEV binary runs an unexpected nearby project:** copy it into a clean
  runtime directory or use an editor build that honors `--path`. Export
  templates may intentionally ignore path overrides.
- **Window/probe tests cannot see WindowServer or Metal:** run them in the
  logged-in macOS graphical session rather than a restricted command sandbox.
- **`--headless` produces no normal GPU renderer:** remove it. GPU Offscreen
  Mode is selected only by `--gpu-offscreen` or
  `--display-driver macos-offscreen`.

## Implementation and validation record

The mode was integrated in independently testable stages: strict startup at
`cb09e2c`, surface-less Metal initialization at `ca583ef`, texture-backed
screen output at `4820f2d`, final compositor routing at `f2ffb0a`, final
readback validation at `2fb350c`, opt-in drawable capture at `505d9c9`, and
four/eight-process stress coverage at `06adeca`. Revision `df1e533` aligns the
SDR drawable and offscreen luminance metadata used by strict parity checks.

On the audited Apple M5/macOS 26 host, the integrated tests verified real-GPU
Forward+ rendering, compute output, exact repeated offscreen final images,
320x240 -> 257x193 -> 320x240 resize/restore, a pre-present normal-window
reference, zero offscreen native-display/present counters, and shared/isolated
four/eight-process runs. Pixel hashes are same-build/same-GPU evidence, not
portable golden values.

The original architecture analysis is retained as an implementation history in
[`GPU_OFFSCREEN_MODE_DESIGN.md`](GPU_OFFSCREEN_MODE_DESIGN.md).
