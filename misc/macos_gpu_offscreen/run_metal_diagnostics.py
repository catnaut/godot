#!/usr/bin/env python3

"""Run negative and positive controls for Metal runtime diagnostics."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


SCHEMA = "godot_metal_runtime_diagnostics_v1"
ENVIRONMENT_VARIABLE = "GODOT_MTL_DIAGNOSTICS"


def run_command(
    godot: Path,
    arguments: list[str],
    timeout: float,
    diagnostics_enabled: bool,
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, Any]]]:
    environment = os.environ.copy()
    if diagnostics_enabled:
        environment[ENVIRONMENT_VARIABLE] = "1"
    else:
        environment.pop(ENVIRONMENT_VARIABLE, None)

    completed = subprocess.run(
        [str(godot), *arguments],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=False,
    )

    reports: list[dict[str, Any]] = []
    for output in (completed.stdout, completed.stderr):
        for line in output.splitlines():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict) and value.get("schema") == SCHEMA:
                reports.append(value)
    return completed, reports


def require_success(name: str, completed: subprocess.CompletedProcess[str]) -> None:
    if completed.returncode != 0:
        raise RuntimeError(
            f"{name} exited with {completed.returncode}\n"
            f"stdout:\n{completed.stdout}\n"
            f"stderr:\n{completed.stderr}"
        )


def require_one_report(name: str, reports: list[dict[str, Any]]) -> dict[str, Any]:
    if len(reports) != 1:
        raise RuntimeError(f"{name} produced {len(reports)} diagnostic reports instead of one")
    return reports[0]


def require_zero_report(name: str, report: dict[str, Any]) -> None:
    if report.get("context_status") != "not_initialized":
        raise RuntimeError(f"{name} unexpectedly initialized Metal: {report}")
    nonzero = {
        key: value
        for key, value in report.items()
        if key
        not in {
            "schema",
            "context_status",
            "gpu_offscreen_mode",
            "process_activation_policy",
            "process_qos_class",
        }
        and value != 0
    }
    if nonzero:
        raise RuntimeError(f"{name} has nonzero diagnostic counters: {nonzero}")


def require_positive_report(report: dict[str, Any]) -> None:
    if report.get("context_status") != "initialized":
        raise RuntimeError(f"windowed Metal control has an unexpected context status: {report}")
    if report.get("metal_context_initialize_failures") != 0:
        raise RuntimeError(f"windowed Metal control reported initialization failures: {report}")

    required_positive = (
        "metal_context_initialize_calls",
        "metal_context_initialize_successes",
        "rendering_context_window_create_calls",
        "metal_surface_create_calls",
        "metal_layer_backed_surface_create_calls",
        "metal_surface_layer_create_calls",
        "metal_swap_chain_create_calls",
        "metal_swap_chain_acquire_framebuffer_calls",
        "metal_layer_next_drawable_calls",
        "metal_layer_next_drawable_successes",
        "metal_present_requests_enqueued",
        "metal_present_api_calls",
        "metal_drawable_presented_callbacks",
        "metal_command_queue_execute_calls_total",
        "metal_command_queue_execute_and_present_calls",
        "metal_command_queue_execute_and_present_swap_chain_arguments",
    )
    missing = {key: report.get(key) for key in required_positive if report.get(key, 0) <= 0}
    if missing:
        raise RuntimeError(f"windowed Metal control did not exercise required paths: {missing}")

    direct_calls = report.get("metal_command_buffer_present_drawable_calls", 0)
    completion_calls = report.get("metal_drawable_present_calls", 0)
    if direct_calls + completion_calls <= 0:
        raise RuntimeError("windowed Metal control exercised neither present API path")


def require_offscreen_report(report: dict[str, Any]) -> None:
    if report.get("context_status") != "initialized":
        raise RuntimeError(f"offscreen Metal control has an unexpected context status: {report}")
    if report.get("metal_context_initialize_failures") != 0:
        raise RuntimeError(f"offscreen Metal control reported initialization failures: {report}")
    if report.get("metal_command_queue_execute_calls_total", 0) <= 0:
        raise RuntimeError(f"offscreen Metal control did not submit GPU work: {report}")

    presentation_counters = (
        "rendering_context_window_create_calls",
        "metal_surface_create_calls",
        "metal_layer_backed_surface_create_calls",
        "metal_surface_layer_create_calls",
        "metal_legacy_offscreen_surface_create_calls",
        "metal_swap_chain_create_calls",
        "metal_swap_chain_acquire_framebuffer_calls",
        "metal_layer_next_drawable_calls",
        "metal_layer_next_drawable_successes",
        "metal_surface_present_calls",
        "metal_surface_next_drawable_calls",
        "metal_surface_next_drawable_successes",
        "metal_present_requests_enqueued",
        "metal_present_api_calls",
        "metal_command_buffer_present_drawable_calls",
        "metal_drawable_present_calls",
        "metal_drawable_presented_callbacks",
        "metal_command_queue_execute_and_present_calls",
        "metal_command_queue_execute_and_present_swap_chain_arguments",
    )
    nonzero = {
        key: report.get(key)
        for key in presentation_counters
        if report.get(key, 0) != 0
    }
    if nonzero:
        raise RuntimeError(f"offscreen Metal control entered presentation paths: {nonzero}")


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--godot", required=True, type=Path)
    parser.add_argument(
        "--project",
        type=Path,
        default=Path(__file__).resolve().parent / "fixtures" / "window_control",
    )
    parser.add_argument("--timeout", type=float, default=15.0)
    return parser.parse_args()


def main() -> int:
    arguments = parse_arguments()
    godot = arguments.godot.resolve()
    project = arguments.project.resolve()
    if not godot.is_file():
        raise RuntimeError(f"Godot executable does not exist: {godot}")
    if not (project / "project.godot").is_file():
        raise RuntimeError(f"Godot control project does not exist: {project}")

    silent, silent_reports = run_command(godot, ["--version"], arguments.timeout, False)
    require_success("default-silent --version", silent)
    if silent_reports:
        raise RuntimeError("diagnostics emitted without explicit environment opt-in")

    negative_reports: dict[str, dict[str, Any]] = {}
    for option in ("--version", "--help"):
        completed, reports = run_command(godot, [option], arguments.timeout, True)
        require_success(option, completed)
        report = require_one_report(option, reports)
        require_zero_report(option, report)
        negative_reports[option] = report

    # Export templates can intentionally reject --path and prefer a project
    # beside the executable. Use an isolated copy so both templates and editor
    # binaries run the exact same checked-in positive-control project.
    with tempfile.TemporaryDirectory(prefix="godot-metal-diagnostics-") as temporary_directory:
        control_directory = Path(temporary_directory) / "window_control"
        shutil.copytree(project, control_directory)
        control_godot = control_directory / godot.name
        shutil.copy2(godot, control_godot)
        positive, reports = run_command(
            control_godot,
            ["--rendering-method", "forward_plus", "--rendering-driver", "metal"],
            arguments.timeout,
            True,
        )
        offscreen, offscreen_reports = run_command(
            control_godot,
            [
                "--gpu-offscreen",
                "--rendering-method",
                "forward_plus",
                "--rendering-driver",
                "metal",
            ],
            arguments.timeout,
            True,
        )
    require_success("windowed Metal control", positive)
    positive_report = require_one_report("windowed Metal control", reports)
    require_positive_report(positive_report)
    require_success("offscreen Metal control", offscreen)
    offscreen_report = require_one_report("offscreen Metal control", offscreen_reports)
    require_offscreen_report(offscreen_report)

    print(
        json.dumps(
            {
                "schema": "godot_metal_runtime_diagnostics_controls_v1",
                "ok": True,
                "negative_context_status": {
                    name: report["context_status"] for name, report in negative_reports.items()
                },
                "offscreen": offscreen_report,
                "positive": positive_report,
            },
            separators=(",", ":"),
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
