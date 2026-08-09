# Final-output readback and parity contract

Status: **implemented** at `df1e533724e6d31516e78c87c7f40a0af17b9cfc`.
Use the current
[GPU Offscreen Mode guide](../../platform/macos/GPU_OFFSCREEN_MODE.md) for
build and script-facing instructions.

This note is retained as the readback/parity design audit. It defines the
minimum seam that was reviewed against the pre-output tree at
`2e7549a3fea561df306dc185f8a9ccd24c4a6b21`; future-tense recommendations below
are historical rationale unless explicitly identified as an extension beyond
the first-version SDR contract.

## Historical finding (resolved)

At the audited revision, the GPU fixture did not capture final screen output.
Its
`_save_root_viewport()` function calls
`get_viewport().get_texture().get_image()`. That image contains the rendered
root viewport, including the fixture's canvas `SCREEN_TEXTURE` effect, but it
is still the input to `RendererCompositorRD::blit_render_targets_to_screen()`.
It therefore omits the compositor's final blit shader, destination rectangle,
pre-rotation, screen format quantization, screen color-space conversion, final
debanding, and the native target's channel layout.

The integrated fixture now captures the logical screen after the final blit
through `DisplayServer.screen_get_image()`. The root image remains a separately
labeled pre-blit diagnostic and is not accepted as final-output parity.

## Implemented API boundary and original rationale

### Texture ownership

The texture-backed screen should own an ordinary main-`RenderingDevice`
texture and framebuffer. For the first SDR-only implementation, its observable
contract should match the normal macOS Metal screen:

- format: `DATA_FORMAT_B8G8R8A8_UNORM`;
- color space: `COLOR_SPACE_REC709_NONLINEAR_SRGB`;
- usage: `TEXTURE_USAGE_COLOR_ATTACHMENT_BIT |`
  `TEXTURE_USAGE_CAN_COPY_FROM_BIT` at minimum;
- size: the sanitized logical main-window size; and
- lifetime: the texture RID is stable while size, format, and color space are
  unchanged. A real resize replaces exactly one generation and releases the
  old generation through normal RD deferred resource release.

`TEXTURE_USAGE_SAMPLING_BIT` and `TEXTURE_USAGE_CAN_COPY_TO_BIT` should only be
added if a real consumer needs them. Readback itself only requires
`CAN_COPY_FROM`.

The target must go through an RD framebuffer and normal `draw_list_begin()` so
the render graph owns its access tracking and barriers. A raw Metal texture or
driver-only framebuffer would make generic `RenderingDevice::texture_get_data`
unavailable and would create a second synchronization system.

### Internal readback

Do not expose the screen texture RID to GDScript. Its ownership belongs to the
screen implementation; exposing it would make resize invalidation, shutdown,
and in-flight frame lifetime part of a new public API.

The original audit proposed a structured, unbound C++ readback record. The
integrated implementation chose a narrower result: internal
`RenderingDevice::screen_get_output_image()` validates a completed
texture-backed screen, synchronously reads its texture, normalizes BGRA to
RGBA8, and returns an `Image`. RenderingServer marshals this call to its render
thread, and `DisplayServerMacOSOffscreen::screen_get_image()` exposes the
existing script API. No texture RID or new script method is published.
`screen_get_image_rect()` was not added in the first version; callers crop the
returned `Image` when needed.

The more explicit record below remains a possible extension if native-format,
generation, or color-space metadata later needs a public C++ carrier; it is not
the current API:

```cpp
struct ScreenReadback {
	PackedByteArray bytes;
	Size2i size;
	RenderingDevice::DataFormat format = RenderingDevice::DATA_FORMAT_MAX;
	RenderingDevice::ColorSpace color_space = RenderingDevice::COLOR_SPACE_MAX;
	uint64_t generation = 0;
};

Error screen_get_data(DisplayServerEnums::WindowID p_screen,
		ScreenReadback &r_readback);
```

For a texture-backed screen, this operation validates the screen and completed
content generation, then calls `RenderingDevice::texture_get_data(texture, 0)`.
That existing function checks `CAN_COPY_FROM`, records a texture-to-buffer
copy, flushes all frames, waits for GPU completion, removes row padding, and
returns tightly packed bytes.

The method should remain a C++ engine API and should not be bound in
`RenderingDevice::_bind_methods()`. A raw RID getter is not needed.

### Script-facing readback

Use the existing `DisplayServer.screen_get_image()` API for the offscreen
display server. In a display server whose only screen is the logical screen,
returning that screen's pixels is consistent with the existing API and avoids
adding a new project API only for macOS offscreen mode.

The call must not access the main RD directly from the main thread. With a
separate rendering thread, the required route is:

```text
DisplayServerMacOSOffscreen::screen_get_image()
  -> unbound RenderingServer synchronous method
  -> RenderingServerDefault push_and_ret to its render thread
  -> RendererCompositor/RenderingDevice screen_get_data()
  -> RenderingDevice::texture_get_data()
```

The synchronous RenderingServer method can be a C++-only virtual and should
not be registered with ClassDB. `screen_get_image_rect()` can validate that the
requested rectangle is contained by the logical screen and crop the normalized
image returned by the same path.

`frame_post_draw` is emitted after `RendererCompositorRD::end_frame()` has
submitted the frame. It is therefore the correct script-visible capture point.
It is not, on its own, a GPU-completion fence; the render-thread
`texture_get_data()` call supplies the required flush and stall.

Before the first final blit, for an invalid screen, or after output teardown,
the operation should return an error and `screen_get_image()` should return a
null image. It must never expose uninitialized or stale freed memory.

### Byte normalization

`RenderingDevice::texture_get_data()` returns bytes in the RD texture format.
For `DATA_FORMAT_B8G8R8A8_UNORM`, those bytes are BGRA, not `Image::FORMAT_RGBA8`
data. The readback conversion must swap byte 0 and byte 2 for every pixel before
constructing the RGBA8 `Image`. No gamma transform is performed during this
channel normalization.

Keep a tightly packed raw BGRA artifact and explicit format metadata in tests,
in addition to the canonical RGBA8 artifact. That makes an accidental channel
swap independently diagnosable.

An HDR extension should use the normal Metal screen contract:
`DATA_FORMAT_R16G16B16A16_SFLOAT` and `COLOR_SPACE_REC709_LINEAR`. Preserve the
raw half-float values and the output luminance metadata. Converting that image
to RGBA8 is useful for visualization, but is not an HDR correctness test.

## Normal-window reference

Neither a root viewport readback nor a desktop screenshot is an authoritative
normal-window reference:

- the root viewport is captured before `blit.glsl` performs final output
  conversion and quantization; and
- a CoreGraphics/WindowServer screenshot can include ColorSync conversion,
  display scaling, occlusion, window decorations, capture permission behavior,
  and other compositor state.

The strict reference is the current `CAMetalDrawable` texture after the final
compositor render pass and before presentation. The integrated opt-in
DEV/integration capture hook follows these rules:

1. For a capture-enabled normal window only, the layer uses
   `framebufferOnly = false`; the production/default path remains unchanged.
2. After the final render encoder has ended and before the command buffer is
   committed/presented, it encodes a Metal blit from the acquired drawable
   texture to a CPU-readable staging buffer.
3. It covers both Metal submission paths: the ordinary `Surface::present()`
   path and the barrier path that obtains a drawable with `next_drawable()`.
4. It completes the artifact only after command-buffer completion and strips
   row padding into a tightly packed raw file.
5. Presentation continues normally; capture does not replace, hide, or
   minimize the positive-control window.

Each raw reference needs a sidecar with at least:

- width, height, tight row bytes, and captured frame sequence;
- `MTLPixelFormat`, RD `DataFormat`, component type/width, and raw channel
  order;
- RD color space and whether HDR output is enabled;
- HDR reference luminance, linear luminance scale, and maximum linear output
  value;
- screen pre-rotation and stored-row orientation; and
- SHA-256 of the raw and canonical artifacts.

For the current SDR path, the expected tuple is `BGRA8Unorm`, tightly packed
BGRA bytes, and nonlinear Rec.709/sRGB output. The compositor shader performs
the linear-to-sRGB conversion when its source is linear; the drawable format
itself is UNORM rather than an sRGB Metal pixel format. Canonicalization must
therefore swap B/R only and must not apply sRGB encoding a second time.

For HDR, compare float values in the linear output space with an explicit
absolute/relative tolerance. Do not compare an HDR capture to an SDR PNG.

An opt-in compositor mirror was considered as an intermediate alternative but
was not selected as the authoritative reference. Any future mirror artifact
must remain labeled `final_blit_mirror`, not `drawable`, because it does not
test the drawable attachment or its channel layout.

## Machine-verifiable tests

The following C++ list is the original comprehensive test plan, not a claim
that every item is in the v1 automated matrix. Current coverage includes
configuration/initialization invariants and pending-present cleanup in C++,
plus real-GPU final readback/resize in the project fixture. In-flight teardown,
public generation metadata, and the full separate-render-thread lifetime
matrix remain extended coverage.

### C++ screen-output tests

Use internal accessors or a test friend; do not publish the RID to scripts.

1. Create the logical screen at `320x240`. Assert valid texture/framebuffer,
   exact format/color space/usage, generation 1, and a nonzero texture RID.
2. Prepare and draw at least three frames without resizing. Assert the RID and
   generation are unchanged.
3. Request the current size again. Assert no allocation, free, RID, or
   generation change.
4. Resize to the odd, non-square size `257x193`. Assert one generation change,
   a new RID, exact framebuffer size, and that the old RID becomes invalid only
   through safe RD release.
5. Resize through invalid/small inputs and assert the display-server policy
   clamps each dimension to at least 2 before the RD resource is created.
6. Draw a known asymmetric corner/channel pattern, end the draw list, submit,
   and call the internal readback. Assert byte count, metadata, BGRA raw bytes,
   canonical RGBA pixels, and orientation.
7. Read twice without a new draw. Assert identical bytes and metadata.
8. Change the pattern, submit the next frame, and read again. Assert the new
   frame is returned, proving the capture is neither one frame stale nor
   uninitialized.
9. Assert invalid window IDs, read-before-first-blit, and read-after-free fail
   without a crash or a valid-looking image.
10. Destroy with an in-flight frame and with a completed readback. Under the
    existing leak/resource diagnostics, assert every allocated screen texture
    and framebuffer is eventually released.

At least one readback test must run with a separate RenderingServer thread. A
main-thread-only test does not cover the required synchronous command-queue
bridge.

### Project fixture (implemented)

The integrated project and runner now:

- keep `viewport_pre_final_blit.png`/`.rgba8` only as an informational
  diagnostic;
- save `final_screen.rgba8`/`.png` in canonical RGBA8 for SDR;
- label offscreen final output as
  `display_server_logical_screen_final_output` and the normal reference as
  `cametal_drawable_pre_present`;
- record format, color-space, dimensions, hashes, stage, and calibration
  metadata, while stating explicitly that screen generation is not exposed by
  the script API;
- use asymmetric red/blue corner markers to detect channel swaps and
  orientation errors; and
- reject root-viewport artifacts as final-output parity inputs.

Capture occurs after `frame_post_draw`. The resize case captures `320x240`,
checks a same-size no-op, resizes to `257x193`, waits for the callback and two
completed draws, then restores `320x240` and verifies the original hash. Each
artifact has the matching byte count and dimensions.

The integrated runner's exact bounded-manifest and candidate-independent frame
selection rules are specified in
[FINAL_OUTPUT_PARITY_CONTRACT.md](FINAL_OUTPUT_PARITY_CONTRACT.md).

### Comparison gates

Fail before comparing pixels if any of these differ between normal and
offscreen captures:

- dimensions, component type/width, canonical channel count, or orientation;
- RD format/channel-order interpretation;
- color space or HDR state; or
- HDR luminance parameters.

For SDR, compare canonical RGBA8 while also reporting raw hashes. Repeated runs
of one mode remain byte-exact. Cross-mode comparison may retain the existing
configurable per-channel and mean-error tolerances.

For HDR, compare canonical linear float arrays with absolute and relative
tolerances and report NaN/Inf counts, maximum error, mean error, and per-channel
errors. PNG is never the parity source.

### Compatibility and concurrency

The normal-window run without capture enabled must retain the current path:
layer-backed Surface and swapchain counts are positive, drawable and present
counts are positive, and no capture allocation or copy occurs.

The offscreen run must report a real Metal device and positive command submits,
while every Surface, layer, swapchain, drawable, and presentation counter stays
zero. Its final-screen capture must still succeed.

Run at least four offscreen processes concurrently with unique artifact
directories. Every process must complete compute and final-screen readback,
produce the expected hashes for its deterministic scene, and remain invisible
to both native-window probes. A timeout, artifact collision, cross-process
metadata mismatch, or any WindowServer entry is a failure.
