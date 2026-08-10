#!/usr/bin/env python3

"""Unit tests for strict macOS GPU offscreen concurrency validation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import run_concurrency_stress as runner


class ActivationPolicyValidationTests(unittest.TestCase):
    def _validate(self, result: dict[str, object]) -> list[str]:
        with tempfile.TemporaryDirectory(
            prefix="godot-cg-policy-test-", dir="/private/tmp"
        ) as temporary_dir:
            case_dir = Path(temporary_dir)
            project = runner.ProjectSpec(
                path=case_dir,
                cache_name="synthetic",
                user_cache_path=case_dir / "cache",
                role="shared",
                slot=None,
            )
            case = runner.RunningCase(
                case_id="synthetic",
                cache_mode="shared",
                round_index=1,
                process_index=1,
                project=project,
                case_dir=case_dir,
                command=[],
                process=None,
                cg_process=SimpleNamespace(returncode=0),
                started_at=0.0,
            )
            (case_dir / "cg_window_probe.stdout").write_text(
                json.dumps(result) + "\n", encoding="utf-8"
            )
            _parsed, failures = runner.validate_cg_probe(case)
            return failures

    @staticmethod
    def _passing_result() -> dict[str, object]:
        return {
            "schema_version": 2,
            "matched": True,
            "query_failed": False,
            "max_all_window_count": 0,
            "max_onscreen_window_count": 0,
            "ever_all_window_ids": [],
            "ever_onscreen_window_ids": [],
            "ever_active": False,
            "ever_frontmost": False,
            "running_application_observed": True,
            "activation_policies": [runner.NS_APPLICATION_ACTIVATION_POLICY_PROHIBITED],
            "transient_unavailable_activation_policy_samples": 1,
            "unexpected_activation_policy_values": [],
        }

    def test_transient_unavailable_sample_does_not_impersonate_policy(self) -> None:
        self.assertEqual(self._validate(self._passing_result()), [])

    def test_regular_or_accessory_policy_still_fails(self) -> None:
        for policy in (0, 1):
            with self.subTest(policy=policy):
                result = self._passing_result()
                result["activation_policies"] = [
                    policy,
                    runner.NS_APPLICATION_ACTIVATION_POLICY_PROHIBITED,
                ]
                failures = self._validate(result)
                self.assertTrue(
                    any("consistently prohibited" in failure for failure in failures),
                    failures,
                )

    def test_undocumented_policy_value_fails(self) -> None:
        result = self._passing_result()
        result["unexpected_activation_policy_values"] = [7]
        failures = self._validate(result)
        self.assertTrue(
            any("undocumented activation policy" in failure for failure in failures),
            failures,
        )

    def test_transient_only_without_prohibited_policy_fails(self) -> None:
        result = self._passing_result()
        result["activation_policies"] = []
        failures = self._validate(result)
        self.assertTrue(
            any("consistently prohibited" in failure for failure in failures),
            failures,
        )


if __name__ == "__main__":
    unittest.main()
