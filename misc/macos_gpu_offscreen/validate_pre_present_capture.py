#!/usr/bin/env python3

"""Strict validator for DEV-only CAMetalDrawable pre-present captures."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1
CAPTURE_SOURCE = "cametal_drawable_pre_present"
CAPTURE_API = "CAMetalDrawable"
MAX_CAPTURE_COUNT = 256
VALIDATION_SCHEMA = "godot_metal_pre_present_capture_validation_v1"


class ValidationError(RuntimeError):
    """A capture artifact does not satisfy the stable validation contract."""


def _load_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValidationError(f"missing JSON artifact: {path}") from error
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValidationError(f"cannot read JSON artifact {path}: {error}") from error
    if not isinstance(value, dict):
        raise ValidationError(f"JSON artifact is not an object: {path}")
    return value


def _require_exact(mapping: dict[str, Any], key: str, expected: Any, label: str) -> None:
    if mapping.get(key) != expected:
        raise ValidationError(
            f"{label}.{key} must be {expected!r}, got {mapping.get(key)!r}"
        )


def _require_int(
    mapping: dict[str, Any], key: str, label: str, minimum: int | None = None
) -> int:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{label}.{key} must be an integer, got {value!r}")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{label}.{key} must be at least {minimum}, got {value}")
    return value


def _require_number(
    mapping: dict[str, Any], key: str, label: str, minimum: float | None = None
) -> float:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{label}.{key} must be numeric, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValidationError(f"{label}.{key} must be finite, got {value!r}")
    if minimum is not None and number < minimum:
        raise ValidationError(f"{label}.{key} must be at least {minimum}, got {number}")
    return number


def _relative_artifact_path(value: Any, expected_name: str, label: str) -> Path:
    if not isinstance(value, str):
        raise ValidationError(f"{label} must be a relative filename, got {value!r}")
    path = Path(value)
    if path.is_absolute() or len(path.parts) != 1 or path.name != expected_name:
        raise ValidationError(f"{label} must be exactly {expected_name!r}, got {value!r}")
    return path


def _read_raw(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise ValidationError(f"cannot read raw artifact {path}: {error}") from error


def _validate_format(frame: dict[str, Any], label: str) -> tuple[int, str]:
    pixel_format = frame.get("pixel_format")
    if pixel_format == "MTLPixelFormatBGRA8Unorm":
        expected = {
            "pixel_format_value": 80,
            "rd_format": "DATA_FORMAT_B8G8R8A8_UNORM",
            "component_type": "UNORM",
            "component_bits": 8,
            "channel_order": "BGRA",
            "color_space": "COLOR_SPACE_REC709_NONLINEAR_SRGB",
            "hdr_enabled": False,
        }
        bytes_per_pixel = 4
    elif pixel_format == "MTLPixelFormatRGBA16Float":
        expected = {
            "pixel_format_value": 115,
            "rd_format": "DATA_FORMAT_R16G16B16A16_SFLOAT",
            "component_type": "FLOAT",
            "component_bits": 16,
            "channel_order": "RGBA",
            "color_space": "COLOR_SPACE_REC709_LINEAR",
            "hdr_enabled": True,
        }
        bytes_per_pixel = 8
    else:
        raise ValidationError(f"{label}.pixel_format is unsupported: {pixel_format!r}")

    for key, value in expected.items():
        _require_exact(frame, key, value, label)
    _require_exact(frame, "orientation", "top_to_bottom", label)
    _require_exact(frame, "pre_rotation_degrees", 0, label)
    _require_exact(frame, "stage", "after_final_blit_before_present", label)
    return bytes_per_pixel, str(expected["channel_order"])


def _validate_frame(
    capture_directory: Path, frame: dict[str, Any], expected_sequence: int
) -> tuple[bytes, Path, Path]:
    label = f"frames[{expected_sequence}]"
    _require_exact(frame, "present_sequence", expected_sequence, label)
    _require_exact(frame, "completed", True, label)
    _require_exact(frame, "status", "completed", label)
    _require_exact(frame, "command_buffer_status", "completed", label)
    if "failure" in frame:
        raise ValidationError(f"{label} is completed but contains a failure field")

    width = _require_int(frame, "width", label, 1)
    height = _require_int(frame, "height", label, 1)
    bytes_per_pixel, _ = _validate_format(frame, label)
    tight_bytes_per_row = _require_int(frame, "tight_bytes_per_row", label, 1)
    bytes_per_row = _require_int(frame, "bytes_per_row", label, 1)
    staging_bytes_per_row = _require_int(frame, "staging_bytes_per_row", label, 1)
    expected_tight_bytes_per_row = width * bytes_per_pixel
    if tight_bytes_per_row != expected_tight_bytes_per_row:
        raise ValidationError(
            f"{label}.tight_bytes_per_row is {tight_bytes_per_row}, expected "
            f"{expected_tight_bytes_per_row}"
        )
    if bytes_per_row != tight_bytes_per_row:
        raise ValidationError(
            f"{label}.bytes_per_row must describe the tight raw file, got {bytes_per_row}"
        )
    if staging_bytes_per_row < tight_bytes_per_row or staging_bytes_per_row % 256 != 0:
        raise ValidationError(
            f"{label}.staging_bytes_per_row must be 256-byte aligned and no smaller than "
            f"the tight row, got {staging_bytes_per_row}"
        )

    reference_luminance = _require_number(
        frame, "hdr_reference_luminance_nits", label, 0.0
    )
    linear_scale = _require_number(frame, "hdr_linear_luminance_scale", label, 0.0)
    max_luminance = _require_number(frame, "hdr_max_luminance_nits", label, 0.0)
    max_linear_output = _require_number(
        frame, "hdr_max_linear_output_value", label, 0.0
    )
    if reference_luminance <= 0.0 or linear_scale <= 0.0 or max_luminance <= 0.0:
        raise ValidationError(f"{label} luminance values must be positive")
    expected_max_linear_output = max_luminance / linear_scale
    if not math.isclose(max_linear_output, expected_max_linear_output, rel_tol=1e-6):
        raise ValidationError(
            f"{label}.hdr_max_linear_output_value is {max_linear_output}, expected "
            f"{expected_max_linear_output}"
        )

    stem = f"frame_{expected_sequence:06d}"
    raw_relative = _relative_artifact_path(
        frame.get("raw_path"), f"{stem}.raw", f"{label}.raw_path"
    )
    metadata_relative = _relative_artifact_path(
        frame.get("metadata_path"), f"{stem}.json", f"{label}.metadata_path"
    )
    raw_path = capture_directory / raw_relative
    metadata_path = capture_directory / metadata_relative
    raw_bytes = _read_raw(raw_path)
    expected_raw_size = tight_bytes_per_row * height
    if len(raw_bytes) != expected_raw_size:
        raise ValidationError(
            f"{label} raw byte count is {len(raw_bytes)}, expected {expected_raw_size}"
        )
    raw_sha256 = frame.get("raw_sha256")
    if not isinstance(raw_sha256, str) or len(raw_sha256) != 64:
        raise ValidationError(f"{label}.raw_sha256 is not a lowercase SHA-256 hex digest")
    if raw_sha256 != raw_sha256.lower() or any(
        character not in "0123456789abcdef" for character in raw_sha256
    ):
        raise ValidationError(f"{label}.raw_sha256 is not a lowercase SHA-256 hex digest")
    actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha256 != raw_sha256:
        raise ValidationError(
            f"{label} raw SHA-256 mismatch: metadata={raw_sha256}, actual={actual_sha256}"
        )

    sidecar = _load_object(metadata_path)
    _require_exact(sidecar, "schema_version", SCHEMA_VERSION, metadata_relative.name)
    _require_exact(sidecar, "source", CAPTURE_SOURCE, metadata_relative.name)
    _require_exact(sidecar, "capture_source", CAPTURE_SOURCE, metadata_relative.name)
    _require_exact(sidecar, "api", CAPTURE_API, metadata_relative.name)
    if sidecar.get("frame") != frame:
        raise ValidationError(
            f"{metadata_relative.name}.frame differs from the manifest frame record"
        )
    return raw_bytes, raw_path, metadata_path


def _bgra8_rgba_at(frame: dict[str, Any], raw_bytes: bytes, x: int, y: int) -> list[int]:
    width = int(frame["width"])
    height = int(frame["height"])
    if not 0 <= x < width or not 0 <= y < height:
        raise ValidationError(f"calibration point ({x}, {y}) is outside {width}x{height}")
    offset = y * int(frame["bytes_per_row"]) + x * 4
    blue, green, red, alpha = raw_bytes[offset : offset + 4]
    return [red, green, blue, alpha]


def _validate_red_blue_calibration(frame: dict[str, Any], raw_bytes: bytes) -> dict[str, Any]:
    if frame.get("pixel_format") != "MTLPixelFormatBGRA8Unorm":
        raise ValidationError("red/blue calibration requires MTLPixelFormatBGRA8Unorm")
    red = _bgra8_rgba_at(frame, raw_bytes, 13, 12)
    blue = _bgra8_rgba_at(frame, raw_bytes, 302, 225)
    if not (
        red[0] >= 192
        and red[0] >= red[1] + 96
        and red[0] >= red[2] + 96
        and red[3] >= 240
    ):
        raise ValidationError(f"calibration red point is not red-dominant: {red}")
    if not (
        blue[2] >= 192
        and blue[2] >= blue[0] + 96
        and blue[2] >= blue[1] + 96
        and blue[3] >= 240
    ):
        raise ValidationError(f"calibration blue point is not blue-dominant: {blue}")
    return {"red_top_left_rgba8": red, "blue_bottom_right_rgba8": blue}


def validate_capture(
    capture_directory: Path,
    *,
    expect_count: int | None = None,
    calibration_sequence: int | None = None,
    require_red_blue: bool = False,
    require_complete: bool = True,
) -> dict[str, Any]:
    capture_directory = capture_directory.resolve()
    manifest_path = capture_directory / "capture_manifest.json"
    manifest = _load_object(manifest_path)
    label = "capture_manifest"
    _require_exact(manifest, "schema_version", SCHEMA_VERSION, label)
    _require_exact(manifest, "source", CAPTURE_SOURCE, label)
    _require_exact(manifest, "capture_source", CAPTURE_SOURCE, label)
    _require_exact(manifest, "api", CAPTURE_API, label)

    requested_count = _require_int(manifest, "requested_count", label, 1)
    if requested_count > MAX_CAPTURE_COUNT:
        raise ValidationError(
            f"{label}.requested_count exceeds the bounded maximum {MAX_CAPTURE_COUNT}"
        )
    if expect_count is not None and requested_count != expect_count:
        raise ValidationError(
            f"{label}.requested_count is {requested_count}, expected {expect_count}"
        )
    configured_start = _require_int(manifest, "configured_start_sequence", label, 1)
    armed_at = _require_int(manifest, "armed_at_present_sequence", label, 0)
    arm_file = manifest.get("arm_file")
    if not isinstance(arm_file, str):
        raise ValidationError(f"{label}.arm_file must be a string")
    if arm_file and not Path(arm_file).is_absolute():
        raise ValidationError(f"{label}.arm_file must be empty or absolute")
    if not arm_file and armed_at != 0:
        raise ValidationError(f"{label}.armed_at_present_sequence must be zero without arm_file")

    capture_complete = manifest.get("capture_complete")
    if not isinstance(capture_complete, bool):
        raise ValidationError(f"{label}.capture_complete must be a boolean")
    if require_complete and not capture_complete:
        raise ValidationError(
            f"capture is incomplete: status={manifest.get('status')!r}, "
            f"selected={manifest.get('selected_count')!r}, "
            f"pending={manifest.get('pending_count')!r}"
        )
    frames = manifest.get("frames")
    if not isinstance(frames, list) or not all(isinstance(frame, dict) for frame in frames):
        raise ValidationError(f"{label}.frames must be an array of objects")
    selected_count = _require_int(manifest, "selected_count", label, 0)
    pending_count = _require_int(manifest, "pending_count", label, 0)
    if selected_count != len(frames):
        raise ValidationError(
            f"{label}.selected_count is {selected_count}, but frames has {len(frames)} entries"
        )
    if capture_complete:
        _require_exact(manifest, "status", "completed", label)
        if selected_count != requested_count or pending_count != 0:
            raise ValidationError(
                "complete capture must have requested_count == selected_count "
                "and pending_count == 0"
            )
        if arm_file and armed_at == 0:
            raise ValidationError("complete armed capture must record armed_at_present_sequence")

    sequences: list[int] = []
    raw_by_sequence: dict[int, bytes] = {}
    referenced_paths: set[Path] = {manifest_path}
    for index, frame in enumerate(frames):
        sequence = _require_int(frame, "present_sequence", f"frames[{index}]", 1)
        sequences.append(sequence)
    if sequences != sorted(set(sequences)):
        raise ValidationError(f"frame sequences must be unique and ascending, got {sequences}")
    if sequences:
        expected_start = armed_at if arm_file and armed_at else configured_start
        expected_sequences = list(range(expected_start, expected_start + len(sequences)))
        if sequences != expected_sequences:
            raise ValidationError(
                f"frame sequences must be consecutive from {expected_start}, got {sequences}"
            )
    for frame, sequence in zip(frames, sequences):
        raw_bytes, raw_path, metadata_path = _validate_frame(
            capture_directory, frame, sequence
        )
        raw_by_sequence[sequence] = raw_bytes
        referenced_paths.update((raw_path, metadata_path))

    unexpected_frame_artifacts = sorted(
        str(path.name)
        for pattern in ("frame_*.raw", "frame_*.json", "*.tmp")
        for path in capture_directory.glob(pattern)
        if path not in referenced_paths
    )
    if unexpected_frame_artifacts:
        raise ValidationError(
            f"capture directory contains unreferenced frame/temp artifacts: "
            f"{unexpected_frame_artifacts}"
        )

    calibration: dict[str, Any] | None = None
    if require_red_blue:
        if not frames:
            raise ValidationError("red/blue calibration requested, but there are no frames")
        if calibration_sequence is not None:
            try:
                frame_index = sequences.index(calibration_sequence)
            except ValueError as error:
                raise ValidationError(
                    f"calibration sequence {calibration_sequence} is not in {sequences}"
                ) from error
            calibration = _validate_red_blue_calibration(
                frames[frame_index], raw_by_sequence[calibration_sequence]
            )
        else:
            calibration_failures: list[str] = []
            for frame, sequence in zip(frames, sequences):
                try:
                    calibration = _validate_red_blue_calibration(
                        frame, raw_by_sequence[sequence]
                    )
                    calibration["present_sequence"] = sequence
                    break
                except ValidationError as error:
                    calibration_failures.append(str(error))
            if calibration is None:
                raise ValidationError(
                    "no captured frame passed red/blue calibration: "
                    + "; ".join(calibration_failures)
                )
        if calibration_sequence is not None and calibration is not None:
            calibration["present_sequence"] = calibration_sequence

    return {
        "schema": VALIDATION_SCHEMA,
        "ok": True,
        "capture_directory": str(capture_directory),
        "capture_complete": capture_complete,
        "requested_count": requested_count,
        "selected_count": selected_count,
        "pending_count": pending_count,
        "present_sequences": sequences,
        "calibration": calibration,
    }


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture-dir", required=True, type=Path)
    parser.add_argument("--expect-count", type=int)
    parser.add_argument("--allow-incomplete", action="store_true")
    parser.add_argument("--require-red-blue", action="store_true")
    parser.add_argument(
        "--calibration-sequence",
        type=int,
        help="Present sequence whose BGRA pixels at the fixture's red/blue points are checked.",
    )
    arguments = parser.parse_args()
    if arguments.expect_count is not None and not 1 <= arguments.expect_count <= MAX_CAPTURE_COUNT:
        parser.error(f"--expect-count must be in [1, {MAX_CAPTURE_COUNT}]")
    if arguments.calibration_sequence is not None and arguments.calibration_sequence <= 0:
        parser.error("--calibration-sequence must be positive")
    if arguments.calibration_sequence is not None:
        arguments.require_red_blue = True
    return arguments


def main() -> int:
    arguments = parse_arguments()
    result = validate_capture(
        arguments.capture_dir,
        expect_count=arguments.expect_count,
        calibration_sequence=arguments.calibration_sequence,
        require_red_blue=arguments.require_red_blue,
        require_complete=not arguments.allow_incomplete,
    )
    print(json.dumps(result, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValidationError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
