"""FR-D4/FR-R2/R3 — argv-only subprocess helper.

Every subprocess in pr-watch is an argv list — ``shell=True`` is
forbidden repo-wide. Children spawn in a new session (``os.setsid``)
so their whole process group can be killed on timeout, and are
deprioritized via ``nice`` best-effort (FR-R2).
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ProcResult:
    argv: tuple[str, ...]
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_s: float
    pgid: int = 0


def run(argv: list[str] | tuple[str, ...],
        *,
        env: dict[str, str] | None = None,
        cwd: Path | str | None = None,
        timeout: float = 60,
        nice: int | None = None,
        input_text: str | None = None) -> ProcResult:
    """Run ``argv``; on timeout SIGKILL the whole process group."""
    argv = tuple(str(a) for a in argv)
    if not argv:
        raise ValueError("argv must be a non-empty list")

    def _preexec() -> None:
        os.setsid()                       # pgid == child pid
        if nice:
            try:
                os.nice(nice)             # FR-R2, best-effort
            except OSError:
                pass

    start = time.monotonic()
    proc = subprocess.Popen(
        list(argv), stdin=subprocess.PIPE if input_text is not None
        else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env, cwd=cwd, text=True,
        preexec_fn=_preexec)
    pgid = proc.pid          # setsid in _preexec makes pgid == pid
    try:
        out, err = proc.communicate(input=input_text, timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        out, err = proc.communicate()
    except BaseException:
        # any other failure (KeyboardInterrupt, OOM, …) must not leave
        # the child process group running
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        raise
    return ProcResult(
        argv=argv, exit_code=proc.returncode if proc.returncode is not None else -1,
        stdout=out or "", stderr=err or "", timed_out=timed_out,
        duration_s=round(time.monotonic() - start, 3),
        pgid=pgid)
