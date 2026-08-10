#!/usr/bin/env python3

"""Exercise macOS GPU offscreen runtime defaults against a built Godot binary."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional


WORKER_COUNT_PATTERN = re.compile(r"WorkerThreadPool: (\d+) threads")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--godot", type=Path, required=True)
    parser.add_argument("--json-output", type=Path)
    return parser.parse_args()


def write_project(path: Path, worker_threads: Optional[int]) -> None:
    worker_setting = ""
    if worker_threads is not None:
        worker_setting = (
            "\n[threading]\n\n"
            f"worker_pool/max_threads={worker_threads}\n"
        )
    (path / "project.godot").write_text(
        "; Engine configuration file.\n\n"
        "config_version=5\n\n"
        "[application]\n\n"
        'config/name="macOS GPU Offscreen Runtime Defaults Test"\n'
        'run/main_scene="res://main.tscn"\n\n'
        "[display]\n\n"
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
        '\tprint("GPU_OFFSCREEN_RUNTIME_DEFAULTS_READY")\n'
        "\tget_tree().quit()\n",
        encoding="utf-8",
    )


def run_case(
    godot: Path,
    root: Path,
    name: str,
    worker_threads: Optional[int],
    expected: int,
) -> dict[str, Any]:
    project = root / name
    project.mkdir()
    write_project(project, worker_threads)
    process = subprocess.run(
        [str(godot), "--verbose", "--gpu-offscreen", "--path", str(project)],
        capture_output=True,
        text=True,
        check=False,
    )
    output = process.stdout + process.stderr
    match = WORKER_COUNT_PATTERN.search(output)
    actual = int(match.group(1)) if match is not None else None
    failures = []
    if process.returncode != 0:
        failures.append(f"Godot exited with {process.returncode}")
    if "GPU_OFFSCREEN_RUNTIME_DEFAULTS_READY" not in output:
        failures.append("probe scene did not run")
    if actual != expected:
        failures.append(f"expected {expected} worker threads, got {actual}")
    return {
        "passed": not failures,
        "failures": failures,
        "return_code": process.returncode,
        "expected_worker_threads": expected,
        "actual_worker_threads": actual,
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
            "automatic_workers": run_case(godot, root, "automatic_workers", None, 2),
            "explicit_workers": run_case(godot, root, "explicit_workers", 4, 4),
        }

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
