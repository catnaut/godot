# macOS Metal/Forward+ GPU validation fixture

`fixtures/gpu_validation` is an ordinary Godot project used by both the normal
macOS window path and strict `--gpu-offscreen`. It is deliberately independent
of engine implementation code. The project exits by itself, reports one
`GPU_FIXTURE_RESULT=<json>` record, and returns a nonzero status when a GPU,
compute, particle, render, or readback assertion fails.

This is not a headless, hidden-window, minimized-window, or virtual-display
test. The `window` case intentionally creates a normal visible window as the
positive control. The `offscreen` case passes only `--gpu-offscreen` and never
adds a workaround that creates or hides a native window.

## Coverage

Every successful run checks all of the following:

- the selected rendering method is `forward_plus` and the rendering driver is
  `metal`;
- `RenderingServer.get_rendering_device()` returns the main device, identifies
  the real adapter, and exposes nonzero logical-device and command-queue native
  handles;
- the main `RenderingDevice` compiles and runs a GLSL compute shader over two
  storage buffers, dispatches two workgroups, inserts a compute barrier, reads
  the output back, and exactly matches 16 expected signed integers;
- a fixed camera, two lit 3D meshes, a custom spatial shader, a custom 2D
  shader, and a root-viewport `SCREEN_TEXTURE` post-process render at 320x240;
- `GPUParticles2D` takes the Forward+/GPU-only explicit emission path and
  reports a non-empty GPU capture rectangle; and
- the final root viewport is read back as RGBA8 and saved as both `frame.png`
  and `frame.rgba8`.

The raw image is part of the test contract. It avoids treating differences in
PNG encoders or metadata as pixel differences, while the PNG remains the
human-inspectable artifact.

## Determinism strategy

The fixture fixes the viewport and window override to 320x240 and disables
MSAA, TAA, screen-space AA, debanding, dynamic resolution, and occlusion
culling. Camera, geometry, lighting, material values, shader inputs, and
post-processing are constant. Shadows are disabled to avoid unrelated shadow
atlas allocation history.

GPU particles use a fixed seed (`0x13579BDF`), fixed 30 Hz simulation,
fractional-delta and interpolation disabled, explicit emissions, an explicit
simulation step, and a frozen timeline before capture. They remain in the
captured parity image and are also checked independently through
`capture_rect()`. The fixture waits for completed render frames and captures
only after the particle state is frozen.

On the audited Apple M5/c8e75ad build, two separate normal-window processes
produced byte-identical PNG and RGBA8 output. Exact hashes are a same-machine,
same-build determinism check; they are not golden hashes for other GPU models
or engine revisions. Window/offscreen parity uses configurable per-channel
tolerance in addition to reporting exact hashes.

## Runner

Run a normal-window determinism control twice:

```sh
python3 misc/macos_gpu_offscreen/run_gpu_fixture.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --mode window \
  --repeat 2 \
  --output-dir /private/tmp/godot-gpu-window
```

Run strict offscreen only:

```sh
python3 misc/macos_gpu_offscreen/run_gpu_fixture.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --mode offscreen \
  --output-dir /private/tmp/godot-gpu-offscreen
```

Run both and compare their first successful images:

```sh
python3 misc/macos_gpu_offscreen/run_gpu_fixture.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --mode both \
  --repeat 2 \
  --channel-tolerance 3 \
  --max-mean-absolute-error 0.25 \
  --min-within-tolerance-pixel-ratio 0.999 \
  --json-output /private/tmp/godot-gpu/result.json
```

The runner starts every Godot process in a new process group, applies a hard
timeout, sends TERM and then KILL to the whole group when necessary, captures
stdout/stderr, and emits one compact JSON result. It does not use PyObjC, GUI
automation, a virtual display, or window-hiding APIs. `--audio-driver Dummy`
only suppresses irrelevant audio setup; the renderer is explicitly Metal.

Runner outcomes are intentionally distinct:

| JSON `status` | Exit | Meaning |
| --- | ---: | --- |
| `pass` | 0 | Every requested run and comparison passed. |
| `fail` | 1 | The process, fixture, artifact, determinism, or parity check failed. |
| `not_ready` | 2 | Strict offscreen failed at the known fail-closed integration seam before the fixture could start. This is never reported as a pass. |

At baseline `c8e75ad`, `--gpu-offscreen` exits 1 with the explicit
"surface-less main RenderingDevice and texture-backed output" unavailable
message. The runner recognizes only this narrow, known diagnostic family as
`not_ready`; crashes and unknown startup failures remain `fail`.

For each image comparison the JSON includes PNG and RGBA8 SHA-256 values,
exact-file and exact-pixel booleans, differing channel/pixel counts, exact and
within-tolerance pixel ratios, mean absolute error, RMS error, maximum error,
and per-channel mean/maximum errors. Repeated runs of one mode must be exactly
pixel-identical. Only the window/offscreen comparison uses the configured
tolerance.

## Artifacts

Each `MODE/run_N` directory contains:

- `frame.png`: root viewport readback;
- `frame.rgba8`: tightly packed row-major RGBA8 pixels;
- `fixture_result.json`: the project's own full result;
- `godot.stdout` and `godot.stderr`: captured process streams; and
- `godot.log`: an explicit per-run Godot log path.

The runner's top-level JSON embeds the fixture result, renderer/device
identity, exact compute input/expected/actual arrays, representative RGBA8
pixels, artifact hashes, command, exit status, elapsed time, timeout/cleanup
state, and comparisons.

## Native-window positive control

Use the existing independent probes to prove that the normal fixture really
does take the visible native-window path:

```sh
GODOT_WINDOW_PROBE_BUILD_DIR=/private/tmp/godot-window-probe \
  misc/macos_gpu_offscreen/build_window_probe.sh

python3 misc/macos_gpu_offscreen/run_window_probe.py \
  --dylib /private/tmp/godot-window-probe/libgodot_nswindow_probe.dylib \
  --cg-probe /private/tmp/godot-window-probe/cg_window_probe \
  --initializer-expectation nonzero \
  --window-expectation onscreen \
  --cwd misc/macos_gpu_offscreen/fixtures/gpu_validation \
  --timeout 20 \
  -- /path/to/godot --path "$PWD/misc/macos_gpu_offscreen/fixtures/gpu_validation" \
     --rendering-driver metal --rendering-method forward_plus \
     --audio-driver Dummy -- --fixture-output-dir /private/tmp/gpu-probed
```

The audited positive control observed one `GodotWindow` initializer and the
same PID in both the all-window and on-screen WindowServer queries.

## Operational notes

- Use an editor/DEV binary, or another binary compiled with project path
  overrides enabled. Export templates may ignore `--path`, and a
  `project.godot`/PCK beside the executable can take precedence. Copying the
  same local DEV executable to a directory without a neighboring project is a
  valid way to avoid that packaging behavior during integration testing.
- Normal-window runs and WindowServer probes must execute in the logged-in
  macOS graphical session. Sandboxed command runners may prevent AppKit from
  launching even though the engine is correct.
- Native handles are required to be nonzero but are process-local pointer-like
  values and therefore differ between runs.
- The main-device `buffer_get_data()` intentionally blocks and flushes GPU work.
  That cost is acceptable in a validation fixture and proves completed GPU
  execution before the project reports PASS.
- The current fixture targets SDR, one root viewport, arm64 macOS, Metal, and
  Forward+. HDR, additional outputs, editor/project-manager mode, Intel macOS,
  and cross-GPU golden images are outside this fixture's first validation scope.
