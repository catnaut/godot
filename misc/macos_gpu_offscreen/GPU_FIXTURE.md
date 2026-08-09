# macOS Metal/Forward+ GPU validation fixture

Status: passing against the integrated implementation at `df1e533` on the
audited Apple Silicon host. Hashes remain same-build/same-GPU evidence rather
than portable golden values.

`fixtures/gpu_validation` is an ordinary Godot project used by both the normal
macOS window path and strict `--gpu-offscreen`. It is deliberately independent
of engine implementation code. The project exits by itself, reports one
`GPU_FIXTURE_RESULT=<json>` record, and returns a nonzero status when a GPU,
compute, particle, render, or readback assertion fails or when the offscreen
final-output readback seam is not ready.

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
  reports a non-empty GPU capture rectangle;
- the root viewport is read back as a **pre-final-compositor-blit** diagnostic
  and saved as both `viewport_pre_final_blit.png` and
  `viewport_pre_final_blit.rgba8`;
- only in `macos-offscreen`, after `RenderingServer.frame_post_draw`,
  `DisplayServer.screen_get_image()` reads the texture-backed logical screen's
  final compositor output. It is saved as `final_screen.png` and tightly packed
  `final_screen.rgba8`, then captured again after two completed frames for an
  exact stability check;
- for an explicitly enabled normal-window reference, the fixture creates the
  runner-provided arm marker only after its deterministic content is stable,
  then remains alive for the bounded capture count plus one completed draw;
  the Metal hook captures the real `CAMetalDrawable` after the final blit and
  before present; and
- asymmetric red/top-left and blue/bottom-right calibration patches verify
  channel order and orientation. Every capture records its source, stage,
  source/canonical image format, expected color space, dimensions, hashes, and
  calibration coordinates/values.

The normal-window case deliberately does **not** call
`DisplayServer.screen_get_image()`: on the macOS window DisplayServer that API
is a physical-screen screenshot, not the swapchain's final drawable contents.
The `both` runner mode instead enables the opt-in pre-present Metal hook. A
normal `window` run without `--capture-window-reference` removes inherited
capture variables and retains the production path. Root-viewport comparison
remains only an auxiliary signal and is never accepted as final-output parity.

The exact manifest, normalization, frame-selection, and metadata gates are in
[FINAL_OUTPUT_PARITY_CONTRACT.md](FINAL_OUTPUT_PARITY_CONTRACT.md). In
particular, CoreGraphics/WindowServer screenshots and root-viewport artifacts
are rejected as the required window reference.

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

As an early pre-final positive control, two separate normal-window processes
on the audited Apple M5/c8e75ad build produced byte-identical PNG and RGBA8
output. That historical result did not validate the later final-output seam.
Exact hashes are same-machine, same-build checks; they are not golden hashes
for other GPU models or engine revisions. The offscreen logical-screen capture
must match its repeat capture exactly. Across repeated offscreen processes,
the runner also requires exact final RGBA8 output. Repeated selected drawable
references are also exact. Configurable per-channel/aggregate tolerances apply
to the required drawable/offscreen final comparison and the separately labeled
auxiliary pre-final-blit comparison.

With `--validate-resize`, offscreen additionally checks a same-size 320x240
no-op followed by 320x240 -> 257x193 -> 320x240. Each real resize must emit a
viewport size callback, report the requested logical size, and complete at
least two post-draw frames before readback. The restored RGBA8 hash must match
the initial hash. The capture API exposes no texture generation identifier, so
the result states that explicitly rather than inventing one.

## Runner

Run the opt-in normal-window final-drawable determinism control twice:

```sh
python3 misc/macos_gpu_offscreen/run_gpu_fixture.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --mode window \
  --repeat 2 \
  --capture-window-reference \
  --output-dir /private/tmp/godot-gpu-window
```

Run strict offscreen only:

```sh
python3 misc/macos_gpu_offscreen/run_gpu_fixture.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --mode offscreen \
  --output-dir /private/tmp/godot-gpu-offscreen
```

Add the optional resize lifecycle validation:

```sh
python3 misc/macos_gpu_offscreen/run_gpu_fixture.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --mode offscreen \
  --validate-resize \
  --output-dir /private/tmp/godot-gpu-offscreen-resize
```

Run both and require final-output parity. This automatically enables a bounded
normal-window capture using a unique per-run directory and arm marker:

```sh
python3 misc/macos_gpu_offscreen/run_gpu_fixture.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --mode both \
  --repeat 2 \
  --channel-tolerance 3 \
  --max-mean-absolute-error 0.25 \
  --min-within-tolerance-pixel-ratio 0.999 \
  --output-dir /private/tmp/godot-gpu \
  --json-output /private/tmp/godot-gpu/result.json
```

Capture and validate a window reference without starting an offscreen case:

```sh
python3 misc/macos_gpu_offscreen/run_gpu_fixture.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --mode window \
  --capture-window-reference \
  --window-capture-count 4 \
  --window-stable-frame-count 3 \
  --output-dir /private/tmp/godot-gpu-window-reference
```

The runner starts every Godot process in a new process group, applies a hard
timeout, sends TERM and then KILL to the whole group when necessary, captures
stdout/stderr, and emits one compact JSON result. It does not use PyObjC, GUI
automation, a virtual display, or window-hiding APIs. `--audio-driver Dummy`
only suppresses irrelevant audio setup; the renderer is explicitly Metal.

Runner outcomes are intentionally distinct:

| JSON `status` | Exit | Meaning |
| --- | ---: | --- |
| `pass` | 0 | Every requested run and required final-output check passed. |
| `fail` | 1 | The process, fixture, artifact, determinism, or parity check failed. |
| `not_ready` | 2 | The tested binary lacks or cannot initialize the strict offscreen startup/rendering path. This is never reported as a pass. |
| `final_output_not_ready` | 2 | Metal, Forward+, compute, and the pre-final-blit capture ran, but the tested binary returned no logical-screen final image. This is never reported as a pass. |

These two readiness results are retained to classify older, partial,
unsupported, or deliberately fault-injected binaries without ever reporting a
false pass. They are not the status of the integrated implementation at
`df1e533`: a supported ordinary project is expected to return `pass`. The
runner recognizes only the narrow startup diagnostic family as `not_ready`.
Once a tested project starts, an empty offscreen final image is reported as
`final_output_not_ready` with process exit 2. Crashes, unknown startup
failures, malformed artifacts, or inconsistent status/exit pairs remain
`fail`.

For each image comparison the JSON includes PNG and RGBA8 SHA-256 values,
exact-file and exact-pixel booleans, differing channel/pixel counts, exact and
within-tolerance pixel ratios, mean absolute error, RMS error, maximum error,
and per-channel mean/maximum errors. Repeated offscreen final-output captures
and repeated selected window references must be exactly pixel-identical. The
required cross-mode comparison is labeled with
`window_reference=cametal_drawable_pre_present`,
`window_reference_api=CAMetalDrawable`, and
`offscreen_source=logical_texture_final_blit`. It verifies dimensions, pixel/RD
format, component width/type, channel order, orientation, color space, HDR
state, luminance metadata, and pre-rotation before reading pixels. PNG is not a
parity input. Pre-final-blit comparisons remain labeled `auxiliary`.
`DisplayServer.screen_get_image()` itself returns only an RGBA8 `Image`; the
offscreen format/color/luminance fields in fixture results are explicit
contract values, not metadata reported by that script call.

## Artifacts

Each `MODE/run_N` directory contains:

- `viewport_pre_final_blit.png`: root viewport readback before the final
  compositor blit;
- `viewport_pre_final_blit.rgba8`: its tightly packed row-major RGBA8 pixels;
- on a passing offscreen run, `final_screen.png` and `final_screen.rgba8`: the
  required logical-screen final output;
- on a passing offscreen run, `final_screen_repeat.png` and
  `final_screen_repeat.rgba8`: the same-process final-output stability capture;
- on a capture-enabled window run, `cametal-drawable-*/capture_manifest.json`,
  per-present tight BGRA `.raw`/metadata artifacts, the fixture arm marker, and
  runner-normalized `window_reference.rgba8`;
- when resize validation is requested, `final_screen_same_size.*`,
  `final_screen_257x193.*`, and `final_screen_restored.*`;
- `fixture_result.json`: the project's own full result;
- `godot.stdout` and `godot.stderr`: captured process streams; and
- `godot.log`: an explicit per-run Godot log path.

The runner's top-level JSON embeds the fixture result, renderer/device
identity, exact compute input/expected/actual arrays, representative and
calibration RGBA8 pixels, capture-source/format/color-space metadata, artifact
hashes, command, exit status, elapsed time, timeout/cleanup state, and required
versus auxiliary comparisons.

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
- The validated v1 fixture scope is SDR, one root viewport, arm64 macOS, Metal,
  and Forward+. HDR, additional outputs, editor/project-manager mode, Intel
  macOS, and cross-GPU golden images remain outside that scope.
