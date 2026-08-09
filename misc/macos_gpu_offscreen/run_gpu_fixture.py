#!/usr/bin/env python3

"""Run and compare the deterministic macOS Metal/Forward+ GPU fixture."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from final_output_parity import (
    OFFSCREEN_SOURCE,
    WINDOW_CAPTURE_MANIFEST,
    WINDOW_REFERENCE_API,
    WINDOW_REFERENCE_SOURCE,
    ParityContractError,
    compare_final_outputs,
    load_window_reference,
    validate_sdr_parity_metadata,
)


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_PROJECT = SCRIPT_DIR / "fixtures" / "gpu_validation"
FIXTURE_RESULT_PREFIX = "GPU_FIXTURE_RESULT="
OUTPUT_TAIL_BYTES = 12_000
FIXTURE_SCHEMA_VERSION = 2
FINAL_OUTPUT_NOT_READY_EXIT = 2
PRE_FINAL_CAPTURE_SOURCE = "root_viewport_pre_final_blit"
FINAL_OUTPUT_CAPTURE_SOURCE = OFFSCREEN_SOURCE
FINAL_WIDTH = 320
FINAL_HEIGHT = 240
RESIZE_WIDTH = 257
RESIZE_HEIGHT = 193
WINDOW_CAPTURE_ENV = "GODOT_MTL_PRE_PRESENT_CAPTURE"
WINDOW_CAPTURE_DIR_ENV = "GODOT_MTL_PRE_PRESENT_CAPTURE_DIR"
WINDOW_CAPTURE_COUNT_ENV = "GODOT_MTL_PRE_PRESENT_CAPTURE_COUNT"
WINDOW_CAPTURE_START_SEQUENCE_ENV = "GODOT_MTL_PRE_PRESENT_CAPTURE_START_SEQUENCE"
WINDOW_CAPTURE_ARM_FILE_ENV = "GODOT_MTL_PRE_PRESENT_CAPTURE_ARM_FILE"
WINDOW_CAPTURE_ENVIRONMENT = (
    WINDOW_CAPTURE_ENV,
    WINDOW_CAPTURE_DIR_ENV,
    WINDOW_CAPTURE_COUNT_ENV,
    WINDOW_CAPTURE_START_SEQUENCE_ENV,
    WINDOW_CAPTURE_ARM_FILE_ENV,
)
NOT_READY_MARKERS = (
    "not available until its surface-less main RenderingDevice",
    "macos-offscreen display server is not available",
    "Can't create the macos-offscreen display server",
    "Unable to initialize macos-offscreen",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run the deterministic Forward+/Metal fixture in a normal macOS window, "
            "strict GPU offscreen mode, or both."
        )
    )
    parser.add_argument("--godot", type=Path, required=True, help="Godot executable to test.")
    parser.add_argument("--project", type=Path, default=DEFAULT_PROJECT)
    parser.add_argument(
        "--mode",
        choices=("window", "normal", "offscreen", "both"),
        default="both",
    )
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument(
        "--validate-resize",
        action="store_true",
        help=(
            "In offscreen mode, validate 320x240 -> 257x193 -> 320x240 final-output "
            "resizing after the primary captures."
        ),
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="Runs per requested mode. Runs after the first must have identical RGBA8 pixels.",
    )
    parser.add_argument(
        "--capture-window-reference",
        action="store_true",
        help=(
            "Opt in to the pre-present CAMetalDrawable capture for --mode window. "
            "The capture is automatically required by --mode both."
        ),
    )
    parser.add_argument(
        "--window-capture-count",
        type=int,
        default=4,
        help="Bounded number of consecutive armed drawable captures (1..256).",
    )
    parser.add_argument(
        "--window-stable-frame-count",
        type=int,
        default=3,
        help="Consecutive metadata/hash-identical frames required for implicit selection.",
    )
    parser.add_argument(
        "--window-reference-present-sequence",
        type=int,
        help="Select this exact present sequence instead of stable-hash matching.",
    )
    parser.add_argument("--max-mean-absolute-error", type=float, default=0.25)
    parser.add_argument("--channel-tolerance", type=int, default=3)
    parser.add_argument("--min-within-tolerance-pixel-ratio", type=float, default=0.999)
    parser.add_argument(
        "--extra-godot-arg",
        action="append",
        default=[],
        help="Additional engine argument inserted before the user-argument separator.",
    )
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero")
    if args.repeat <= 0:
        parser.error("--repeat must be greater than zero")
    if not 1 <= args.window_capture_count <= 256:
        parser.error("--window-capture-count must be in [1, 256]")
    if args.window_stable_frame_count < 2:
        parser.error("--window-stable-frame-count must be at least 2")
    if (
        args.window_reference_present_sequence is None
        and args.window_stable_frame_count > args.window_capture_count
    ):
        parser.error(
            "--window-stable-frame-count cannot exceed --window-capture-count "
            "without an explicit present sequence"
        )
    if (
        args.window_reference_present_sequence is not None
        and args.window_reference_present_sequence <= 0
    ):
        parser.error("--window-reference-present-sequence must be greater than zero")
    if args.capture_window_reference and args.mode == "offscreen":
        parser.error("--capture-window-reference requires a window run")
    if args.max_mean_absolute_error < 0:
        parser.error("--max-mean-absolute-error cannot be negative")
    if not 0 <= args.channel_tolerance <= 255:
        parser.error("--channel-tolerance must be in [0, 255]")
    if not 0.0 <= args.min_within_tolerance_pixel_ratio <= 1.0:
        parser.error("--min-within-tolerance-pixel-ratio must be in [0, 1]")
    return args


def tail_bytes(data: bytes, limit: int = OUTPUT_TAIL_BYTES) -> str:
    return data[-limit:].decode("utf-8", errors="replace")


def terminate_process_group(process: subprocess.Popen[Any], grace_seconds: float = 1.5) -> bool:
    if process.poll() is not None:
        return False
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    try:
        process.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=grace_seconds)
    return True


def parse_fixture_result(stdout: str, stderr: str) -> tuple[dict[str, Any] | None, list[str]]:
    matches: list[dict[str, Any]] = []
    errors: list[str] = []
    for stream_name, text in (("stdout", stdout), ("stderr", stderr)):
        for line_number, line in enumerate(text.splitlines(), 1):
            position = line.find(FIXTURE_RESULT_PREFIX)
            if position < 0:
                continue
            encoded = line[position + len(FIXTURE_RESULT_PREFIX) :].strip()
            try:
                value = json.loads(encoded)
            except json.JSONDecodeError as error:
                errors.append(
                    f"invalid fixture JSON in {stream_name} line {line_number}: {error}"
                )
                continue
            if isinstance(value, dict):
                matches.append(value)
            else:
                errors.append(f"fixture result in {stream_name} line {line_number} is not an object")
    if not matches:
        return None, errors
    if len(matches) > 1:
        errors.append(f"fixture emitted {len(matches)} result records; expected exactly one")
    return matches[-1], errors


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _is_red_dominant(rgba: list[int]) -> bool:
    return (
        len(rgba) == 4
        and rgba[0] >= 192
        and rgba[0] >= rgba[1] + 96
        and rgba[0] >= rgba[2] + 96
        and rgba[3] >= 240
    )


def _is_blue_dominant(rgba: list[int]) -> bool:
    return (
        len(rgba) == 4
        and rgba[2] >= 192
        and rgba[2] >= rgba[0] + 96
        and rgba[2] >= rgba[1] + 96
        and rgba[3] >= 240
    )


def validate_calibration_pixels(
    capture: dict[str, Any], raw_bytes: bytes, width: int, height: int, label: str
) -> list[str]:
    failures: list[str] = []
    calibration = capture.get("calibration_pixels")
    if not isinstance(calibration, dict):
        return [f"{label} has no calibration_pixels object"]

    observed: dict[str, list[int]] = {}
    for name in ("red_top_left", "blue_bottom_right"):
        sample = calibration.get(name)
        if not isinstance(sample, dict):
            failures.append(f"{label} has no {name} calibration sample")
            continue
        point = sample.get("point")
        rgba = sample.get("rgba8")
        if (
            not isinstance(point, list)
            or len(point) != 2
            or not all(isinstance(value, int) for value in point)
        ):
            failures.append(f"{label} {name} has an invalid point: {point}")
            continue
        if (
            not isinstance(rgba, list)
            or len(rgba) != 4
            or not all(isinstance(value, int) and 0 <= value <= 255 for value in rgba)
        ):
            failures.append(f"{label} {name} has invalid RGBA8 values: {rgba}")
            continue
        x, y = point
        if not 0 <= x < width or not 0 <= y < height:
            failures.append(f"{label} {name} point is outside {width}x{height}: {point}")
            continue
        offset = (y * width + x) * 4
        artifact_rgba = list(raw_bytes[offset : offset + 4])
        if artifact_rgba != rgba:
            failures.append(
                f"{label} {name} metadata differs from its RGBA8 artifact: "
                f"{rgba} != {artifact_rgba}"
            )
        observed[name] = rgba

    red = observed.get("red_top_left")
    blue = observed.get("blue_bottom_right")
    if red is not None and not _is_red_dominant(red):
        failures.append(f"{label} red calibration pixel is not red-dominant: {red}")
    if blue is not None and not _is_blue_dominant(blue):
        failures.append(f"{label} blue calibration pixel is not blue-dominant: {blue}")
    if capture.get("calibration_passed") is not True:
        failures.append(f"{label} did not report calibration_passed=true")
    return failures


def validate_capture_artifacts(
    case_dir: Path,
    capture: dict[str, Any],
    label: str,
    expected_source: str,
    expected_size: tuple[int, int],
) -> tuple[dict[str, Any], list[str]]:
    failures: list[str] = []
    if capture.get("schema_version") != 1:
        failures.append(
            f"{label} has unsupported capture schema: {capture.get('schema_version')}"
        )
    if capture.get("capture_source") != expected_source:
        failures.append(
            f"{label} capture_source mismatch: {capture.get('capture_source')}"
        )
    if capture.get("status") != "pass" or capture.get("passed") is not True:
        failures.append(f"{label} did not report a passing capture")
    if capture.get("canonical_format") != "RGBA8":
        failures.append(
            f"{label} canonical format is not RGBA8: {capture.get('canonical_format')}"
        )
    color_space = capture.get("color_space")
    if not isinstance(color_space, dict) or "expected" not in color_space:
        failures.append(f"{label} has no color-space metadata")

    width = capture.get("width")
    height = capture.get("height")
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        failures.append(f"{label} returned an invalid image size: {width}x{height}")
        width = 0
        height = 0
    elif (width, height) != expected_size:
        failures.append(
            f"{label} size mismatch: expected {expected_size[0]}x{expected_size[1]}, "
            f"got {width}x{height}"
        )

    parity_metadata: dict[str, Any] | None = None
    if expected_source == FINAL_OUTPUT_CAPTURE_SOURCE:
        try:
            parity_metadata = validate_sdr_parity_metadata(
                capture.get("parity_metadata"), width, height, label
            )
        except ParityContractError as error:
            failures.append(str(error))

    png_value = capture.get("png_path")
    rgba_value = capture.get("rgba8_path")
    png_path = Path(str(png_value)) if isinstance(png_value, str) else case_dir / "missing.png"
    rgba_path = (
        Path(str(rgba_value)) if isinstance(rgba_value, str) else case_dir / "missing.rgba8"
    )
    artifacts: dict[str, Any] = {
        "label": label,
        "capture_source": capture.get("capture_source"),
        "width": width,
        "height": height,
        "canonical_format": capture.get("canonical_format"),
        "parity_metadata": parity_metadata,
        "png_path": str(png_path),
        "rgba8_path": str(rgba_path),
    }
    if not png_path.is_file():
        failures.append(f"{label} PNG artifact does not exist: {png_path}")
    else:
        artifacts["png_byte_count"] = png_path.stat().st_size
        artifacts["png_sha256"] = sha256_file(png_path)
        if artifacts["png_byte_count"] <= 0:
            failures.append(f"{label} PNG artifact is empty: {png_path}")
    if not rgba_path.is_file():
        failures.append(f"{label} RGBA8 artifact does not exist: {rgba_path}")
    else:
        expected_byte_count = width * height * 4
        actual_size = rgba_path.stat().st_size
        artifacts["rgba8_byte_count"] = actual_size
        artifacts["rgba8_sha256"] = sha256_file(rgba_path)
        if actual_size != expected_byte_count:
            failures.append(
                f"{label} RGBA8 artifact size mismatch: expected {expected_byte_count}, "
                f"got {actual_size}"
            )
        fixture_hash = capture.get("raw_sha256")
        if fixture_hash and fixture_hash != artifacts["rgba8_sha256"]:
            failures.append(
                f"{label} fixture and runner disagree on RGBA8 SHA-256: "
                f"{fixture_hash} != {artifacts['rgba8_sha256']}"
            )
        raw_bytes = rgba_path.read_bytes()
        if actual_size == expected_byte_count and width > 0 and height > 0:
            failures.extend(
                validate_calibration_pixels(capture, raw_bytes, width, height, label)
            )
    return artifacts, failures


def validate_resize_wait(
    capture: dict[str, Any], label: str, expected_size: tuple[int, int]
) -> list[str]:
    failures: list[str] = []
    wait = capture.get("wait")
    if not isinstance(wait, dict) or wait.get("passed") is not True:
        return [f"{label} has no successful resize wait record"]
    if wait.get("target_size") != list(expected_size):
        failures.append(f"{label} target-size metadata mismatch: {wait.get('target_size')}")
    if wait.get("applied_size") != list(expected_size):
        failures.append(f"{label} applied-size metadata mismatch: {wait.get('applied_size')}")
    callback_delta = wait.get("size_changed_callback_delta")
    if not isinstance(callback_delta, int) or callback_delta < 1:
        failures.append(f"{label} did not observe a size_changed callback")
    completed_frames = wait.get("completed_frames")
    if not isinstance(completed_frames, int) or completed_frames < 2:
        failures.append(f"{label} did not wait for at least two completed frames")
    return failures


def validate_final_output(
    case_dir: Path,
    fixture: dict[str, Any],
    mode: str,
    validate_resize: bool,
) -> tuple[dict[str, Any], list[str], bool]:
    failures: list[str] = []
    final_output = fixture.get("final_output")
    if not isinstance(final_output, dict):
        return {}, ["fixture result has no final_output object"], False

    if mode == "window":
        if final_output.get("status") != "not_applicable":
            failures.append("normal-window final_output status is not not_applicable")
        if final_output.get("attempted") is not False:
            failures.append("normal-window fixture attempted DisplayServer.screen_get_image")
        if final_output.get("capture_source") != "not_applicable_normal_window":
            failures.append("normal-window final_output has an unexpected capture source")
        if final_output.get("png_path") or final_output.get("rgba8_path"):
            failures.append("normal-window fixture reported physical-screen capture artifacts")
        return {"status": "not_applicable", "attempted": False}, failures, False

    if final_output.get("capture_source") != FINAL_OUTPUT_CAPTURE_SOURCE:
        failures.append(
            "offscreen final_output capture_source mismatch: "
            f"{final_output.get('capture_source')}"
        )
    if final_output.get("capture_api") != "DisplayServer.screen_get_image":
        failures.append("offscreen final_output did not use DisplayServer.screen_get_image")
    if final_output.get("attempted") is not True:
        failures.append("offscreen final_output was not attempted")

    if final_output.get("status") == "not_ready":
        if final_output.get("passed") is not False:
            failures.append("not-ready final_output incorrectly reported passed=true")
        if not isinstance(final_output.get("failure"), str) or not final_output["failure"]:
            failures.append("not-ready final_output has no failure reason")
        return {"status": "not_ready", "attempted": True}, failures, True

    if final_output.get("status") != "pass" or final_output.get("passed") is not True:
        failures.append(
            f"offscreen final_output did not pass: {final_output.get('status')} "
            f"{final_output.get('failure')}"
        )
        return {}, failures, False

    primary, primary_failures = validate_capture_artifacts(
        case_dir,
        final_output,
        "final_output.primary",
        FINAL_OUTPUT_CAPTURE_SOURCE,
        (FINAL_WIDTH, FINAL_HEIGHT),
    )
    failures.extend(primary_failures)
    color_space = final_output.get("color_space")
    if not isinstance(color_space, dict) or color_space.get("expected") != "rec709_nonlinear_srgb":
        failures.append("final_output has an unexpected expected color space")

    repeat_capture = final_output.get("repeat_capture")
    repeat: dict[str, Any] = {}
    if not isinstance(repeat_capture, dict):
        failures.append("final_output has no repeat_capture object")
    else:
        repeat, repeat_failures = validate_capture_artifacts(
            case_dir,
            repeat_capture,
            "final_output.repeat",
            FINAL_OUTPUT_CAPTURE_SOURCE,
            (FINAL_WIDTH, FINAL_HEIGHT),
        )
        failures.extend(repeat_failures)

    determinism = final_output.get("determinism")
    if not isinstance(determinism, dict) or determinism.get("passed") is not True:
        failures.append("final_output did not report exact within-process determinism")
    if primary.get("rgba8_sha256") != repeat.get("rgba8_sha256"):
        failures.append("primary and repeat final-output RGBA8 artifacts are not identical")

    artifacts: dict[str, Any] = {
        "status": "pass",
        "primary": primary,
        "repeat": repeat,
        "resize": None,
    }
    resize = final_output.get("resize_validation")
    if validate_resize:
        if not isinstance(resize, dict) or resize.get("requested") is not True:
            failures.append("requested resize validation has no result object")
        elif resize.get("status") != "pass" or resize.get("passed") is not True:
            failures.append(f"resize validation did not pass: {resize.get('failure')}")
        else:
            same_capture = resize.get("same_size")
            resized_capture = resize.get("resized")
            restored_capture = resize.get("restored")
            resize_artifacts: dict[str, Any] = {}
            if not isinstance(same_capture, dict):
                failures.append("resize validation has no same_size capture")
            else:
                same_artifacts, same_failures = validate_capture_artifacts(
                    case_dir,
                    same_capture,
                    "final_output.resize.same_size",
                    FINAL_OUTPUT_CAPTURE_SOURCE,
                    (FINAL_WIDTH, FINAL_HEIGHT),
                )
                failures.extend(same_failures)
                resize_artifacts["same_size"] = same_artifacts
                if same_capture.get("size_changed_callback_delta") != 0:
                    failures.append("same-size no-op emitted a size_changed callback")
                if same_capture.get("matches_initial_sha256") is not True:
                    failures.append("same-size no-op did not match the initial final output")
                if same_artifacts.get("rgba8_sha256") != primary.get("rgba8_sha256"):
                    failures.append("same-size no-op artifact differs from primary final output")

            if not isinstance(resized_capture, dict):
                failures.append("resize validation has no 257x193 capture")
            else:
                resized_artifacts, resized_failures = validate_capture_artifacts(
                    case_dir,
                    resized_capture,
                    "final_output.resize.257x193",
                    FINAL_OUTPUT_CAPTURE_SOURCE,
                    (RESIZE_WIDTH, RESIZE_HEIGHT),
                )
                failures.extend(resized_failures)
                failures.extend(
                    validate_resize_wait(
                        resized_capture,
                        "final_output.resize.257x193",
                        (RESIZE_WIDTH, RESIZE_HEIGHT),
                    )
                )
                resize_artifacts["resized"] = resized_artifacts

            if not isinstance(restored_capture, dict):
                failures.append("resize validation has no restored capture")
            else:
                restored_artifacts, restored_failures = validate_capture_artifacts(
                    case_dir,
                    restored_capture,
                    "final_output.resize.restored",
                    FINAL_OUTPUT_CAPTURE_SOURCE,
                    (FINAL_WIDTH, FINAL_HEIGHT),
                )
                failures.extend(restored_failures)
                failures.extend(
                    validate_resize_wait(
                        restored_capture,
                        "final_output.resize.restored",
                        (FINAL_WIDTH, FINAL_HEIGHT),
                    )
                )
                resize_artifacts["restored"] = restored_artifacts
                if restored_capture.get("matches_initial_sha256") is not True:
                    failures.append("restored output did not match the initial final output")
                if restored_artifacts.get("rgba8_sha256") != primary.get("rgba8_sha256"):
                    failures.append("restored artifact differs from primary final output")
            artifacts["resize"] = resize_artifacts
    elif not isinstance(resize, dict) or resize.get("requested") is not False:
        failures.append("unrequested resize validation has inconsistent metadata")

    return artifacts, failures, False


def build_command(
    godot: Path,
    project: Path,
    mode: str,
    case_dir: Path,
    extra_arguments: list[str],
    validate_resize: bool,
) -> list[str]:
    command = [str(godot)]
    if mode == "offscreen":
        command.append("--gpu-offscreen")
    command.extend(
        [
            "--path",
            str(project),
            "--log-file",
            str(case_dir / "godot.log"),
            "--rendering-driver",
            "metal",
            "--rendering-method",
            "forward_plus",
            "--audio-driver",
            "Dummy",
            "--max-fps",
            "60",
        ]
    )
    if mode == "window":
        command.extend(["--display-driver", "macos"])
    command.extend(extra_arguments)
    command.extend(
        [
            "--",
            "--fixture-output-dir",
            str(case_dir),
            "--fixture-mode",
            mode,
        ]
    )
    if validate_resize and mode == "offscreen":
        command.append("--fixture-validate-resize")
    return command


def build_case_environment(
    mode: str,
    case_dir: Path,
    capture_window_reference: bool,
    window_capture_count: int,
) -> tuple[dict[str, str], dict[str, Any]]:
    environment = os.environ.copy()
    # Never inherit an accidental capture opt-in. A normal window case must
    # retain the production path unless this runner explicitly requests it.
    for variable in WINDOW_CAPTURE_ENVIRONMENT:
        environment.pop(variable, None)

    coordination: dict[str, Any] = {
        "requested": capture_window_reference,
        "capture_source": WINDOW_REFERENCE_SOURCE,
        "capture_api": WINDOW_REFERENCE_API,
        "capture_dir": None,
        "manifest_path": None,
        "arm_file": None,
        "requested_count": 0,
    }
    if not capture_window_reference:
        return environment, coordination
    if mode != "window":
        raise ValueError("CAMetalDrawable capture may only be enabled for a window case")

    capture_dir = Path(
        tempfile.mkdtemp(prefix="cametal-drawable-", dir=str(case_dir))
    ).resolve()
    arm_file = (capture_dir / "fixture_final_output.arm").resolve()
    manifest_path = capture_dir / WINDOW_CAPTURE_MANIFEST
    environment[WINDOW_CAPTURE_ENV] = "1"
    environment[WINDOW_CAPTURE_DIR_ENV] = str(capture_dir)
    environment[WINDOW_CAPTURE_COUNT_ENV] = str(window_capture_count)
    environment[WINDOW_CAPTURE_ARM_FILE_ENV] = str(arm_file)
    coordination.update(
        {
            "capture_dir": str(capture_dir),
            "manifest_path": str(manifest_path),
            "arm_file": str(arm_file),
            "requested_count": window_capture_count,
        }
    )
    return environment, coordination


def classify_not_ready(mode: str, return_code: int | None, output: str) -> bool:
    return (
        mode == "offscreen"
        and return_code not in (None, 0)
        and any(marker in output for marker in NOT_READY_MARKERS)
    )


def run_case(
    godot: Path,
    project: Path,
    mode: str,
    case_dir: Path,
    timeout: float,
    extra_arguments: list[str],
    validate_resize: bool,
    capture_window_reference: bool,
    window_capture_count: int,
    window_stable_frame_count: int,
    window_reference_present_sequence: int | None,
) -> dict[str, Any]:
    case_dir.mkdir(parents=True, exist_ok=True)
    command = build_command(
        godot, project, mode, case_dir, extra_arguments, validate_resize
    )
    stdout_path = case_dir / "godot.stdout"
    stderr_path = case_dir / "godot.stderr"
    process: subprocess.Popen[Any] | None = None
    timed_out = False
    terminated_by_runner = False
    launch_error = ""
    environment: dict[str, str] = os.environ.copy()
    capture_coordination: dict[str, Any] = {
        "requested": capture_window_reference,
        "capture_source": WINDOW_REFERENCE_SOURCE,
        "capture_api": WINDOW_REFERENCE_API,
    }
    try:
        environment, capture_coordination = build_case_environment(
            mode,
            case_dir,
            capture_window_reference,
            window_capture_count,
        )
    except (OSError, ValueError) as error:
        launch_error = f"unable to prepare window capture: {error}"
    started = time.monotonic()
    try:
        if launch_error:
            raise OSError(launch_error)
        with stdout_path.open("wb") as stdout_file, stderr_path.open("wb") as stderr_file:
            process = subprocess.Popen(
                command,
                cwd=project,
                env=environment,
                stdout=stdout_file,
                stderr=stderr_file,
                start_new_session=True,
            )
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                terminated_by_runner = terminate_process_group(process) or terminated_by_runner
    except (OSError, subprocess.SubprocessError) as error:
        if not launch_error:
            launch_error = str(error)
    finally:
        if process is not None and process.poll() is None:
            terminated_by_runner = terminate_process_group(process) or terminated_by_runner

    duration = time.monotonic() - started
    stdout_bytes = stdout_path.read_bytes() if stdout_path.is_file() else b""
    stderr_bytes = stderr_path.read_bytes() if stderr_path.is_file() else b""
    stdout = stdout_bytes.decode("utf-8", errors="replace")
    stderr = stderr_bytes.decode("utf-8", errors="replace")
    fixture, parse_failures = parse_fixture_result(stdout, stderr)
    return_code = process.returncode if process is not None else None
    failures = list(parse_failures)
    if launch_error:
        failures.append(f"unable to launch Godot: {launch_error}")
    if timed_out:
        failures.append(f"Godot exceeded the hard timeout of {timeout:.3f} seconds")

    combined_output = stdout + "\n" + stderr
    startup_not_ready = fixture is None and classify_not_ready(mode, return_code, combined_output)
    final_output_not_ready = False
    artifacts: dict[str, Any] = {}
    final_output_artifacts: dict[str, Any] = {}
    window_reference_artifacts: dict[str, Any] = {}
    if fixture is not None:
        if fixture.get("schema_version") != FIXTURE_SCHEMA_VERSION:
            failures.append(
                f"fixture schema mismatch: expected {FIXTURE_SCHEMA_VERSION}, "
                f"got {fixture.get('schema_version')}"
            )

        pre_final_blit = fixture.get("pre_final_blit")
        if not isinstance(pre_final_blit, dict):
            failures.append("fixture result has no pre_final_blit object")
        else:
            artifacts, artifact_failures = validate_capture_artifacts(
                case_dir,
                pre_final_blit,
                "pre_final_blit",
                PRE_FINAL_CAPTURE_SOURCE,
                (FINAL_WIDTH, FINAL_HEIGHT),
            )
            failures.extend(artifact_failures)

        (
            final_output_artifacts,
            final_output_failures,
            final_output_not_ready,
        ) = validate_final_output(case_dir, fixture, mode, validate_resize)
        failures.extend(final_output_failures)

        fixture_coordination = fixture.get("window_reference_capture")
        if not isinstance(fixture_coordination, dict):
            failures.append("fixture result has no window_reference_capture object")
        elif capture_window_reference:
            if fixture_coordination.get("requested") is not True:
                failures.append("window fixture did not acknowledge drawable capture")
            if fixture_coordination.get("passed") is not True:
                failures.append(
                    "window fixture drawable coordination failed: "
                    f"{fixture_coordination.get('failure')}"
                )
            if fixture_coordination.get("capture_source") != WINDOW_REFERENCE_SOURCE:
                failures.append("window fixture reported a non-CAMetalDrawable capture source")
            if fixture_coordination.get("capture_api") != WINDOW_REFERENCE_API:
                failures.append("window fixture reported a non-CAMetalDrawable capture API")
            if fixture_coordination.get("arm_file") != capture_coordination.get("arm_file"):
                failures.append("window fixture capture arm-file metadata mismatch")
            if fixture_coordination.get("requested_count") != window_capture_count:
                failures.append("window fixture capture-count metadata mismatch")
            waited = fixture_coordination.get("post_draw_frames_waited")
            if not isinstance(waited, int) or isinstance(waited, bool) or waited < window_capture_count + 1:
                failures.append(
                    "window fixture did not remain alive for capture_count + 1 post-draw frames"
                )
            if fixture_coordination.get("marker_created") is not True:
                failures.append("window fixture did not create the capture arm marker")
        elif fixture_coordination.get("requested") is not False:
            failures.append("uncaptured case unexpectedly enabled drawable capture")

        fixture_failures = fixture.get("failures")
        readiness_failures = fixture.get("readiness_failures")
        if not isinstance(fixture_failures, list):
            failures.append("fixture failures field is not an array")
            fixture_failures = []
        if not isinstance(readiness_failures, list):
            failures.append("fixture readiness_failures field is not an array")
            readiness_failures = []
        if fixture_failures:
            failures.extend(f"fixture: {failure}" for failure in fixture_failures)

        fixture_status = fixture.get("status")
        if final_output_not_ready:
            if mode != "offscreen":
                failures.append("only offscreen mode may report final_output_not_ready")
            if fixture_status != "final_output_not_ready":
                failures.append(
                    f"not-ready final_output has inconsistent fixture status: {fixture_status}"
                )
            if fixture.get("passed") is not False:
                failures.append("final_output_not_ready fixture incorrectly reported passed=true")
            if not readiness_failures:
                failures.append("final_output_not_ready fixture has no readiness failure")
            if return_code != FINAL_OUTPUT_NOT_READY_EXIT:
                failures.append(
                    "final_output_not_ready fixture exited with "
                    f"{return_code}, expected {FINAL_OUTPUT_NOT_READY_EXIT}"
                )
        else:
            if readiness_failures:
                failures.extend(
                    f"unexpected readiness failure: {failure}"
                    for failure in readiness_failures
                )
            if fixture_status != "pass" or fixture.get("passed") is not True:
                failures.append(f"fixture reported non-passing status: {fixture_status}")
            if return_code != 0:
                failures.append(f"fixture process exited with {return_code}, expected 0")
    elif not startup_not_ready:
        failures.append("Godot did not emit a GPU_FIXTURE_RESULT record")
        if return_code != 0:
            failures.append(f"Godot exited with {return_code}")

    if capture_window_reference:
        manifest_value = capture_coordination.get("manifest_path")
        arm_value = capture_coordination.get("arm_file")
        if not isinstance(manifest_value, str) or not isinstance(arm_value, str):
            failures.append("runner has incomplete window capture coordination metadata")
        else:
            try:
                window_reference_artifacts = load_window_reference(
                    Path(manifest_value),
                    case_dir / "window_reference.rgba8",
                    window_stable_frame_count,
                    explicit_present_sequence=window_reference_present_sequence,
                    expected_size=(FINAL_WIDTH, FINAL_HEIGHT),
                    expected_arm_file=Path(arm_value),
                )
            except ParityContractError as error:
                failures.append(f"window drawable capture: {error}")

    if failures:
        status = "fail"
        passed = False
    elif startup_not_ready:
        status = "not_ready"
        passed = False
    elif final_output_not_ready:
        status = "final_output_not_ready"
        passed = False
    else:
        status = "pass"
        passed = True
    return {
        "mode": mode,
        "status": status,
        "passed": passed,
        "not_ready": startup_not_ready,
        "final_output_not_ready": final_output_not_ready,
        "failures": failures,
        "command": command,
        "cwd": str(project),
        "output_dir": str(case_dir),
        "process": {
            "pid": process.pid if process is not None else None,
            "exit_code": return_code,
            "timed_out": timed_out,
            "terminated_by_runner": terminated_by_runner,
            "duration_seconds": round(duration, 6),
            "stdout_path": str(stdout_path),
            "stderr_path": str(stderr_path),
            "stdout_tail": tail_bytes(stdout_bytes),
            "stderr_tail": tail_bytes(stderr_bytes),
        },
        "fixture": fixture,
        "artifacts": artifacts,
        "final_output_artifacts": final_output_artifacts,
        "final_artifacts": final_output_artifacts.get("primary", {}),
        "window_reference_capture": capture_coordination,
        "window_reference_artifacts": window_reference_artifacts,
    }


def compare_rgba8(
    reference: dict[str, Any],
    candidate: dict[str, Any],
    channel_tolerance: int,
    max_mean_absolute_error: float,
    min_within_tolerance_pixel_ratio: float,
    artifact_key: str = "artifacts",
    comparison_source: str = "pre_final_blit",
) -> dict[str, Any]:
    ref_artifacts = reference[artifact_key]
    candidate_artifacts = candidate[artifact_key]
    dimensions_match = (
        ref_artifacts.get("width") == candidate_artifacts.get("width")
        and ref_artifacts.get("height") == candidate_artifacts.get("height")
    )
    result: dict[str, Any] = {
        "comparison_source": comparison_source,
        "reference_mode": reference["mode"],
        "candidate_mode": candidate["mode"],
        "dimensions_match": dimensions_match,
        "reference_png_sha256": ref_artifacts.get("png_sha256"),
        "candidate_png_sha256": candidate_artifacts.get("png_sha256"),
        "reference_rgba8_sha256": ref_artifacts.get("rgba8_sha256"),
        "candidate_rgba8_sha256": candidate_artifacts.get("rgba8_sha256"),
        "exact_png": ref_artifacts.get("png_sha256") == candidate_artifacts.get("png_sha256"),
        "exact_pixels": ref_artifacts.get("rgba8_sha256")
        == candidate_artifacts.get("rgba8_sha256"),
        "thresholds": {
            "channel_tolerance": channel_tolerance,
            "max_mean_absolute_error": max_mean_absolute_error,
            "min_within_tolerance_pixel_ratio": min_within_tolerance_pixel_ratio,
        },
    }
    if not dimensions_match:
        result.update({"passed": False, "failure": "image dimensions differ"})
        return result

    reference_bytes = Path(ref_artifacts["rgba8_path"]).read_bytes()
    candidate_bytes = Path(candidate_artifacts["rgba8_path"]).read_bytes()
    if len(reference_bytes) != len(candidate_bytes) or len(reference_bytes) % 4:
        result.update({"passed": False, "failure": "RGBA8 byte counts differ or are invalid"})
        return result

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
            channel_absolute_sums[channel] += difference
            maximum = max(maximum, difference)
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
    tolerance_passed = (
        mean_absolute_error <= max_mean_absolute_error
        and within_tolerance_pixel_ratio >= min_within_tolerance_pixel_ratio
    )
    result.update(
        {
            "passed": tolerance_passed,
            "pixel_count": pixel_count,
            "channel_count": channel_count,
            "differing_channel_count": differing_channels,
            "differing_pixel_count": pixel_count - exact_pixels,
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
    )
    if not tolerance_passed:
        result["failure"] = "pixel comparison exceeded configured tolerance"
    return result


def emit_result(result: dict[str, Any], output_path: Path | None) -> None:
    encoded = json.dumps(result, sort_keys=True, separators=(",", ":"))
    print(encoded)
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(encoded + "\n", encoding="utf-8")


def main() -> int:
    args = parse_args()
    godot = args.godot.resolve()
    project = args.project.resolve()
    configuration_failures: list[str] = []
    if not godot.is_file():
        configuration_failures.append(f"Godot executable does not exist: {godot}")
    elif not os.access(godot, os.X_OK):
        configuration_failures.append(f"Godot path is not executable: {godot}")
    if not (project / "project.godot").is_file():
        configuration_failures.append(f"Godot project does not exist: {project}")
    if configuration_failures:
        result = {
            "schema_version": FIXTURE_SCHEMA_VERSION,
            "tool": "run_gpu_fixture",
            "status": "fail",
            "passed": False,
            "failures": configuration_failures,
            "window_reference": WINDOW_REFERENCE_SOURCE,
            "window_reference_api": WINDOW_REFERENCE_API,
            "offscreen_source": OFFSCREEN_SOURCE,
        }
        emit_result(result, args.json_output)
        return 1

    output_dir = (
        args.output_dir.resolve()
        if args.output_dir is not None
        else Path(tempfile.mkdtemp(prefix="godot-macos-gpu-fixture-")).resolve()
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    requested_mode = "window" if args.mode == "normal" else args.mode
    modes = ["window", "offscreen"] if requested_mode == "both" else [requested_mode]
    capture_window_reference = requested_mode == "both" or args.capture_window_reference
    cases: dict[str, list[dict[str, Any]]] = {}
    for mode in modes:
        cases[mode] = []
        for run_index in range(args.repeat):
            case_dir = output_dir / mode / f"run_{run_index + 1}"
            cases[mode].append(
                run_case(
                    godot,
                    project,
                    mode,
                    case_dir,
                    args.timeout,
                    args.extra_godot_arg,
                    args.validate_resize,
                    capture_window_reference and mode == "window",
                    args.window_capture_count,
                    args.window_stable_frame_count,
                    args.window_reference_present_sequence,
                )
            )
            if cases[mode][-1]["status"] in (
                "not_ready",
                "final_output_not_ready",
            ):
                break

    comparisons: dict[str, Any] = {
        "pre_final_blit": {
            "role": "auxiliary",
            "determinism": {},
            "window_vs_offscreen": None,
        },
        "final_output": {
            "role": (
                "required_window_vs_offscreen"
                if requested_mode == "both"
                else "single_mode_validation"
            ),
            "window_reference": WINDOW_REFERENCE_SOURCE,
            "window_reference_api": WINDOW_REFERENCE_API,
            "offscreen_source": OFFSCREEN_SOURCE,
            "window_capture_requested": capture_window_reference,
            "determinism": {"window": [], "offscreen": []},
            "window_vs_offscreen": None,
        },
    }
    comparison_failures: list[str] = []
    auxiliary_findings: list[str] = []
    for mode, mode_cases in cases.items():
        comparisons["pre_final_blit"]["determinism"][mode] = []
        if not mode_cases or not all(case["passed"] for case in mode_cases):
            continue
        for run_index in range(1, len(mode_cases)):
            comparison = compare_rgba8(
                mode_cases[0],
                mode_cases[run_index],
                0,
                0.0,
                1.0,
                comparison_source="root_viewport_pre_final_blit",
            )
            comparisons["pre_final_blit"]["determinism"][mode].append(comparison)
            if not comparison["exact_pixels"]:
                auxiliary_findings.append(
                    f"auxiliary pre-final-blit {mode} run 1 and run "
                    f"{run_index + 1} are not pixel-exact"
                )

    offscreen_cases = cases.get("offscreen", [])
    if offscreen_cases and all(case["passed"] for case in offscreen_cases):
        for run_index in range(1, len(offscreen_cases)):
            comparison = compare_rgba8(
                offscreen_cases[0],
                offscreen_cases[run_index],
                0,
                0.0,
                1.0,
                artifact_key="final_artifacts",
                comparison_source=OFFSCREEN_SOURCE,
            )
            comparisons["final_output"]["determinism"]["offscreen"].append(comparison)
            if not comparison["exact_pixels"]:
                comparison_failures.append(
                    f"offscreen final output run 1 and run {run_index + 1} "
                    "are not pixel-exact"
                )

    window_cases = cases.get("window", [])
    if (
        capture_window_reference
        and window_cases
        and all(case["passed"] for case in window_cases)
    ):
        for run_index in range(1, len(window_cases)):
            comparison = compare_rgba8(
                window_cases[0],
                window_cases[run_index],
                0,
                0.0,
                1.0,
                artifact_key="window_reference_artifacts",
                comparison_source=WINDOW_REFERENCE_SOURCE,
            )
            comparisons["final_output"]["determinism"]["window"].append(comparison)
            if not comparison["exact_pixels"]:
                comparison_failures.append(
                    f"window drawable reference run 1 and run {run_index + 1} "
                    "are not pixel-exact"
                )

    if (
        requested_mode == "both"
        and cases["window"]
        and cases["offscreen"]
        and cases["window"][0]["passed"]
        and cases["offscreen"][0]["passed"]
    ):
        cross_comparison = compare_rgba8(
            cases["window"][0],
            cases["offscreen"][0],
            args.channel_tolerance,
            args.max_mean_absolute_error,
            args.min_within_tolerance_pixel_ratio,
            comparison_source="root_viewport_pre_final_blit",
        )
        comparisons["pre_final_blit"]["window_vs_offscreen"] = cross_comparison
        if not cross_comparison["passed"]:
            auxiliary_findings.append(
                "auxiliary window/offscreen pre-final-blit images exceeded tolerance"
            )


    if requested_mode == "both" and cases["window"] and cases["offscreen"]:
        window_reference = cases["window"][0]["window_reference_artifacts"]
        offscreen_candidate = cases["offscreen"][0]["final_artifacts"]
        if window_reference and offscreen_candidate:
            final_comparison = compare_final_outputs(
                window_reference,
                offscreen_candidate,
                args.channel_tolerance,
                args.max_mean_absolute_error,
                args.min_within_tolerance_pixel_ratio,
            )
        else:
            final_comparison = {
                "comparison_source": "final_output_pre_present",
                "window_reference": WINDOW_REFERENCE_SOURCE,
                "window_reference_api": WINDOW_REFERENCE_API,
                "offscreen_source": OFFSCREEN_SOURCE,
                "passed": False,
                "source_match": False,
                "metadata_match": False,
                "pixel_comparison_performed": False,
                "failure": "required window or offscreen final-output artifact is unavailable",
            }
        comparisons["final_output"]["window_vs_offscreen"] = final_comparison
        parity_deferred_by_not_ready = any(
            case["status"] in ("not_ready", "final_output_not_ready")
            for case in (cases["window"][0], cases["offscreen"][0])
        )
        if not final_comparison["passed"] and not parity_deferred_by_not_ready:
            comparison_failures.append(
                "CAMetalDrawable/offscreen logical-texture final outputs failed parity"
            )

    flat_cases = [case for mode_cases in cases.values() for case in mode_cases]
    any_failure = any(case["status"] == "fail" for case in flat_cases)
    any_not_ready = any(case["status"] == "not_ready" for case in flat_cases)
    any_final_output_not_ready = any(
        case["status"] == "final_output_not_ready" for case in flat_cases
    )
    if any_failure or comparison_failures:
        status = "fail"
        exit_code = 1
    elif any_final_output_not_ready:
        status = "final_output_not_ready"
        exit_code = FINAL_OUTPUT_NOT_READY_EXIT
    elif any_not_ready:
        status = "not_ready"
        exit_code = FINAL_OUTPUT_NOT_READY_EXIT
    else:
        status = "pass"
        exit_code = 0
    result = {
        "schema_version": FIXTURE_SCHEMA_VERSION,
        "tool": "run_gpu_fixture",
        "status": status,
        "passed": status == "pass",
        "offscreen_ready": (
            all(case["passed"] for case in cases.get("offscreen", []))
            if "offscreen" in cases
            else None
        ),
        "requested_mode": requested_mode,
        "repeat": args.repeat,
        "validate_resize": args.validate_resize,
        "window_reference": WINDOW_REFERENCE_SOURCE,
        "window_reference_api": WINDOW_REFERENCE_API,
        "offscreen_source": OFFSCREEN_SOURCE,
        "window_capture_requested": capture_window_reference,
        "window_capture_count": args.window_capture_count,
        "window_stable_frame_count": args.window_stable_frame_count,
        "window_reference_present_sequence": args.window_reference_present_sequence,
        "godot": str(godot),
        "project": str(project),
        "output_dir": str(output_dir),
        "failures": comparison_failures,
        "auxiliary_findings": auxiliary_findings,
        "cases": cases,
        "comparisons": comparisons,
    }
    emit_result(result, args.json_output)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
