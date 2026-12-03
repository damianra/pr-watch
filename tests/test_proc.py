"""FR-D4 — proc.run: argv-only, timeout kills the process group."""

from __future__ import annotations

import time

import pytest

from pr_watch import proc


def test_run_echo():
    res = proc.run(["echo", "hello"])
    assert res.exit_code == 0 and res.stdout.strip() == "hello"
    assert res.argv == ("echo", "hello")
    assert res.duration_s >= 0


def test_run_env_and_cwd(tmp_path):
    res = proc.run(["sh", "-c", "echo $MARKER"],
                   env={"PATH": "/usr/bin:/bin", "MARKER": "yes"})
    assert res.stdout.strip() == "yes"
    res = proc.run(["pwd"], cwd=tmp_path)
    assert res.stdout.strip() == str(tmp_path)


def test_run_input():
    res = proc.run(["cat"], input_text="piped\n")
    assert res.stdout == "piped\n"


def test_timeout_kills_group():
    start = time.monotonic()
    res = proc.run(["sleep", "30"], timeout=0.2)
    assert res.timed_out and res.exit_code != 0
    assert time.monotonic() - start < 5   # killed, not waited


def test_empty_argv_raises():
    with pytest.raises(ValueError):
        proc.run([])


def test_nice_best_effort():
    # nice is relative to the parent and clamps at 19 — assert the
    # effective result (the suite itself runs niced inside bwrap).
    base = proc.run(["sh", "-c", "nice"],
                    env={"PATH": "/usr/bin:/bin"})
    niced = proc.run(["sh", "-c", "nice"],
                     env={"PATH": "/usr/bin:/bin"}, nice=10)
    assert int(niced.stdout.strip()) == min(19,
                                            int(base.stdout.strip()) + 10)
