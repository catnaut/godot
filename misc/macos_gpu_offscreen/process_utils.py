"""Bounded subprocess execution with process-group cleanup."""

from __future__ import annotations

import math
import os
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

DEFAULT_TERMINATION_GRACE_SECONDS = 2.0


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool


def _signal_process_group(process: subprocess.Popen[str], value: signal.Signals) -> None:
    try:
        os.killpg(process.pid, value)
    except ProcessLookupError:
        pass


def _timeout_output(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value


def run_process(
    command: Sequence[str],
    timeout: float,
    *,
    environment: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    termination_grace: float = DEFAULT_TERMINATION_GRACE_SECONDS,
) -> CommandResult:
    """Run a command with a hard timeout and reap its whole process group."""

    if not math.isfinite(timeout) or timeout <= 0 or not math.isfinite(termination_grace) or termination_grace <= 0:
        raise ValueError("timeouts must be positive")

    process = subprocess.Popen(
        list(command),
        cwd=cwd,
        env=dict(environment) if environment is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    stdout = ""
    stderr = ""
    timed_out = False
    try:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _signal_process_group(process, signal.SIGTERM)
            try:
                stdout, stderr = process.communicate(timeout=termination_grace)
            except subprocess.TimeoutExpired:
                _signal_process_group(process, signal.SIGKILL)
                try:
                    stdout, stderr = process.communicate(timeout=termination_grace)
                except subprocess.TimeoutExpired as error:
                    # A descendant would have to escape the process group while
                    # retaining a pipe to reach this path. Close the pipes so it
                    # cannot defeat the hard timeout, then reap the direct child.
                    stdout = _timeout_output(error.stdout)
                    stderr = _timeout_output(error.stderr)
                    if process.stdout is not None:
                        process.stdout.close()
                    if process.stderr is not None:
                        process.stderr.close()
                    process.wait(timeout=termination_grace)
    finally:
        if process.poll() is None:
            _signal_process_group(process, signal.SIGKILL)
            process.wait(timeout=termination_grace)

    if process.returncode is None:
        raise RuntimeError("subprocess was not reaped")
    return CommandResult(process.returncode, stdout, stderr, timed_out)
