# CAMetalDrawable/offscreen final-output parity contract

Status: implemented by the integrated drawable-capture and parity runner at
`df1e533`.

This contract applies only to the opt-in final-output parity run. It does not
change the normal windowed Metal path when capture is disabled. The window
reference is the `CAMetalDrawable` texture after Godot's final compositor blit
and before present. The offscreen candidate is the logical texture after the
same final blit.

CoreGraphics screenshots, WindowServer screenshots, root-viewport readbacks,
and compositor mirrors are never accepted as the required final-output
reference. They may remain separately labeled diagnostics.

## Window capture manifest

The capture hook writes one bounded manifest after all requested asynchronous
copies have completed. The integrated runner and hook share the same manifest
schema and opt-in mechanism. Every manifest identifies its source as
`cametal_drawable_pre_present` and its API as `CAMetalDrawable`.

Each completed frame record contains:

- a unique, monotonically increasing present sequence;
- raw artifact path and SHA-256;
- width, height, buffer row pitch, and tight row-byte count;
- Metal pixel format and corresponding RD data format;
- component type and width, raw and canonical channel orders, and stored-row
  orientation;
- RD output color space, HDR state, and applicable luminance parameters; and
- the capture stage `after_final_blit_before_present`.

The SDR v1 tuple is BGRA8 UNORM, nonlinear Rec.709/sRGB, and top-to-bottom
stored rows. Its reference luminance, linear luminance scale, and maximum
luminance are all 200 nits, so the maximum linear output value is 1.0. The v1
hook strips its 256-byte-aligned staging pitch and writes a tight raw row pitch,
while the normalizer itself honors a declared raw pitch and removes padding one
row at a time. It changes BGRA to tight RGBA8 by swapping red and blue only. It
does not flip rows or apply another transfer function.

## Frame matching

Frame selection is made without examining the offscreen candidate pixels.
There are two permitted strategies, in priority order:

1. An explicit target present sequence uniquely selects one completed capture.
   A missing or duplicate sequence is an error.
2. Otherwise, the runner finds consecutive completed captures with identical
   metadata and canonical hashes. It selects the frame where the first stable
   run reaches the configured minimum length. Multiple stable runs with
   different hashes are ambiguous and fail; they are not scored against the
   offscreen image.

The hook bounds the number of captured frames and reports that bound. A
truncated, incomplete, empty, over-bound, unordered, or duplicate frame set is
an error. If startup and settled content both form stable runs, the capture
must provide an explicit target sequence (or an unambiguous fixture epoch in
the manifest); the runner must not guess.

## Comparison order

Before reading candidate pixels, the runner requires equality of dimensions,
component type/width, RD format interpretation, source and canonical channel
orders, stored-row orientation, color space, HDR state, and HDR luminance
parameters. PNG is never a parity input.

For SDR the runner then compares canonical tight RGBA8 and reports exact hash
equality, differing pixel/channel counts, exact-pixel ratio, configured
within-tolerance pixel ratio, mean absolute error, RMS error, maximum absolute
error, and per-channel mean/maximum errors. Metadata failure short-circuits the
pixel comparison.

The result labels the sources explicitly:

```json
{
  "window_reference": "cametal_drawable_pre_present",
  "window_reference_api": "CAMetalDrawable",
  "offscreen_source": "logical_texture_final_blit"
}
```
