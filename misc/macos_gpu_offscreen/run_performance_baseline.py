#!/usr/bin/env python3

"""Measure bounded macOS GPU-offscreen concurrency with low observer overhead.

The performance campaign deliberately does not inject the native-window probe,
poll WindowServer, or enable the Metal diagnostic stream. A separate optional
correctness gate invokes run_concurrency_stress.py after measurements finish.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from run_concurrency_stress import ProjectSpec, prepare_project, snapshot_cache_roots
from run_gpu_fixture import build_command, parse_fixture_result, tail_bytes


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_PROJECT = SCRIPT_DIR / "fixtures" / "gpu_validation"
RESULT_SCHEMA = "godot_macos_gpu_offscreen_performance_v1"
FIRST_FRAME_MARKER_SCHEMA = "godot_gpu_fixture_first_frame_v1"
DEFAULT_LEVELS = "1,2,4,8,12,16"
PROC_PIDLISTFDS = 1
PROC_PIDTASKINFO = 4
RUSAGE_INFO_V4 = 4
PROCESS_TERM_GRACE_SECONDS = 2.0
ACTIVE_CASES: list["RunningCase"] = []


class ProcTaskInfo(ctypes.Structure):
    _fields_ = [
        ("pti_virtual_size", ctypes.c_uint64),
        ("pti_resident_size", ctypes.c_uint64),
        ("pti_total_user", ctypes.c_uint64),
        ("pti_total_system", ctypes.c_uint64),
        ("pti_threads_user", ctypes.c_uint64),
        ("pti_threads_system", ctypes.c_uint64),
        ("pti_policy", ctypes.c_int32),
        ("pti_faults", ctypes.c_int32),
        ("pti_pageins", ctypes.c_int32),
        ("pti_cow_faults", ctypes.c_int32),
        ("pti_messages_sent", ctypes.c_int32),
        ("pti_messages_received", ctypes.c_int32),
        ("pti_syscalls_mach", ctypes.c_int32),
        ("pti_syscalls_unix", ctypes.c_int32),
        ("pti_csw", ctypes.c_int32),
        ("pti_threadnum", ctypes.c_int32),
        ("pti_numrunning", ctypes.c_int32),
        ("pti_priority", ctypes.c_int32),
    ]


class ProcFdInfo(ctypes.Structure):
    _fields_ = [("proc_fd", ctypes.c_int32), ("proc_fdtype", ctypes.c_uint32)]


class RUsageInfoV4(ctypes.Structure):
    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64)
        for name in (
            "ri_user_time",
            "ri_system_time",
            "ri_pkg_idle_wkups",
            "ri_interrupt_wkups",
            "ri_pageins",
            "ri_wired_size",
            "ri_resident_size",
            "ri_phys_footprint",
            "ri_proc_start_abstime",
            "ri_proc_exit_abstime",
            "ri_child_user_time",
            "ri_child_system_time",
            "ri_child_pkg_idle_wkups",
            "ri_child_interrupt_wkups",
            "ri_child_pageins",
            "ri_child_elapsed_abstime",
            "ri_diskio_bytesread",
            "ri_diskio_byteswritten",
            "ri_cpu_time_qos_default",
            "ri_cpu_time_qos_maintenance",
            "ri_cpu_time_qos_background",
            "ri_cpu_time_qos_utility",
            "ri_cpu_time_qos_legacy",
            "ri_cpu_time_qos_user_initiated",
            "ri_cpu_time_qos_user_interactive",
            "ri_billed_system_time",
            "ri_serviced_system_time",
            "ri_logical_writes",
            "ri_lifetime_max_phys_footprint",
            "ri_instructions",
            "ri_cycles",
            "ri_billed_energy",
            "ri_serviced_energy",
            "ri_interval_max_phys_footprint",
            "ri_runnable_time",
        )
    ]


class MacProcessMetrics:
    """Thin ctypes wrapper over the public libproc process APIs."""

    def __init__(self) -> None:
        self.available = platform.system() == "Darwin"
        self.failure = ""
        self._libproc: ctypes.CDLL | None = None
        self._fd_buffer = (ProcFdInfo * 4096)()
        if not self.available:
            self.failure = "libproc sampling is available only on macOS"
            return
        try:
            library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
            library.proc_pidinfo.argtypes = [
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint64,
                ctypes.c_void_p,
                ctypes.c_int,
            ]
            library.proc_pidinfo.restype = ctypes.c_int
            library.proc_pid_rusage.argtypes = [
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
            ]
            library.proc_pid_rusage.restype = ctypes.c_int
            self._libproc = library
        except OSError as error:
            self.available = False
            self.failure = str(error)

    def sample(self, pid: int) -> dict[str, int] | None:
        if self._libproc is None:
            return None
        task = ProcTaskInfo()
        task_bytes = self._libproc.proc_pidinfo(
            pid,
            PROC_PIDTASKINFO,
            0,
            ctypes.byref(task),
            ctypes.sizeof(task),
        )
        if task_bytes != ctypes.sizeof(task):
            return None
        usage = RUsageInfoV4()
        usage_result = self._libproc.proc_pid_rusage(
            pid, RUSAGE_INFO_V4, ctypes.byref(usage)
        )
        fd_bytes = self._libproc.proc_pidinfo(
            pid,
            PROC_PIDLISTFDS,
            0,
            ctypes.byref(self._fd_buffer),
            ctypes.sizeof(self._fd_buffer),
        )
        return {
            "rss_bytes": int(task.pti_resident_size),
            "virtual_bytes": int(task.pti_virtual_size),
            "threads": int(task.pti_threadnum),
            "fds": max(0, fd_bytes) // ctypes.sizeof(ProcFdInfo),
            "fds_may_be_truncated": int(fd_bytes == ctypes.sizeof(self._fd_buffer)),
            "cpu_user_ns": int(
                usage.ri_user_time if usage_result == 0 else task.pti_total_user
            ),
            "cpu_system_ns": int(
                usage.ri_system_time if usage_result == 0 else task.pti_total_system
            ),
            "physical_footprint_bytes": int(
                usage.ri_phys_footprint if usage_result == 0 else 0
            ),
            "lifetime_max_physical_footprint_bytes": int(
                usage.ri_lifetime_max_phys_footprint if usage_result == 0 else 0
            ),
            "disk_read_bytes": int(
                usage.ri_diskio_bytesread if usage_result == 0 else 0
            ),
            "disk_write_bytes": int(
                usage.ri_diskio_byteswritten if usage_result == 0 else 0
            ),
        }


@dataclass
class RunningCase:
    case_id: str
    case_dir: Path
    project: ProjectSpec
    command: list[str]
    process: subprocess.Popen[Any]
    started_monotonic: float
    started_wall_ns: int
    marker_path: Path
    launch_error: str = ""
    ended_monotonic: float | None = None
    timed_out: bool = False
    terminated_by_runner: bool = False
    first_frame_observed_monotonic: float | None = None
    first_frame_mtime_ns: int | None = None
    first_frame_record: dict[str, Any] | None = None
    sample_count: int = 0
    first_sample: dict[str, int] | None = None
    last_sample: dict[str, int] | None = None
    first_frame_sample: dict[str, int] | None = None
    peak_rss_bytes: int = 0
    peak_physical_footprint_bytes: int = 0
    lifetime_max_physical_footprint_bytes: int = 0
    peak_virtual_bytes: int = 0
    max_threads: int = 0
    max_fds: int = 0
    fds_may_be_truncated: bool = False
    peak_cpu_percent_one_core: float = 0.0
    last_cpu_sample_ns: int | None = None
    last_cpu_sample_monotonic: float | None = None
    observation_quantization_ms: int | None = None
    failures: list[str] = field(default_factory=list)

    def observe_marker(self, now: float) -> None:
        if self.first_frame_observed_monotonic is not None or not self.marker_path.is_file():
            return
        try:
            value = json.loads(self.marker_path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                return
            stat = self.marker_path.stat()
        except (OSError, json.JSONDecodeError):
            # FileAccess creates the marker before store_line() completes. An
            # empty/partial read is an expected sub-sample race; retry on the
            # next monitor tick and fail only if no valid marker exists at exit.
            return
        self.first_frame_observed_monotonic = now
        self.first_frame_mtime_ns = stat.st_mtime_ns
        self.first_frame_record = value

    def add_sample(self, sample: dict[str, int], now: float) -> None:
        self.sample_count += 1
        if self.first_sample is None:
            self.first_sample = dict(sample)
        self.last_sample = dict(sample)
        if self.first_frame_observed_monotonic is not None and self.first_frame_sample is None:
            self.first_frame_sample = dict(sample)
        self.peak_rss_bytes = max(self.peak_rss_bytes, sample["rss_bytes"])
        self.peak_virtual_bytes = max(self.peak_virtual_bytes, sample["virtual_bytes"])
        self.peak_physical_footprint_bytes = max(
            self.peak_physical_footprint_bytes,
            sample["physical_footprint_bytes"],
        )
        self.lifetime_max_physical_footprint_bytes = max(
            self.lifetime_max_physical_footprint_bytes,
            sample["lifetime_max_physical_footprint_bytes"],
        )
        self.max_threads = max(self.max_threads, sample["threads"])
        self.max_fds = max(self.max_fds, sample["fds"])
        self.fds_may_be_truncated = (
            self.fds_may_be_truncated or bool(sample["fds_may_be_truncated"])
        )
        cpu_ns = sample["cpu_user_ns"] + sample["cpu_system_ns"]
        if self.last_cpu_sample_ns is not None and self.last_cpu_sample_monotonic is not None:
            elapsed = now - self.last_cpu_sample_monotonic
            if elapsed > 0:
                percent = (cpu_ns - self.last_cpu_sample_ns) / (elapsed * 1e9) * 100.0
                self.peak_cpu_percent_one_core = max(
                    self.peak_cpu_percent_one_core, max(0.0, percent)
                )
        self.last_cpu_sample_ns = cpu_ns
        self.last_cpu_sample_monotonic = now


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run a bounded warm-cache macOS GPU-offscreen performance staircase."
    )
    parser.add_argument("--godot", required=True, type=Path)
    parser.add_argument("--project", type=Path, default=DEFAULT_PROJECT)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--markdown-output", type=Path)
    parser.add_argument("--levels", default=DEFAULT_LEVELS)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument(
        "--cache-seed-strategy",
        choices=("single_then_clone", "concurrent"),
        default="single_then_clone",
        help=(
            "Populate each target level with one cold process and clone identical "
            "isolated caches, or stress cold compilation at full concurrency."
        ),
    )
    parser.add_argument(
        "--cache-modes",
        default="shared,isolated",
        help="Comma-separated subset of shared,isolated.",
    )
    parser.add_argument("--timeout", type=float, default=90.0)
    parser.add_argument("--sample-interval-ms", type=int, default=100)
    parser.add_argument("--cooldown-seconds", type=float, default=2.0)
    parser.add_argument("--cooldown-timeout", type=float, default=60.0)
    parser.add_argument("--max-load-per-logical-cpu", type=float, default=1.5)
    parser.add_argument("--min-available-memory-gib", type=float, default=3.0)
    parser.add_argument("--max-batch-footprint-fraction", type=float, default=0.70)
    parser.add_argument("--max-processes", type=int, default=24)
    parser.add_argument("--run-id")
    parser.add_argument("--expected-version-fragment")
    parser.add_argument(
        "--correctness-probe-build-dir",
        type=Path,
        help="After measurements, run the strict zero-window diagnostic gate.",
    )
    parser.add_argument("--correctness-processes", type=int, default=4)
    parser.add_argument(
        "--extra-godot-arg",
        action="append",
        default=[],
        help="Engine argument inserted before the fixture user arguments.",
    )
    args = parser.parse_args()
    try:
        args.level_values = sorted({int(value) for value in args.levels.split(",")})
    except ValueError:
        parser.error("--levels must be a comma-separated list of integers")
    if not args.level_values or args.level_values[0] < 1:
        parser.error("--levels must contain positive integers")
    if args.level_values[-1] > args.max_processes:
        parser.error("largest --levels value exceeds --max-processes")
    if args.rounds < 2:
        parser.error("--rounds must be at least 2")
    args.cache_mode_values = [value.strip() for value in args.cache_modes.split(",")]
    if not args.cache_mode_values or any(
        value not in ("shared", "isolated") for value in args.cache_mode_values
    ):
        parser.error("--cache-modes must be a comma-separated subset of shared,isolated")
    if len(set(args.cache_mode_values)) != len(args.cache_mode_values):
        parser.error("--cache-modes contains a duplicate")
    if args.timeout <= 0 or args.cooldown_timeout <= 0 or args.cooldown_seconds < 0:
        parser.error("timeouts must be positive and cooldown must be nonnegative")
    if not 10 <= args.sample_interval_ms <= 1000:
        parser.error("--sample-interval-ms must be in [10, 1000]")
    if args.max_load_per_logical_cpu <= 0:
        parser.error("--max-load-per-logical-cpu must be positive")
    if args.min_available_memory_gib < 0:
        parser.error("--min-available-memory-gib cannot be negative")
    if not 0.05 <= args.max_batch_footprint_fraction <= 0.95:
        parser.error("--max-batch-footprint-fraction must be in [0.05, 0.95]")
    if args.correctness_processes < 4:
        parser.error("--correctness-processes must be at least 4")
    return args


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def host_memory() -> dict[str, Any]:
    page_size = os.sysconf("SC_PAGE_SIZE")
    total_bytes = page_size * os.sysconf("SC_PHYS_PAGES")
    result: dict[str, Any] = {
        "total_bytes": total_bytes,
        "available_estimate_bytes": None,
        "available_definition": (
            "vm_stat pages free + inactive + speculative + purgeable; reclaimable estimate"
        ),
    }
    try:
        completed = subprocess.run(
            ["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=5, check=True
        )
        match = re.search(r"page size of (\d+) bytes", completed.stdout)
        vm_page_size = int(match.group(1)) if match else page_size
        values: dict[str, int] = {}
        for line in completed.stdout.splitlines():
            name, separator, encoded = line.partition(":")
            if not separator:
                continue
            number = re.match(r"\s*(\d+)", encoded)
            if number:
                values[name.strip()] = int(number.group(1))
        result["available_estimate_bytes"] = vm_page_size * sum(
            values.get(name, 0)
            for name in (
                "Pages free",
                "Pages inactive",
                "Pages speculative",
                "Pages purgeable",
            )
        )
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        result["sampling_error"] = str(error)
    return result


def host_snapshot() -> dict[str, Any]:
    logical_cpu = os.cpu_count() or 1
    load = os.getloadavg()
    return {
        "timestamp": time.time(),
        "logical_cpu_count": logical_cpu,
        "load_average_1m": load[0],
        "load_average_5m": load[1],
        "load_average_15m": load[2],
        "memory": host_memory(),
    }


def capacity_failures(snapshot: dict[str, Any], args: argparse.Namespace) -> list[str]:
    failures: list[str] = []
    maximum_load = (
        snapshot["logical_cpu_count"] * args.max_load_per_logical_cpu
    )
    if snapshot["load_average_1m"] > maximum_load:
        failures.append(
            f"1m load {snapshot['load_average_1m']:.2f} exceeds {maximum_load:.2f}"
        )
    available = snapshot["memory"].get("available_estimate_bytes")
    minimum = int(args.min_available_memory_gib * 1024**3)
    if isinstance(available, int) and available < minimum:
        failures.append(
            f"available-memory estimate {available / 1024**3:.2f} GiB is below "
            f"{args.min_available_memory_gib:.2f} GiB"
        )
    return failures


def wait_for_capacity(args: argparse.Namespace) -> dict[str, Any]:
    deadline = time.monotonic() + args.cooldown_timeout
    observations: list[dict[str, Any]] = []
    while True:
        snapshot = host_snapshot()
        failures = capacity_failures(snapshot, args)
        observations.append(
            {
                "timestamp": snapshot["timestamp"],
                "load_average_1m": snapshot["load_average_1m"],
                "available_estimate_bytes": snapshot["memory"].get(
                    "available_estimate_bytes"
                ),
                "failures": failures,
            }
        )
        if not failures:
            if args.cooldown_seconds:
                time.sleep(min(args.cooldown_seconds, 60.0))
            final = host_snapshot()
            final_failures = capacity_failures(final, args)
            if not final_failures:
                return {"passed": True, "observations": observations, "launch": final}
        if time.monotonic() >= deadline:
            return {
                "passed": False,
                "observations": observations,
                "failures": failures,
            }
        time.sleep(min(1.0, max(0.01, deadline - time.monotonic())))


def terminate_cases(cases: list[RunningCase]) -> None:
    alive = [case for case in cases if case.process.poll() is None]
    for case in alive:
        try:
            os.killpg(case.process.pid, signal.SIGTERM)
            case.terminated_by_runner = True
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + PROCESS_TERM_GRACE_SECONDS
    while time.monotonic() < deadline and any(
        case.process.poll() is None for case in alive
    ):
        time.sleep(0.02)
    for case in alive:
        if case.process.poll() is None:
            try:
                os.killpg(case.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    for case in alive:
        try:
            case.process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            case.failures.append("process group did not exit after SIGKILL")


def handle_termination_signal(signum: int, _frame: Any) -> None:
    terminate_cases(list(ACTIVE_CASES))
    raise SystemExit(128 + signum)


def start_case(
    godot: Path,
    project: ProjectSpec,
    case_dir: Path,
    case_id: str,
    extra_godot_args: list[str],
) -> RunningCase:
    case_dir.mkdir(parents=True, exist_ok=False)
    marker_path = case_dir / "first_frame.json"
    command = build_command(
        godot, project.path, "offscreen", case_dir, extra_godot_args, False
    )
    command.extend(["--fixture-first-frame-marker", str(marker_path)])
    environment = os.environ.copy()
    # The measured path is intentionally free of diagnostic interposition.
    for name in tuple(environment):
        if name.startswith("GODOT_NS_WINDOW_PROBE") or name.startswith(
            "GODOT_MTL_PRE_PRESENT_CAPTURE"
        ):
            environment.pop(name, None)
    environment.pop("GODOT_MTL_DIAGNOSTICS", None)
    environment.pop("DYLD_INSERT_LIBRARIES", None)
    stdout_path = case_dir / "godot.stdout"
    stderr_path = case_dir / "godot.stderr"
    started_monotonic = time.monotonic()
    started_wall_ns = time.time_ns()
    with stdout_path.open("wb") as stdout_file, stderr_path.open("wb") as stderr_file:
        process = subprocess.Popen(
            command,
            cwd=project.path,
            env=environment,
            stdout=stdout_file,
            stderr=stderr_file,
            start_new_session=True,
        )
    return RunningCase(
        case_id=case_id,
        case_dir=case_dir,
        project=project,
        command=command,
        process=process,
        started_monotonic=started_monotonic,
        started_wall_ns=started_wall_ns,
        marker_path=marker_path,
    )


def monitor_batch(
    cases: list[RunningCase], args: argparse.Namespace, metrics: MacProcessMetrics
) -> dict[str, Any]:
    interval = args.sample_interval_ms / 1000.0
    deadline = max(case.started_monotonic for case in cases) + args.timeout
    total_memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    footprint_limit = int(total_memory * args.max_batch_footprint_fraction)
    peak_batch_current_footprint = 0
    peak_batch_observed_rss = 0
    sample_cycles = 0
    safety_failure = ""
    while True:
        now = time.monotonic()
        all_done = True
        current_footprint = 0
        current_rss = 0
        for case in cases:
            case.observe_marker(now)
            sample = metrics.sample(case.process.pid)
            if sample is not None:
                case.add_sample(sample, now)
                current_footprint += sample["physical_footprint_bytes"]
                current_rss += sample["rss_bytes"]
            return_code = case.process.poll()
            if return_code is None:
                all_done = False
            elif case.ended_monotonic is None:
                case.ended_monotonic = now
        sample_cycles += 1
        peak_batch_current_footprint = max(
            peak_batch_current_footprint, current_footprint
        )
        peak_batch_observed_rss = max(peak_batch_observed_rss, current_rss)
        if current_footprint > footprint_limit:
            safety_failure = (
                f"batch physical footprint {current_footprint / 1024**3:.2f} GiB "
                f"exceeded {footprint_limit / 1024**3:.2f} GiB hard limit"
            )
            terminate_cases(cases)
            break
        if all_done:
            break
        if now >= deadline:
            safety_failure = f"batch exceeded {args.timeout:.3f}s hard timeout"
            for case in cases:
                if case.process.poll() is None:
                    case.timed_out = True
            terminate_cases(cases)
            break
        time.sleep(interval)
    ended = time.monotonic()
    for case in cases:
        case.observe_marker(ended)
        if case.ended_monotonic is None:
            case.ended_monotonic = ended
        case.process.poll()
    return {
        "sample_cycles": sample_cycles,
        "sample_interval_ms": args.sample_interval_ms,
        "peak_batch_current_physical_footprint_bytes": peak_batch_current_footprint,
        "peak_batch_observed_rss_bytes": peak_batch_observed_rss,
        "hard_footprint_limit_bytes": footprint_limit,
        "safety_failure": safety_failure,
    }


def case_result(case: RunningCase, logical_cpu_count: int) -> dict[str, Any]:
    stdout_path = case.case_dir / "godot.stdout"
    stderr_path = case.case_dir / "godot.stderr"
    stdout_bytes = stdout_path.read_bytes() if stdout_path.is_file() else b""
    stderr_bytes = stderr_path.read_bytes() if stderr_path.is_file() else b""
    fixture, parse_failures = parse_fixture_result(
        stdout_bytes.decode("utf-8", errors="replace"),
        stderr_bytes.decode("utf-8", errors="replace"),
    )
    failures = [*case.failures, *parse_failures]
    exit_code = case.process.returncode
    if exit_code != 0:
        failures.append(f"Godot exited with {exit_code}, expected 0")
    if case.timed_out:
        failures.append("Godot exceeded the hard timeout")
    if fixture is None:
        failures.append("GPU fixture result is missing")
        fixture = {}
    if fixture.get("status") != "pass" or fixture.get("passed") is not True:
        failures.append(f"GPU fixture did not pass: {fixture.get('status')}")
    compute = fixture.get("compute") if isinstance(fixture.get("compute"), dict) else {}
    if compute.get("passed") is not True or compute.get("actual") != compute.get(
        "expected"
    ):
        failures.append("main RenderingDevice compute result is invalid")
    renderer = (
        fixture.get("renderer") if isinstance(fixture.get("renderer"), dict) else {}
    )
    for name, expected in (
        ("display_server", "macos-offscreen"),
        ("rendering_driver", "metal"),
        ("rendering_method", "forward_plus"),
    ):
        if renderer.get(name) != expected:
            failures.append(f"renderer {name} is {renderer.get(name)}, expected {expected}")
    final_output = (
        fixture.get("final_output")
        if isinstance(fixture.get("final_output"), dict)
        else {}
    )
    final_hash = final_output.get("raw_sha256")
    if final_output.get("passed") is not True or not final_hash:
        failures.append("final logical-screen output is invalid")
    if case.first_frame_record is None:
        failures.append("first fixture-observed completed-frame marker is missing")
    elif case.first_frame_record.get("schema") != FIRST_FRAME_MARKER_SCHEMA:
        failures.append("first-frame marker schema is invalid")

    wall_seconds = max(
        0.0, (case.ended_monotonic or time.monotonic()) - case.started_monotonic
    )
    startup_observed = (
        case.first_frame_observed_monotonic - case.started_monotonic
        if case.first_frame_observed_monotonic is not None
        else None
    )
    startup_mtime = (
        max(0.0, (case.first_frame_mtime_ns - case.started_wall_ns) / 1e9)
        if case.first_frame_mtime_ns is not None
        else None
    )
    last = case.last_sample or {}
    cpu_user_ns = int(last.get("cpu_user_ns", 0))
    cpu_system_ns = int(last.get("cpu_system_ns", 0))
    cpu_seconds = (cpu_user_ns + cpu_system_ns) / 1e9
    average_cpu_one_core = cpu_seconds / wall_seconds * 100.0 if wall_seconds else 0.0
    return {
        "case_id": case.case_id,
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
            "exit_code": exit_code,
            "timed_out": case.timed_out,
            "terminated_by_runner": case.terminated_by_runner,
            "stdout_tail": tail_bytes(stdout_bytes),
            "stderr_tail": tail_bytes(stderr_bytes),
        },
        "timing": {
            "wall_seconds": round(wall_seconds, 6),
            "startup_to_first_fixture_frame_seconds": (
                round(startup_mtime, 6) if startup_mtime is not None else None
            ),
            "startup_to_marker_observation_seconds": (
                round(startup_observed, 6) if startup_observed is not None else None
            ),
            "observation_quantization_ms": case.observation_quantization_ms,
        },
        "resources": {
            "sample_count": case.sample_count,
            "rss_first_bytes": (case.first_sample or {}).get("rss_bytes"),
            "rss_at_first_frame_bytes": (case.first_frame_sample or {}).get(
                "rss_bytes"
            ),
            "rss_last_observed_bytes": last.get("rss_bytes"),
            "rss_peak_observed_bytes": case.peak_rss_bytes,
            "virtual_peak_observed_bytes": case.peak_virtual_bytes,
            "physical_footprint_last_observed_bytes": last.get(
                "physical_footprint_bytes"
            ),
            "physical_footprint_peak_observed_bytes": (
                case.peak_physical_footprint_bytes
            ),
            "physical_footprint_lifetime_max_bytes": (
                case.lifetime_max_physical_footprint_bytes
            ),
            "cpu_user_seconds_last_observed": round(cpu_user_ns / 1e9, 6),
            "cpu_system_seconds_last_observed": round(cpu_system_ns / 1e9, 6),
            "cpu_total_seconds_last_observed": round(cpu_seconds, 6),
            "cpu_average_percent_one_core_100": round(average_cpu_one_core, 3),
            "cpu_average_percent_host_capacity_100": round(
                average_cpu_one_core / logical_cpu_count, 3
            ),
            "cpu_peak_sample_percent_one_core_100": round(
                case.peak_cpu_percent_one_core, 3
            ),
            "thread_count_peak_observed": case.max_threads,
            "fd_count_peak_observed": case.max_fds,
            "fd_count_may_be_truncated": case.fds_may_be_truncated,
            "disk_read_bytes_last_observed": last.get("disk_read_bytes"),
            "disk_write_bytes_last_observed": last.get("disk_write_bytes"),
        },
        "renderer": {
            name: renderer.get(name)
            for name in (
                "display_server",
                "rendering_driver",
                "rendering_method",
                "adapter_vendor",
                "adapter_name",
                "adapter_api_version",
                "rd_vendor",
                "rd_device",
            )
        },
        "compute": {
            "passed": compute.get("passed"),
            "actual": compute.get("actual"),
            "expected": compute.get("expected"),
        },
        "final_rgba8_sha256": final_hash,
        "first_frame_marker": case.first_frame_record,
    }


def median_field(cases: list[dict[str, Any]], section: str, field_name: str) -> float | None:
    values = [
        case[section].get(field_name)
        for case in cases
        if isinstance(case.get(section), dict)
        and isinstance(case[section].get(field_name), (int, float))
    ]
    return float(statistics.median(values)) if values else None


def summarize_cases(cases: list[dict[str, Any]], duration_seconds: float) -> dict[str, Any]:
    return {
        "process_count": len(cases),
        "passed_count": sum(case["passed"] for case in cases),
        "batch_wall_seconds": round(duration_seconds, 6),
        "throughput_processes_per_second": round(
            len(cases) / duration_seconds if duration_seconds else 0.0, 6
        ),
        "process_wall_median_seconds": median_field(cases, "timing", "wall_seconds"),
        "process_wall_max_seconds": max(
            (case["timing"]["wall_seconds"] for case in cases), default=None
        ),
        "startup_first_frame_median_seconds": median_field(
            cases, "timing", "startup_to_first_fixture_frame_seconds"
        ),
        "startup_first_frame_max_seconds": max(
            (
                case["timing"]["startup_to_first_fixture_frame_seconds"]
                for case in cases
                if case["timing"]["startup_to_first_fixture_frame_seconds"] is not None
            ),
            default=None,
        ),
        "cpu_total_median_seconds": median_field(
            cases, "resources", "cpu_total_seconds_last_observed"
        ),
        "rss_peak_median_bytes": median_field(
            cases, "resources", "rss_peak_observed_bytes"
        ),
        "physical_footprint_lifetime_max_median_bytes": median_field(
            cases, "resources", "physical_footprint_lifetime_max_bytes"
        ),
        "physical_footprint_lifetime_max_sum_bytes": sum(
            case["resources"]["physical_footprint_lifetime_max_bytes"] for case in cases
        ),
        "thread_count_peak_max": max(
            (case["resources"]["thread_count_peak_observed"] for case in cases),
            default=None,
        ),
        "fd_count_peak_max": max(
            (case["resources"]["fd_count_peak_observed"] for case in cases),
            default=None,
        ),
    }


def run_batch(
    godot: Path,
    projects: list[ProjectSpec],
    output_dir: Path,
    cache_mode: str,
    level: int,
    stage: str,
    round_index: int,
    args: argparse.Namespace,
    metrics: MacProcessMetrics,
) -> dict[str, Any]:
    global ACTIVE_CASES
    capacity = wait_for_capacity(args)
    if not capacity["passed"]:
        return {
            "cache_mode": cache_mode,
            "level": level,
            "actual_process_count": len(projects),
            "stage": stage,
            "round": round_index,
            "passed": False,
            "failures": ["prelaunch capacity gate timed out"],
            "capacity": capacity,
            "cases": [],
        }
    batch_dir = output_dir / "batches" / cache_mode / f"n{level:02d}" / (
        f"{stage}_{round_index:02d}"
    )
    batch_dir.mkdir(parents=True, exist_ok=False)
    cache_before = snapshot_cache_roots(projects)
    launch_started = time.monotonic()
    cases: list[RunningCase] = []
    ACTIVE_CASES = cases
    try:
        for index, project in enumerate(projects, 1):
            cases.append(
                start_case(
                    godot,
                    project,
                    batch_dir / f"process_{index:02d}",
                    f"{cache_mode}_n{level:02d}_{stage}_r{round_index:02d}_p{index:02d}",
                    args.extra_godot_arg,
                )
            )
    except (OSError, subprocess.SubprocessError) as error:
        terminate_cases(cases)
        ACTIVE_CASES = []
        return {
            "cache_mode": cache_mode,
            "level": level,
            "actual_process_count": len(projects),
            "stage": stage,
            "round": round_index,
            "passed": False,
            "failures": [f"launch failed: {error}"],
            "capacity": capacity,
            "cases": [],
        }
    launch_finished = time.monotonic()
    monitor = monitor_batch(cases, args, metrics)
    ACTIVE_CASES = []
    batch_ended = time.monotonic()
    for case in cases:
        case.observation_quantization_ms = args.sample_interval_ms
    case_results = [
        case_result(case, capacity["launch"]["logical_cpu_count"]) for case in cases
    ]
    cache_after = snapshot_cache_roots(projects)
    failures = [
        f"{case['case_id']}: {failure}"
        for case in case_results
        for failure in case["failures"]
    ]
    if monitor["safety_failure"]:
        failures.append(monitor["safety_failure"])
    hashes = sorted(
        {
            case["final_rgba8_sha256"]
            for case in case_results
            if case["final_rgba8_sha256"]
        }
    )
    if len(hashes) != 1:
        failures.append(f"final output hashes differ within batch: {hashes}")
    duration = batch_ended - launch_started
    return {
        "cache_mode": cache_mode,
        "level": level,
        "actual_process_count": len(projects),
        "stage": stage,
        "round": round_index,
        "passed": not failures,
        "failures": failures,
        "capacity": capacity,
        "launch_spread_seconds": round(launch_finished - launch_started, 6),
        "duration_seconds": round(duration, 6),
        "monitor": monitor,
        "summary": summarize_cases(case_results, duration),
        "final_rgba8_sha256_values": hashes,
        "cache_before": cache_before,
        "cache_after": cache_after,
        "cases": case_results,
    }


def clone_seeded_isolated_caches(
    source: ProjectSpec, destinations: list[ProjectSpec]
) -> dict[str, Any]:
    copied: list[dict[str, str]] = []
    failures: list[str] = []
    source_project_data = source.path / ".godot"
    if not source.user_cache_path.is_dir():
        return {
            "method": "single cold population followed by byte-for-byte cache clone",
            "source": source.cache_name,
            "destination_count": len(destinations),
            "copied": [],
            "passed": False,
            "failures": [f"source user cache is missing: {source.user_cache_path}"],
        }
    for destination in destinations:
        try:
            if source.user_cache_path.is_dir():
                if destination.user_cache_path.exists():
                    raise FileExistsError(
                        f"destination user cache exists: {destination.user_cache_path}"
                    )
                shutil.copytree(source.user_cache_path, destination.user_cache_path)
            destination_project_data = destination.path / ".godot"
            for child in source_project_data.iterdir():
                if child.name == "global_script_class_cache.cfg":
                    continue
                target = destination_project_data / child.name
                if target.exists():
                    raise FileExistsError(f"destination project cache exists: {target}")
                if child.is_dir():
                    shutil.copytree(child, target)
                else:
                    shutil.copy2(child, target)
            copied.append(
                {
                    "source_user_cache": str(source.user_cache_path),
                    "destination_user_cache": str(destination.user_cache_path),
                    "source_project_cache": str(source_project_data),
                    "destination_project_cache": str(destination_project_data),
                }
            )
        except OSError as error:
            failures.append(str(error))
            break
    return {
        "method": "single cold population followed by byte-for-byte cache clone",
        "source": source.cache_name,
        "destination_count": len(destinations),
        "copied": copied,
        "passed": not failures and len(copied) == len(destinations),
        "failures": failures,
    }


def write_checkpoint(
    path: Path,
    source_godot: Path,
    version: str,
    args: argparse.Namespace,
    batches: list[dict[str, Any]],
) -> None:
    checkpoint = {
        "schema": RESULT_SCHEMA,
        "status": "in_progress",
        "source_godot": str(source_godot),
        "version": version,
        "levels": args.level_values,
        "cache_modes": args.cache_mode_values,
        "cache_seed_strategy": args.cache_seed_strategy,
        "completed_batch_count": len(batches),
        "updated_at": time.time(),
        "batches": batches,
    }
    atomic_write_text(
        path,
        json.dumps(checkpoint, sort_keys=True, separators=(",", ":")) + "\n",
    )


def percent_change(cold: float | None, warm: float | None) -> float | None:
    if cold is None or warm is None or cold == 0:
        return None
    return round((warm - cold) / cold * 100.0, 3)


def cache_comparisons(batches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    comparisons: list[dict[str, Any]] = []
    pairs = sorted(
        {
            (batch["cache_mode"], batch["level"])
            for batch in batches
            if batch.get("cases")
        }
    )
    for cache_mode, level in pairs:
        cold = next(
            (
                batch
                for batch in batches
                if batch["cache_mode"] == cache_mode
                and batch["level"] == level
                and batch["stage"] == "cold_seed"
            ),
            None,
        )
        warm = [
            batch
            for batch in batches
            if batch["cache_mode"] == cache_mode
            and batch["level"] == level
            and batch["stage"] == "warm"
        ]
        if cold is None or not warm:
            continue
        warm_cases = [case for batch in warm for case in batch["cases"]]
        cold_cases = cold["cases"]
        fields = (
            ("startup_seconds", "timing", "startup_to_first_fixture_frame_seconds"),
            ("wall_seconds", "timing", "wall_seconds"),
            ("cpu_seconds", "resources", "cpu_total_seconds_last_observed"),
            ("peak_rss_bytes", "resources", "rss_peak_observed_bytes"),
            (
                "lifetime_max_physical_footprint_bytes",
                "resources",
                "physical_footprint_lifetime_max_bytes",
            ),
        )
        metrics: dict[str, Any] = {}
        for label, section, name in fields:
            cold_value = median_field(cold_cases, section, name)
            warm_value = median_field(warm_cases, section, name)
            metrics[label] = {
                "cold_median": cold_value,
                "warm_median": warm_value,
                "warm_vs_cold_percent": percent_change(cold_value, warm_value),
            }
        comparisons.append(
            {
                "cache_mode": cache_mode,
                "level": level,
                "cold_batch": f"cold_seed:{cold['round']}",
                "warm_rounds": len(warm),
                "metrics": metrics,
                "interpretation": (
                    "Cache reuse is proven by identical configured paths and a nonempty "
                    "cache_before snapshot. Godot exposes no per-run shader-cache hit counter; "
                    "timing/CPU deltas are observational, not direct hit counts."
                ),
            }
        )
    return comparisons


def run_correctness_gate(
    godot: Path, output_dir: Path, args: argparse.Namespace
) -> dict[str, Any] | None:
    if args.correctness_probe_build_dir is None:
        return None
    gate_dir = output_dir / "correctness_gate"
    result_path = gate_dir / "concurrency_result.json"
    command = [
        sys.executable,
        str(SCRIPT_DIR / "run_concurrency_stress.py"),
        "--godot",
        str(godot),
        "--project",
        str(args.project.resolve()),
        "--probe-build-dir",
        str(args.correctness_probe_build_dir.resolve()),
        "--output-dir",
        str(gate_dir),
        "--json-output",
        str(result_path),
        "--processes",
        str(args.correctness_processes),
        "--shared-rounds",
        "3",
        "--isolated-rounds",
        "1",
        "--eight-process-count",
        str(args.correctness_processes),
        "--eight-process-rounds",
        "0",
        "--timeout",
        str(args.timeout),
    ]
    started = time.monotonic()
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    parsed: dict[str, Any] | None = None
    if result_path.is_file():
        try:
            value = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                parsed = value
        except json.JSONDecodeError:
            pass
    return {
        "kind": "strict_zero_window_diagnostics",
        "separate_from_performance_measurements": True,
        "command": command,
        "duration_seconds": round(time.monotonic() - started, 6),
        "exit_code": completed.returncode,
        "passed": completed.returncode == 0 and bool(parsed and parsed.get("passed")),
        "result_path": str(result_path),
        "result_schema": parsed.get("schema") if parsed else None,
        "failure_count": len(parsed.get("failures", [])) if parsed else None,
        "stdout_tail": tail_bytes(completed.stdout.encode("utf-8")),
        "stderr_tail": tail_bytes(completed.stderr.encode("utf-8")),
    }


def format_seconds(value: Any) -> str:
    return f"{value:.3f}" if isinstance(value, (int, float)) else "n/a"


def format_mib(value: Any) -> str:
    return f"{value / 1024**2:.1f}" if isinstance(value, (int, float)) else "n/a"


def render_markdown(result: dict[str, Any]) -> str:
    lines = [
        "# macOS GPU Offscreen performance baseline",
        "",
        f"Status: **{result['status']}**. Source revision `{result['source']['revision']}`; "
        f"binary `{result['source']['binary_sha256']}`.",
        "",
        "The performance batches use no injected NSWindow hook, WindowServer poller, or "
        "Metal diagnostic stream. The strict zero-window test is a separate correctness gate.",
        "",
        "| Cache | Target N | Actual PIDs | Stage | Round | Batch s | "
        "First frame median s | CPU median s | "
        "Peak RSS median MiB | Physical footprint median MiB | Pass |",
        "| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for batch in result["batches"]:
        summary = batch.get("summary", {})
        lines.append(
            "| {cache} | {level} | {actual} | {stage} | {round} | {batch_s} | {startup} | "
            "{cpu} | {rss} | {footprint} | {passed} |".format(
                cache=batch["cache_mode"],
                level=batch["level"],
                actual=batch.get("actual_process_count", len(batch.get("cases", []))),
                stage=batch["stage"],
                round=batch["round"],
                batch_s=format_seconds(summary.get("batch_wall_seconds")),
                startup=format_seconds(summary.get("startup_first_frame_median_seconds")),
                cpu=format_seconds(summary.get("cpu_total_median_seconds")),
                rss=format_mib(summary.get("rss_peak_median_bytes")),
                footprint=format_mib(
                    summary.get("physical_footprint_lifetime_max_median_bytes")
                ),
                passed="yes" if batch["passed"] else "no",
            )
        )
    lines.extend(
        [
            "",
            "## Measurement contract",
            "",
            f"Sampling interval is {result['configuration']['sample_interval_ms']} ms. "
            "Wall and marker-observation times are quantized by that interval; the primary "
            "first-frame time uses the marker file's nanosecond mtime.",
            "",
            "RSS, thread count, and file-descriptor count come from `proc_pidinfo`. Current "
            "and lifetime-maximum physical footprint plus CPU time come from "
            "`proc_pid_rusage(RUSAGE_INFO_V4)`. Both are public macOS libproc APIs.",
            "",
            "There is no supported public per-process Metal allocation counter in this "
            "runner. GPU memory is therefore reported as unavailable, never inferred from "
            "RSS or physical footprint.",
            "",
            "Every level has one measured cold cache-population control followed by at least "
            "two measured warm batches. By default one process seeds the cache and isolated "
            "copies are cloned byte-for-byte before measurement, avoiding a disruptive burst "
            "of cold compilers. Shared warm mode deliberately contends on one project and user "
            "cache; isolated warm mode gives each process its own copies.",
            "",
            "## Correctness gate",
            "",
        ]
    )
    gate = result.get("correctness_gate")
    if gate is None:
        lines.append("Not requested in this invocation.")
    else:
        lines.append(
            f"Strict probe gate: **{'pass' if gate['passed'] else 'fail'}**; "
            f"machine-readable result: `{gate['result_path']}`."
        )
    lines.extend(
        [
            "",
            "## Safety",
            "",
            "The staircase is bounded by an explicit maximum process count, per-batch hard "
            "timeout, aggregate physical-footprint limit, prelaunch host load/available-memory "
            "gate, and finite cooldown. A threshold violation terminates the active process "
            "groups and stops escalation.",
            "",
        ]
    )
    return "\n".join(lines)


def emit_result(
    result: dict[str, Any], json_output: Path, markdown_output: Path
) -> None:
    atomic_write_text(
        json_output,
        json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n",
    )
    atomic_write_text(markdown_output, render_markdown(result))
    print(
        json.dumps(
            {
                "schema": result["schema"],
                "status": result["status"],
                "passed": result["passed"],
                "json_output": str(json_output),
                "markdown_output": str(markdown_output),
                "failures": result["failures"],
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    )


def main() -> int:
    args = parse_args()
    signal.signal(signal.SIGTERM, handle_termination_signal)
    signal.signal(signal.SIGINT, handle_termination_signal)
    source_godot = args.godot.resolve()
    source_project = args.project.resolve()
    output_dir = args.output_dir.resolve()
    json_output = (
        args.json_output.resolve()
        if args.json_output is not None
        else output_dir / "performance_result.json"
    )
    markdown_output = (
        args.markdown_output.resolve()
        if args.markdown_output is not None
        else output_dir / "performance_report.md"
    )
    configuration_failures: list[str] = []
    if platform.system() != "Darwin":
        configuration_failures.append("runner requires macOS")
    if not source_godot.is_file() or not os.access(source_godot, os.X_OK):
        configuration_failures.append(f"Godot executable is invalid: {source_godot}")
    if not (source_project / "project.godot").is_file():
        configuration_failures.append(f"fixture project is invalid: {source_project}")
    if output_dir.exists() and any(output_dir.iterdir()):
        configuration_failures.append(f"output directory is not empty: {output_dir}")
    if configuration_failures:
        output_dir.mkdir(parents=True, exist_ok=True)
        result = {
            "schema": RESULT_SCHEMA,
            "status": "fail",
            "passed": False,
            "failures": configuration_failures,
            "source": {"revision": "unknown", "binary_sha256": "unknown"},
            "configuration": {"sample_interval_ms": args.sample_interval_ms},
            "batches": [],
        }
        emit_result(result, json_output, markdown_output)
        return 1

    output_dir.mkdir(parents=True, exist_ok=True)
    version = subprocess.run(
        [str(source_godot), "--version"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    ).stdout.strip()
    if args.expected_version_fragment and args.expected_version_fragment not in version:
        configuration_failures.append(
            f"version {version!r} lacks {args.expected_version_fragment!r}"
        )
    run_id = args.run_id or f"{time.strftime('%Y%m%dT%H%M%S')}_{os.getpid()}"
    safe_run_id = re.sub(r"[^A-Za-z0-9_-]", "_", run_id)
    workspaces = output_dir / "workspaces"
    workspaces.mkdir()
    runtime_dir = workspaces / "runtime"
    runtime_dir.mkdir()
    godot = runtime_dir / source_godot.name
    shutil.copy2(source_godot, godot)

    project_sets: dict[tuple[str, int], list[ProjectSpec]] = {}
    configured_projects: list[ProjectSpec] = []
    for cache_mode in args.cache_mode_values:
        for level in args.level_values:
            if cache_mode == "shared":
                shared = prepare_project(
                    source_project,
                    workspaces / f"shared_n{level:02d}",
                    f"GodotOffscreenPerf_{safe_run_id}_shared_n{level:02d}",
                    "shared",
                    None,
                )
                projects = [shared] * level
            else:
                projects = [
                    prepare_project(
                        source_project,
                        workspaces / f"isolated_n{level:02d}_p{index:02d}",
                        f"GodotOffscreenPerf_{safe_run_id}_isolated_n{level:02d}_p{index:02d}",
                        "isolated",
                        index,
                    )
                    for index in range(1, level + 1)
                ]
            project_sets[(cache_mode, level)] = projects
            configured_projects.extend(projects)

    preexisting_cache_roots = sorted(
        {
            str(project.user_cache_path)
            for project in configured_projects
            if project.user_cache_path.exists()
        }
    )
    if preexisting_cache_roots:
        configuration_failures.append(
            "configured cache roots already exist; select a fresh --run-id"
        )
    metrics = MacProcessMetrics()
    if not metrics.available:
        configuration_failures.append(
            f"public macOS libproc metrics unavailable: {metrics.failure}"
        )

    batches: list[dict[str, Any]] = []
    campaign_stopped = False
    checkpoint_output = output_dir / "performance_checkpoint.json"
    if not configuration_failures:
        for level in args.level_values:
            for cache_mode in args.cache_mode_values:
                projects = project_sets[(cache_mode, level)]
                seed_projects = (
                    projects
                    if args.cache_seed_strategy == "concurrent"
                    else projects[:1]
                )
                cold_batch = run_batch(
                    godot,
                    seed_projects,
                    output_dir,
                    cache_mode,
                    level,
                    "cold_seed",
                    0,
                    args,
                    metrics,
                )
                if (
                    cold_batch["passed"]
                    and cache_mode == "isolated"
                    and args.cache_seed_strategy == "single_then_clone"
                ):
                    cache_clone = clone_seeded_isolated_caches(
                        projects[0], projects[1:]
                    )
                    cold_batch["cache_clone"] = cache_clone
                    cold_batch["cache_after_cloning"] = snapshot_cache_roots(projects)
                    if not cache_clone["passed"]:
                        cold_batch["failures"].extend(cache_clone["failures"])
                        cold_batch["passed"] = False
                batches.append(cold_batch)
                write_checkpoint(
                    checkpoint_output, source_godot, version, args, batches
                )
                if not cold_batch["passed"]:
                    campaign_stopped = True
                    break
                for round_index in range(1, args.rounds + 1):
                    batch = run_batch(
                        godot,
                        projects,
                        output_dir,
                        cache_mode,
                        level,
                        "warm",
                        round_index,
                        args,
                        metrics,
                    )
                    batches.append(batch)
                    write_checkpoint(
                        checkpoint_output, source_godot, version, args, batches
                    )
                    if not batch["passed"]:
                        campaign_stopped = True
                        break
                if campaign_stopped:
                    break
            if campaign_stopped:
                break

    correctness_gate = None
    if not configuration_failures and not campaign_stopped:
        capacity = wait_for_capacity(args)
        if capacity["passed"]:
            correctness_gate = run_correctness_gate(godot, output_dir, args)
        else:
            correctness_gate = {
                "kind": "strict_zero_window_diagnostics",
                "separate_from_performance_measurements": True,
                "passed": False,
                "failure": "capacity gate timed out before correctness diagnostics",
                "capacity": capacity,
            }

    failures = [*configuration_failures]
    failures.extend(
        f"{batch['cache_mode']} n={batch['level']} {batch['stage']} "
        f"r={batch['round']}: {failure}"
        for batch in batches
        for failure in batch["failures"]
    )
    if correctness_gate is not None and not correctness_gate.get("passed"):
        failures.append("strict zero-window correctness gate failed")
    hashes = sorted(
        {
            case["final_rgba8_sha256"]
            for batch in batches
            for case in batch.get("cases", [])
            if case.get("final_rgba8_sha256")
        }
    )
    if batches and len(hashes) != 1:
        failures.append(f"final output hashes differ across campaign: {hashes}")
    revision_match = re.search(r"\.([0-9a-f]{9,40})(?:\.|$)", version)
    result = {
        "schema": RESULT_SCHEMA,
        "status": "pass" if not failures else "fail",
        "passed": not failures,
        "failures": failures,
        "source": {
            "source_godot": str(source_godot),
            "runtime_copy": str(godot),
            "binary_sha256": sha256_file(source_godot),
            "version": version,
            "revision": revision_match.group(1) if revision_match else "unknown",
            "project": str(source_project),
        },
        "configuration": {
            "run_id": safe_run_id,
            "levels": args.level_values,
            "warm_rounds_per_level": args.rounds,
            "cold_seed_rounds_per_level": 1,
            "cache_seed_strategy": args.cache_seed_strategy,
            "cache_modes": args.cache_mode_values,
            "timeout_seconds": args.timeout,
            "sample_interval_ms": args.sample_interval_ms,
            "cooldown_seconds": args.cooldown_seconds,
            "cooldown_timeout_seconds": args.cooldown_timeout,
            "max_load_per_logical_cpu": args.max_load_per_logical_cpu,
            "min_available_memory_gib": args.min_available_memory_gib,
            "max_batch_footprint_fraction": args.max_batch_footprint_fraction,
            "max_processes": args.max_processes,
            "checkpoint_output": str(checkpoint_output),
            "pure_performance_instrumentation": {
                "nswindow_dylib_injected": False,
                "windowserver_poller": False,
                "metal_diagnostics": False,
                "fixture_first_frame_marker": True,
            },
        },
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "mac_version": platform.mac_ver()[0],
            **host_snapshot(),
        },
        "resource_measurement": {
            "api": "public macOS libproc",
            "rss_threads_fds": "proc_pidinfo(PROC_PIDTASKINFO/PROC_PIDLISTFDS)",
            "physical_footprint_cpu": "proc_pid_rusage(RUSAGE_INFO_V4)",
            "gpu_memory": {
                "status": "unavailable",
                "reason": (
                    "no supported public per-process Metal allocation counter is used; "
                    "RSS and physical footprint are not GPU-memory substitutes"
                ),
            },
        },
        "cache_observability": {
            "direct_shader_cache_hit_counter": "unavailable",
            "method": (
                "measure cold population, verify nonempty same-path cache_before, then "
                "compare two or more warm rounds"
            ),
        },
        "preexisting_cache_roots": preexisting_cache_roots,
        "final_rgba8_sha256_values": hashes,
        "cache_comparisons": cache_comparisons(batches),
        "correctness_gate": correctness_gate,
        "batches": batches,
    }
    emit_result(result, json_output, markdown_output)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
