#!/usr/bin/env python3

"""Strict CAMetalDrawable/logical-texture final-output parity helpers."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any


WINDOW_CAPTURE_MANIFEST = "capture_manifest.json"
WINDOW_CAPTURE_SCHEMA_VERSION = 1
WINDOW_REFERENCE_SOURCE = "cametal_drawable_pre_present"
WINDOW_REFERENCE_API = "CAMetalDrawable"
OFFSCREEN_SOURCE = "logical_texture_final_blit"
CAPTURE_STAGE = "after_final_blit_before_present"
MAX_CAPTURE_FRAMES = 256

EXPECTED_SDR_METADATA: dict[str, Any] = {
    "pixel_format": "MTLPixelFormatBGRA8Unorm",
    "pixel_format_value": 80,
    "rd_format": "DATA_FORMAT_B8G8R8A8_UNORM",
    "component_type": "UNORM",
    "component_bits": 8,
    "source_channel_order": "BGRA",
    "canonical_channel_order": "RGBA",
    "orientation": "top_to_bottom",
    "color_space": "COLOR_SPACE_REC709_NONLINEAR_SRGB",
    "hdr_enabled": False,
    "hdr_reference_luminance_nits": 200.0,
    "hdr_linear_luminance_scale": 200.0,
    "hdr_max_luminance_nits": 1000.0,
    "hdr_max_linear_output_value": 5.0,
    "pre_rotation_degrees": 0,
}

PARITY_METADATA_KEYS = (
    "width",
    "height",
    "pixel_format",
    "pixel_format_value",
    "rd_format",
    "component_type",
    "component_bits",
    "source_channel_order",
    "canonical_channel_order",
    "orientation",
    "color_space",
    "hdr_enabled",
    "hdr_reference_luminance_nits",
    "hdr_linear_luminance_scale",
    "hdr_max_luminance_nits",
    "hdr_max_linear_output_value",
    "pre_rotation_degrees",
)

_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")


class ParityContractError(ValueError):
    """A capture or comparison violated the final-output parity contract."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require_plain_int(value: Any, field: str, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ParityContractError(f"{field} must be an integer")
    if minimum is not None and value < minimum:
        raise ParityContractError(f"{field} must be at least {minimum}, got {value}")
    return value


def _resolve_artifact_path(manifest_path: Path, value: Any, field: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ParityContractError(f"{field} must be a non-empty path string")
    path = Path(value)
    if path.is_absolute():
        raise ParityContractError(f"{field} must be relative to the capture manifest")
    resolved = (manifest_path.parent / path).resolve()
    capture_root = manifest_path.parent.resolve()
    try:
        resolved.relative_to(capture_root)
    except ValueError as error:
        raise ParityContractError(f"{field} escapes the capture directory: {value}") from error
    return resolved


def canonicalize_bgra8_rows(
    raw_bytes: bytes, width: int, height: int, bytes_per_row: int
) -> bytes:
    """Remove row padding and convert stored BGRA8 rows to tight RGBA8."""

    width = _require_plain_int(width, "width", 1)
    height = _require_plain_int(height, "height", 1)
    bytes_per_row = _require_plain_int(bytes_per_row, "bytes_per_row", 1)
    tight_bytes_per_row = width * 4
    if bytes_per_row < tight_bytes_per_row:
        raise ParityContractError(
            f"bytes_per_row {bytes_per_row} is smaller than tight row size "
            f"{tight_bytes_per_row}"
        )
    expected_size = bytes_per_row * height
    if len(raw_bytes) != expected_size:
        raise ParityContractError(
            f"raw byte count mismatch: expected {expected_size}, got {len(raw_bytes)}"
        )

    rgba = bytearray(tight_bytes_per_row * height)
    for y in range(height):
        source_row = y * bytes_per_row
        destination_row = y * tight_bytes_per_row
        for x in range(width):
            source = source_row + x * 4
            destination = destination_row + x * 4
            blue, green, red, alpha = raw_bytes[source : source + 4]
            rgba[destination : destination + 4] = bytes((red, green, blue, alpha))
    return bytes(rgba)


def _validate_sdr_frame_metadata(frame: dict[str, Any], label: str) -> dict[str, Any]:
    width = _require_plain_int(frame.get("width"), f"{label}.width", 1)
    height = _require_plain_int(frame.get("height"), f"{label}.height", 1)
    bytes_per_row = _require_plain_int(
        frame.get("bytes_per_row"), f"{label}.bytes_per_row", width * 4
    )
    tight_bytes_per_row = _require_plain_int(
        frame.get("tight_bytes_per_row"), f"{label}.tight_bytes_per_row", 1
    )
    if tight_bytes_per_row != width * 4:
        raise ParityContractError(
            f"{label}.tight_bytes_per_row must be {width * 4}, got "
            f"{tight_bytes_per_row}"
        )
    if bytes_per_row != tight_bytes_per_row:
        raise ParityContractError(
            f"{label}.bytes_per_row must describe the tight raw artifact: "
            f"{bytes_per_row} != {tight_bytes_per_row}"
        )
    staging_bytes_per_row = _require_plain_int(
        frame.get("staging_bytes_per_row"), f"{label}.staging_bytes_per_row", bytes_per_row
    )
    if staging_bytes_per_row % 256 != 0:
        raise ParityContractError(
            f"{label}.staging_bytes_per_row is not 256-byte aligned: "
            f"{staging_bytes_per_row}"
        )

    source_values = {
        "pixel_format": frame.get("pixel_format"),
        "pixel_format_value": frame.get("pixel_format_value"),
        "rd_format": frame.get("rd_format"),
        "component_type": frame.get("component_type"),
        "component_bits": frame.get("component_bits"),
        "source_channel_order": frame.get("channel_order"),
        "canonical_channel_order": "RGBA",
        "orientation": frame.get("orientation"),
        "color_space": frame.get("color_space"),
        "hdr_enabled": frame.get("hdr_enabled"),
        "hdr_reference_luminance_nits": frame.get("hdr_reference_luminance_nits"),
        "hdr_linear_luminance_scale": frame.get("hdr_linear_luminance_scale"),
        "hdr_max_luminance_nits": frame.get("hdr_max_luminance_nits"),
        "hdr_max_linear_output_value": frame.get("hdr_max_linear_output_value"),
        "pre_rotation_degrees": frame.get("pre_rotation_degrees"),
    }
    mismatches = {
        key: {"expected": expected, "actual": source_values.get(key)}
        for key, expected in EXPECTED_SDR_METADATA.items()
        if (
            source_values.get(key).__class__ is not expected.__class__
            or source_values.get(key) != expected
        )
    }
    if mismatches:
        raise ParityContractError(f"{label} has unsupported SDR metadata: {mismatches}")
    return {
        "width": width,
        "height": height,
        **source_values,
    }


def validate_sdr_parity_metadata(
    metadata: Any, width: int, height: int, label: str
) -> dict[str, Any]:
    """Validate canonical parity metadata attached to an offscreen artifact."""

    if not isinstance(metadata, dict):
        raise ParityContractError(f"{label} has no parity_metadata object")
    expected = {"width": width, "height": height, **EXPECTED_SDR_METADATA}
    missing = [key for key in expected if key not in metadata]
    unexpected = [key for key in metadata if key not in expected]
    mismatches = {
        key: {"expected": value, "actual": metadata.get(key)}
        for key, value in expected.items()
        if metadata.get(key).__class__ is not value.__class__ or metadata.get(key) != value
    }
    if missing or unexpected or mismatches:
        raise ParityContractError(
            f"{label} parity metadata mismatch: missing={missing}, "
            f"unexpected={unexpected}, mismatches={mismatches}"
        )
    return dict(metadata)


def _load_and_normalize_frame(
    manifest_path: Path,
    frame: dict[str, Any],
    index: int,
    expected_size: tuple[int, int] | None,
) -> dict[str, Any]:
    label = f"frames[{index}]"
    if frame.get("completed") is not True or frame.get("status") != "completed":
        raise ParityContractError(f"{label} is not a completed capture")
    if frame.get("stage") != CAPTURE_STAGE:
        raise ParityContractError(
            f"{label}.stage is not {CAPTURE_STAGE}: {frame.get('stage')}"
    )
    present_sequence = _require_plain_int(
        frame.get("present_sequence"), f"{label}.present_sequence", 1
    )
    metadata = _validate_sdr_frame_metadata(frame, label)
    frame_size = (metadata["width"], metadata["height"])
    if expected_size is not None and frame_size != expected_size:
        raise ParityContractError(
            f"{label} size mismatch: {frame_size} != {expected_size}"
        )
    raw_path = _resolve_artifact_path(manifest_path, frame.get("raw_path"), f"{label}.raw_path")
    if not raw_path.is_file():
        raise ParityContractError(f"{label} raw artifact does not exist: {raw_path}")
    raw_bytes = raw_path.read_bytes()
    raw_sha256 = _sha256_bytes(raw_bytes)
    reported_hash = frame.get("raw_sha256")
    if not isinstance(reported_hash, str) or _SHA256_PATTERN.fullmatch(reported_hash) is None:
        raise ParityContractError(f"{label}.raw_sha256 is not lowercase SHA-256")
    if raw_sha256 != reported_hash:
        raise ParityContractError(
            f"{label} raw SHA-256 mismatch: {reported_hash} != {raw_sha256}"
        )
    rgba8 = canonicalize_bgra8_rows(
        raw_bytes,
        metadata["width"],
        metadata["height"],
        frame["bytes_per_row"],
    )
    return {
        "present_sequence": present_sequence,
        "raw_path": str(raw_path),
        "raw_byte_count": len(raw_bytes),
        "raw_sha256": raw_sha256,
        "rgba8": rgba8,
        "rgba8_byte_count": len(rgba8),
        "rgba8_sha256": _sha256_bytes(rgba8),
        "parity_metadata": metadata,
        "staging_bytes_per_row": frame["staging_bytes_per_row"],
    }


def _stable_selection(
    frames: list[dict[str, Any]], stable_frame_count: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    stable_frame_count = _require_plain_int(stable_frame_count, "stable_frame_count", 2)
    if stable_frame_count > len(frames):
        raise ParityContractError(
            f"stable_frame_count {stable_frame_count} exceeds captured frame count "
            f"{len(frames)}"
        )

    stable_runs: list[tuple[int, int, str]] = []
    run_start = 0
    for index in range(1, len(frames) + 1):
        same_run = False
        if index < len(frames):
            previous = frames[index - 1]
            current = frames[index]
            same_run = (
                current["present_sequence"] == previous["present_sequence"] + 1
                and current["rgba8_sha256"] == previous["rgba8_sha256"]
                and current["parity_metadata"] == previous["parity_metadata"]
            )
        if same_run:
            continue
        run_length = index - run_start
        if run_length >= stable_frame_count:
            stable_runs.append(
                (run_start, index, frames[run_start]["rgba8_sha256"])
            )
        run_start = index

    if not stable_runs:
        raise ParityContractError(
            f"no run of {stable_frame_count} consecutive metadata/hash-stable frames"
        )
    stable_hashes = {run[2] for run in stable_runs}
    if len(stable_hashes) > 1:
        raise ParityContractError(
            "capture contains multiple stable runs with different hashes; "
            "an explicit present sequence is required"
        )
    selected_index = stable_runs[0][0] + stable_frame_count - 1
    selected = frames[selected_index]
    return selected, {
        "strategy": "first_stable_hash_run",
        "stable_frame_count": stable_frame_count,
        "selected_present_sequence": selected["present_sequence"],
        "stable_run_start_present_sequence": frames[stable_runs[0][0]][
            "present_sequence"
        ],
        "stable_run_end_present_sequence": frames[stable_runs[0][1] - 1][
            "present_sequence"
        ],
        "candidate_pixels_consulted": False,
    }


def load_window_reference(
    manifest_path: Path,
    canonical_output_path: Path,
    stable_frame_count: int,
    explicit_present_sequence: int | None = None,
    expected_size: tuple[int, int] | None = None,
    expected_arm_file: Path | None = None,
) -> dict[str, Any]:
    """Validate a bounded manifest, select independently, and save tight RGBA8."""

    if not manifest_path.is_file():
        raise ParityContractError(f"window capture manifest does not exist: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ParityContractError(f"unable to read window capture manifest: {error}") from error
    if not isinstance(manifest, dict):
        raise ParityContractError("window capture manifest is not a JSON object")
    if manifest.get("schema_version") != WINDOW_CAPTURE_SCHEMA_VERSION:
        raise ParityContractError(
            "window capture schema mismatch: expected "
            f"{WINDOW_CAPTURE_SCHEMA_VERSION}, got {manifest.get('schema_version')}"
        )
    for field in ("source", "capture_source"):
        if manifest.get(field) != WINDOW_REFERENCE_SOURCE:
            raise ParityContractError(
                f"window manifest {field} must be {WINDOW_REFERENCE_SOURCE}, "
                f"got {manifest.get(field)}"
            )
    if manifest.get("api") != WINDOW_REFERENCE_API:
        raise ParityContractError(
            f"window manifest api must be {WINDOW_REFERENCE_API}, got {manifest.get('api')}"
        )
    if manifest.get("capture_complete") is not True:
        raise ParityContractError("window capture did not report capture_complete=true")

    requested_count = _require_plain_int(
        manifest.get("requested_count"), "requested_count", 1
    )
    if requested_count > MAX_CAPTURE_FRAMES:
        raise ParityContractError(
            f"requested_count exceeds the hard bound of {MAX_CAPTURE_FRAMES}"
        )
    _require_plain_int(
        manifest.get("configured_start_sequence"), "configured_start_sequence", 1
    )
    frames_value = manifest.get("frames")
    if not isinstance(frames_value, list):
        raise ParityContractError("window capture frames is not an array")
    if len(frames_value) != requested_count:
        raise ParityContractError(
            f"window capture returned {len(frames_value)} frames, expected {requested_count}"
        )
    if not frames_value:
        raise ParityContractError("window capture returned no frames")
    if not all(isinstance(frame, dict) for frame in frames_value):
        raise ParityContractError("window capture contains a non-object frame")

    arm_file = manifest.get("arm_file")
    armed_sequence = _require_plain_int(
        manifest.get("armed_at_present_sequence"), "armed_at_present_sequence", 0
    )
    if expected_arm_file is not None:
        expected_arm = expected_arm_file.resolve()
        if not expected_arm.is_file():
            raise ParityContractError(f"fixture arm marker does not exist: {expected_arm}")
        if not isinstance(arm_file, str) or not Path(arm_file).is_absolute():
            raise ParityContractError("window capture arm_file is not an absolute path")
        reported_arm = Path(arm_file).resolve()
        if reported_arm != expected_arm:
            raise ParityContractError(
                f"window capture arm_file mismatch: {reported_arm} != {expected_arm}"
            )
        if armed_sequence <= 0:
            raise ParityContractError("window capture marker was not armed")
    elif arm_file not in (None, ""):
        raise ParityContractError("unexpected window capture arm_file in manifest")

    frames = [
        _load_and_normalize_frame(manifest_path, frame, index, expected_size)
        for index, frame in enumerate(frames_value)
    ]
    sequences = [frame["present_sequence"] for frame in frames]
    if len(set(sequences)) != len(sequences):
        raise ParityContractError("window capture has duplicate present sequences")
    if any(current != previous + 1 for previous, current in zip(sequences, sequences[1:])):
        raise ParityContractError(
            f"window capture present sequences are not consecutive: {sequences}"
        )
    if armed_sequence > 0 and sequences[0] != armed_sequence:
        raise ParityContractError(
            "first captured sequence does not match armed_at_present_sequence: "
            f"{sequences[0]} != {armed_sequence}"
        )

    if explicit_present_sequence is not None:
        explicit_present_sequence = _require_plain_int(
            explicit_present_sequence, "explicit_present_sequence", 1
        )
        matches = [
            frame for frame in frames if frame["present_sequence"] == explicit_present_sequence
        ]
        if len(matches) != 1:
            raise ParityContractError(
                "explicit present sequence must match exactly one completed frame: "
                f"{explicit_present_sequence} matched {len(matches)}"
            )
        selected = matches[0]
        selection = {
            "strategy": "explicit_present_sequence",
            "selected_present_sequence": explicit_present_sequence,
            "candidate_pixels_consulted": False,
        }
    else:
        selected, selection = _stable_selection(frames, stable_frame_count)

    canonical_output_path.parent.mkdir(parents=True, exist_ok=True)
    canonical_output_path.write_bytes(selected["rgba8"])
    return {
        "capture_source": WINDOW_REFERENCE_SOURCE,
        "capture_api": WINDOW_REFERENCE_API,
        "manifest_path": str(manifest_path),
        "raw_path": selected["raw_path"],
        "raw_byte_count": selected["raw_byte_count"],
        "raw_sha256": selected["raw_sha256"],
        "rgba8_path": str(canonical_output_path),
        "rgba8_byte_count": selected["rgba8_byte_count"],
        "rgba8_sha256": selected["rgba8_sha256"],
        "width": selected["parity_metadata"]["width"],
        "height": selected["parity_metadata"]["height"],
        "parity_metadata": selected["parity_metadata"],
        "selection": selection,
        "captured_present_sequences": sequences,
        "requested_count": requested_count,
        "armed_at_present_sequence": armed_sequence,
        "staging_bytes_per_row": selected["staging_bytes_per_row"],
    }


def _compare_rgba8_bytes(
    reference_bytes: bytes,
    candidate_bytes: bytes,
    channel_tolerance: int,
    max_mean_absolute_error: float,
    min_within_tolerance_pixel_ratio: float,
) -> dict[str, Any]:
    if len(reference_bytes) != len(candidate_bytes) or len(reference_bytes) % 4:
        return {
            "passed": False,
            "failure": "RGBA8 byte counts differ or are invalid",
            "pixel_comparison_performed": False,
        }

    channel_count = len(reference_bytes)
    pixel_count = channel_count // 4
    absolute_sum = 0
    squared_sum = 0
    maximum = 0
    differing_channels = 0
    exact_pixels = 0
    within_tolerance_pixels = 0
    channel_absolute_sums = [0, 0, 0, 0]
    channel_maxima = [0, 0, 0, 0]
    for pixel_offset in range(0, channel_count, 4):
        pixel_exact = True
        pixel_within_tolerance = True
        for channel in range(4):
            difference = abs(
                reference_bytes[pixel_offset + channel]
                - candidate_bytes[pixel_offset + channel]
            )
            absolute_sum += difference
            squared_sum += difference * difference
            maximum = max(maximum, difference)
            channel_absolute_sums[channel] += difference
            channel_maxima[channel] = max(channel_maxima[channel], difference)
            if difference:
                differing_channels += 1
                pixel_exact = False
            if difference > channel_tolerance:
                pixel_within_tolerance = False
        if pixel_exact:
            exact_pixels += 1
        if pixel_within_tolerance:
            within_tolerance_pixels += 1

    mean_absolute_error = absolute_sum / channel_count if channel_count else math.inf
    root_mean_square_error = math.sqrt(squared_sum / channel_count) if channel_count else math.inf
    exact_pixel_ratio = exact_pixels / pixel_count if pixel_count else 0.0
    within_tolerance_pixel_ratio = (
        within_tolerance_pixels / pixel_count if pixel_count else 0.0
    )
    passed = (
        mean_absolute_error <= max_mean_absolute_error
        and within_tolerance_pixel_ratio >= min_within_tolerance_pixel_ratio
    )
    result: dict[str, Any] = {
        "passed": passed,
        "pixel_comparison_performed": True,
        "exact_pixels": differing_channels == 0,
        "pixel_count": pixel_count,
        "channel_count": channel_count,
        "differing_channel_count": differing_channels,
        "differing_pixel_count": pixel_count - exact_pixels,
        "exact_pixel_count": exact_pixels,
        "exact_pixel_ratio": exact_pixel_ratio,
        "within_tolerance_pixel_count": within_tolerance_pixels,
        "within_tolerance_pixel_ratio": within_tolerance_pixel_ratio,
        "mean_absolute_error": mean_absolute_error,
        "root_mean_square_error": root_mean_square_error,
        "max_absolute_error": maximum,
        "per_channel_mean_absolute_error": [
            value / pixel_count if pixel_count else math.inf
            for value in channel_absolute_sums
        ],
        "per_channel_max_absolute_error": channel_maxima,
    }
    if not passed:
        result["failure"] = "pixel comparison exceeded configured tolerance"
    return result


def compare_final_outputs(
    window_reference: dict[str, Any],
    offscreen_candidate: dict[str, Any],
    channel_tolerance: int,
    max_mean_absolute_error: float,
    min_within_tolerance_pixel_ratio: float,
) -> dict[str, Any]:
    """Fail on source/metadata mismatch before comparing canonical SDR pixels."""

    result: dict[str, Any] = {
        "comparison_source": "final_output_pre_present",
        "window_reference": WINDOW_REFERENCE_SOURCE,
        "window_reference_api": WINDOW_REFERENCE_API,
        "offscreen_source": OFFSCREEN_SOURCE,
        "reference_raw_sha256": window_reference.get("raw_sha256"),
        "reference_rgba8_sha256": window_reference.get("rgba8_sha256"),
        "candidate_rgba8_sha256": offscreen_candidate.get("rgba8_sha256"),
        "thresholds": {
            "channel_tolerance": channel_tolerance,
            "max_mean_absolute_error": max_mean_absolute_error,
            "min_within_tolerance_pixel_ratio": min_within_tolerance_pixel_ratio,
        },
    }
    source_failures: list[str] = []
    if window_reference.get("capture_source") != WINDOW_REFERENCE_SOURCE:
        source_failures.append(
            f"window source is not {WINDOW_REFERENCE_SOURCE}: "
            f"{window_reference.get('capture_source')}"
        )
    if window_reference.get("capture_api") != WINDOW_REFERENCE_API:
        source_failures.append(
            f"window API is not {WINDOW_REFERENCE_API}: "
            f"{window_reference.get('capture_api')}"
        )
    if offscreen_candidate.get("capture_source") != OFFSCREEN_SOURCE:
        source_failures.append(
            f"offscreen source is not {OFFSCREEN_SOURCE}: "
            f"{offscreen_candidate.get('capture_source')}"
        )
    if source_failures:
        result.update(
            {
                "passed": False,
                "source_match": False,
                "metadata_match": False,
                "pixel_comparison_performed": False,
                "failure": "; ".join(source_failures),
            }
        )
        return result
    result["source_match"] = True

    reference_metadata = window_reference.get("parity_metadata")
    candidate_metadata = offscreen_candidate.get("parity_metadata")
    if not isinstance(reference_metadata, dict) or not isinstance(candidate_metadata, dict):
        result.update(
            {
                "passed": False,
                "metadata_match": False,
                "pixel_comparison_performed": False,
                "failure": "missing final-output parity metadata",
            }
        )
        return result
    missing_metadata = {
        "reference": [key for key in PARITY_METADATA_KEYS if key not in reference_metadata],
        "candidate": [key for key in PARITY_METADATA_KEYS if key not in candidate_metadata],
    }
    metadata_mismatches = {
        key: {
            "reference": reference_metadata.get(key),
            "candidate": candidate_metadata.get(key),
        }
        for key in PARITY_METADATA_KEYS
        if reference_metadata.get(key) != candidate_metadata.get(key)
    }
    result["metadata"] = {
        "reference": reference_metadata,
        "candidate": candidate_metadata,
        "missing": missing_metadata,
        "mismatches": metadata_mismatches,
    }
    if any(missing_metadata.values()) or metadata_mismatches:
        result.update(
            {
                "passed": False,
                "metadata_match": False,
                "pixel_comparison_performed": False,
                "failure": "final-output metadata differs; pixel comparison was not run",
            }
        )
        return result
    result["metadata_match"] = True

    try:
        reference_bytes = Path(window_reference["rgba8_path"]).read_bytes()
        candidate_bytes = Path(offscreen_candidate["rgba8_path"]).read_bytes()
    except (KeyError, OSError, TypeError) as error:
        result.update(
            {
                "passed": False,
                "pixel_comparison_performed": False,
                "failure": f"unable to read canonical RGBA8 artifacts: {error}",
            }
        )
        return result
    metrics = _compare_rgba8_bytes(
        reference_bytes,
        candidate_bytes,
        channel_tolerance,
        max_mean_absolute_error,
        min_within_tolerance_pixel_ratio,
    )
    result.update(metrics)
    result["exact_pixels"] = (
        window_reference.get("rgba8_sha256")
        == offscreen_candidate.get("rgba8_sha256")
        and metrics.get("exact_pixels") is True
    )
    return result
