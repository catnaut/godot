# macOS GPU Offscreen Mode

GPU Offscreen Mode runs an ordinary Godot project with the real Metal device,
the main `RenderingDevice`, and the Forward+ renderer without creating an
`NSApplication`, `NSWindow`, display `CAMetalLayer`, Metal surface, swap chain,
or `CAMetalDrawable`. Rendering reaches the normal final compositor blit and is
submitted to the GPU, but is never presented to a display.

This is distinct from `--headless`: it does not select the dummy renderer or
disable rendering. It also does not create and hide or minimize a window.

## Build requirements

The mode requires a macOS Apple Silicon build with RenderingDevice and Metal
enabled. A typical development build is:

```sh
scons platform=macos target=editor dev_build=yes arch=arm64 \
  metal=yes vulkan=no
```

Requests fail without falling back to another display server when the build or
GPU cannot provide the required backend.

## Run a project

Use the dedicated option:

```sh
./bin/godot.macos.editor.dev.arm64 \
  --gpu-offscreen \
  --path /absolute/path/to/project \
  --resolution 1280x720
```

The equivalent explicit display-driver spelling is:

```sh
./bin/godot.macos.editor.dev.arm64 \
  --display-driver macos-offscreen \
  --path /absolute/path/to/project \
  --resolution 1280x720
```

Metal and Forward+ are selected through the project settings by default. If
overridden on the command line, they must be spelled as
`--rendering-driver metal --rendering-method forward_plus`.

Do not combine this mode with `--headless`, `--embedded`, another display
driver, `--wid`, XR, a non-Metal rendering driver, or a rendering method other
than Forward+. Editor, project-manager, command-line-tool, and dedicated-server
execution are not supported. Invalid combinations and initialization failures
terminate instead of falling back to a path which could create a window.

Audio remains enabled. Select `--audio-driver Dummy` separately when a worker
does not need audio.

Without an offscreen option, normal macOS startup is unchanged and creates its
usual application and window.

## Rendering and output

The display server exposes one logical main window. Its output is a tracked
BGRA8 SDR RenderingDevice texture and framebuffer. Scene rendering, shaders,
GPU particles, post-processing, and compute workloads obtained through
`RenderingServer.get_rendering_device()` continue through their normal GPU
paths. Only the native display surface and final presentation are absent.

After a completed draw, `DisplayServer.screen_get_image()` returns the final
logical-screen image as `Image.FORMAT_RGBA8`. It includes final scaling, color
conversion, screen-format quantization, and debanding. It is not a root
`ViewportTexture` capture.

```gdscript
await RenderingServer.frame_post_draw
var image := DisplayServer.screen_get_image()
if image == null or image.is_empty():
	push_error("No completed offscreen frame is available.")
else:
	image.save_png("user://offscreen.png")
```

Readback is synchronous. It marshals to the render thread and waits for the
relevant GPU work. Before the first completed submitted frame, and immediately
after a successful resize until another frame completes, it returns `null`.

`screen_get_image_rect()` is not implemented for this mode. Read the final
image once and use `Image.get_region()` when a smaller region is needed.

## Resize

`DisplayServer.window_set_size()` resizes the logical main output. Dimensions
are clamped to at least 2 by 2 pixels. A same-size request is a no-op. A failed
allocation preserves the previous output and size; a successful resize replaces
the internal texture and framebuffer and invokes the normal rectangle-changed
callback.

No texture RID is exposed to scripts, so callers cannot retain an invalid RID
across resize or shutdown.

## Process behavior

The offscreen process uses a non-AppKit main loop and launches child instances
directly instead of through LaunchServices. It owns no native window, focus,
display layer, drawable, or presentation state. Each process owns its own Metal
context, command queues, and rendering resources.
