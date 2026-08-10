#!/usr/bin/env python3

"""Stress strict macOS GPU offscreen rendering in concurrent processes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from run_gpu_fixture import (
    FINAL_HEIGHT,
    FINAL_WIDTH,
    FIXTURE_SCHEMA_VERSION,
    PRE_FINAL_CAPTURE_SOURCE,
    build_command,
    parse_fixture_result,
    tail_bytes,
    validate_capture_artifacts,
    validate_final_output,
)


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_PROJECT = SCRIPT_DIR / "fixtures" / "gpu_validation"
DIAGNOSTIC_SCHEMA = "godot_metal_runtime_diagnostics_v1"
RESULT_SCHEMA = "godot_macos_gpu_offscreen_concurrency_v1"
METAL_PIPELINE_CACHE_STATUS = "disabled_in_current_metal_backend"
ABORT_EXIT_CODE = 86
NS_APPLICATION_ACTIVATION_POLICY_PROHIBITED = 2
PROBE_EXIT_GRACE_SECONDS = 3.0
PROCESS_TERM_GRACE_SECONDS = 2.0
MONITOR_INTERVAL_SECONDS = 0.02

PRESENTATION_COUNTERS = (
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

LOG_FAILURE_PATTERNS = (
    re.compile(r"^(?:ERROR|WARNING|SCRIPT ERROR|USER ERROR):", re.IGNORECASE),
    re.compile(r"\b(?:RID|ObjectDB|resource)[^\n]{0,120}\bleak(?:ed|s)?\b", re.IGNORECASE),
    re.compile(r"\b(?:segmentation fault|abort trap|uncaught exception|fatal error)\b", re.IGNORECASE),
)
CACHE_ERROR_PATTERN = re.compile(
    r"(?:cache[^\n]{0,100}(?:corrupt|invalid|error|fail|unable)|"
    r"(?:corrupt|invalid|error|fail|unable)[^\n]{0,100}cache)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ProjectSpec:
    path: Path
    cache_name: str
    user_cache_path: Path
    role: str
    slot: int | None


@dataclass
class RunningCase:
    case_id: str
    cache_mode: str
    round_index: int
    process_index: int
    project: ProjectSpec
    case_dir: Path
    command: list[str]
    process: subprocess.Popen[Any] | None
    cg_process: subprocess.Popen[Any] | None
    started_at: float
    launch_error: str = ""
    timed_out: bool = False
    terminated_by_runner: bool = False
    probe_triggered_cleanup: bool = False
    residual_process_group: bool = False
    cg_residual_process_group: bool = False


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run strict macOS GPU offscreen fixtures concurrently against shared "
            "and isolated shader/pipeline caches."
        )
    )
    parser.add_argument("--godot", required=True, type=Path)
    parser.add_argument("--project", type=Path, default=DEFAULT_PROJECT)
    parser.add_argument("--probe-build-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--processes", type=int, default=4)
    parser.add_argument("--shared-rounds", type=int, default=3)
    parser.add_argument("--isolated-rounds", type=int, default=1)
    parser.add_argument("--eight-process-rounds", type=int, default=1)
    parser.add_argument("--eight-process-count", type=int, default=8)
    parser.add_argument(
        "--require-pipeline-cache",
        action="store_true",
        help=(
            "Fail when no persistent pipeline cache is emitted. The current Metal "
            "backend intentionally disables this cache, so this is a future-backend gate."
        ),
    )
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--poll-interval-ms", type=int, default=10)
    parser.add_argument(
        "--validate-resize",
        action="store_true",
        help="Also run the fixture's resize lifecycle checks in every process.",
    )
    parser.add_argument(
        "--extra-godot-arg",
        action="append",
        default=[],
        help="Additional engine argument inserted before the fixture user arguments.",
    )
    parser.add_argument(
        "--run-id",
        help="Stable identifier used in cache directory names; defaults to time and PID.",
    )
    args = parser.parse_args()
    if args.processes < 4:
        parser.error("--processes must be at least 4")
    if args.shared_rounds < 1:
        parser.error("--shared-rounds must be at least 1")
    if args.isolated_rounds < 0:
        parser.error("--isolated-rounds cannot be negative")
    if args.eight_process_rounds < 0:
        parser.error("--eight-process-rounds cannot be negative")
    if args.eight_process_count < args.processes:
        parser.error("--eight-process-count cannot be smaller than --processes")
    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero")
    if args.poll_interval_ms <= 0 or args.poll_interval_ms > int(args.timeout * 1000):
        parser.error("--poll-interval-ms must fit within --timeout")
    return args


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _replace_section_values(
    text: str, section: str, values: dict[str, str]
) -> str:
    lines = text.splitlines()
    header = f"[{section}]"
    try:
        start = lines.index(header)
    except ValueError as error:
        raise RuntimeError(f"project.godot has no {header} section") from error
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("[") and lines[index].endswith("]"):
            end = index
            break

    remaining = dict(values)
    for index in range(start + 1, end):
        key, separator, _value = lines[index].partition("=")
        if separator and key in remaining:
            lines[index] = f"{key}={remaining.pop(key)}"

    additions = [f"{key}={value}" for key, value in remaining.items()]
    if additions:
        insertion = end
        while insertion > start + 1 and not lines[insertion - 1].strip():
            insertion -= 1
        lines[insertion:insertion] = additions
    return "\n".join(lines) + "\n"


def prepare_project(
    source: Path, destination: Path, cache_name: str, role: str, slot: int | None
) -> ProjectSpec:
    shutil.copytree(
        source,
        destination,
        ignore=shutil.ignore_patterns(".godot", "*.tmp", "*.temp"),
    )
    project_file = destination / "project.godot"
    text = project_file.read_text(encoding="utf-8")
    text = _replace_section_values(
        text,
        "application",
        {
            "config/use_custom_user_dir": "true",
            "config/custom_user_dir_name": json.dumps(cache_name),
        },
    )
    text = _replace_section_values(
        text,
        "rendering",
        {
            "rendering_device/pipeline_cache/enable": "true",
            "shader_compiler/shader_cache/enabled": "true",
        },
    )
    project_file.write_text(text, encoding="utf-8")
    # This fixture declares no global script classes. Seed the valid empty
    # cache that an imported ordinary project would have so performance runs
    # do not measure or log a synthetic missing-editor-cache error. Keeping it
    # inside each copied project also avoids an unrelated first-writer race.
    project_data = destination / ".godot"
    project_data.mkdir()
    (project_data / "global_script_class_cache.cfg").write_text(
        "list=[]\n", encoding="utf-8"
    )
    user_cache_path = Path.home() / "Library" / "Application Support" / cache_name
    return ProjectSpec(destination, cache_name, user_cache_path, role, slot)


def parse_json_lines(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    events: list[dict[str, Any]] = []
    failures: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return [], [f"JSON Lines file does not exist: {path}"]
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as error:
            failures.append(f"invalid JSON on {path}:{line_number}: {error}")
            continue
        if isinstance(value, dict):
            events.append(value)
        else:
            failures.append(f"non-object JSON on {path}:{line_number}")
    return events, failures


def parse_last_json_object(path: Path) -> tuple[dict[str, Any] | None, list[str]]:
    events, failures = parse_json_lines(path)
    if not events:
        failures.append(f"no JSON object found in {path}")
        return None, failures
    if len(events) != 1:
        failures.append(f"expected one JSON object in {path}, found {len(events)}")
    return events[-1], failures


def parse_diagnostics(stdout: str, stderr: str) -> tuple[dict[str, Any] | None, list[str]]:
    reports: list[dict[str, Any]] = []
    failures: list[str] = []
    for stream_name, output in (("stdout", stdout), ("stderr", stderr)):
        for line_number, line in enumerate(output.splitlines(), 1):
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict) and value.get("schema") == DIAGNOSTIC_SCHEMA:
                reports.append(value)
            elif isinstance(value, dict) and value.get("schema", "").startswith(
                "godot_metal_runtime_diagnostics"
            ):
                failures.append(
                    f"unknown Metal diagnostic schema in {stream_name} line {line_number}"
                )
    if len(reports) != 1:
        failures.append(f"expected one Metal diagnostic report, found {len(reports)}")
        return (reports[-1] if reports else None), failures
    return reports[0], failures


def validate_diagnostics(report: dict[str, Any] | None) -> list[str]:
    if report is None:
        return ["Metal diagnostic report is missing"]
    failures: list[str] = []
    if report.get("context_status") != "initialized":
        failures.append(f"Metal context status is {report.get('context_status')}")
    for field in ("metal_context_initialize_calls", "metal_context_initialize_successes"):
        if report.get(field, 0) <= 0:
            failures.append(f"diagnostic counter {field} is not positive")
    if report.get("metal_context_initialize_failures", 0) != 0:
        failures.append("Metal context initialization reported failures")
    if report.get("metal_command_queue_execute_calls_total", 0) <= 0:
        failures.append("no Metal command queue submission was recorded")
    nonzero = {
        field: report.get(field)
        for field in PRESENTATION_COUNTERS
        if report.get(field, 0) != 0
    }
    if nonzero:
        failures.append(f"presentation counters are nonzero: {nonzero}")
    return failures


def scan_logs(paths: list[Path]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    findings: list[dict[str, Any]] = []
    cache_findings: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str]] = set()
    for path in paths:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for line_number, line in enumerate(text.splitlines(), 1):
            if any(pattern.search(line) for pattern in LOG_FAILURE_PATTERNS):
                key = (str(path), line_number, line)
                if key not in seen:
                    seen.add(key)
                    findings.append(
                        {"path": str(path), "line": line_number, "text": line[:2000]}
                    )
            if CACHE_ERROR_PATTERN.search(line):
                cache_findings.append(
                    {"path": str(path), "line": line_number, "text": line[:2000]}
                )
    return findings, cache_findings


def process_group_exists(process_group_id: int) -> bool:
    try:
        os.killpg(process_group_id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def signal_process_group(process: subprocess.Popen[Any] | None, sig: signal.Signals) -> bool:
    if process is None:
        return False
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        return False
    return True


def terminate_processes(
    processes: list[subprocess.Popen[Any]], grace_seconds: float
) -> set[int]:
    signaled: set[int] = set()
    for process in processes:
        if process.poll() is None and signal_process_group(process, signal.SIGTERM):
            signaled.add(process.pid)
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline and any(
        process.poll() is None for process in processes
    ):
        time.sleep(MONITOR_INTERVAL_SECONDS)
    for process in processes:
        if process.poll() is None:
            signal_process_group(process, signal.SIGKILL)
            signaled.add(process.pid)
    for process in processes:
        try:
            process.wait(timeout=grace_seconds)
        except subprocess.TimeoutExpired:
            pass
    return signaled


def cleanup_residual_group(process_group_id: int) -> bool:
    if not process_group_exists(process_group_id):
        return False
    try:
        os.killpg(process_group_id, signal.SIGTERM)
    except ProcessLookupError:
        return False
    deadline = time.monotonic() + PROCESS_TERM_GRACE_SECONDS
    while time.monotonic() < deadline:
        if not process_group_exists(process_group_id):
            return True
        time.sleep(MONITOR_INTERVAL_SECONDS)
    try:
        os.killpg(process_group_id, signal.SIGKILL)
    except ProcessLookupError:
        pass
    return True


def start_case(
    godot: Path,
    project: ProjectSpec,
    dylib: Path,
    cg_probe: Path,
    batch_dir: Path,
    cache_mode: str,
    round_index: int,
    process_index: int,
    timeout: float,
    poll_interval_ms: int,
    extra_arguments: list[str],
    validate_resize: bool,
) -> RunningCase:
    case_id = f"{cache_mode}_r{round_index:02d}_p{process_index:02d}"
    case_dir = batch_dir / f"process_{process_index:02d}"
    case_dir.mkdir(parents=True, exist_ok=False)
    command = build_command(
        godot,
        project.path,
        "offscreen",
        case_dir,
        extra_arguments,
        validate_resize,
    )
    environment = os.environ.copy()
    inserted_libraries = str(dylib)
    if environment.get("DYLD_INSERT_LIBRARIES"):
        inserted_libraries += ":" + environment["DYLD_INSERT_LIBRARIES"]
    environment.update(
        {
            "DYLD_INSERT_LIBRARIES": inserted_libraries,
            "GODOT_NS_WINDOW_PROBE_OUTPUT": str(case_dir / "nswindow_probe.jsonl"),
            "GODOT_NS_WINDOW_PROBE_MODE": "abort",
            "GODOT_NS_WINDOW_PROBE_EXIT_CODE": str(ABORT_EXIT_CODE),
            "GODOT_NS_WINDOW_PROBE_BACKTRACE": "1",
            "GODOT_MTL_DIAGNOSTICS": "1",
        }
    )
    started_at = time.monotonic()
    process: subprocess.Popen[Any] | None = None
    cg_process: subprocess.Popen[Any] | None = None
    launch_error = ""
    try:
        with (case_dir / "godot.stdout").open("wb") as stdout_file, (
            case_dir / "godot.stderr"
        ).open("wb") as stderr_file:
            process = subprocess.Popen(
                command,
                cwd=project.path,
                env=environment,
                stdout=stdout_file,
                stderr=stderr_file,
                start_new_session=True,
            )
        cg_command = [
            str(cg_probe),
            "--pid",
            str(process.pid),
            "--timeout-ms",
            str(max(1, int(timeout * 1000))),
            "--interval-ms",
            str(poll_interval_ms),
            "--expect",
            "none",
        ]
        with (case_dir / "cg_window_probe.stdout").open("wb") as stdout_file, (
            case_dir / "cg_window_probe.stderr"
        ).open("wb") as stderr_file:
            cg_process = subprocess.Popen(
                cg_command,
                stdout=stdout_file,
                stderr=stderr_file,
                start_new_session=True,
            )
    except (OSError, subprocess.SubprocessError) as error:
        launch_error = str(error)
        if process is not None:
            terminate_processes([process], PROCESS_TERM_GRACE_SECONDS)
    return RunningCase(
        case_id=case_id,
        cache_mode=cache_mode,
        round_index=round_index,
        process_index=process_index,
        project=project,
        case_dir=case_dir,
        command=command,
        process=process,
        cg_process=cg_process,
        started_at=started_at,
        launch_error=launch_error,
    )


def monitor_cases(cases: list[RunningCase], timeout: float) -> None:
    deadline = max(case.started_at for case in cases) + timeout
    while True:
        all_children_done = True
        for case in cases:
            if case.process is not None and case.process.poll() is None:
                all_children_done = False
                if case.cg_process is not None:
                    cg_return = case.cg_process.poll()
                    if cg_return not in (None, 0):
                        case.probe_triggered_cleanup = True
                        case.terminated_by_runner = (
                            signal_process_group(case.process, signal.SIGTERM)
                            or case.terminated_by_runner
                        )
        if all_children_done:
            break
        if time.monotonic() >= deadline:
            alive = [
                case.process
                for case in cases
                if case.process is not None and case.process.poll() is None
            ]
            for case in cases:
                if case.process in alive:
                    case.timed_out = True
                    case.terminated_by_runner = True
            terminate_processes(alive, PROCESS_TERM_GRACE_SECONDS)
            break
        time.sleep(MONITOR_INTERVAL_SECONDS)

    probe_deadline = time.monotonic() + PROBE_EXIT_GRACE_SECONDS
    while time.monotonic() < probe_deadline and any(
        case.cg_process is not None and case.cg_process.poll() is None for case in cases
    ):
        # Polling the child above reaps it; cg_window_probe then observes ESRCH.
        time.sleep(MONITOR_INTERVAL_SECONDS)
    lingering_probes = [
        case.cg_process
        for case in cases
        if case.cg_process is not None and case.cg_process.poll() is None
    ]
    terminate_processes(lingering_probes, 1.0)

    for case in cases:
        if case.process is not None:
            case.process.poll()
            case.residual_process_group = cleanup_residual_group(case.process.pid)
        if case.cg_process is not None:
            case.cg_process.poll()
            case.cg_residual_process_group = cleanup_residual_group(case.cg_process.pid)


def validate_initializer_probe(case: RunningCase) -> tuple[dict[str, Any], list[str]]:
    events, failures = parse_json_lines(case.case_dir / "nswindow_probe.jsonl")
    ready = [event for event in events if event.get("event") == "probe_ready"]
    initializer_events = [
        event for event in events if event.get("event") == "nswindow_initializer"
    ]
    summaries = [event for event in events if event.get("event") == "probe_summary"]
    initializer_calls = max(
        [int(event.get("count", 0)) for event in initializer_events]
        + [int(event.get("initializer_calls", 0)) for event in summaries]
        + [0]
    )
    if not ready:
        failures.append("NSWindow abort probe did not emit probe_ready")
    elif int(ready[-1].get("hooks", 0)) < 4:
        failures.append(f"NSWindow abort probe installed too few hooks: {ready[-1]}")
    if initializer_calls != 0:
        failures.append(f"NSWindow initializer calls observed: {initializer_calls}")
    if not summaries and case.process is not None and case.process.returncode == 0:
        failures.append("NSWindow probe did not emit its normal-exit summary")
    return {
        "mode": "abort",
        "ready": bool(ready),
        "hooks": int(ready[-1].get("hooks", 0)) if ready else 0,
        "initializer_calls": initializer_calls,
        "summary_seen": bool(summaries),
        "events": events,
    }, failures


def validate_cg_probe(case: RunningCase) -> tuple[dict[str, Any] | None, list[str]]:
    result, failures = parse_last_json_object(case.case_dir / "cg_window_probe.stdout")
    if case.cg_process is None:
        failures.append("CGWindowList probe was not launched")
        return result, failures
    if case.cg_process.returncode != 0:
        failures.append(f"CGWindowList probe exited with {case.cg_process.returncode}")
    if result is None:
        return None, failures
    if result.get("matched") is not True or result.get("query_failed") is not False:
        failures.append(f"CGWindowList expectation did not pass: {result}")
    if result.get("max_all_window_count") != 0:
        failures.append(
            f"WindowServer all-list count reached {result.get('max_all_window_count')}"
        )
    if result.get("max_onscreen_window_count") != 0:
        failures.append(
            "WindowServer onscreen-list count reached "
            f"{result.get('max_onscreen_window_count')}"
        )
    if result.get("ever_all_window_ids"):
        failures.append(f"WindowServer all-list IDs observed: {result['ever_all_window_ids']}")
    if result.get("ever_onscreen_window_ids"):
        failures.append(
            f"WindowServer onscreen IDs observed: {result['ever_onscreen_window_ids']}"
        )
    if result.get("ever_active") is not False:
        failures.append("target process became an active NSRunningApplication")
    if result.get("ever_frontmost") is not False:
        failures.append("target process became the frontmost application")
    if result.get("running_application_observed") is not True:
        failures.append("target NSRunningApplication was never observed")
    if result.get("activation_policies") != [
        NS_APPLICATION_ACTIVATION_POLICY_PROHIBITED
    ]:
        failures.append(
            "target activation policy was not consistently prohibited: "
            f"{result.get('activation_policies')}"
        )
    if result.get("unexpected_activation_policy_values", []):
        failures.append(
            "target reported undocumented activation policy values: "
            f"{result.get('unexpected_activation_policy_values')}"
        )
    return result, failures


def validate_fixture(
    case: RunningCase, stdout: str, stderr: str, validate_resize: bool
) -> tuple[dict[str, Any] | None, dict[str, Any], list[str]]:
    fixture, failures = parse_fixture_result(stdout, stderr)
    artifacts: dict[str, Any] = {}
    if fixture is None:
        failures.append("Godot did not emit GPU_FIXTURE_RESULT")
        return None, artifacts, failures
    if fixture.get("schema_version") != FIXTURE_SCHEMA_VERSION:
        failures.append(
            f"fixture schema is {fixture.get('schema_version')}, expected {FIXTURE_SCHEMA_VERSION}"
        )
    if fixture.get("status") != "pass" or fixture.get("passed") is not True:
        failures.append(
            f"fixture did not pass: {fixture.get('status')} {fixture.get('failures')} "
            f"{fixture.get('readiness_failures')}"
        )

    renderer = fixture.get("renderer")
    if not isinstance(renderer, dict):
        failures.append("fixture renderer metadata is missing")
    else:
        expected = {
            "display_server": "macos-offscreen",
            "rendering_method": "forward_plus",
            "rendering_driver": "metal",
            "rendering_device_present": True,
        }
        for field, value in expected.items():
            if renderer.get(field) != value:
                failures.append(f"renderer {field} is {renderer.get(field)}, expected {value}")
        for field in ("logical_device_handle", "command_queue_handle"):
            if not isinstance(renderer.get(field), int) or renderer[field] == 0:
                failures.append(f"renderer {field} is not a nonzero integer")
        for field in ("adapter_name", "rd_device", "adapter_vendor", "rd_vendor"):
            if not isinstance(renderer.get(field), str) or not renderer[field]:
                failures.append(f"renderer {field} is empty")

    compute = fixture.get("compute")
    if not isinstance(compute, dict):
        failures.append("fixture compute metadata is missing")
    else:
        if compute.get("passed") is not True:
            failures.append(f"compute did not pass: {compute.get('failure')}")
        if compute.get("uses_main_rendering_device") is not True:
            failures.append("compute did not use the main RenderingDevice")
        if compute.get("actual") != compute.get("expected"):
            failures.append("compute actual values differ from exact expected values")

    pre_final = fixture.get("pre_final_blit")
    if not isinstance(pre_final, dict):
        failures.append("fixture pre_final_blit result is missing")
    else:
        pre_artifacts, pre_failures = validate_capture_artifacts(
            case.case_dir,
            pre_final,
            "pre_final_blit",
            PRE_FINAL_CAPTURE_SOURCE,
            (FINAL_WIDTH, FINAL_HEIGHT),
        )
        failures.extend(pre_failures)
        artifacts["pre_final_blit"] = pre_artifacts

    final_artifacts, final_failures, final_not_ready = validate_final_output(
        case.case_dir, fixture, "offscreen", validate_resize
    )
    failures.extend(final_failures)
    if final_not_ready:
        failures.append("final logical-screen output is not ready")
    artifacts["final_output"] = final_artifacts

    fixture_file = case.case_dir / "fixture_result.json"
    if not fixture_file.is_file():
        failures.append("fixture_result.json does not exist")
    else:
        try:
            file_fixture = json.loads(fixture_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            failures.append(f"fixture_result.json is invalid: {error}")
        else:
            if file_fixture != fixture:
                failures.append("fixture_result.json differs from emitted GPU_FIXTURE_RESULT")
    return fixture, artifacts, failures


def validate_case(case: RunningCase, validate_resize: bool) -> dict[str, Any]:
    stdout_path = case.case_dir / "godot.stdout"
    stderr_path = case.case_dir / "godot.stderr"
    stdout_bytes = stdout_path.read_bytes() if stdout_path.is_file() else b""
    stderr_bytes = stderr_path.read_bytes() if stderr_path.is_file() else b""
    stdout = stdout_bytes.decode("utf-8", errors="replace")
    stderr = stderr_bytes.decode("utf-8", errors="replace")
    failures: list[str] = []
    if case.launch_error:
        failures.append(f"launch failed: {case.launch_error}")
    if case.process is None:
        failures.append("Godot process was not created")
        return {
            "case_id": case.case_id,
            "passed": False,
            "failures": failures,
            "output_dir": str(case.case_dir),
        }
    if case.timed_out:
        failures.append("Godot exceeded the hard batch timeout")
    if case.process.returncode != 0:
        failures.append(f"Godot exited with {case.process.returncode}, expected 0")
    if case.probe_triggered_cleanup:
        failures.append("CGWindowList probe failure triggered process-group cleanup")
    if case.residual_process_group:
        failures.append("Godot left a residual process-group member; runner cleaned it")
    if case.cg_residual_process_group:
        failures.append("CG probe left a residual process-group member; runner cleaned it")

    fixture, artifacts, fixture_failures = validate_fixture(
        case, stdout, stderr, validate_resize
    )
    failures.extend(fixture_failures)
    diagnostic, diagnostic_failures = parse_diagnostics(stdout, stderr)
    failures.extend(diagnostic_failures)
    failures.extend(validate_diagnostics(diagnostic))
    initializer, initializer_failures = validate_initializer_probe(case)
    failures.extend(initializer_failures)
    cg_result, cg_failures = validate_cg_probe(case)
    failures.extend(cg_failures)
    log_findings, cache_log_findings = scan_logs(
        [stdout_path, stderr_path, case.case_dir / "godot.log"]
    )
    if log_findings:
        failures.append(f"error/warning/leak signatures found in logs: {len(log_findings)}")

    final_primary = artifacts.get("final_output", {}).get("primary", {})
    renderer = fixture.get("renderer", {}) if isinstance(fixture, dict) else {}
    return {
        "case_id": case.case_id,
        "cache_mode": case.cache_mode,
        "round": case.round_index,
        "process_index": case.process_index,
        "passed": not failures,
        "failures": failures,
        "command": case.command,
        "cwd": str(case.project.path),
        "output_dir": str(case.case_dir),
        "cache": {
            "role": case.project.role,
            "name": case.project.cache_name,
            "user_path": str(case.project.user_cache_path),
            "project_path": str(case.project.path),
        },
        "process": {
            "pid": case.process.pid,
            "exit_code": case.process.returncode,
            "timed_out": case.timed_out,
            "terminated_by_runner": case.terminated_by_runner,
            "probe_triggered_cleanup": case.probe_triggered_cleanup,
            "residual_process_group": case.residual_process_group,
            "stdout_path": str(stdout_path),
            "stderr_path": str(stderr_path),
            "godot_log_path": str(case.case_dir / "godot.log"),
            "stdout_tail": tail_bytes(stdout_bytes),
            "stderr_tail": tail_bytes(stderr_bytes),
        },
        "renderer_identity": {
            field: renderer.get(field)
            for field in (
                "adapter_vendor",
                "adapter_name",
                "adapter_api_version",
                "rd_vendor",
                "rd_device",
            )
        },
        "fixture": fixture,
        "artifacts": artifacts,
        "final_rgba8_sha256": final_primary.get("rgba8_sha256"),
        "diagnostics": diagnostic,
        "initializer_probe": initializer,
        "window_and_activation_probe": cg_result,
        "log_findings": log_findings,
        "cache_log_findings": cache_log_findings,
    }


def snapshot_cache_roots(projects: list[ProjectSpec]) -> dict[str, Any]:
    roots: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for project in projects:
        candidates = (
            ("user", project.user_cache_path),
            ("resource_shader", project.path / ".godot" / "shader_cache"),
        )
        for kind, path in candidates:
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            files: list[dict[str, Any]] = []
            if path.is_dir():
                for file_path in sorted(item for item in path.rglob("*") if item.is_file()):
                    relative = file_path.relative_to(path)
                    files.append(
                        {
                            "relative_path": str(relative),
                            "size": file_path.stat().st_size,
                            "sha256": sha256_file(file_path),
                        }
                    )
            roots.append(
                {
                    "kind": kind,
                    "path": str(path),
                    "exists": path.is_dir(),
                    "file_count": len(files),
                    "total_bytes": sum(file["size"] for file in files),
                    "files": files,
                }
            )
    return {"roots": roots}


def cache_manifest(files: list[dict[str, Any]]) -> str:
    encoded = json.dumps(
        sorted(files, key=lambda file: file["relative_path"]),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def analyze_cache_snapshot(
    snapshot: dict[str, Any],
    expected_user_roots: int,
    require_pipeline_cache: bool,
) -> dict[str, Any]:
    failures: list[str] = []
    analyses: list[dict[str, Any]] = []
    user_roots = [root for root in snapshot["roots"] if root["kind"] == "user"]
    if len(user_roots) != expected_user_roots:
        failures.append(
            f"cache snapshot has {len(user_roots)} user roots, expected {expected_user_roots}"
        )
    for root in user_roots:
        shader_files = [
            file
            for file in root["files"]
            if file["relative_path"].startswith("shader_cache/")
        ]
        pipeline_files = [
            file
            for file in root["files"]
            if file["relative_path"].startswith(("vulkan/", "metal/"))
        ]
        cache_files = shader_files + pipeline_files
        empty = [file["relative_path"] for file in cache_files if file["size"] == 0]
        temporary_files = [
            file["relative_path"]
            for file in shader_files
            if file["relative_path"].endswith(".tmp")
        ]
        if empty:
            failures.append(f"zero-byte cache files under {root['path']}: {empty}")
        if temporary_files:
            failures.append(
                f"temporary shader-cache files remain under {root['path']}: "
                f"{temporary_files}"
            )
        if require_pipeline_cache and not pipeline_files:
            failures.append(f"no pipeline cache file found under {root['path']}")
        if not shader_files:
            failures.append(f"no shader cache file found under {root['path']}")
        analyses.append(
            {
                "path": root["path"],
                "shader_file_count": len(shader_files),
                "shader_total_bytes": sum(file["size"] for file in shader_files),
                "shader_manifest_sha256": cache_manifest(shader_files),
                "temporary_shader_files": temporary_files,
                "pipeline_file_count": len(pipeline_files),
                "pipeline_total_bytes": sum(file["size"] for file in pipeline_files),
                "pipeline_manifest_sha256": cache_manifest(pipeline_files),
                "pipeline_status": (
                    "present"
                    if pipeline_files
                    else METAL_PIPELINE_CACHE_STATUS
                ),
            }
        )
    return {
        "passed": not failures,
        "failures": failures,
        "expected_user_roots": expected_user_roots,
        "require_pipeline_cache": require_pipeline_cache,
        "roots": analyses,
    }


def run_batch(
    godot: Path,
    projects: list[ProjectSpec],
    dylib: Path,
    cg_probe: Path,
    output_dir: Path,
    cache_mode: str,
    round_index: int,
    timeout: float,
    poll_interval_ms: int,
    extra_arguments: list[str],
    validate_resize: bool,
    require_pipeline_cache: bool,
) -> dict[str, Any]:
    batch_dir = output_dir / "batches" / f"{cache_mode}_round_{round_index:02d}"
    batch_dir.mkdir(parents=True, exist_ok=False)
    before = snapshot_cache_roots(projects)
    cases = [
        start_case(
            godot,
            project,
            dylib,
            cg_probe,
            batch_dir,
            cache_mode,
            round_index,
            process_index,
            timeout,
            poll_interval_ms,
            extra_arguments,
            validate_resize,
        )
        for process_index, project in enumerate(projects, 1)
    ]
    launch_spread = max(case.started_at for case in cases) - min(
        case.started_at for case in cases
    )
    started = time.monotonic()
    monitor_cases(cases, timeout)
    results = [validate_case(case, validate_resize) for case in cases]
    after = snapshot_cache_roots(projects)
    cache_validation = analyze_cache_snapshot(
        after,
        1 if cache_mode.startswith("shared") else len(projects),
        require_pipeline_cache,
    )
    failures: list[str] = []
    for result in results:
        failures.extend(f"{result['case_id']}: {failure}" for failure in result["failures"])
    failures.extend(f"cache: {failure}" for failure in cache_validation["failures"])
    hashes = sorted(
        {
            result["final_rgba8_sha256"]
            for result in results
            if result.get("final_rgba8_sha256")
        }
    )
    if len(hashes) != 1:
        failures.append(f"final-output hashes are not identical in batch: {hashes}")
    identities = {
        json.dumps(result["renderer_identity"], sort_keys=True)
        for result in results
        if result.get("renderer_identity")
    }
    if len(identities) != 1:
        failures.append("renderer/device identity differs between concurrent processes")
    return {
        "cache_mode": cache_mode,
        "round": round_index,
        "process_count": len(projects),
        "passed": not failures,
        "failures": failures,
        "duration_seconds": round(time.monotonic() - started, 6),
        "launch_spread_seconds": round(launch_spread, 6),
        "final_rgba8_sha256_values": hashes,
        "cache_before": before,
        "cache_after": after,
        "cache_validation": cache_validation,
        "cases": results,
    }


def analyze_cache_consistency(batches: list[dict[str, Any]]) -> dict[str, Any]:
    samples: list[dict[str, Any]] = []
    for batch in batches:
        for root in batch["cache_validation"]["roots"]:
            samples.append(
                {
                    "cache_mode": batch["cache_mode"],
                    "round": batch["round"],
                    **root,
                }
            )
    shader_manifests = sorted(
        {
            sample["shader_manifest_sha256"]
            for sample in samples
            if sample["shader_file_count"] > 0
        }
    )
    failures: list[str] = []
    if not samples:
        failures.append("no cache roots were analyzed")
    if len(shader_manifests) != 1:
        failures.append(
            "shader-cache manifests differ between shared/warm/isolated roots: "
            f"{shader_manifests}"
        )
    return {
        "passed": not failures,
        "failures": failures,
        "shader_manifest_sha256_values": shader_manifests,
        "samples": samples,
    }


def collect_race_evidence(batches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    evidence: list[dict[str, Any]] = []
    isolated_passed = all(
        batch["passed"] for batch in batches if batch["cache_mode"] == "isolated"
    )
    for batch in batches:
        if not batch["cache_mode"].startswith("shared"):
            continue
        fixture_completed = all(
            isinstance(case.get("fixture"), dict)
            and case["fixture"].get("status") == "pass"
            for case in batch["cases"]
        )
        cache_findings = [
            finding
            for case in batch["cases"]
            for finding in case.get("cache_log_findings", [])
        ]
        if cache_findings:
            evidence.append(
                {
                    "batch": f"{batch['cache_mode']}:{batch['round']}",
                    "kind": "cache_error_log",
                    "findings": cache_findings,
                }
            )
        cache_failures = [
            failure for failure in batch["failures"] if failure.startswith("cache:")
        ]
        if cache_failures and fixture_completed:
            evidence.append(
                {
                    "batch": f"{batch['cache_mode']}:{batch['round']}",
                    "kind": "cache_artifact_failure",
                    "failures": cache_failures,
                }
            )
        if not batch["passed"] and isolated_passed:
            evidence.append(
                {
                    "batch": f"{batch['cache_mode']}:{batch['round']}",
                    "kind": "shared_failed_while_isolated_passed",
                    "failures": batch["failures"],
                }
            )
    return evidence


def emit_result(result: dict[str, Any], output_path: Path) -> None:
    encoded = json.dumps(result, sort_keys=True, separators=(",", ":"))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)


def main() -> int:
    args = parse_args()
    source_godot = args.godot.resolve()
    source_project = args.project.resolve()
    probe_build_dir = args.probe_build_dir.resolve()
    output_dir = args.output_dir.resolve()
    json_output = (
        args.json_output.resolve()
        if args.json_output is not None
        else output_dir / "concurrency_result.json"
    )
    dylib = probe_build_dir / "libgodot_nswindow_probe.dylib"
    cg_probe = probe_build_dir / "cg_window_probe"
    configuration_failures: list[str] = []
    if platform.system() != "Darwin":
        configuration_failures.append("runner requires macOS")
    if not source_godot.is_file() or not os.access(source_godot, os.X_OK):
        configuration_failures.append(
            f"Godot executable is missing or not executable: {source_godot}"
        )
    if not (source_project / "project.godot").is_file():
        configuration_failures.append(f"fixture project is missing: {source_project}")
    for label, path in (("NSWindow probe", dylib), ("CGWindowList probe", cg_probe)):
        if not path.is_file() or not os.access(path, os.X_OK):
            configuration_failures.append(f"{label} is missing or not executable: {path}")
    if output_dir.exists() and any(output_dir.iterdir()):
        configuration_failures.append(f"output directory is not empty: {output_dir}")
    if configuration_failures:
        output_dir.mkdir(parents=True, exist_ok=True)
        result = {
            "schema": RESULT_SCHEMA,
            "status": "fail",
            "passed": False,
            "failures": configuration_failures,
        }
        emit_result(result, json_output)
        return 1

    output_dir.mkdir(parents=True, exist_ok=True)
    run_id = args.run_id or f"{time.strftime('%Y%m%dT%H%M%S')}_{os.getpid()}"
    safe_run_id = re.sub(r"[^A-Za-z0-9_-]", "_", run_id)
    workspaces = output_dir / "workspaces"
    workspaces.mkdir()
    # A project/PCK beside an executable can intentionally take precedence over
    # --path. Copy only the executable into a clean directory so the exact
    # checked-in fixture project is always selected.
    runtime_dir = workspaces / "runtime"
    runtime_dir.mkdir()
    godot = runtime_dir / source_godot.name
    shutil.copy2(source_godot, godot)
    shared_project = prepare_project(
        source_project,
        workspaces / "shared_project",
        f"GodotOffscreenConcurrency_{safe_run_id}_shared",
        "shared",
        None,
    )
    shared_eight_project = prepare_project(
        source_project,
        workspaces / "shared_eight_project",
        f"GodotOffscreenConcurrency_{safe_run_id}_shared_eight",
        "shared_eight",
        None,
    )
    maximum_count = max(args.processes, args.eight_process_count)
    isolated_projects = [
        prepare_project(
            source_project,
            workspaces / f"isolated_project_{index:02d}",
            f"GodotOffscreenConcurrency_{safe_run_id}_isolated_{index:02d}",
            "isolated",
            index,
        )
        for index in range(1, maximum_count + 1)
    ]

    configured_projects = [shared_project, shared_eight_project, *isolated_projects]
    preexisting_cache_roots = sorted(
        {
            str(project.user_cache_path)
            for project in configured_projects
            if project.user_cache_path.exists()
        }
    )
    if preexisting_cache_roots:
        result = {
            "schema": RESULT_SCHEMA,
            "status": "fail",
            "passed": False,
            "failures": [
                "configured user cache roots already exist; choose a fresh --run-id"
            ],
            "preexisting_cache_roots": preexisting_cache_roots,
        }
        emit_result(result, json_output)
        return 1

    batches: list[dict[str, Any]] = []
    for round_index in range(1, args.shared_rounds + 1):
        batches.append(
            run_batch(
                godot,
                [shared_project] * args.processes,
                dylib,
                cg_probe,
                output_dir,
                "shared",
                round_index,
                args.timeout,
                args.poll_interval_ms,
                args.extra_godot_arg,
                args.validate_resize,
                args.require_pipeline_cache,
            )
        )
    for round_index in range(1, args.isolated_rounds + 1):
        batches.append(
            run_batch(
                godot,
                isolated_projects[: args.processes],
                dylib,
                cg_probe,
                output_dir,
                "isolated",
                round_index,
                args.timeout,
                args.poll_interval_ms,
                args.extra_godot_arg,
                args.validate_resize,
                args.require_pipeline_cache,
            )
        )
    for round_index in range(1, args.eight_process_rounds + 1):
        batches.append(
            run_batch(
                godot,
                [shared_eight_project] * args.eight_process_count,
                dylib,
                cg_probe,
                output_dir,
                "shared_eight",
                round_index,
                args.timeout,
                args.poll_interval_ms,
                args.extra_godot_arg,
                args.validate_resize,
                args.require_pipeline_cache,
            )
        )

    failures = [
        f"{batch['cache_mode']} round {batch['round']}: {failure}"
        for batch in batches
        for failure in batch["failures"]
    ]
    all_hashes = sorted(
        {
            case["final_rgba8_sha256"]
            for batch in batches
            for case in batch["cases"]
            if case.get("final_rgba8_sha256")
        }
    )
    if len(all_hashes) != 1:
        failures.append(f"final-output hashes differ across the complete run: {all_hashes}")
    renderer_identities = sorted(
        {
            json.dumps(case["renderer_identity"], sort_keys=True)
            for batch in batches
            for case in batch["cases"]
        }
    )
    if len(renderer_identities) != 1:
        failures.append("renderer/device identity differs across the complete run")
    cache_consistency = analyze_cache_consistency(batches)
    failures.extend(
        f"cache consistency: {failure}"
        for failure in cache_consistency["failures"]
    )
    race_evidence = collect_race_evidence(batches)
    result = {
        "schema": RESULT_SCHEMA,
        "status": "pass" if not failures else "fail",
        "passed": not failures,
        "failures": failures,
        "configuration": {
            "godot": str(godot),
            "source_godot": str(source_godot),
            "source_project": str(source_project),
            "output_dir": str(output_dir),
            "probe_build_dir": str(probe_build_dir),
            "run_id": safe_run_id,
            "processes": args.processes,
            "shared_rounds": args.shared_rounds,
            "isolated_rounds": args.isolated_rounds,
            "eight_process_rounds": args.eight_process_rounds,
            "eight_process_count": args.eight_process_count,
            "timeout_seconds": args.timeout,
            "poll_interval_ms": args.poll_interval_ms,
            "validate_resize": args.validate_resize,
            "require_pipeline_cache": args.require_pipeline_cache,
        },
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "mac_version": platform.mac_ver()[0],
        },
        "cache_contract": {
            "shared_project": str(shared_project.path),
            "shared_user_cache": str(shared_project.user_cache_path),
            "shared_eight_project": str(shared_eight_project.path),
            "shared_eight_user_cache": str(shared_eight_project.user_cache_path),
            "isolated_user_caches": [
                str(project.user_cache_path) for project in isolated_projects
            ],
            "shader_cache_project_setting_enabled": True,
            "pipeline_cache_project_setting_enabled": True,
            "pipeline_cache_required": args.require_pipeline_cache,
            "pipeline_cache_status": METAL_PIPELINE_CACHE_STATUS,
            "pipeline_cache_engine_path_pattern": (
                "user://vulkan/pipelines.<rendering_method>.<device>.cache"
            ),
            "preserved_for_inspection": True,
        },
        "final_rgba8_sha256_values": all_hashes,
        "renderer_identity_values": [json.loads(value) for value in renderer_identities],
        "cache_race_observed": bool(race_evidence),
        "cache_race_evidence": race_evidence,
        "cache_consistency": cache_consistency,
        "batches": batches,
    }
    emit_result(result, json_output)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
