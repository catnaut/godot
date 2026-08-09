#!/usr/bin/env python3

from __future__ import annotations

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import ModuleType


SCRIPT = Path(__file__).resolve().parents[1] / "validate_pre_present_capture.py"


def _load_validator() -> ModuleType:
    specification = importlib.util.spec_from_file_location("validate_pre_present_capture", SCRIPT)
    if specification is None or specification.loader is None:
        raise RuntimeError(f"cannot import {SCRIPT}")
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


VALIDATOR = _load_validator()


class PrePresentCaptureValidatorTest(unittest.TestCase):
    def _write_capture(self, directory: Path, count: int = 2) -> dict[str, object]:
        width = 320
        height = 240
        row_pitch = width * 4
        raw = bytearray([36, 36, 36, 255]) * (width * height)
        red_offset = (12 * width + 13) * 4
        raw[red_offset : red_offset + 4] = bytes([0, 0, 255, 255])
        blue_offset = (225 * width + 302) * 4
        raw[blue_offset : blue_offset + 4] = bytes([255, 0, 0, 255])
        digest = hashlib.sha256(raw).hexdigest()
        frames: list[dict[str, object]] = []
        for sequence in range(7, 7 + count):
            stem = f"frame_{sequence:06d}"
            frame: dict[str, object] = {
                "present_sequence": sequence,
                "raw_path": f"{stem}.raw",
                "metadata_path": f"{stem}.json",
                "raw_sha256": digest,
                "width": width,
                "height": height,
                "bytes_per_row": row_pitch,
                "tight_bytes_per_row": row_pitch,
                "staging_bytes_per_row": row_pitch,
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
                "command_buffer_status": "completed",
            }
            frames.append(frame)
            (directory / f"{stem}.raw").write_bytes(raw)
            sidecar = {
                "schema_version": 1,
                "source": "cametal_drawable_pre_present",
                "capture_source": "cametal_drawable_pre_present",
                "api": "CAMetalDrawable",
                "frame": frame,
            }
            (directory / f"{stem}.json").write_text(
                json.dumps(sidecar), encoding="utf-8"
            )
        manifest: dict[str, object] = {
            "schema_version": 1,
            "source": "cametal_drawable_pre_present",
            "capture_source": "cametal_drawable_pre_present",
            "api": "CAMetalDrawable",
            "capture_complete": True,
            "status": "completed",
            "configured_start_sequence": 3,
            "requested_count": count,
            "arm_file": "/private/tmp/capture.arm",
            "armed_at_present_sequence": 7,
            "selected_count": count,
            "pending_count": 0,
            "frames": frames,
        }
        (directory / "capture_manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        return manifest

    def test_accepts_complete_tight_bgra_capture_and_calibration(self) -> None:
        with tempfile.TemporaryDirectory(prefix="godot-pre-present-validator-") as temporary:
            directory = Path(temporary)
            self._write_capture(directory)
            result = VALIDATOR.validate_capture(
                directory,
                expect_count=2,
                calibration_sequence=8,
                require_red_blue=True,
            )
            self.assertTrue(result["ok"])
            self.assertEqual(result["present_sequences"], [7, 8])
            self.assertEqual(result["calibration"]["red_top_left_rgba8"], [255, 0, 0, 255])
            self.assertEqual(
                result["calibration"]["blue_bottom_right_rgba8"], [0, 0, 255, 255]
            )

    def test_rejects_raw_hash_mismatch(self) -> None:
        with tempfile.TemporaryDirectory(prefix="godot-pre-present-validator-") as temporary:
            directory = Path(temporary)
            self._write_capture(directory, count=1)
            raw_path = directory / "frame_000007.raw"
            raw = bytearray(raw_path.read_bytes())
            raw[0] ^= 0xFF
            raw_path.write_bytes(raw)
            with self.assertRaisesRegex(VALIDATOR.ValidationError, "SHA-256 mismatch"):
                VALIDATOR.validate_capture(directory)

    def test_rejects_unbounded_or_stale_frame_artifact(self) -> None:
        with tempfile.TemporaryDirectory(prefix="godot-pre-present-validator-") as temporary:
            directory = Path(temporary)
            self._write_capture(directory, count=1)
            (directory / "frame_999999.raw").write_bytes(b"stale")
            with self.assertRaisesRegex(VALIDATOR.ValidationError, "unreferenced"):
                VALIDATOR.validate_capture(directory)

    def test_rejects_unsafe_artifact_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="godot-pre-present-validator-") as temporary:
            directory = Path(temporary)
            manifest = self._write_capture(directory, count=1)
            frames = manifest["frames"]
            assert isinstance(frames, list)
            frame = frames[0]
            assert isinstance(frame, dict)
            frame["raw_path"] = "../frame_000007.raw"
            (directory / "capture_manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            with self.assertRaisesRegex(VALIDATOR.ValidationError, "must be exactly"):
                VALIDATOR.validate_capture(directory)


if __name__ == "__main__":
    unittest.main()
