#!/usr/bin/env python3

from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from final_output_parity import (
    EXPECTED_SDR_METADATA,
    OFFSCREEN_SOURCE,
    WINDOW_REFERENCE_API,
    WINDOW_REFERENCE_SOURCE,
    ParityContractError,
    canonicalize_bgra8_rows,
    compare_final_outputs,
    load_window_reference,
)
from run_gpu_fixture import (
    WINDOW_CAPTURE_ARM_FILE_ENV,
    WINDOW_CAPTURE_COUNT_ENV,
    WINDOW_CAPTURE_DIR_ENV,
    WINDOW_CAPTURE_ENV,
    WINDOW_CAPTURE_ENVIRONMENT,
    build_case_environment,
    run_case,
)


def rgba_to_bgra(rgba: bytes) -> bytes:
    result = bytearray(len(rgba))
    for offset in range(0, len(rgba), 4):
        red, green, blue, alpha = rgba[offset : offset + 4]
        result[offset : offset + 4] = bytes((blue, green, red, alpha))
    return bytes(result)


class FinalOutputParityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory(
            prefix="godot-final-output-parity-test-"
        )
        self.root = Path(self.temporary_directory.name)
        self.arm_file = self.root / "fixture.arm"
        self.arm_file.write_text("armed\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def _frame(self, sequence: int, rgba: bytes) -> dict[str, Any]:
        raw = rgba_to_bgra(rgba)
        raw_name = f"frame_{sequence:06d}.raw"
        (self.root / raw_name).write_bytes(raw)
        return {
            "present_sequence": sequence,
            "raw_path": raw_name,
            "raw_sha256": hashlib.sha256(raw).hexdigest(),
            "width": 2,
            "height": 2,
            "bytes_per_row": 8,
            "tight_bytes_per_row": 8,
            "staging_bytes_per_row": 256,
            "pixel_format": "MTLPixelFormatBGRA8Unorm",
            "pixel_format_value": 80,
            "rd_format": "DATA_FORMAT_B8G8R8A8_UNORM",
            "component_type": "UNORM",
            "component_bits": 8,
            "channel_order": "BGRA",
            "orientation": "top_to_bottom",
            "color_space": "COLOR_SPACE_REC709_NONLINEAR_SRGB",
            "hdr_enabled": False,
            "hdr_reference_luminance_nits": 200.0,
            "hdr_linear_luminance_scale": 200.0,
            "hdr_max_luminance_nits": 1000.0,
            "hdr_max_linear_output_value": 5.0,
            "pre_rotation_degrees": 0,
            "stage": "after_final_blit_before_present",
            "completed": True,
            "status": "completed",
        }

    def _write_manifest(self, frames: list[dict[str, Any]]) -> Path:
        manifest = {
            "schema_version": 1,
            "source": WINDOW_REFERENCE_SOURCE,
            "capture_source": WINDOW_REFERENCE_SOURCE,
            "api": WINDOW_REFERENCE_API,
            "capture_complete": True,
            "configured_start_sequence": 1,
            "requested_count": len(frames),
            "arm_file": str(self.arm_file),
            "armed_at_present_sequence": frames[0]["present_sequence"],
            "frames": frames,
        }
        path = self.root / "capture_manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return path

    def test_bgra_row_pitch_is_removed_without_flip_or_gamma(self) -> None:
        # Two pixels followed by four padding bytes on each stored row.
        raw = bytes(
            [
                30,
                20,
                10,
                255,
                70,
                60,
                50,
                128,
                1,
                2,
                3,
                4,
                110,
                100,
                90,
                64,
                150,
                140,
                130,
                0,
                5,
                6,
                7,
                8,
            ]
        )
        self.assertEqual(
            canonicalize_bgra8_rows(raw, 2, 2, 12),
            bytes(
                [
                    10,
                    20,
                    30,
                    255,
                    50,
                    60,
                    70,
                    128,
                    90,
                    100,
                    110,
                    64,
                    130,
                    140,
                    150,
                    0,
                ]
            ),
        )

    def test_stable_selection_uses_only_window_hashes(self) -> None:
        rgba = bytes(range(16))
        frames = [self._frame(sequence, rgba) for sequence in range(7, 11)]
        manifest = self._write_manifest(frames)
        canonical = self.root / "selected.rgba8"
        result = load_window_reference(
            manifest,
            canonical,
            stable_frame_count=3,
            expected_size=(2, 2),
            expected_arm_file=self.arm_file,
        )
        self.assertEqual(result["selection"]["selected_present_sequence"], 9)
        self.assertFalse(result["selection"]["candidate_pixels_consulted"])
        self.assertEqual(canonical.read_bytes(), rgba)
        self.assertEqual(result["capture_source"], WINDOW_REFERENCE_SOURCE)

    def test_explicit_sequence_is_unique_and_authoritative(self) -> None:
        first = bytes(range(16))
        second = bytes(reversed(range(16)))
        frames = [self._frame(20, first), self._frame(21, second)]
        result = load_window_reference(
            self._write_manifest(frames),
            self.root / "explicit.rgba8",
            stable_frame_count=2,
            explicit_present_sequence=21,
            expected_arm_file=self.arm_file,
        )
        self.assertEqual(result["selection"]["strategy"], "explicit_present_sequence")
        self.assertEqual((self.root / "explicit.rgba8").read_bytes(), second)

    def test_different_stable_epochs_are_ambiguous(self) -> None:
        first = bytes(range(16))
        second = bytes(reversed(range(16)))
        frames = [
            self._frame(30, first),
            self._frame(31, first),
            self._frame(32, second),
            self._frame(33, second),
        ]
        with self.assertRaisesRegex(ParityContractError, "multiple stable runs"):
            load_window_reference(
                self._write_manifest(frames),
                self.root / "ambiguous.rgba8",
                stable_frame_count=2,
                expected_arm_file=self.arm_file,
            )

    def test_manifest_rejects_non_drawable_final_references(self) -> None:
        frames = [self._frame(sequence, bytes(range(16))) for sequence in range(40, 43)]
        for forbidden_source in (
            "coregraphics_window_screenshot",
            "root_viewport_pre_final_blit",
            "final_blit_mirror",
        ):
            with self.subTest(source=forbidden_source):
                manifest_path = self._write_manifest(frames)
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["source"] = forbidden_source
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaisesRegex(ParityContractError, "window manifest source"):
                    load_window_reference(
                        manifest_path,
                        self.root / "forbidden.rgba8",
                        stable_frame_count=3,
                        expected_arm_file=self.arm_file,
                    )

    def _comparison_artifacts(self, rgba: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
        reference_path = self.root / "reference.rgba8"
        candidate_path = self.root / "candidate.rgba8"
        reference_path.write_bytes(rgba)
        candidate_path.write_bytes(rgba)
        metadata = {"width": 2, "height": 2, **EXPECTED_SDR_METADATA}
        reference = {
            "capture_source": WINDOW_REFERENCE_SOURCE,
            "capture_api": WINDOW_REFERENCE_API,
            "raw_sha256": "0" * 64,
            "rgba8_sha256": hashlib.sha256(rgba).hexdigest(),
            "rgba8_path": str(reference_path),
            "parity_metadata": metadata,
        }
        candidate = {
            "capture_source": OFFSCREEN_SOURCE,
            "rgba8_sha256": hashlib.sha256(rgba).hexdigest(),
            "rgba8_path": str(candidate_path),
            "parity_metadata": copy.deepcopy(metadata),
        }
        return reference, candidate

    def test_metadata_mismatch_short_circuits_pixel_comparison(self) -> None:
        reference, candidate = self._comparison_artifacts(bytes(range(16)))
        candidate["parity_metadata"]["color_space"] = "COLOR_SPACE_REC709_LINEAR"
        comparison = compare_final_outputs(reference, candidate, 3, 0.25, 0.999)
        self.assertFalse(comparison["passed"])
        self.assertFalse(comparison["metadata_match"])
        self.assertFalse(comparison["pixel_comparison_performed"])

    def test_exact_final_outputs_report_all_metrics(self) -> None:
        reference, candidate = self._comparison_artifacts(bytes(range(16)))
        comparison = compare_final_outputs(reference, candidate, 0, 0.0, 1.0)
        self.assertTrue(comparison["passed"])
        self.assertTrue(comparison["exact_pixels"])
        self.assertEqual(comparison["mean_absolute_error"], 0.0)
        self.assertEqual(comparison["root_mean_square_error"], 0.0)
        self.assertEqual(comparison["max_absolute_error"], 0)
        self.assertEqual(comparison["exact_pixel_ratio"], 1.0)
        self.assertEqual(comparison["within_tolerance_pixel_ratio"], 1.0)
        self.assertEqual(comparison["window_reference"], WINDOW_REFERENCE_SOURCE)
        self.assertEqual(comparison["window_reference_api"], WINDOW_REFERENCE_API)
        self.assertEqual(comparison["offscreen_source"], OFFSCREEN_SOURCE)

    def test_uncaptured_window_strips_inherited_capture_opt_in(self) -> None:
        inherited = {variable: "inherited" for variable in WINDOW_CAPTURE_ENVIRONMENT}
        with mock.patch.dict(os.environ, inherited, clear=False):
            environment, coordination = build_case_environment(
                "window", self.root, False, 4
            )
        self.assertFalse(coordination["requested"])
        for variable in WINDOW_CAPTURE_ENVIRONMENT:
            self.assertNotIn(variable, environment)

    def test_requested_window_capture_uses_isolated_armed_directory(self) -> None:
        environment, coordination = build_case_environment(
            "window", self.root, True, 4
        )
        capture_dir = Path(coordination["capture_dir"])
        arm_file = Path(coordination["arm_file"])
        self.assertTrue(capture_dir.is_dir())
        self.assertFalse(arm_file.exists())
        self.assertEqual(environment[WINDOW_CAPTURE_ENV], "1")
        self.assertEqual(environment[WINDOW_CAPTURE_DIR_ENV], str(capture_dir))
        self.assertEqual(environment[WINDOW_CAPTURE_COUNT_ENV], "4")
        self.assertEqual(environment[WINDOW_CAPTURE_ARM_FILE_ENV], str(arm_file))

    def test_run_case_retains_hard_timeout_and_process_group_cleanup(self) -> None:
        fake_godot = self.root / "fake-godot"
        fake_godot.write_text("#!/bin/sh\nsleep 60 &\nwait\n", encoding="utf-8")
        fake_godot.chmod(0o755)
        result = run_case(
            fake_godot,
            self.root,
            "window",
            self.root / "timeout-case",
            0.05,
            [],
            False,
            False,
            4,
            3,
            None,
        )
        self.assertEqual(result["status"], "fail")
        self.assertTrue(result["process"]["timed_out"])
        self.assertTrue(result["process"]["terminated_by_runner"])
        self.assertIsNotNone(result["process"]["exit_code"])


if __name__ == "__main__":
    unittest.main()
