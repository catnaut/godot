# macOS GPU offscreen concurrency stress test

Status: implemented and integrated at `06adeca`, with the final documented
baseline at `df1e533`.

`run_concurrency_stress.py` launches real Metal/Forward+ Godot projects in
parallel and treats window creation, presentation, cache damage, divergent
output, and incomplete cleanup as test failures. It does not use headless mode,
a hidden/minimized window, a virtual display, or a software renderer.

Run this test from a logged-in macOS graphical session. Some command sandboxes
deny `CGWindowListCopyWindowInfo`; a null WindowServer query is a test error,
not proof that the target owns no windows.

## Prerequisites

Build the native probes first:

```sh
GODOT_WINDOW_PROBE_BUILD_DIR=/private/tmp/godot-window-probe \
  misc/macos_gpu_offscreen/build_window_probe.sh
```

Use an unsigned local DEV/editor Godot binary which supports
`--gpu-offscreen`. Library validation can prevent the `NSWindow` abort probe
from loading into a signed production binary.

## Default gate

The output directory must be new or empty:

```sh
python3 misc/macos_gpu_offscreen/run_concurrency_stress.py \
  --godot /path/to/godot.macos.editor.dev.arm64 \
  --probe-build-dir /private/tmp/godot-window-probe \
  --output-dir /private/tmp/godot-offscreen-concurrency-run \
  --timeout 120
```

The default campaign contains:

1. three rounds of four processes using one copied project and one shared
   writable user cache; the first round is cold and the next two exercise the
   cache produced under contention;
2. one round of four processes, each with an independent project copy and user
   cache, as the control;
3. one cold round of eight processes using a second shared project/cache.

Use a fresh output directory for each independent cold-cache repetition. A
release stress gate should run the command three times, preserving all three
result directories. Configured user cache roots must not already exist; a
reused explicit `--run-id` fails instead of silently turning a cold test into a
warm one. `--processes`, `--shared-rounds`,
`--isolated-rounds`, `--eight-process-count`, and
`--eight-process-rounds` tune the campaign. The default release campaign keeps
three shared rounds and one isolated round. A targeted post-optimization smoke
gate may explicitly use one shared round, zero isolated rounds, and zero
eight-process rounds; this reduced invocation is not a replacement for the
default release stress gate. The minimum process count remains four.

The runner copies the executable into a clean runtime directory. This prevents
an unrelated project or PCK beside the source executable from taking precedence
over the explicit fixture project.

The activation probe reports the documented AppKit policies (`0`, `1`, and
`2`) separately from a transient `-1` observed during early process
registration. A run still passes only when
the complete documented-policy set is exactly `Prohibited` (`2`); observing
`Regular` (`0`), `Accessory` (`1`), any other undocumented value, a frontmost
transition, or an active transition fails the gate. The result preserves the
number of transient unavailable samples for auditability.

## Per-process assertions

Every process has its own result and log directory and must satisfy all of the
following:

- exit normally before the hard timeout, with no residual process-group
  member;
- report `macos-offscreen`, Metal, Forward+, a real Apple adapter, a nonzero
  logical-device handle, and a nonzero command-queue handle;
- run the fixture's compute shader on the main `RenderingDevice` and match the
  exact expected integer output;
- save valid pre-final and logical-screen final captures, repeat the final
  readback exactly, and match every other process's canonical RGBA8 hash;
- emit one initialized Metal diagnostic report with a positive command-queue
  submission count;
- keep every context-window, Surface, layer, swapchain, drawable,
  `nextDrawable`, present, and execute-and-present counter at zero;
- load the `NSWindow`/`NSPanel` abort hooks before `main()` and call none of
  them;
- remain absent from both all-window and onscreen `CGWindowList` queries for
  its entire sampled lifetime;
- remain inactive, never become frontmost, and keep
  `NSApplicationActivationPolicyProhibited`; these AppKit/workspace checks are
  read-only;
- produce no `ERROR`, `WARNING`, crash, resource-leak, or cache-corruption
  signature in stdout, stderr, or the Godot log.

Each Godot process and each external poller gets a separate process group. On
timeout or probe failure, the runner sends TERM, waits briefly, sends KILL if
needed, reaps all children, checks the process groups again, and records any
cleanup it had to perform as a failure.

## Cache contract

Copied projects enable both the shader-cache and pipeline-cache project
settings. Shared rounds use the same `user://shader_cache` tree concurrently;
isolated rounds use separate trees. The runner hashes every cache file, rejects
zero-byte or leftover `.tmp` files, requires a nonempty shader cache, reuses it
in warm rounds, and requires identical manifests across shared and isolated
copies.

At revision `df1e533`, Metal's
`RenderingDeviceDriverMetal::pipeline_cache_create()` returns `false` while
native pipeline caching is disabled. Godot still creates the historical
`user://vulkan` directory, but no persistent pipeline cache file is expected.
The JSON records `disabled_in_current_metal_backend` instead of treating this
as success or cache-race evidence. If Metal pipeline caching is enabled later,
`--require-pipeline-cache` turns file emission into a mandatory gate.

User cache roots are created under:

```text
~/Library/Application Support/GodotOffscreenConcurrency_<run-id>_...
```

They and all per-process artifacts are deliberately preserved for race
analysis. Exact cache paths are listed in `cache_contract` and in each case's
`cache` object; remove only those exact directories after the evidence is no
longer needed.

## Result format

The runner writes and prints one compact
`godot_macos_gpu_offscreen_concurrency_v1` JSON object. By default it is stored
as `<output-dir>/concurrency_result.json`; `--json-output` selects another
path. Exit status is zero only when every case, batch, cross-batch hash, cache
manifest, and cleanup assertion passes.

Important top-level fields are:

- `configuration` and `host`: the executable, fixture, campaign sizes,
  timeout, and macOS host identity;
- `cache_contract`, `cache_consistency`, and `cache_race_evidence`: exact
  shared/isolated roots, file manifests, current pipeline-cache status, and
  preserved cache-related errors;
- `final_rgba8_sha256_values` and `renderer_identity_values`: cross-process
  determinism and real-device identity;
- `batches[].cases[]`: commands, PIDs, exit/cleanup status, fixture data,
  capture artifacts, Metal diagnostics, native-window/focus observations, and
  log findings.

The complete stdout/stderr, Godot log, probe JSON, fixture JSON, PNG files, and
raw RGBA8 files remain in each process directory. Do not discard a failed
shared-cache run merely because the isolated control passes; that distinction
is the evidence used to diagnose a cache race.
