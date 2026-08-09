#!/usr/bin/env python3

"""Run a process under the NSWindow and WindowServer probes."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


ABORT_EXIT_CODE = 86
OUTPUT_TAIL_BYTES = 2048


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run a command while checking NSWindow initializers and CGWindowList entries."
    )
    parser.add_argument("--dylib", type=Path, help="Path to libgodot_nswindow_probe.dylib.")
    parser.add_argument("--cg-probe", type=Path, help="Path to the cg_window_probe executable.")
    parser.add_argument(
        "--initializer-expectation",
        choices=("zero", "nonzero", "ignore"),
        default="zero",
    )
    parser.add_argument(
        "--window-expectation",
        choices=("none", "any", "onscreen", "ignore"),
        default="none",
    )
    parser.add_argument("--guard-mode", choices=("count", "abort"), default="count")
    parser.add_argument("--expect-exit", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--poll-interval-ms", type=int, default=20)
    parser.add_argument("--cwd", type=Path, help="Working directory for the child process.")
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command and args.command[0] == "--":
        args.command = args.command[1:]
    if not args.command:
        parser.error("a command is required after --")
    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero")
    if args.poll_interval_ms <= 0 or args.poll_interval_ms > int(args.timeout * 1000):
        parser.error("--poll-interval-ms must fit within --timeout")
    if args.initializer_expectation != "ignore" and args.dylib is None:
        parser.error("--dylib is required when checking initializer calls")
    if args.window_expectation != "ignore" and args.cg_probe is None:
        parser.error("--cg-probe is required when checking WindowServer entries")
    if args.cwd is not None and not args.cwd.is_dir():
        parser.error(f"--cwd is not a directory: {args.cwd}")
    return args


def tail_text(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - OUTPUT_TAIL_BYTES))
            return stream.read().decode("utf-8", errors="replace")
    except FileNotFoundError:
        return ""


def parse_json_lines(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    events: list[dict[str, Any]] = []
    errors: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return events, ["initializer probe did not create its output file"]
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as error:
            errors.append(f"invalid initializer probe JSON on line {line_number}: {error}")
            continue
        if isinstance(value, dict):
            events.append(value)
        else:
            errors.append(f"initializer probe line {line_number} is not a JSON object")
    return events, errors


def terminate_process_group(process: subprocess.Popen[Any], grace_seconds: float = 1.0) -> bool:
    if process.poll() is not None:
        return False
    terminated = True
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
    return terminated


def emit_result(result: dict[str, Any], output_path: Path | None) -> None:
    encoded = json.dumps(result, sort_keys=True, separators=(",", ":"))
    print(encoded)
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(encoded + "\n", encoding="utf-8")


def run(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    failures: list[str] = []
    for label, path in (("dylib", args.dylib), ("cg probe", args.cg_probe)):
        if path is not None and not path.is_file():
            failures.append(f"{label} does not exist: {path}")
    if failures:
        return {"schema_version": 1, "passed": False, "failures": failures}, 1

    with tempfile.TemporaryDirectory(prefix="godot-window-probe-") as temporary_directory:
        temporary_path = Path(temporary_directory)
        initializer_log = temporary_path / "initializer.jsonl"
        child_stdout_path = temporary_path / "child.stdout"
        child_stderr_path = temporary_path / "child.stderr"
        environment = os.environ.copy()

        initializer_enabled = args.dylib is not None
        if initializer_enabled:
            inserted_libraries = str(args.dylib.resolve())
            if environment.get("DYLD_INSERT_LIBRARIES"):
                inserted_libraries += ":" + environment["DYLD_INSERT_LIBRARIES"]
            environment["DYLD_INSERT_LIBRARIES"] = inserted_libraries
            environment["GODOT_NS_WINDOW_PROBE_OUTPUT"] = str(initializer_log)
            environment["GODOT_NS_WINDOW_PROBE_MODE"] = args.guard_mode
            environment["GODOT_NS_WINDOW_PROBE_EXIT_CODE"] = str(ABORT_EXIT_CODE)
            environment["GODOT_NS_WINDOW_PROBE_BACKTRACE"] = "1" if args.guard_mode == "abort" else "0"

        child: subprocess.Popen[Any] | None = None
        cg_process: subprocess.Popen[str] | None = None
        cg_result: dict[str, Any] | None = None
        cg_stdout = ""
        cg_stderr = ""
        child_timed_out = False
        child_terminated = False

        try:
            with child_stdout_path.open("wb") as child_stdout, child_stderr_path.open("wb") as child_stderr:
                child = subprocess.Popen(
                    args.command,
                    cwd=args.cwd,
                    env=environment,
                    stdout=child_stdout,
                    stderr=child_stderr,
                    start_new_session=True,
                )
                start = time.monotonic()
                deadline = start + args.timeout

                if args.window_expectation != "ignore":
                    cg_command = [
                        str(args.cg_probe.resolve()),
                        "--pid",
                        str(child.pid),
                        "--timeout-ms",
                        str(max(1, int(args.timeout * 1000))),
                        "--interval-ms",
                        str(args.poll_interval_ms),
                        "--expect",
                        args.window_expectation,
                    ]
                    cg_process = subprocess.Popen(
                        cg_command,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        start_new_session=True,
                    )
                    try:
                        cg_stdout, cg_stderr = cg_process.communicate(timeout=args.timeout + 1.0)
                    except subprocess.TimeoutExpired:
                        terminate_process_group(cg_process)
                        cg_stdout, cg_stderr = cg_process.communicate()
                        failures.append("CGWindowList probe exceeded its timeout")
                    if cg_stdout.strip():
                        try:
                            parsed = json.loads(cg_stdout.strip().splitlines()[-1])
                            if isinstance(parsed, dict):
                                cg_result = parsed
                            else:
                                failures.append("CGWindowList probe output was not a JSON object")
                        except json.JSONDecodeError as error:
                            failures.append(f"CGWindowList probe returned invalid JSON: {error}")
                    else:
                        failures.append("CGWindowList probe produced no JSON result")
                    if cg_process.returncode != 0:
                        failures.append(f"CGWindowList probe exited with {cg_process.returncode}")
                    if cg_result is not None and not cg_result.get("matched", False):
                        failures.append(
                            "WindowServer expectation failed: "
                            f"expected {args.window_expectation}, max all={cg_result.get('max_all_window_count')}, "
                            f"max onscreen={cg_result.get('max_onscreen_window_count')}"
                        )
                        child_terminated = terminate_process_group(child) or child_terminated

                remaining = max(0.0, deadline - time.monotonic())
                try:
                    child.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    child_timed_out = True
                    child_terminated = terminate_process_group(child) or child_terminated
                    failures.append(f"child process exceeded {args.timeout:.3f} seconds")
        except (OSError, subprocess.SubprocessError) as error:
            failures.append(f"unable to run probes: {error}")
        finally:
            if cg_process is not None and cg_process.poll() is None:
                terminate_process_group(cg_process)
            if child is not None and child.poll() is None:
                child_terminated = terminate_process_group(child) or child_terminated

        events: list[dict[str, Any]] = []
        event_errors: list[str] = []
        initializer_calls = 0
        ready_events: list[dict[str, Any]] = []
        summary_events: list[dict[str, Any]] = []
        if initializer_enabled:
            events, event_errors = parse_json_lines(initializer_log)
            failures.extend(event_errors)
            ready_events = [event for event in events if event.get("event") == "probe_ready"]
            initializer_events = [event for event in events if event.get("event") == "nswindow_initializer"]
            summary_events = [event for event in events if event.get("event") == "probe_summary"]
            initializer_calls = max(
                [int(event.get("count", 0)) for event in initializer_events]
                + [int(event.get("initializer_calls", 0)) for event in summary_events]
                + [0]
            )
            if not ready_events:
                failures.append(
                    "initializer probe was not loaded (DYLD injection may be restricted by SIP, hardened runtime, or library validation)"
                )
            elif int(ready_events[-1].get("hooks", 0)) < 4:
                failures.append(f"initializer probe installed too few hooks: {ready_events[-1].get('hooks')}")

        if args.initializer_expectation == "zero" and initializer_calls != 0:
            failures.append(f"expected zero NSWindow initializer calls, observed {initializer_calls}")
        elif args.initializer_expectation == "nonzero" and initializer_calls == 0:
            failures.append("expected at least one NSWindow initializer call, observed zero")

        child_exit_code = child.returncode if child is not None else None
        if child_exit_code != args.expect_exit:
            failures.append(f"expected child exit {args.expect_exit}, observed {child_exit_code}")

        result = {
            "schema_version": 1,
            "tool": "run_window_probe",
            "passed": not failures,
            "failures": failures,
            "command": args.command,
            "cwd": str(args.cwd.resolve()) if args.cwd is not None else None,
            "child": {
                "pid": child.pid if child is not None else None,
                "exit_code": child_exit_code,
                "expected_exit_code": args.expect_exit,
                "timed_out": child_timed_out,
                "terminated_by_runner": child_terminated,
                "stdout_tail": tail_text(child_stdout_path),
                "stderr_tail": tail_text(child_stderr_path),
            },
            "initializer_probe": {
                "enabled": initializer_enabled,
                "mode": args.guard_mode if initializer_enabled else None,
                "expectation": args.initializer_expectation,
                "ready": bool(ready_events),
                "hooks": int(ready_events[-1].get("hooks", 0)) if ready_events else 0,
                "initializer_calls": initializer_calls,
                "summary_seen": bool(summary_events),
                "events": events,
            },
            "window_server_probe": {
                "enabled": args.window_expectation != "ignore",
                "expectation": args.window_expectation,
                "return_code": cg_process.returncode if cg_process is not None else None,
                "result": cg_result,
                "stderr": cg_stderr,
            },
        }
        return result, 0 if not failures else 1


def main() -> int:
    args = parse_args()
    result, exit_code = run(args)
    emit_result(result, args.json_output)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
