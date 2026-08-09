# macOS Metal baseline

Status: historical pre-implementation evidence. For the implemented mode, see
the [macOS GPU Offscreen Mode guide](../../platform/macos/GPU_OFFSCREEN_MODE.md).

This records the pre-change baseline for the native GPU offscreen work. The
baseline was captured on 2026-08-10 from Godot `4.7.1-stable` at commit
`a13da4feb8d8aefc283c3763d33a2f170a18d541`.

## Host and tools

- macOS 26.5.2 (25F84), Apple M5 with a 10-core integrated GPU.
- `system_profiler SPDisplaysDataType` reports `Metal: Supported`.
- Apple Clang 21.0.0 and macOS SDK 26.5 from Command Line Tools.
- Python 3.9.6 and SCons 4.10.1 in an isolated virtual environment.

The source checkout is shallow and uses the official Godot remote at
`https://github.com/godotengine/godot.git`.

## Build

The successful native arm64 build used:

```sh
/private/tmp/godot-offscreen-venv/bin/scons -j8 \
  platform=macos target=template_debug arch=arm64 \
  vulkan=no angle=no accesskit=no debug_symbols=no
```

On Apple arm64, the macOS platform enables `metal=yes` by default. Vulkan was
disabled because no MoltenVK SDK was installed; ANGLE and AccessKit were also
disabled because their optional dependencies were not installed. These options
do not remove Metal, RenderingDevice, Forward+, or the normal scene renderer.

The sandboxed attempt reached the Metal sources but Apple Clang could not write
its module cache under `~/.cache/clang/ModuleCache`. Re-running the same command
with normal host filesystem access completed successfully. The resulting file
was `bin/godot.macos.template_debug.arm64` (Mach-O arm64, 57 MiB), with SHA-256:

```text
1ac266f50c2167e6c788bffc140add9a02d8f3416725deb0ceaf8a28f42067f8
```

`otool -L` confirms links to Metal, MetalKit, MetalFX, QuartzCore, and AppKit.

## Normal-window smoke test

A temporary 320 x 240 project rendered a lit red `BoxMesh` with a dark-blue
environment. Because an export template intentionally ignores project path
overrides by default, the temporary unpacked project was placed beside the
template binary for this test. It was launched with:

```sh
./bin/godot.macos.template_debug.arm64 \
  --display-driver macos \
  --rendering-driver metal \
  --rendering-method forward_plus \
  --audio-driver Dummy \
  --max-fps 60
```

The process exited with status 0. Relevant output was:

```text
Metal 4.0 - Forward+ - Using Device #0: Apple - Apple M5 (Apple9)
SMOKE_DISPLAY_DRIVER=macOS
SMOKE_NSWINDOW_HANDLE=32931005056
SMOKE_RENDERING_METHOD=forward_plus
SMOKE_ADAPTER_VENDOR=Apple
SMOKE_ADAPTER_NAME=Apple M5 (Apple9)
SMOKE_ADAPTER_API_VERSION=4.0
SMOKE_RD_PRESENT=true
SMOKE_RD_VENDOR=Apple
SMOKE_RD_DEVICE=Apple M5 (Apple9)
SMOKE_FRAME=60
SMOKE_IMAGE_SIZE=(320, 240)
SMOKE_CENTER_PIXEL=(1.0, 0.2353, 0.1451, 1.0)
SMOKE_SAVE_ERROR=0
```

`SMOKE_NSWINDOW_HANDLE` is the non-zero `NSWindow *` returned by
`DisplayServer.window_get_native_handle(DisplayServer.WINDOW_HANDLE)`. The
viewport readback was saved as a 320 x 240 RGB PNG with SHA-256:

```text
941f728a1ff0ec3bcbf7d969a05454580e2c8775b3e61137367067fb0b0f5721
```

This establishes that the unmodified engine can build and run its normal
macOS window path with Metal, Forward+, a real RenderingDevice, GPU shader
compilation, scene rendering, and viewport readback before offscreen changes.
