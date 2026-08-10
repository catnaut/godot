#!/usr/bin/env python3

"""Exercise macOS GPU offscreen runtime defaults against a built Godot binary."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional


WORKER_COUNT_PATTERN = re.compile(r"WorkerThreadPool: (\d+) threads")
PROFILE_PATTERN = re.compile(r"GPU_OFFSCREEN_RUNTIME_DEFAULTS=(\{[^\r\n]+\})")
TERMINATION_GRACE_SECONDS = 2.0


def positive_seconds(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return seconds


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--godot", type=Path, required=True)
    parser.add_argument("--json-output", type=Path)
    parser.add_argument(
        "--timeout",
        type=positive_seconds,
        default=30.0,
        help="Hard timeout in seconds for each Godot process (default: 30).",
    )
    parser.add_argument(
        "--include-window-control",
        action="store_true",
        help="Also create a normal macOS window and verify its unlimited default.",
    )
    return parser.parse_args()


def signal_process_group(process: subprocess.Popen[str], signal_number: int) -> None:
    try:
        os.killpg(process.pid, signal_number)
    except ProcessLookupError:
        pass


def timeout_output(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value


def run_process(command: list[str], timeout: float) -> dict[str, Any]:
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    stdout = ""
    stderr = ""
    timed_out = False
    try:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            signal_process_group(process, signal.SIGTERM)
            try:
                stdout, stderr = process.communicate(
                    timeout=TERMINATION_GRACE_SECONDS
                )
            except subprocess.TimeoutExpired:
                signal_process_group(process, signal.SIGKILL)
                try:
                    stdout, stderr = process.communicate(
                        timeout=TERMINATION_GRACE_SECONDS
                    )
                except subprocess.TimeoutExpired as error:
                    # A descendant would have to escape the process group and keep a
                    # pipe open to reach this path. Do not let that defeat the hard
                    # timeout or leave the direct child unreaped.
                    stdout = timeout_output(error.stdout)
                    stderr = timeout_output(error.stderr)
                    if process.stdout is not None:
                        process.stdout.close()
                    if process.stderr is not None:
                        process.stderr.close()
                    process.wait(timeout=TERMINATION_GRACE_SECONDS)
    finally:
        if process.poll() is None:
            signal_process_group(process, signal.SIGKILL)
            process.wait(timeout=TERMINATION_GRACE_SECONDS)
    return {
        "return_code": process.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": timed_out,
    }


def write_project(
    path: Path,
    worker_threads: Optional[int],
    max_fps: Optional[int],
) -> None:
    worker_setting = ""
    if worker_threads is not None:
        worker_setting = (
            "\n[threading]\n\n"
            f"worker_pool/max_threads={worker_threads}\n"
        )
    max_fps_setting = ""
    if max_fps is not None:
        max_fps_setting = f"run/max_fps={max_fps}\n"
    (path / "project.godot").write_text(
        "; Engine configuration file.\n\n"
        "config_version=5\n\n"
        "[application]\n\n"
        'config/name="macOS GPU Offscreen Runtime Defaults Test"\n'
        'run/main_scene="res://main.tscn"\n'
        + max_fps_setting
        + "\n[display]\n\n"
        "window/size/viewport_width=64\n"
        "window/size/viewport_height=64\n\n"
        "[rendering]\n\n"
        'renderer/rendering_method="forward_plus"\n'
        'rendering_device/driver="metal"\n'
        + worker_setting,
        encoding="utf-8",
    )
    (path / "main.tscn").write_text(
        "[gd_scene load_steps=2 format=3]\n\n"
        '[ext_resource path="res://probe.gd" type="Script" id="1"]\n\n'
        '[node name="RuntimeDefaultsProbe" type="Node"]\n'
        'script = ExtResource("1")\n',
        encoding="utf-8",
    )
    (path / "probe.gd").write_text(
        "extends Node\n\n"
        "func _ready() -> void:\n"
        '\tprint("GPU_OFFSCREEN_RUNTIME_DEFAULTS=" + JSON.stringify({'
        '"display_server": DisplayServer.get_name(), '
        '"max_fps": Engine.max_fps}))\n'
        "\tget_tree().quit()\n",
        encoding="utf-8",
    )


def run_case(
    godot: Path,
    root: Path,
    name: str,
    worker_threads: Optional[int],
    project_max_fps: Optional[int],
    cli_max_fps: Optional[int],
    expected_worker_threads: Optional[int],
    expected_max_fps: int,
    timeout: float,
    entrypoint: str = "gpu-offscreen",
) -> dict[str, Any]:
    project = root / name
    project.mkdir()
    write_project(project, worker_threads, project_max_fps)
    command = [str(godot), "--verbose"]
    if entrypoint == "gpu-offscreen":
        command.append("--gpu-offscreen")
        expected_display_server = "macos-offscreen"
    elif entrypoint == "display-driver":
        command.extend(["--display-driver", "macos-offscreen"])
        expected_display_server = "macos-offscreen"
    elif entrypoint == "window":
        command.extend(["--display-driver", "macos"])
        expected_display_server = "macOS"
    else:
        raise ValueError(f"unknown entrypoint: {entrypoint}")
    if cli_max_fps is not None:
        command.extend(["--max-fps", str(cli_max_fps)])
    command.extend(["--path", str(project)])
    process = run_process(command, timeout)
    output = process["stdout"] + process["stderr"]
    match = WORKER_COUNT_PATTERN.search(output)
    actual_worker_threads = int(match.group(1)) if match is not None else None
    profile_match = PROFILE_PATTERN.search(output)
    profile = json.loads(profile_match.group(1)) if profile_match is not None else {}
    actual_max_fps = profile.get("max_fps")
    actual_display_server = profile.get("display_server")
    failures = []
    if process["timed_out"]:
        failures.append(f"Godot timed out after {timeout:g} seconds")
    if process["return_code"] != 0:
        failures.append(f"Godot exited with {process['return_code']}")
    if profile_match is None:
        failures.append("probe scene did not run")
    if (
        expected_worker_threads is not None
        and actual_worker_threads != expected_worker_threads
    ):
        failures.append(
            f"expected {expected_worker_threads} worker threads, got {actual_worker_threads}"
        )
    if actual_max_fps != expected_max_fps:
        failures.append(f"expected max FPS {expected_max_fps}, got {actual_max_fps}")
    if actual_display_server != expected_display_server:
        failures.append(
            f"expected display server {expected_display_server}, got {actual_display_server}"
        )
    return {
        "passed": not failures,
        "failures": failures,
        "return_code": process["return_code"],
        "timed_out": process["timed_out"],
        "timeout_seconds": timeout,
        "entrypoint": entrypoint,
        "expected_worker_threads": expected_worker_threads,
        "actual_worker_threads": actual_worker_threads,
        "project_max_fps": project_max_fps,
        "cli_max_fps": cli_max_fps,
        "expected_max_fps": expected_max_fps,
        "actual_max_fps": actual_max_fps,
        "expected_display_server": expected_display_server,
        "actual_display_server": actual_display_server,
    }


def main() -> int:
    args = parse_args()
    godot = args.godot.resolve()
    if not godot.is_file():
        print(json.dumps({"passed": False, "failures": [f"Godot binary not found: {godot}"]}))
        return 1

    with tempfile.TemporaryDirectory(prefix="godot-offscreen-runtime-defaults-") as temporary:
        root = Path(temporary)
        cases = {
            "automatic_defaults": run_case(
                godot,
                root,
                "automatic_defaults",
                None,
                None,
                None,
                2,
                240,
                args.timeout,
            ),
            "explicit_workers": run_case(
                godot,
                root,
                "explicit_workers",
                4,
                None,
                None,
                4,
                240,
                args.timeout,
            ),
            "project_fps": run_case(
                godot,
                root,
                "project_fps",
                None,
                144,
                None,
                2,
                144,
                args.timeout,
            ),
            "explicit_project_zero": run_case(
                godot,
                root,
                "explicit_project_zero",
                None,
                0,
                None,
                2,
                240,
                args.timeout,
            ),
            "cli_fps_overrides_project": run_case(
                godot,
                root,
                "cli_fps_overrides_project",
                None,
                144,
                137,
                2,
                137,
                args.timeout,
            ),
            "cli_unlimited": run_case(
                godot,
                root,
                "cli_unlimited",
                None,
                None,
                0,
                2,
                0,
                args.timeout,
            ),
            "display_driver_automatic_defaults": run_case(
                godot,
                root,
                "display_driver_automatic_defaults",
                None,
                None,
                None,
                2,
                240,
                args.timeout,
                "display-driver",
            ),
            "display_driver_cli_unlimited": run_case(
                godot,
                root,
                "display_driver_cli_unlimited",
                None,
                None,
                0,
                2,
                0,
                args.timeout,
                "display-driver",
            ),
        }
        if args.include_window_control:
            cases["window_defaults"] = run_case(
                godot,
                root,
                "window_defaults",
                None,
                None,
                None,
                None,
                0,
                args.timeout,
                "window",
            )

    failed_cases = [name for name, case in cases.items() if not case["passed"]]
    result = {
        "schema_version": 1,
        "tool": "test_runtime_defaults",
        "passed": not failed_cases,
        "failed_cases": failed_cases,
        "godot": str(godot),
        "cases": cases,
    }
    encoded = json.dumps(result, sort_keys=True, separators=(",", ":"))
    print(encoded)
    if args.json_output is not None:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(encoded + "\n", encoding="utf-8")
    return 0 if not failed_cases else 1


if __name__ == "__main__":
    sys.exit(main())
