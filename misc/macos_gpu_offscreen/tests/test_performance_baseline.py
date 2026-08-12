#!/usr/bin/env python3

from __future__ import annotations

import ctypes
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))

import run_performance_baseline as baseline  # noqa: E402
from run_concurrency_stress import prepare_project  # noqa: E402


class PerformanceBaselineTest(unittest.TestCase):
    def test_public_libproc_struct_layout_matches_macos_sdk(self) -> None:
        self.assertEqual(ctypes.sizeof(baseline.ProcTaskInfo), 96)
        self.assertEqual(ctypes.sizeof(baseline.RUsageInfoV4), 296)

    def test_percent_change_preserves_improvement_sign(self) -> None:
        self.assertEqual(baseline.percent_change(2.0, 1.5), -25.0)
        self.assertEqual(baseline.percent_change(2.0, 2.5), 25.0)
        self.assertIsNone(baseline.percent_change(0.0, 1.0))

    def test_launch_target_preserves_minimum_actual_spacing(self) -> None:
        batch_started = 100.0
        self.assertEqual(
            baseline.launch_target_monotonic(batch_started, None, 250.0),
            batch_started,
        )
        self.assertAlmostEqual(
            baseline.launch_target_monotonic(batch_started, 100.137, 250.0),
            100.387,
        )
        self.assertAlmostEqual(
            baseline.launch_target_monotonic(batch_started, 100.137, 0.0),
            100.137,
        )

    def test_launch_controls_default_to_existing_immediate_behavior(self) -> None:
        with mock.patch.object(
            sys,
            "argv",
            [
                "run_performance_baseline.py",
                "--godot",
                "godot",
                "--output-dir",
                "out",
                "--timeout",
                "10",
                "--rounds",
                "1",
            ],
        ):
            args = baseline.parse_args()
        self.assertEqual(args.launch_stagger_ms, 0.0)
        self.assertEqual(args.launch_gate, "none")
        self.assertEqual(args.rounds, 1)

    def test_correctness_runner_timeout_is_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="godot-perf-correctness-") as temporary:
            root = Path(temporary)
            output_dir = root / "output"
            output_dir.mkdir()
            args = SimpleNamespace(
                correctness_probe_build_dir=root / "probes",
                project=root / "project",
                correctness_processes=4,
                correctness_runner_timeout=0.25,
                timeout=1.0,
            )
            timed_out = SimpleNamespace(
                returncode=-15,
                stdout="",
                stderr="",
                timed_out=True,
            )
            with mock.patch.object(
                baseline, "run_process", return_value=timed_out
            ) as run_process:
                result = baseline.run_correctness_gate(
                    Path("/synthetic/godot"), output_dir, args
                )
            self.assertIsNotNone(result)
            self.assertTrue(result["timed_out"])
            self.assertFalse(result["passed"])
            self.assertEqual(result["timeout_seconds"], 0.25)
            self.assertEqual(run_process.call_args.args[1], 0.25)

    def test_first_frame_launch_gate_is_fail_closed(self) -> None:
        running = SimpleNamespace(poll=lambda: None)
        predecessor = SimpleNamespace(
            case_id="p01", first_frame_record=None, process=running
        )
        self.assertEqual(
            baseline.launch_gate_state(predecessor, "none", 1.0, 2.0),
            ("ready", ""),
        )
        self.assertEqual(
            baseline.launch_gate_state(predecessor, "first-frame", 1.0, 2.0),
            ("waiting", ""),
        )
        status, failure = baseline.launch_gate_state(
            predecessor, "first-frame", 2.0, 2.0
        )
        self.assertEqual(status, "failed")
        self.assertIn("before timeout", failure)

        predecessor.first_frame_record = {
            "schema": baseline.FIRST_FRAME_MARKER_SCHEMA
        }
        self.assertEqual(
            baseline.launch_gate_state(predecessor, "first-frame", 2.0, 2.0),
            ("ready", ""),
        )

        predecessor.first_frame_record = {"schema": "wrong"}
        predecessor.process = SimpleNamespace(poll=lambda: 0)
        status, failure = baseline.launch_gate_state(
            predecessor, "first-frame", 1.0, 2.0
        )
        self.assertEqual(status, "failed")
        self.assertIn("exited before a valid", failure)

    def test_active_load_guard_stops_launched_processes(self) -> None:
        args = SimpleNamespace(
            max_batch_footprint_fraction=0.7,
            max_load_per_logical_cpu=1.5,
        )
        state = baseline.new_monitor_state(args)
        case = SimpleNamespace(
            marker_path=Path("unused"),
            first_frame_record=None,
            ended_monotonic=None,
            process=SimpleNamespace(pid=123, poll=lambda: None),
            observe_marker=lambda _now: None,
            add_sample=lambda _sample, _now: None,
        )
        metrics = SimpleNamespace(sample=lambda _pid: None)
        with mock.patch.object(
            baseline.os,
            "getloadavg",
            return_value=(state["hard_load_average_1m_limit"] + 0.5, 0.0, 0.0),
        ):
            all_done = baseline.sample_monitor_state([case], args, metrics, state)
        self.assertFalse(all_done)
        self.assertIn("active-batch 1m load", state["safety_failure"])

    def test_prepare_project_seeds_valid_empty_global_class_cache(self) -> None:
        source = SCRIPT_DIR / "fixtures" / "gpu_validation"
        with tempfile.TemporaryDirectory(prefix="godot-perf-project-") as temporary:
            destination = Path(temporary) / "project"
            prepared = prepare_project(
                source, destination, "GodotOffscreenPerfUnitTest", "shared", None
            )
            cache = destination / ".godot" / "global_script_class_cache.cfg"
            self.assertEqual(cache.read_text(encoding="utf-8"), "list=[]\n")
            self.assertEqual(prepared.path, destination)
            project_text = (destination / "project.godot").read_text(encoding="utf-8")
            self.assertIn("shader_compiler/shader_cache/enabled=true", project_text)

    def test_first_frame_marker_retries_partial_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="godot-perf-marker-") as temporary:
            directory = Path(temporary)
            marker = directory / "first_frame.json"
            marker.write_text("", encoding="utf-8")
            project = baseline.ProjectSpec(
                directory, "unit", directory / "user", "shared", None
            )
            case = baseline.RunningCase(
                case_id="unit",
                case_dir=directory,
                project=project,
                command=[],
                process=None,  # type: ignore[arg-type]
                started_monotonic=time.monotonic(),
                started_wall_ns=time.time_ns(),
                marker_path=marker,
            )
            case.observe_marker(time.monotonic())
            self.assertIsNone(case.first_frame_record)
            self.assertEqual(case.failures, [])
            expected = {
                "schema": baseline.FIRST_FRAME_MARKER_SCHEMA,
                "ticks_usec": 123,
                "frame": 1,
            }
            marker.write_text(json.dumps(expected), encoding="utf-8")
            case.observe_marker(time.monotonic())
            self.assertEqual(case.first_frame_record, expected)

    def test_parse_metal_diagnostics_accepts_one_exit_report(self) -> None:
        expected = {
            "schema": baseline.METAL_DIAGNOSTIC_SCHEMA,
            "metal_render_pipeline_creates_total": 12,
        }
        report, failures = baseline.parse_metal_diagnostics(
            "ordinary output\n", json.dumps(expected) + "\n"
        )
        self.assertEqual(report, expected)
        self.assertEqual(failures, [])

    def test_parse_metal_diagnostics_rejects_missing_or_unknown_schema(self) -> None:
        report, failures = baseline.parse_metal_diagnostics("", "")
        self.assertIsNone(report)
        self.assertEqual(failures, ["expected one Metal diagnostic report, found 0"])

        report, failures = baseline.parse_metal_diagnostics(
            json.dumps({"schema": "godot_metal_runtime_diagnostics_v2"}), ""
        )
        self.assertIsNone(report)
        self.assertEqual(len(failures), 2)
        self.assertIn("unknown Metal diagnostic schema", failures[0])


if __name__ == "__main__":
    unittest.main()
