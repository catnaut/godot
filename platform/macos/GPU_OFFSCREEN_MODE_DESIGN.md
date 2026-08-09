# macOS GPU Offscreen Mode: startup, Metal, and RenderingDevice design

Status: **implemented**. The complete startup, surface-less Metal
`RenderingDevice`, texture-backed screen, final compositor, readback,
pre-present reference, and concurrency validation path is present at
`df1e533724e6d31516e78c87c7f40a0af17b9cfc`.

This document is retained as the architecture and staged-implementation
record. Its source audit, line references, alternatives, imperative wording,
and implementation plan describe the pre-change Godot `4.7.1-stable` revision
`a13da4f`; they are not statements that the current mode is unavailable. Use
[`GPU_OFFSCREEN_MODE.md`](GPU_OFFSCREEN_MODE.md) for current build and usage
instructions. `ERR_UNAVAILABLE` now denotes an unsupported build/context or a
real capability failure, not a placeholder for an unfinished rendering seam.

The completed implementation kept the fail-closed startup invariant: a mode
error terminates without falling back to the regular `macos` DisplayServer.
"Fail-closed" therefore describes safety behavior, not the implementation
status.

The validated v1 scope is Apple Silicon macOS, Metal, Forward+, SDR, ordinary
project execution, and one logical main output. Editor/project-manager/tool
modes, non-Metal drivers, non-Forward+ methods, dedicated-server projects, and
native embedding are rejected explicitly. HDR, XR/additional outputs, Intel,
async readback, and public output generation/format metadata remain outside the
validated scope; this record's original proposal that every such combination
must have an early rejection is not a claim about current coverage.

## Goal and invariants

The target mode is a macOS-only GPU offscreen runtime mode. It must use the
normal Metal `RenderingDevice` and Forward+ renderer, but it must never call an
`NSWindow` or `NSPanel` initializer, create a display `CAMetalLayer`, acquire a
`CAMetalDrawable`, create a rendering-context Surface/swapchain, or issue a
native present operation. Creating a window and hiding, minimizing, ordering
out, or making it transparent later is not an implementation of this contract.

The public spelling is `--gpu-offscreen`; the internal `DisplayServer` name is
`macos-offscreen`. Explicit `--display-driver macos-offscreen` selects the same
startup path. A project setting cannot select the mode because the macOS OS
implementation is chosen before project settings are loaded.

The original first validation target was arm64 macOS, Metal, ordinary project
execution, Forward+, and SDR output. The implemented v1 restrictions and the
remaining unvalidated combinations are summarized above and in the user guide.

The implementation must preserve these invariants:

1. `MTL::CreateSystemDefaultDevice()` creates the real GPU device.
2. Scene rendering, shaders, GPU particles, post-processing, and user `RenderingDevice` compute workloads use the normal renderer and resource paths.
3. The root viewport has a deterministic logical pixel size and remains render-visible.
4. The final compositor blit is retained so output format, color conversion, content scaling, letterboxing, and debanding match windowed Metal mode.
5. Frame submission is retained, but native display presentation is absent by construction.
6. The completed output is an ordinary `RenderingDevice` texture that can be read back or saved.
7. The mode is explicit and is not an alias for `--headless`, the dummy renderer, a hidden window, or the existing `GODOT_MTL_OFF_SCREEN` experiment.
8. Startup is fail-closed: an error cannot fall back to the regular `macos`
   display driver or create AppKit error UI.
9. The process never calls `[NSApplication sharedApplication]`, activates the
   application, claims focus, or builds regular application menus.

## Executive conclusion

Metal device and `RenderingDevice` initialization already work without a display surface. Compute is also surface-independent. Forward+ renders every viewport into an ordinary render target before the compositor performs the final screen blit. The only hard coupling is the current representation of the main `RenderingDevice` and final output as a presentable screen.

The recommended seam is therefore **an offscreen screen/output implemented inside `RenderingDevice` with ordinary RD textures and framebuffers, not a Metal `Surface` or swapchain**. A logical macOS display backend can keep `MAIN_WINDOW_ID` and its size semantics while never calling `RenderingContextDriver::window_create()`. The renderer can still call `draw_viewports(true)` and execute the existing final blit into the offscreen framebuffer. Because no swapchain is acquired or added to `Frame::swap_chains_to_present`, normal command buffers are submitted without drawable acquisition or presentation. The integrated driver may use its execute-and-present entry point as a generic submit with an empty swapchain list; the relevant invariant is zero swapchain-bearing calls, not that the function is unreachable.

This is a smaller and safer long-term seam than repairing the current Metal `SurfaceOffscreen`: it provides normal RID lifetime and hazard tracking, makes readback straightforward, preserves the final compositor shader, and leaves native Metal window presentation unchanged.

## Pre-change macOS startup and server-selection audit

### Process and OS selection happen before `Main::setup()`

The macOS entry point has an early decision which the generic command-line
parser cannot make later:

1. `platform/macos/godot_main_macos.mm::main()` performs a preliminary scan for
   `--embedded`, strings in `OS_MacOS::headless_args`, and the
   `--display-driver headless` pair. It constructs `OS_MacOS_Embedded`,
   `OS_MacOS_Headless`, or `OS_MacOS_NSApp` before `Main::setup()` parses the
   complete command line.
2. `OS_MacOS_NSApp::OS_MacOS_NSApp()` in `platform/macos/os_macos.mm` calls
   `[GodotApplication sharedApplication]`, selects the regular activation
   policy, installs the application delegate, and builds application menus.
   `OS_MacOS_NSApp::run()` then enters `[NSApp run]`. A strict offscreen process
   must never take this branch.
3. `platform/macos/godot_application_delegate.mm::GodotApplicationDelegate::
   applicationDidFinishLaunching:` calls `OS_MacOS_NSApp::start_main()`.
   `start_main()` runs `Main::setup()`, `Main::start()`, initializes the
   `MainLoop`, and installs a CFRunLoop observer which calls
   `Main::iteration()`.
4. `OS_MacOS_Headless::run()` and `OS_MacOS_Embedded::run()` already
   demonstrate the required alternative shape: setup/start, a manual
   `Main::iteration()` and CFRunLoop loop, then `MainLoop::finalize()` and
   `Main::cleanup()`. Embedded startup also transforms the process to a
   background application in `godot_main_macos.mm::main()`.
5. The `OS_MacOS::create_instance()` (`create_instance()`) override chooses
   direct Unix process creation only
   when an argument matches `OS_MacOS::headless_args`; other bundled launches
   use LaunchServices. Both offscreen spellings must use the early/direct route
   so restarts and child instances cannot re-enter normal application startup.

`OS_MacOS::OS_MacOS()` currently registers `DisplayServerMacOS`
unconditionally. That is unsafe for a strict mode: even if offscreen creation
fails later, generic fallback can instantiate the regular display server. The
offscreen OS class must therefore use a constructor/registration path which
does not register the regular `macos` driver.

### Generic command-line parsing and fallback

`main/main.cpp` contains the authoritative full parse:

- `NULL_DISPLAY_DRIVER` is `headless`, and `--headless` also forces Dummy
  audio.
- `EMBEDDED_DISPLAY_DRIVER` is `embedded`, and `--embedded` selects it only on
  macOS.
- `Main::setup()` parses `--display-driver`, rendering method, rendering
  driver, and window resolution. The normal arm64 macOS RenderingDevice driver
  is Metal.
- `Main::setup2()` creates the selected `DisplayServer`. On failure it
  currently tries every registered non-headless display server. Explicit
  offscreen selection must disable this fallback; otherwise a Metal or factory
  error can silently instantiate `DisplayServerMacOS` and an `NSWindow`.
- After server setup, `Main::setup2()` calls `DisplayServer::show_window()`
  when subwindows are supported and initializes `RenderingServerDefault`.

The normal path then calls `DisplayServerMacOS::_create_window()`, allocates
`GodotWindow`/`GodotContentView`, and reaches
`platform/macos/godot_content_view.mm::GodotContentView::makeBackingLayer()`,
which returns a `CAMetalLayer`.
`DisplayServerMacOS::show_window()` calls
`GodotApplication::activateApplication()` and orders the native window front.
The offscreen branch must occur before all of those operations, not inside
`show_window()`.

### Draw eligibility is not native-present eligibility

`main/main.cpp::Main::iteration()` computes `wants_present` from
`DisplayServer::can_any_window_draw()` or additional outputs and decides
whether to call `RenderingServer::draw(wants_present, ...)`. Despite the
variable name, the boolean controls more than native presentation:

- `servers/rendering/rendering_server_default.cpp::RenderingServerDefault::_draw()`
  performs scene and particle work, then passes it to
  `servers/rendering/renderer_viewport.cpp::RendererViewport::draw_viewports()`;
- eligible viewports render independently, but their final
  render-target-to-screen blits run only when `p_swap_buffers` is true; and
- `RendererCompositorRD::end_frame()` passes the same value to
  `RenderingDevice::swap_buffers(p_present)`.

`RenderingDevice::swap_buffers(false)` can still submit GPU work, so
`RendererViewport::draw_viewports(false)` is useful for an early
root-viewport-only vertical slice. It is not the final parity architecture,
because it suppresses the final compositor blit. The final texture-backed
output keeps logical draw eligibility true and passes
`p_swap_buffers=true`; native presentation is absent because the output kind
has no Surface/swapchain and contributes nothing to
`Frame::swap_chains_to_present`. Do not introduce a
`can_any_window_present()` result that passes false and accidentally removes
required final-output work.

## Pre-change native Metal display path and reusable device path

### Device creation does not depend on a window

The real Metal device path is:

```text
DisplayServerMacOS constructor
  -> RenderingContextDriverMetal::initialize()
       -> MTL::CreateSystemDefaultDevice()
       -> MetalDeviceProperties and GPU identity
  -> RenderingDevice::initialize(context, main_window)
       -> context->driver_create()
       -> MTL3::RenderingDeviceDriverMetal
       -> RenderingDeviceDriverMetal::_initialize()
       -> RenderingDeviceDriverMetal::_create_device()
       -> MTL3::RenderingDeviceDriverMetal::_create_device()
            -> device->newCommandQueue()
```

Relevant source:

- `drivers/metal/rendering_context_driver_metal.cpp:60`, `RenderingContextDriverMetal::initialize()`, creates the device with `MTL::CreateSystemDefaultDevice()` at line 65 and fills the Apple GPU device record at lines 71-76.
- `drivers/metal/rendering_context_driver_metal.cpp:90`, `RenderingContextDriverMetal::driver_create()`, constructs the Metal 3 driver.
- `drivers/metal/rendering_device_driver_metal.cpp:2775`, `RenderingDeviceDriverMetal::_create_device()`, takes the already-created `MTL::Device` from the context.
- `drivers/metal/rendering_device_driver_metal.cpp:2861`, `RenderingDeviceDriverMetal::_initialize()`, creates device properties, pixel formats, resource cache, shader container, and copy queue without consulting a surface.
- `drivers/metal/rendering_device_driver_metal3.cpp:94`, `MTL3::RenderingDeviceDriverMetal::_create_device()`, creates the real `MTLCommandQueue` at line 98.
- `drivers/metal/rendering_device_driver_metal.cpp:2428`, `get_resource_native_handle()`, exposes nonzero native handles for `DRIVER_RESOURCE_LOGICAL_DEVICE` and `DRIVER_RESOURCE_COMMAND_QUEUE` at lines 2430-2441. These are useful validation probes.

The audited revision needed an explicit null check immediately after
`MTL::CreateSystemDefaultDevice()`. The integrated implementation now uses
`ERR_FAIL_NULL_V_MSG(..., ERR_CANT_CREATE, ...)` before dereferencing the
device.

### Native window and Surface creation

The native display path is currently inseparable inside `DisplayServerMacOS::_create_window()`:

```text
DisplayServerMacOS::_create_window()
  -> [[GodotWindow alloc] initWithContentRect:...]
  -> GodotContentView
  -> setWantsLayer:YES
  -> [view layer]
  -> WindowPlatformData.metal.layer = CA::MetalLayer*
  -> RenderingContextDriver::window_create(window_id, platform_data)
  -> RenderingContextDriverMetal::surface_create(platform_data)
  -> SurfaceLayer(CA::MetalLayer*, MTL::Device*)
```

Relevant source:

- `platform/macos/display_server_macos.mm:108`, `DisplayServerMacOS::_create_window()`.
- The `GodotWindow` allocation is at lines 136-141; the content view and `setWantsLayer:TRUE` are at lines 145-151; the layer is obtained at line 170.
- The Metal layer is placed in `RenderingContextDriverMetal::WindowPlatformData` at lines 202-204, followed by `rendering_context->window_create()` at line 206.
- `servers/rendering/rendering_context_driver.cpp:36-53` maps a logical `WindowID` to a `SurfaceID`; `window_create()` always calls the backend's `surface_create()`.
- `drivers/metal/rendering_context_driver_metal.h:81-84` shows that Metal `WindowPlatformData` contains only a `CA::MetalLayer *`.
- `platform/macos/display_server_macos.mm:3786-3927`, the `DisplayServerMacOS` constructor, initializes the rendering context, unconditionally calls `_create_window()` at line 3888, then initializes the main RD with `MAIN_WINDOW_ID`, creates its screen, and selects `RendererCompositorRD` at lines 3921-3926.

An offscreen runtime must branch before `_create_window()`. Creating a window and then hiding, ordering out, minimizing, or making it transparent does not meet the invariant.

### CAMetalLayer, drawable acquisition, and presentation

`SurfaceLayer` is the native path:

- `drivers/metal/rendering_context_driver_metal.cpp:98`, `SurfaceLayer`, stores a `CA::MetalLayer`.
- Its constructor configures `framebufferOnly`, opacity, pixel format, and device at lines 107-114.
- `SurfaceLayer::resize()` at line 120 sets drawable size/count, display sync, EDR/color space, and the screen format.
- `SurfaceLayer::acquire_next_frame_buffer()` at line 181 calls `layer->nextDrawable()` at line 192 and attaches the drawable texture to the driver framebuffer.
- `SurfaceLayer::present()` at line 200 calls `presentDrawable*()` at lines 213-216.
- The barrier-enabled path instead takes `Surface::next_drawable()` and later calls `MTL::Drawable::present*()`.

The generic screen/swapchain path is:

```text
RenderingDevice::screen_create(window_id)
  -> context->surface_get_from_window(window_id)
  -> driver->swap_chain_create(surface)

RendererCompositorRD::blit_render_targets_to_screen()
  -> RenderingDevice::screen_prepare_for_drawing()
       -> driver->swap_chain_acquire_framebuffer()
       -> Frame::swap_chains_to_present.push_back()
  -> RenderingDevice::draw_list_begin_for_screen()
  -> final blit draw

RendererCompositorRD::end_frame(p_present)
  -> RenderingDevice::swap_buffers(p_present)
  -> RenderingDevice::_end_frame()
  -> RenderingDevice::_execute_frame(p_present)
  -> driver->command_queue_execute_and_present(..., swapchains)
  -> Metal Surface present/drawable path
```

Relevant source:

- `servers/rendering/rendering_device.cpp:5360-5374`, `screen_create()`.
- `servers/rendering/rendering_device.cpp:5377-5424`, `screen_prepare_for_drawing()`, acquires the framebuffer and appends the swapchain to `swap_chains_to_present` at line 5422.
- `servers/rendering/rendering_device.cpp:5512-5543`, `draw_list_begin_for_screen()`, uses the surface size, swapchain render pass, and acquired framebuffer.
- `servers/rendering/rendering_device.cpp:7868`, `swap_buffers()`.
- `servers/rendering/rendering_device.cpp:8048`, `_begin_frame()`; line 8102, `_end_frame()`; line 8130, `execute_chained_cmds()`; line 8187, `_execute_frame()`.
- `drivers/metal/rendering_device_driver_metal.cpp:896-1007` implements Metal swapchain creation, resize, acquisition, and destruction over a `RenderingContextDriverMetal::Surface`.
- `drivers/metal/rendering_device_driver_metal3.cpp:196-295`, `_execute_and_present_barriers()`, obtains drawables at lines 254-265 and calls `Drawable::present*()` at lines 267-279.
- `drivers/metal/rendering_device_driver_metal3.cpp:297-325`, `_execute_and_present()`, calls `Surface::present()` at lines 317-320.

Calling `swap_buffers(false)` is not sufficient if a screen swapchain is still used. `_execute_frame()` only clears `swap_chains_to_present` when `frame_can_present` is true (`servers/rendering/rendering_device.cpp:8187-8211`). A later `screen_prepare_for_drawing()` detects an already-pending swapchain and directly calls `command_queue_execute_and_present()` at lines 5387-5395. True offscreen mode must not create or queue a swapchain in the first place.

### The existing `GODOT_MTL_OFF_SCREEN` path is not true offscreen

`drivers/metal/rendering_context_driver_metal.cpp:242-394` defines
`drivers/metal/rendering_context_driver_metal.cpp::SurfaceOffscreen`, selected
by the `GODOT_MTL_OFF_SCREEN=1` environment variable at lines 396-403. It is
unsuitable for this feature:

- Its constructor still requires and configures a `CA::MetalLayer` (`SurfaceOffscreen::SurfaceOffscreen()`, lines 254-263).
- It calls `layer->nextDrawable()` (the `nextDrawable()` API) periodically at
  lines 346-355.
- It calls `presentDrawable()` at lines 360-371.
- Its residency set is obtained from the layer at lines 390-392.
- It uses a fixed three-slot ring instead of `p_desired_framebuffer_count`.
- Slot retirement is keyed from `rear`, not an immutable per-submission slot.
- It retires a texture from an `addScheduledHandler`, which only means the command buffer was scheduled, not that GPU use completed.
- Its private textures request only `MTL::TextureUsageRenderTarget`, use untracked hazards, and are not directly represented by an RD `RID` for ordinary readback.

This environment variable must not become the public mode switch. The class should eventually be removed, or renamed as an experimental throttled presentation path if it has another intended use.

## RenderingDevice and compute without a Surface

### Surface-less RD initialization is already supported

`RenderingDevice::initialize()` takes an optional main window. With `INVALID_WINDOW_ID`:

- `main_surface` remains zero (`servers/rendering/rendering_device.cpp:8320-8330`).
- Device selection accepts a graphics device without testing presentation support (`8351-8364`).
- A graphics+compute main queue and transfer queue are created normally (`8391-8434`).
- Frames, command buffers, fences, draw graph, staging resources, samplers, and capability state are initialized normally after line 8443.

There are multiple in-tree proofs:

- `DisplayServer::is_rendering_device_supported()` constructs a context and calls `rd->initialize(rcd)` with no surface at `servers/display/display_server.cpp:2092-2167`, especially lines 2146-2151.
- `DisplayServer::can_create_rendering_device()` repeats that path at `servers/display/display_server.cpp:2174-2253`, especially lines 2228-2233.
- `RenderingDevice::create_local_device()` calls `initialize(context)` with no window at `servers/rendering/rendering_device.cpp:9026-9033`.
- Betsy creates a Metal context and surface-less RD at `modules/betsy/image_compress_betsy.cpp:95-129`, dispatches compute work at lines 639-819, and reads the result at line 832.
- The RD lightmapper similarly initializes without a surface at `modules/lightmapper_rd/lightmapper_rd.cpp:1181-1205`, dispatches compute throughout the file, and uses `texture_get_data()` for results.

`DisplayServer::can_create_rendering_device()` explicitly rejects a display server named `headless` at `servers/display/display_server.cpp:2174-2177`. The new mode should have its own identity and must not masquerade as the headless display server.

### Main-device semantics are incorrectly coupled to a display Surface

A naïve call to `RenderingDevice::initialize(context)` is not enough for the main renderer:

- `is_main_instance` is currently `(singleton == this) && (p_main_window != INVALID_WINDOW_ID)` at `servers/rendering/rendering_device.cpp:8325`.
- Without a main surface, `frame_count` is forced to one at lines 8366-8369 instead of using the configured frame queue.
- Device/header reporting and main pipeline-cache setup are guarded by `is_main_instance` at lines 8378 and 8581.
- `submit()` and `sync()` reject main instances at lines 7884-7904, so changing this flag also changes public behavior, not just logging.

The implementation must separate these concepts:

1. singleton/main renderer role;
2. whether a native present surface exists;
3. frame queue depth;
4. whether explicit local-device `submit()`/`sync()` is allowed.

An initialization options structure is preferable to another boolean. For example, a main offscreen RD should be a main renderer with the normal configured frame queue, no present surface, and normal main-device API semantics.

### Compute is independent of Surface and presentation

The Metal compute path has no reference to `Surface`, swapchain, layer, or drawable:

- `drivers/metal/rendering_device_driver_metal.cpp:2191-2268` binds compute pipelines and uniform sets, dispatches, and creates the `MTLComputePipelineState`.
- `drivers/metal/metal3_objects.cpp:1378-1497` creates a `MTLComputeCommandEncoder`, binds resources, and calls `dispatchThreadgroups()`.
- `drivers/metal/rendering_device_driver_metal.cpp:849-859`, `command_queue_family_get()`, can return compute and transfer queue families without a surface.
- GPU particles use the same main RD compute-list API in `servers/rendering/renderer_rd/storage_rd/particles_storage.cpp:1207-1233` and other dispatch sites in that file.

Therefore compute should work unchanged once the main surface assumption is removed. It still needs a runtime test because initialization support alone does not prove command submission and readback in the new main-device role.

## Forward+ viewport dependencies

### Scene rendering is already offscreen

Every RD viewport owns an ordinary render target:

- `RendererViewport::viewport_initialize()` creates it at `servers/rendering/renderer_viewport.cpp:991-997`.
- `_configure_3d_render_buffers()` configures scene buffers from the render target and viewport sizes at `servers/rendering/renderer_viewport.cpp:136-301`.
- `_draw_3d()` calls `RSG::scene->render_camera()` with those render buffers at lines 305-335.
- `_draw_viewport()` renders the normal 3D and 2D paths into that target.
- `RendererViewport::Viewport::viewport_to_screen` defaults to `INVALID_WINDOW_ID` in `servers/rendering/renderer_viewport.h:83` and is only a final-output attachment.

The render target is a regular readback-capable RD texture. `TextureStorage::_update_render_target()` creates it at `servers/rendering/renderer_rd/storage_rd/texture_storage.cpp:4263-4379`. `render_target_get_color_usage_bits()` includes `TEXTURE_USAGE_CAN_COPY_FROM_BIT` for the non-MSAA resolve texture at lines 5293-5299. SDR uses `R8G8B8A8_UNORM`; HDR uses `R16G16B16A16_SFLOAT` at lines 5285-5290.

`RenderingDevice::texture_get_data()` implements synchronous copy/readback at `servers/rendering/rendering_device.cpp:2673-2789`; the ordinary texture API reaches it through `TextureStorage::texture_2d_get()` at `servers/rendering/renderer_rd/storage_rd/texture_storage.cpp:1882-1893`. `ViewportTexture::get_image()` calls the RenderingServer texture path at `scene/main/viewport.cpp:197-203`.

The movie writer is another useful precedent: `MovieWriter::add_frame()` finds the viewport attached to `MAIN_WINDOW_ID` and reads its render-target texture at `servers/movie_writer/movie_writer.cpp:186-203`. It proves ordinary main viewport capture, but it captures before the final screen blit and relies on a logical screen attachment.

### Visibility and logical attachment must be preserved

`RendererViewport::draw_viewports()` determines visibility at `servers/rendering/renderer_viewport.cpp:782-985`:

- A nonempty `viewport_to_screen_rect` initially marks a viewport visible at line 827.
- `VIEWPORT_UPDATE_ALWAYS`, `VIEWPORT_UPDATE_ONCE`, or a used render target can also mark it visible at lines 835-847.
- Size must be greater than one pixel in both dimensions at line 851.
- Rendering occurs at lines 925-929.
- A final blit is queued only when `viewport_to_screen != INVALID_WINDOW_ID` at lines 931-951.
- Collected blits execute only when `p_swap_buffers` is true at lines 979-984.

The root `Window` assumes `MAIN_WINDOW_ID`, obtains its size/focus state from the DisplayServer, and uses `VIEWPORT_UPDATE_WHEN_VISIBLE` (`scene/main/window.cpp:1679-1705`). `_update_viewport_size()` allocates the viewport only when it is visible and has a valid logical window or embedder, then attaches it to that window at `scene/main/window.cpp:1302-1435`.

Consequently, the offscreen display implementation should retain a logical `MAIN_WINDOW_ID` record with deterministic size and visible semantics even though there is no native object. Detaching the root viewport and relying on accidental render-target use is fragile.

### The final blit is part of output parity

`RendererCompositorRD::blit_render_targets_to_screen()` at `servers/rendering/renderer_rd/renderer_compositor_rd.cpp:42-121`:

1. prepares the screen framebuffer;
2. chooses a pipeline for its format;
3. samples the viewport render target;
4. applies source/destination rectangles, rotation, lens mode, color-space metadata, HDR scaling, and optional debanding;
5. draws into the screen framebuffer.

The shader performs final linear/sRGB conversion and deterministic screen-space dither at `servers/rendering/renderer_rd/shaders/blit.glsl:88-190`. Native SDR Metal output is `B8G8R8A8_UNORM` with `COLOR_SPACE_REC709_NONLINEAR_SRGB`, while HDR is `R16G16B16A16_SFLOAT` with `COLOR_SPACE_REC709_LINEAR` (`SurfaceLayer::resize()`, `drivers/metal/rendering_context_driver_metal.cpp:156-175`).

Reading only the viewport texture is useful, but it is not always byte-equivalent to the final window output. Offscreen parity should therefore retain this final blit and make its destination readable.

## Comparison with existing screen-less paths

| Existing path | Real GPU/RD | Scene Forward+ | Final blit parity | Native window-free | Reusable conclusion |
| --- | --- | --- | --- | --- | --- |
| `OS_MacOS_Headless` / `DisplayServerHeadless` | No normal renderer | No | No | Yes | Reuse the manual OS loop and no-op UI shape only; `DisplayServerHeadless::get_rendering_drivers_func()` exposes `dummy`, its factory chooses `RasterizerDummy`, logical sizes are empty, `can_any_window_draw() == false`, and it is rejected by `can_create_rendering_device()` |
| `OS_MacOS_Embedded` / `DisplayServerMacOSEmbedded` | Yes | Yes | Different transport | **No** | Reuse the background-startup and virtual-window ideas only; it is tools-only and still creates a `CAMetalLayer`, Metal Surface/swapchain, and `CAContext` |
| Local RD (`create_local_device`, Betsy, Lightmapper) | Yes | Not a main scene renderer | N/A | Yes | Proves Metal/RD/compute/readback need no Surface |
| Viewport/SubViewport render target | Yes | Yes | Before final screen blit | Yes when used independently | Reuse normal render-target and readback machinery |
| `--write-movie` / MovieWriter capture | Yes | Yes | Before final screen blit | No, currently attached to main screen | Reuse logical viewport lookup/capture pattern |
| Web `OFFSCREEN_FRAMEBUFFER` | GL/Emscripten-specific | Different backend | Different | Platform-specific | Not a Metal/RD seam |
| Metal `GODOT_MTL_OFF_SCREEN` | Yes | Yes | Sometimes | **No** | Do not use; it still creates/uses/presents a drawable |
| `--disable-render-loop` | Driver-dependent | Stops automatic scene rendering | No | No guarantee | Not reusable: it disables the render loop rather than removing native presentation |

At the audited pre-change revision, there was no generic RD main-output
abstraction that was both screen-less and retained the final compositor blit.
The integrated `ScreenOutput::TEXTURE_OFFSCREEN` path supplies that seam.

## Implemented architecture and original design rationale

The architecture recommended below was implemented. The subsections preserve
their original proposal wording so design decisions remain reviewable; the
current names and user-facing behavior are summarized in the usage guide.

### 1. Select an explicit, fail-closed macOS runtime mode

Add `OS_MacOS_Offscreen`, selected by the preliminary parser in
`godot_main_macos.mm` for `--gpu-offscreen` and the
`--display-driver macos-offscreen` pair. It must:

- use the `OS_MacOS_Headless::run()` manual-loop pattern without calling
  `[NSApplication sharedApplication]`;
- transform the process to a background application so it does not claim a
  Dock presence, activation, focus, or Spaces state;
- register only `macos-offscreen` plus the existing final headless sentinel,
  never the regular `macos` driver;
- override `OS_MacOS::alert()` with stderr logging, because the base
  implementation constructs `NSAlert`/`NSPanel` and calls
  `[NSApplication sharedApplication]`;
- preserve normal audio unless the user separately disables it;
- route `OS_MacOS::create_instance()` directly for either offscreen spelling;
  and
- reject conflicts with headless/embedded modes, editor/project-manager entry,
  `gl_compatibility`, non-Metal rendering drivers, and unsupported builds
  before DisplayServer creation.

Explicit offscreen creation in `Main::setup2()` is fail-closed: it cannot try a
different registered DisplayServer after factory or Metal initialization
failure. Current macOS code switches Metal to Vulkan on `__x86_64__` at
`platform/macos/display_server_macos.mm:3791-3801`; the strict mode must never
take that fallback. Intel remains unvalidated and should report a clear
capability error only if its dedicated Metal/RenderingDevice initialization
actually fails.

### 2. Provide logical display state without native UI

Add `DisplayServerMacOSOffscreen`, preferably deriving from
`DisplayServerHeadless` to reuse no-op native UI/input methods. It owns a
`RenderingContextDriverMetal` and the main `RenderingDevice`, and exposes one
logical `MAIN_WINDOW_ID` whose size is the requested project/CLI resolution.
Required behavior is:

- `get_name()` returns `macos-offscreen`, and the only rendering driver is
  `metal`;
- the logical main screen/window has position `(0, 0)`, scale `1`, a stable
  nominal DPI, windowed mode, a requested non-zero size, visible semantics,
  and deterministic focus/input defaults;
- `window_can_draw()` and `can_any_window_draw()` return true so ordinary
  project frames and force-redraw requests run;
- native handles are zero, native menus/dialogs/status items are unavailable,
  and no subwindow feature is advertised (child windows are embedded);
- logical resize changes only size/callback state; and
- destruction releases the `RenderingDevice` before the rendering context.

Its records contain no Objective-C window, view, layer, menu, or delegate
pointers. Initialization must not call
`DisplayServerMacOS::_create_window()`, `RenderingContextDriver::window_create()`,
`RenderingContextDriver::surface_create()`, or native
`RenderingDevice::screen_create()`.

### 3. Initialize a main RenderingDevice without a present Surface

Refactor `RenderingDevice::initialize()` so main-renderer role is not inferred from `p_main_window != INVALID_WINDOW_ID`. A structured configuration should specify:

- main renderer versus local device;
- optional present surface/window;
- frame queue count policy;
- explicit-submit API policy;
- pipeline-cache/header behavior.

For GPU offscreen mode:

- call `RenderingContextDriverMetal::initialize()` normally;
- do **not** call `RenderingContextDriver::window_create()`;
- initialize the singleton RD as a main renderer with no main surface;
- use the normal configured frame queue, not the local-device one-frame default;
- create `RendererCompositorRD`/Forward+ normally.

### 4. Add an RD texture-backed offscreen screen/output

Generalize the internal `screen_*` implementation in `servers/rendering/rendering_device.{h,cpp}` from two maps of swapchain IDs/framebuffers into a screen output record with two kinds:

```text
NativePresentOutput
  SurfaceID + SwapChainID + driver framebuffer

TextureOffscreenOutput
  logical size + format + color-space/HDR metadata
  one normal RD texture/framebuffer slot per queued frame
  latest submitted/completed slot
```

Add an internal or public engine method such as `screen_create_offscreen(window_id, size, format, color_space, metadata)`. The name is illustrative; the API should describe an output, not pretend an OS display surface exists.

For `TextureOffscreenOutput`:

- allocate ordinary RD textures with `COLOR_ATTACHMENT`, `CAN_COPY_FROM`, and any sampling/copy usages required by the readback API;
- use `B8G8R8A8_UNORM` plus nonlinear Rec.709/sRGB metadata for normal SDR parity;
- use `R16G16B16A16_SFLOAT` plus linear Rec.709 and explicit luminance metadata for opt-in HDR;
- create normal RD framebuffer RIDs;
- select the current frame's slot in `screen_prepare_for_drawing()`;
- branch `draw_list_begin_for_screen()` to the ordinary RID framebuffer path;
- do not create a context `SurfaceID`, driver `SwapChainID`, or `CAMetalLayer`;
- do not append anything to `Frame::swap_chains_to_present`;
- expose the most recently completed texture RID and an Image/readback helper.

The existing compositor can then continue calling `screen_prepare_for_drawing()`, `screen_get_framebuffer_format()`, `screen_get_color_space()`, and `draw_list_begin_for_screen()` unchanged. `RenderingServerDefault::_draw()` must continue receiving `p_swap_buffers=true`: at `servers/rendering/rendering_server_default.cpp:76-115`, that value controls both viewport final blits and RD presentation. In offscreen mode it means "produce the final output"; the empty present list guarantees only command submission occurs.

`RendererCompositorRD` currently obtains HDR luminance values directly from the context driver's window Surface (`renderer_compositor_rd.cpp:54-58` and `255-259`). Move those queries behind RD screen-output getters so native outputs delegate to the Surface and offscreen outputs return their stored metadata. This also prevents division by zero for linear HDR offscreen output.

### 5. Define slot completion and readback precisely

The texture-ring state machine must be:

```text
available -> recording -> submitted -> GPU completed/readable -> available
```

Use ordinary RD resource tracking and the per-frame fence already waited by `_begin_frame()` before a slot is reused. Do not use `MTLCommandBuffer.addScheduledHandler` as a completion signal. A synchronous image request may call the existing `texture_get_data()` path, which flushes and stalls all frames. A throughput-oriented API should use `texture_get_data_async()` and retain the source slot until its callback/completion.

On resize, flush/stall all frames before replacing output textures and framebuffers, then invalidate previously returned transient texture handles. A stable public texture resource may instead proxy the latest completed slot.

### 6. Keep native Metal presentation unchanged

Normal window mode should keep `SurfaceLayer`, Metal swapchains, and drawable presentation. The offscreen mode should not enter that code at all. Avoid adding null-layer behavior to `SurfaceLayer`, because that makes violations difficult to detect and leaves drawable-specific assumptions throughout the path.

## Alternatives considered

### No screen/output; capture only the root viewport

This is the smallest vertical slice and is useful for proving Forward+ and compute. Initialize RD without a surface, force the root viewport visible, skip compositor screen blits, submit with no present, and read the root viewport texture.

It is not the final architecture because:

- it loses final color conversion/debanding/content-scale output;
- `p_swap_buffers=false` suppresses the compositor blit itself;
- current main-instance/frame-count semantics become local-device semantics;
- MovieWriter and root-window attachment assumptions need special cases;
- parity can only be claimed at the pre-blit viewport texture.

### Repair Metal `SurfaceOffscreen` into a layerless texture swapchain

This is superficially small and keeps `screen_*` call sites. A correct version would remove the layer, allocate texture slots, distinguish submission/retirement from native presentation in both Metal barrier paths, handle null/no residency sets, and expose completed textures for RD readback.

It is not recommended as the primary seam because:

- it models a non-presentable texture target as a display Surface and swapchain;
- driver-owned raw `MTLTexture` objects are outside ordinary RID lifetime/hazard tracking;
- exposing them requires careful external-texture ownership or an extra copy;
- both `_execute_and_present()` implementations must be changed despite no presentation being desired;
- the current API name and pending-swapchain behavior make accidental native presentation easier.

It may be a fallback if minimizing generic RD changes is valued over maintainability, but it must still have explicit `requires_native_present`/`frame_submitted` semantics and completion-based slot retirement.

### Compositor-specific final texture target

The compositor could directly own a final-output texture and refactor the final blit helper to draw either to screen or that texture. This avoids changes to RD screens but duplicates logical output size, color metadata, lifecycle, and root-viewport attachment behavior at the compositor layer. An RD offscreen output record centralizes those concerns and keeps the current compositor call graph.

## Readback contract

Two outputs should be documented separately:

1. **Viewport render result**: the existing `ViewportTexture`, before the final compositor blit. It is already readable and useful for render pipelines that want linear/HDR scene data.
2. **Final offscreen output**: the texture-backed screen result, after final scaling/color conversion/debanding. This is the parity target for normal windowed Metal rendering immediately before native presentation.

The final output API should report width, height, RD data format, color space, and frame sequence number. For SDR, raw bytes are BGRA if the target matches `B8G8R8A8_UNORM`; an Image/save helper must normalize channel order explicitly. It must also state whether alpha is meaningful. Display ICC/ColorSync processing performed after the Metal layer is outside this contract and must not be included in parity comparisons.

The integrated v1 script API is narrower than that proposal: it returns a
synchronous RGBA8 `Image` and does not expose a raw RID, generation, frame
sequence, format, or color-space object. The engine retains the fixed SDR
metadata internally, and validation artifacts declare the expected contract.

## Original validation plan and current coverage

The core real-GPU, compute, final readback, resize, drawable-reference,
zero-window/present, and four/eight-process gates are implemented. Long-duration
1,000-frame/resource-count testing, the full render-thread/barrier matrix,
local-RD compute control, HDR, and async/ring readback remain extended coverage
rather than validated v1 claims.

### Build and boot probes

1. Build the macOS Metal target with validation enabled.
2. Run a normal project with the explicit offscreen flag and a fixed output size such as 640x360.
3. Assert throughout process lifetime:
   - `DisplayServerMacOS::_create_window()` was never called;
   - no `NSApplication` singleton was constructed; if one exists
     unexpectedly, its window count is zero;
   - a PID-filtered `CGWindowListCopyWindowInfo` query finds no application window;
   - `RenderingContextDriverMetal::surface_create()` and `SurfaceLayer` construction counts are zero;
   - native `RenderingDevice::screen_create()` and Metal swapchain creation
     counts are zero (the texture-backed output has its own explicit creation
     path);
   - `CAMetalLayer::nextDrawable`, `Surface::present`, `presentDrawable*`, and `Drawable::present*` counters are zero;
   - `RenderingDeviceDriverMetal::command_queue_execute_and_present()` receives no swapchains (preferably is not called).
4. Assert the normal windowed mode still creates one main window/layer and presents.

### Automated zero-`NSWindow` proof

Use two independent checks. Inspecting `[NSApp windows]` only at process exit
is insufficient because it misses create/destroy cycles, panels, and paths
which never intentionally create an application singleton.

1. Add a DEV/test-only guard enabled before OS construction in
   `godot_main_macos.mm`, for example with
   `GODOT_TEST_ABORT_ON_NS_WINDOW=1`. Interpose or swizzle the public
   `NSWindow` designated initializers, including the screen variant, and fail
   immediately with a distinctive exit code and backtrace. `NSPanel` and
   `NSAlert` use the same window hierarchy, so this also covers accidental
   error-dialog paths. Run it only in an unsigned/local integration build
   where interposition is reliable.
2. While the child is alive, poll
   `CGWindowListCopyWindowInfo(kCGWindowListOptionAll, ...)`, filter by its PID,
   and fail on every WindowServer entry, including hidden, minimized, and
   off-screen windows. This black-box check covers guard gaps.

Also expose DEV-only counters or trace events for native window construction,
Metal Surface creation, native `RenderingDevice::screen_create()`, drawable
acquisition, swapchain enqueue, and present. A valid run has:

```text
DisplayServer = macos-offscreen
Metal device name != empty
NSWindow initializer calls = 0
WindowServer entries for PID = 0
Metal native surfaces/screens/swapchains = 0
drawable acquisitions = 0
present submissions = 0
```

### Startup and negative-path matrix

Zero-window behavior is required on failures as well as successful project
frames:

| Case | Required result |
| --- | --- |
| `--gpu-offscreen` ordinary project | `macos-offscreen`, real Metal GPU, no native UI, successful output |
| `--display-driver macos-offscreen` | Same OS and DisplayServer path as the public shorthand |
| `--version` with either spelling | Console output and exit without constructing `NSApplication` or a window |
| Missing/invalid project | Console-only error; the `OS_MacOS::alert()` override prevents `NSAlert`/`NSPanel` |
| Intentional offscreen factory or Metal failure | Clear nonzero exit with no fallback to regular `macos`, Vulkan, OpenGL, dummy, or headless rendering |
| Conflicting `--headless`, `--embedded`, editor, or project-manager request | Rejected before DisplayServer creation, with no native UI |
| Explicit non-Metal driver or `gl_compatibility` | Rejected before fallback |
| `GODOT_MTL_OFF_SCREEN=1` together with the new mode | Legacy variable neither selects nor weakens the strict mode; all zero-present assertions still hold |
| Normal windowed Metal control | One main `NSWindow`/layer and ordinary presentation still work |
| Regular and separate render-thread modes | Identical zero-window/present contract, including macOS-version-specific frame barriers |

The engine cannot prevent a GDExtension from independently calling AppKit.
Run representative extension cases under the same guard so such external
window creation is detected and reported separately from engine compliance.

### Real GPU and RenderingDevice gate

Log/assert:

- `RenderingServer.get_rendering_device()` is non-null;
- API name is Metal and rendering method is Forward+;
- device vendor/name match the real Apple GPU record;
- native logical-device and command-queue handles from `get_resource_native_handle()` are nonzero;
- no dummy/OpenGL/Vulkan fallback occurred.

### Compute gate

Use a deterministic compute shader that transforms a storage buffer, for example `out[i] = in[i] * 3 + 7`. Dispatch through the main `RenderingDevice`, read back, and require exact expected bytes. Repeat on a local RD as a control, with barrier mode enabled and disabled where supported.

### Forward+ and output gate

Use a deterministic scene containing:

- opaque and transparent meshes;
- a custom spatial shader;
- GPU particles with a fixed seed and fixed simulation step;
- lights and shadows;
- WorldEnvironment tonemapping/glow/post-processing;
- a 2D overlay and content-scaling/letterbox case.

After fixed warm-up and simulation frame counts, read both the root viewport texture and final offscreen output and save them. Validate format, dimensions, and nonempty/non-clear content.

For parity, capture the normal windowed Metal result at the same **pre-present final framebuffer boundary**, not with a macOS screenshot after ColorSync. The integrated opt-in test hook copies the real `CAMetalDrawable` after final blit and before present. The SDR runner reports exact equality and, for the required cross-mode comparison, defaults to:

- exact hashes for clear/solid/gradient and compute fixtures;
- per-channel tolerance 3, maximum mean absolute error 0.25, and at least a
  0.999 within-tolerance pixel ratio; and
- no HDR comparison in v1. A future HDR gate must compare linear float values
  rather than quantizing them to SDR.

Temporal effects, particle timing, exposure, and random seeds must be fixed before interpreting image differences.

### Lifetime, resize, and concurrency gates

- The integrated fixture resizes 320x240 -> 257x193 -> 320x240 after the
  expected synchronization and verifies the restored hash.
- The integrated stress runner exercises shared/isolated-cache campaigns with
  4 and 8 independent processes. Each reports the correct GPU and hash, zero
  windows/layers/drawables/presents, prohibited activation policy, no focus
  theft, and complete cleanup.
- A 1,000-frame live-resource-count soak and explicit GPU-memory-pressure
  campaign remain extended gates.

## Original risk register and current disposition

| Area | Risk | Mitigation |
| --- | --- | --- |
| Early OS selection | Generic parsing occurs after `OS_MacOS_NSApp` can already create `NSApplication`, menus, and activation policy. | Recognize both offscreen spellings in `godot_main_macos.mm` and construct `OS_MacOS_Offscreen` before `Main::setup()`. |
| DisplayServer fallback | A factory/Metal error can escape into regular `macos` and create a window. | Do not register regular `macos` in the offscreen OS instance and make explicit offscreen selection fail-closed in `Main::setup2()`. |
| Native error UI | Base `OS_MacOS::alert()` constructs `NSAlert`/`NSPanel`, including on invalid-project and startup failures. | Override it with stderr-only reporting and run all negative paths under the `NSWindow` initializer guard. |
| Restart/child routing | `OS_MacOS::create_instance()` can use LaunchServices and re-enter normal app startup. | Treat both offscreen spellings like `OS_MacOS::headless_args` and use direct Unix process creation. |
| Main RD semantics | `is_main_instance`, frame count, reporting, cache, and submit policy are coupled to a present window. | Introduce explicit initialization roles/options before building the output path. |
| Final blit control | `p_swap_buffers` currently means both "run final blits" and "present". Passing false silently removes required output work. | Keep it true for offscreen output; distinguish native-present work by output kind/present-list contents. |
| Pending swapchains | Acquiring a swapchain and later using `swap_buffers(false)` can trigger presentation on a subsequent prepare. | Create no Surface or swapchain in offscreen mode. Add zero-present assertions. |
| GPU lifetime | Replacing an output while queued work references it can corrupt frames/readback. | The implemented single texture/framebuffer pair uses ordinary RID tracking and flushes/stalls before resize/free. |
| Async readback | A future nonblocking API would need slot completion and resize lifetime semantics. | V1 exposes only synchronous full-image readback; sequence/ring semantics remain out of scope. |
| Resize | Textures/framebuffers can be destroyed while referenced by queued command buffers. | Flush/stall before reallocation and invalidate or proxy returned handles. |
| Root viewport | `VIEWPORT_UPDATE_WHEN_VISIBLE` can skip a detached root viewport, and sizes <=1 are culled. | Retain logical `MAIN_WINDOW_ID`, visible attachment, and deterministic dimensions >1. |
| SDR parity | Root RT is RGBA linear/scene-oriented while native output is BGRA nonlinear; final dither changes bytes. | Retain the existing final blit into a BGRA nonlinear offscreen target. |
| HDR | A layer normally supplies EDR/color-space/luminance behavior; Surface-less getters return zeros. | Store explicit output metadata and route compositor queries through RD output getters. Default to documented SDR. |
| Alpha | Native layer opacity and framebuffer alpha semantics may differ from a readable texture. | Define opaque versus transparent output explicitly and test alpha. |
| Display color management | ICC/ColorSync is outside the GPU texture and cannot be reproduced without a display. | Define parity at the pre-present Metal framebuffer boundary. |
| Metal barrier mode | Layer residency sets are assumed by swapchain creation. | RD texture output avoids layer residency entirely; test both barrier modes. |
| Intel Macs | The strict mode is not validated on Intel, and this tree enables Metal only for arm64. | Keep Intel outside v1 until a supported Metal build and full validation matrix exist. |
| Device failure | `CreateSystemDefaultDevice()` can return null. | Implemented: fail with `ERR_CANT_CREATE` and an actionable error before dereference. |
| Multi-process caches | Concurrent processes sharing `user://` could truncate or race cache publication. | Implemented for shader caches with idempotent directories and atomic publication; persistent Metal pipeline caching remains disabled. |
| GPU pressure | Many processes multiply output textures, shader resources, and queues. | The stress runner covers 4/8 workers; explicit memory-pressure limits remain extended coverage. |
| Determinism | TAA, temporal upscalers, auto exposure, particles, clocks, and random seeds change results. | Fixed timestep/seeds/warm-up and separate deterministic parity fixtures. |
| Mode scope | Editor/project manager, XR/additional outputs, OpenGL, HDR, and Intel can reach unvalidated behavior. | V1 explicitly rejects editor/tool, native-parent, non-Metal, non-Forward+, and dedicated-server paths; document XR/HDR/additional outputs/Intel as unsupported scope. |
| Threading | Regular and separate render-thread paths, including macOS-version-specific barriers, may submit or retire frames differently. | Run the zero-window, zero-swapchain, lifetime, and readback suite in both modes. |
| External code | A GDExtension can call AppKit independently of the engine. | State this boundary explicitly and use the process-wide DEV window guard to detect it in tests. |

## Completed implementation sequence

The work followed the staged sequence below, with each boundary compiled and
validated before the next was integrated. The numbered items retain the
original plan wording and now serve as a record of the gates used.

1. **Instrumentation, fixtures, and negative-path harness.** Add the
   `GODOT_TEST_ABORT_ON_NS_WINDOW`-style guard plus counters for window/layer,
   Surface/native screen/swapchain, drawable, and present calls. Add a
   deterministic compute fixture and a root-viewport readback fixture. Prove
   that the normal windowed control trips/increments the expected probes, so a
   zero count in later phases is meaningful.
2. **Startup contract and fail-closed selection.** Touch `main/main.cpp`,
   `platform/macos/godot_main_macos.mm`, `platform/macos/os_macos.h`,
   `platform/macos/os_macos.mm`, new
   `platform/macos/display_server_macos_offscreen.h`,
   `platform/macos/display_server_macos_offscreen.mm`, and
   `platform/macos/SCsub`. Add the CLI spellings, `OS_MacOS_Offscreen` manual
   loop, background policy, console-only alerts, direct child-process routing,
   restricted driver registration, and strict no-fallback selection. A
   deliberately failing minimal factory is acceptable here. Run `--version`,
   invalid project, conflicting options, and intentional factory/Metal failure
   under both zero-window checks.
3. **Surface-free main RenderingDevice and compute.** Extend the two offscreen
   DisplayServer files, `servers/rendering/rendering_device.h`, and
   `servers/rendering/rendering_device.cpp`;
   change Metal context files only if a demonstrated null-surface defect
   requires it. Separate main role, optional Surface, frame queue depth,
   diagnostics/cache behavior, and explicit-submit policy. Initialize the real
   Metal device without `window_create()`, then require exact compute output,
   nonzero logical-device/command-queue handles, and zero Surface/native-screen
   counters.
4. **Logical display state and a pre-blit renderer slice.** Touch
   `main/main.cpp`, `servers/display/display_server.h`, and the offscreen
   DisplayServer. Supply `MAIN_WINDOW_ID`, deterministic size/scale/DPI,
   visibility, draw eligibility, null native handles, resize callbacks, and no
   subwindow/native-UI features. As an intermediate assertion only, render a
   fixed Forward+ project with `draw(false)` and read the root `ViewportTexture`;
   save it after `frame_post_draw`. This proves scenes, shaders, particles,
   post-processing, and readback while Surface/screen/present counts remain
   zero. It is not the final parity output.
5. **RD texture-backed offscreen output.** Generalize
   `servers/rendering/rendering_device.h` and
   `servers/rendering/rendering_device.cpp` screen/output records, add the
   per-frame ordinary texture/framebuffer RIDs and size/format/color metadata,
   and branch the `screen_*` methods by output kind. Assert that
   `Frame::swap_chains_to_present` stays empty and that no Metal Surface,
   swapchain, layer, or drawable path is reached across frame reuse and resize.
6. **Final compositor and readback integration.** Route compositor HDR/luminance
   queries through RD output getters, keep `p_swap_buffers=true`, retain the
   normal final blit, and expose the latest completed output texture/Image plus
   format, color space, and sequence metadata. Pass solid/gradient exact tests
   and the documented SDR parity tolerances at the pre-present final-framebuffer
   boundary.
7. **Full Forward+ and threading fixture.** Add opaque/transparent meshes,
   custom shaders, fixed-step GPU particles, lights/shadows, environment
   effects, a 2D overlay, scaling/letterboxing, and deterministic windowed
   comparison. Run both normal and separate render-thread modes, with Metal
   barrier mode enabled and disabled where supported.
8. **Concurrency, cache, and lifetime hardening.** Run four and then eight
   isolated processes, stress at least 1,000 frames and logical resizes, and
   check output hashes, slot completion, live resource counts, focus/Spaces,
   and WindowServer absence. Isolate caches for the test first, then add locking
   and temp-file/atomic replacement if shared `user://` cache robustness is a
   product requirement.
9. **Cleanup and regression.** Remove or clearly quarantine
   `GODOT_MTL_OFF_SCREEN`, document the public mode and both readback contracts,
   run the full startup negative matrix, and repeat normal macOS window/layer/
   present regressions before expanding first-version scope.

This order proves the startup invariant before GPU initialization, then proves
independent Metal/RD and renderer assumptions before introducing the final
output abstraction. It keeps native presentation unchanged and makes every
architectural seam independently testable.
