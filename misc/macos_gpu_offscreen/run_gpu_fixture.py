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


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_PROJECT = SCRIPT_DIR / "fixtures" / "gpu_validation"
FIXTURE_RESULT_PREFIX = "GPU_FIXTURE_RESULT="
OUTPUT_TAIL_BYTES = 12_000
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
        "--repeat",
        type=int,
        default=1,
        help="Runs per requested mode. Runs after the first must have identical RGBA8 pixels.",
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


def validate_artifacts(case_dir: Path, fixture: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    failures: list[str] = []
    image = fixture.get("image")
    if not isinstance(image, dict):
        return {}, ["fixture result has no image object"]
    width = image.get("width")
    height = image.get("height")
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        failures.append(f"fixture returned an invalid image size: {width}x{height}")
        width = 0
        height = 0

    png_path = Path(str(image.get("png_path", case_dir / "frame.png")))
    rgba_path = Path(str(image.get("rgba8_path", case_dir / "frame.rgba8")))
    artifacts: dict[str, Any] = {
        "width": width,
        "height": height,
        "png_path": str(png_path),
        "rgba8_path": str(rgba_path),
    }
    if not png_path.is_file():
        failures.append(f"PNG artifact does not exist: {png_path}")
    else:
        artifacts["png_byte_count"] = png_path.stat().st_size
        artifacts["png_sha256"] = sha256_file(png_path)
    if not rgba_path.is_file():
        failures.append(f"RGBA8 artifact does not exist: {rgba_path}")
    else:
        expected_size = width * height * 4
        actual_size = rgba_path.stat().st_size
        artifacts["rgba8_byte_count"] = actual_size
        artifacts["rgba8_sha256"] = sha256_file(rgba_path)
        if actual_size != expected_size:
            failures.append(
                f"RGBA8 artifact size mismatch: expected {expected_size}, got {actual_size}"
            )
        fixture_hash = image.get("raw_sha256")
        if fixture_hash and fixture_hash != artifacts["rgba8_sha256"]:
            failures.append(
                "fixture and runner disagree on RGBA8 SHA-256: "
                f"{fixture_hash} != {artifacts['rgba8_sha256']}"
            )
    return artifacts, failures


def build_command(
    godot: Path,
    project: Path,
    mode: str,
    case_dir: Path,
    extra_arguments: list[str],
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
    return command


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
) -> dict[str, Any]:
    case_dir.mkdir(parents=True, exist_ok=True)
    command = build_command(godot, project, mode, case_dir, extra_arguments)
    stdout_path = case_dir / "godot.stdout"
    stderr_path = case_dir / "godot.stderr"
    process: subprocess.Popen[Any] | None = None
    timed_out = False
    terminated_by_runner = False
    launch_error = ""
    started = time.monotonic()
    try:
        with stdout_path.open("wb") as stdout_file, stderr_path.open("wb") as stderr_file:
            process = subprocess.Popen(
                command,
                cwd=project,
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
    not_ready = classify_not_ready(mode, return_code, combined_output)
    artifacts: dict[str, Any] = {}
    if fixture is not None:
        artifacts, artifact_failures = validate_artifacts(case_dir, fixture)
        failures.extend(artifact_failures)
        if not fixture.get("passed", False):
            failures.append("fixture reported failure")
        if return_code != 0:
            failures.append(f"fixture process exited with {return_code}, expected 0")
    elif not not_ready:
        failures.append("Godot did not emit a GPU_FIXTURE_RESULT record")
        if return_code != 0:
            failures.append(f"Godot exited with {return_code}")

    if not_ready:
        status = "not_ready"
        passed = False
    elif failures:
        status = "fail"
        passed = False
    else:
        status = "pass"
        passed = True
    return {
        "mode": mode,
        "status": status,
        "passed": passed,
        "not_ready": not_ready,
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
    }


def compare_rgba8(
    reference: dict[str, Any],
    candidate: dict[str, Any],
    channel_tolerance: int,
    max_mean_absolute_error: float,
    min_within_tolerance_pixel_ratio: float,
) -> dict[str, Any]:
    ref_artifacts = reference["artifacts"]
    candidate_artifacts = candidate["artifacts"]
    dimensions_match = (
        ref_artifacts.get("width") == candidate_artifacts.get("width")
        and ref_artifacts.get("height") == candidate_artifacts.get("height")
    )
    result: dict[str, Any] = {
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
            "schema_version": 1,
            "tool": "run_gpu_fixture",
            "status": "fail",
            "passed": False,
            "failures": configuration_failures,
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
                )
            )
            if cases[mode][-1]["status"] == "not_ready":
                break

    comparisons: dict[str, Any] = {"determinism": {}, "window_vs_offscreen": None}
    comparison_failures: list[str] = []
    for mode, mode_cases in cases.items():
        comparisons["determinism"][mode] = []
        if not mode_cases or not all(case["passed"] for case in mode_cases):
            continue
        for run_index in range(1, len(mode_cases)):
            comparison = compare_rgba8(
                mode_cases[0],
                mode_cases[run_index],
                0,
                0.0,
                1.0,
            )
            comparisons["determinism"][mode].append(comparison)
            if not comparison["exact_pixels"]:
                comparison_failures.append(
                    f"{mode} run 1 and run {run_index + 1} are not pixel-exact"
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
        )
        comparisons["window_vs_offscreen"] = cross_comparison
        if not cross_comparison["passed"]:
            comparison_failures.append("window and offscreen images exceeded tolerance")

    flat_cases = [case for mode_cases in cases.values() for case in mode_cases]
    any_failure = any(case["status"] == "fail" for case in flat_cases)
    any_not_ready = any(case["status"] == "not_ready" for case in flat_cases)
    if any_failure or comparison_failures:
        status = "fail"
        exit_code = 1
    elif any_not_ready:
        status = "not_ready"
        exit_code = 2
    else:
        status = "pass"
        exit_code = 0
    result = {
        "schema_version": 1,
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
        "godot": str(godot),
        "project": str(project),
        "output_dir": str(output_dir),
        "failures": comparison_failures,
        "cases": cases,
        "comparisons": comparisons,
    }
    emit_result(result, args.json_output)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
