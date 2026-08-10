#!/usr/bin/env python3

from __future__ import annotations

import ctypes
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path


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


if __name__ == "__main__":
    unittest.main()
