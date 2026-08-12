"""Unit tests for bounded native-window control orchestration."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import run_controls

SCRIPT_DIR = Path(__file__).resolve().parent
BUILD_SCRIPT = SCRIPT_DIR / "build_window_probe.sh"


class RunControlsTests(unittest.TestCase):
    def _wait_for_path(self, path: Path, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if path.exists():
                return
            time.sleep(0.01)
        self.fail(f"timed out waiting for {path}")

    def test_hanging_control_is_killed_by_outer_timeout(self) -> None:
        with tempfile.TemporaryDirectory(prefix="godot-control-timeout-") as temporary:
            child_pid_path = Path(temporary) / "child.pid"
            command = [
                sys.executable,
                "-c",
                (
                    "import pathlib, subprocess, sys, time; "
                    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                    "pathlib.Path(sys.argv[1]).write_text(str(child.pid)); "
                    "time.sleep(60)"
                ),
                str(child_pid_path),
            ]
            started = time.monotonic()
            result = run_controls.run_case(command, 0.25)
            self.assertLess(time.monotonic() - started, 5.0)
            self.assertTrue(result["timed_out"])
            self.assertFalse(result["passed"])
            self.assertIn("timed out", result["failures"][0])
            child_pid = int(child_pid_path.read_text(encoding="utf-8"))
            with self.assertRaises(ProcessLookupError):
                os.kill(child_pid, 0)

    def test_nonzero_runner_cannot_report_success(self) -> None:
        result = run_controls.run_case(
            [
                sys.executable,
                "-c",
                "import sys; print('{\"passed\": true}'); sys.exit(3)",
            ],
            2.0,
        )
        self.assertFalse(result["passed"])
        self.assertEqual(result["runner_return_code"], 3)
        self.assertIn("exited with 3", result["failures"][-1])

    def _fake_tool_environment(self, root: Path) -> dict[str, str]:
        tools = root / "tools"
        tools.mkdir()
        fake_clang = tools / "fake-clang"
        fake_clang.write_text(
            "#!/bin/sh\n"
            "set -eu\n"
            "sleep 0.2\n"
            "output=\n"
            'while [ "$#" -gt 0 ]; do\n'
            '  if [ "$1" = -o ]; then shift; output=$1; fi\n'
            "  shift\n"
            "done\n"
            'test -n "$output"\n'
            ': > "$output"\n',
            encoding="utf-8",
        )
        fake_clang.chmod(0o700)
        fake_xcrun = tools / "xcrun"
        fake_xcrun.write_text(
            "#!/bin/sh\n"
            "set -eu\n"
            'if [ "${1:-}" = --find ]; then\n'
            "  printf '%s\\n' \"$FAKE_CLANG\"\n"
            'elif [ "${1:-}" = --sdk ]; then\n'
            "  printf '/\\n'\n"
            "else\n"
            "  exit 2\n"
            "fi\n",
            encoding="utf-8",
        )
        fake_xcrun.chmod(0o700)
        environment = os.environ.copy()
        environment["PATH"] = f"{tools}:{environment.get('PATH', '')}"
        environment["FAKE_CLANG"] = str(fake_clang)
        return environment

    def test_concurrent_builders_cannot_share_explicit_directory(self) -> None:
        with tempfile.TemporaryDirectory(prefix="godot-probe-build-test-") as temporary:
            root = Path(temporary)
            build_dir = root / "build"
            build_dir.mkdir()
            environment = self._fake_tool_environment(root)
            environment["GODOT_WINDOW_PROBE_BUILD_DIR"] = str(build_dir)
            first = subprocess.Popen(
                [str(BUILD_SCRIPT)],
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            time.sleep(0.05)
            second = subprocess.run(
                [str(BUILD_SCRIPT)],
                env=environment,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            first_stdout, first_stderr = first.communicate(timeout=5)
            self.assertEqual(first.returncode, 0, first_stderr)
            self.assertNotEqual(second.returncode, 0, second.stderr)
            self.assertTrue("must be empty" in second.stderr or "already in use" in second.stderr)
            self.assertEqual(Path(first_stdout.strip()), build_dir)
            self.assertTrue((build_dir / "libgodot_nswindow_probe.dylib").is_file())
            self.assertTrue((build_dir / "cg_window_probe").is_file())

    def test_failed_contender_cannot_release_another_builders_lock(self) -> None:
        with tempfile.TemporaryDirectory(prefix="godot-probe-lock-test-") as temporary:
            root = Path(temporary)
            build_dir = root / "build"
            build_dir.mkdir()
            environment = self._fake_tool_environment(root)
            environment["GODOT_WINDOW_PROBE_BUILD_DIR"] = str(build_dir)

            real_mkdir = shutil.which("mkdir")
            self.assertIsNotNone(real_mkdir)
            contender_waiting = root / "contender-waiting"
            holder_locked = root / "holder-locked"
            release_holder = root / "release-holder"
            fake_mkdir = root / "tools" / "mkdir"
            fake_mkdir.write_text(
                "#!/bin/sh\n"
                "set -eu\n"
                'wait_for_file() {\n'
                "  count=0\n"
                '  while [ ! -e "$1" ]; do\n'
                "    count=$((count + 1))\n"
                '    if [ "$count" -ge 500 ]; then exit 91; fi\n'
                "    sleep 0.01\n"
                "  done\n"
                "}\n"
                'case "$PROBE_TEST_ROLE" in\n'
                "  contender)\n"
                '    : > "$CONTENDER_WAITING"\n'
                '    wait_for_file "$HOLDER_LOCKED"\n'
                '    exec "$REAL_MKDIR" "$@"\n'
                "    ;;\n"
                "  holder)\n"
                '    wait_for_file "$CONTENDER_WAITING"\n'
                '    "$REAL_MKDIR" "$@"\n'
                '    : > "$HOLDER_LOCKED"\n'
                "    ;;\n"
                "  *)\n"
                '    exec "$REAL_MKDIR" "$@"\n'
                "    ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            fake_mkdir.chmod(0o700)

            fake_xcrun = root / "tools" / "xcrun"
            fake_xcrun.write_text(
                "#!/bin/sh\n"
                "set -eu\n"
                'if [ -n "${PROBE_ENTERED_PATH:-}" ]; then\n'
                '  : > "$PROBE_ENTERED_PATH"\n'
                "fi\n"
                'if [ "${PROBE_TEST_ROLE:-}" = holder ]; then\n'
                "  count=0\n"
                '  while [ ! -e "$RELEASE_HOLDER" ]; do\n'
                "    count=$((count + 1))\n"
                '    if [ "$count" -ge 500 ]; then exit 92; fi\n'
                "    sleep 0.01\n"
                "  done\n"
                "fi\n"
                'if [ "${1:-}" = --find ]; then\n'
                "  printf '%s\\n' \"$FAKE_CLANG\"\n"
                'elif [ "${1:-}" = --sdk ]; then\n'
                "  printf '/\\n'\n"
                "else\n"
                "  exit 2\n"
                "fi\n",
                encoding="utf-8",
            )
            fake_xcrun.chmod(0o700)

            environment.update(
                {
                    "CONTENDER_WAITING": str(contender_waiting),
                    "HOLDER_LOCKED": str(holder_locked),
                    "RELEASE_HOLDER": str(release_holder),
                    "REAL_MKDIR": real_mkdir or "",
                }
            )

            def launch(role: str) -> tuple[subprocess.Popen[str], Path]:
                entered = root / f"{role}-entered"
                role_environment = environment.copy()
                role_environment["PROBE_TEST_ROLE"] = role
                role_environment["PROBE_ENTERED_PATH"] = str(entered)
                process = subprocess.Popen(
                    [str(BUILD_SCRIPT)],
                    env=role_environment,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=True,
                )
                return process, entered

            contender, contender_entered = launch("contender")
            self._wait_for_path(contender_waiting)
            holder, holder_entered = launch("holder")
            try:
                contender_stdout, contender_stderr = contender.communicate(timeout=5)
                self.assertNotEqual(contender.returncode, 0, contender_stdout)
                self.assertIn("already in use", contender_stderr)
                self._wait_for_path(holder_entered)
                self.assertTrue(holder_locked.is_file())
                self.assertFalse(contender_entered.exists())

                third, third_entered = launch("third")
                third_stdout, third_stderr = third.communicate(timeout=5)
                self.assertFalse(third_entered.exists())
                self.assertNotEqual(third.returncode, 0, third_stdout)
                self.assertIn("must be empty", third_stderr)
                self.assertTrue((build_dir / ".godot-window-probe-build-lock").is_dir())
                self.assertIsNone(holder.poll())
            finally:
                release_holder.touch()

            holder_stdout, holder_stderr = holder.communicate(timeout=5)
            self.assertEqual(holder.returncode, 0, holder_stderr)
            self.assertEqual(Path(holder_stdout.strip()), build_dir)

    def test_implicit_build_directory_is_removed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="godot-probe-build-test-") as temporary:
            root = Path(temporary)
            environment = self._fake_tool_environment(root)
            environment["TMPDIR"] = str(root)
            environment.pop("GODOT_WINDOW_PROBE_BUILD_DIR", None)
            completed = subprocess.run(
                [str(BUILD_SCRIPT)],
                env=environment,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            ephemeral_build_dir = Path(completed.stdout.strip())
            self.assertFalse(ephemeral_build_dir.exists())


if __name__ == "__main__":
    unittest.main()
