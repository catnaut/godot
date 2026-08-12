#!/usr/bin/env python3

"""Build and run the no-window negative and normal-window positive controls."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from process_utils import run_process

SCRIPT_DIR = Path(__file__).resolve().parent


def positive_seconds(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return seconds


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--godot", type=Path, required=True)
    parser.add_argument("--build-dir", type=Path)
    parser.add_argument("--json-output", type=Path)
    parser.add_argument(
        "--build-timeout",
        type=positive_seconds,
        default=60.0,
        help="Hard timeout for the native probe build (default: 60 seconds).",
    )
    parser.add_argument(
        "--control-timeout",
        type=positive_seconds,
        default=15.0,
        help="Outer hard timeout for each control runner (default: 15 seconds).",
    )
    return parser.parse_args()


def run_case(arguments: list[str], timeout: float) -> dict[str, Any]:
    process = run_process(arguments, timeout)
    if process.timed_out:
        return {
            "passed": False,
            "failures": [f"control runner timed out after {timeout:g} seconds"],
            "stdout": process.stdout,
            "stderr": process.stderr,
            "return_code": process.returncode,
            "timed_out": True,
        }
    try:
        decoded = json.loads(process.stdout.strip().splitlines()[-1])
        if not isinstance(decoded, dict):
            raise ValueError("last output line is not a JSON object")
        result: dict[str, Any] = decoded
    except (IndexError, json.JSONDecodeError, ValueError) as error:
        return {
            "passed": False,
            "failures": [f"control runner did not return JSON: {error}"],
            "stdout": process.stdout,
            "stderr": process.stderr,
            "return_code": process.returncode,
            "timed_out": False,
        }
    result["runner_return_code"] = process.returncode
    result["runner_timed_out"] = False
    if process.returncode != 0:
        result["passed"] = False
        failures = result.setdefault("failures", [])
        if isinstance(failures, list):
            failures.append(f"control runner exited with {process.returncode}")
    if process.stderr:
        result["runner_stderr"] = process.stderr
    return result


def main() -> int:
    args = parse_args()
    if not args.godot.is_file():
        print(json.dumps({"passed": False, "failures": [f"Godot binary not found: {args.godot}"]}))
        return 1

    environment = os.environ.copy()
    temporary_build: tempfile.TemporaryDirectory[str] | None = None
    if args.build_dir is None:
        temporary_build = tempfile.TemporaryDirectory(prefix="godot-window-probe-build-")
        build_dir = Path(temporary_build.name)
    else:
        build_dir = args.build_dir.resolve()
    environment["GODOT_WINDOW_PROBE_BUILD_DIR"] = str(build_dir)
    build = run_process(
        [str(SCRIPT_DIR / "build_window_probe.sh")],
        args.build_timeout,
        environment=environment,
    )
    if build.returncode != 0 or build.timed_out:
        result = {
            "schema_version": 1,
            "tool": "run_window_probe_controls",
            "passed": False,
            "failures": [
                (
                    f"probe build timed out after {args.build_timeout:g} seconds"
                    if build.timed_out
                    else "probe build failed"
                )
            ],
            "build_stdout": build.stdout,
            "build_stderr": build.stderr,
            "build_timed_out": build.timed_out,
        }
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        if temporary_build is not None:
            temporary_build.cleanup()
        return 1

    runner = str(SCRIPT_DIR / "run_window_probe.py")
    dylib = str(build_dir / "libgodot_nswindow_probe.dylib")
    cg_probe = str(build_dir / "cg_window_probe")
    common = [sys.executable, runner, "--dylib", dylib, "--cg-probe", cg_probe]
    fixture = SCRIPT_DIR / "fixtures" / "window_control"

    cases = {
        "version_negative": run_case(
            common
            + [
                "--timeout",
                "0.75",
                "--initializer-expectation",
                "zero",
                "--window-expectation",
                "none",
                "--",
                str(args.godot.resolve()),
                "--version",
            ],
            args.control_timeout,
        ),
        "help_negative": run_case(
            common
            + [
                "--timeout",
                "1.25",
                "--initializer-expectation",
                "zero",
                "--window-expectation",
                "none",
                "--",
                str(args.godot.resolve()),
                "--help",
            ],
            args.control_timeout,
        ),
        "window_positive": run_case(
            common
            + [
                "--timeout",
                "8",
                "--initializer-expectation",
                "nonzero",
                "--window-expectation",
                "onscreen",
                "--cwd",
                str(fixture),
                "--",
                str(args.godot.resolve()),
            ],
            args.control_timeout,
        ),
        "abort_positive": run_case(
            common
            + [
                "--timeout",
                "3",
                "--guard-mode",
                "abort",
                "--expect-exit",
                "86",
                "--initializer-expectation",
                "nonzero",
                "--window-expectation",
                "ignore",
                "--cwd",
                str(fixture),
                "--",
                str(args.godot.resolve()),
            ],
            args.control_timeout,
        ),
    }
    failures = [name for name, result in cases.items() if not result.get("passed", False)]
    result = {
        "schema_version": 1,
        "tool": "run_window_probe_controls",
        "passed": not failures,
        "failed_cases": failures,
        "build_dir": str(build_dir),
        "godot": str(args.godot.resolve()),
        "build_timeout_seconds": args.build_timeout,
        "control_timeout_seconds": args.control_timeout,
        "cases": cases,
    }
    encoded = json.dumps(result, sort_keys=True, separators=(",", ":"))
    print(encoded)
    if args.json_output is not None:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(encoded + "\n", encoding="utf-8")
    if temporary_build is not None:
        temporary_build.cleanup()
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
