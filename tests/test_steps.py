"""FR-D2..D8 — step contract, resolution, sandbox argv, execution."""

from __future__ import annotations

import pytest

from pr_watch import config as cfg
from pr_watch import proc
from pr_watch import steps


@pytest.fixture
def wt(tmp_path):
    return tmp_path


def _watched(**kw):
    return cfg.WatchedRepo(name="a/b", **kw)


# ---- contract parsing -------------------------------------------------

def test_load_contract_valid(wt):
    (wt / "pr-watch.yaml").write_text("""
steps:
  - {name: t, argv: [pytest, -q], timeout: 60, required: true, net: true}
  - argv: [make, check]
""")
    s, err = steps.load_contract(wt)
    assert err is None and len(s) == 2
    assert s[0].required and s[0].net and s[0].timeout == 60
    assert s[1].name == "step-2" and not s[1].required


def test_load_contract_errors(wt):
    assert steps.load_contract(wt) == ([], None)          # absent
    (wt / "pr-watch.yaml").write_text("steps: notalist\n")
    s, err = steps.load_contract(wt)
    assert s == [] and "list" in err
    (wt / "pr-watch.yaml").write_text("steps: [{name: x}]\n")
    s, err = steps.load_contract(wt)
    assert s == [] and "argv" in err


# ---- resolution order + FR-D7 ------------------------------------------

def test_resolve_order(wt):
    conf = cfg.Config(github_user="x")
    w = _watched(validate_command=("make", "test"))
    (wt / "pr-watch.yaml").write_text("steps: [{argv: [t]}]\n")
    steps_l, src, _ = steps.resolve(conf, w, wt, ["a.py"])
    assert src == "contract" and steps_l[0].argv == ("t",)
    (wt / "pr-watch.yaml").unlink()
    steps_l, src, _ = steps.resolve(conf, w, wt, ["a.py"])
    assert src == "validate_command"
    w2 = _watched()
    steps_l, src, _ = steps.resolve(conf, w2, wt, ["a.py"])
    assert src == "none" and steps_l == []


def test_autodetect_package_managers(wt):
    (wt / "pnpm-lock.yaml").write_text("lockfileVersion: 9")
    (wt / "package.json").write_text('{"packageManager": "pnpm@9"}')
    s = steps.autodetect(wt)
    assert s[0].argv == ("pnpm", "test") and len(s) == 1  # no npm dup


def test_docs_only_skips_fallback(wt):
    (wt / "package.json").write_text("{}")
    conf = cfg.Config(github_user="x")
    s, src, note = steps.resolve(conf, _watched(), wt,
                                 ["README.md", "docs/x.md"])
    assert s == [] and "docs-only" in note
    # but an explicit contract still runs
    (wt / "pr-watch.yaml").write_text("steps: [{argv: [t]}]\n")
    s, src, _ = steps.resolve(conf, _watched(), wt, ["README.md"])
    assert src == "contract" and s


# ---- sandbox argv -------------------------------------------------------

def test_bwrap_argv_shape(wt):
    cache = wt / "cache"; cache.mkdir()
    argv = steps._bwrap_argv(
        steps.Step("t", ("pytest",), net=False), wt,
        {"PATH": "/usr/bin"}, (str(cache), "/nonexistent/dir"))
    joined = " ".join(argv)
    assert argv[0] == "bwrap" and "--unshare-net" in argv
    assert "--clearenv" in argv and f"--bind {wt} /tmp/work" in joined
    assert f"--bind {cache} {cache}" in joined
    assert "/nonexistent/dir" not in joined          # skipped, not fatal
    # scrubbed env only — GH_TOKEN never reaches --setenv
    senv = cfg.step_env({"GH_TOKEN": "leak", "PATH": "/usr/bin"},
                        extra={"HOME": "/tmp"})
    argv2 = " ".join(steps._bwrap_argv(
        steps.Step("t", ("x",)), wt, senv, ()))
    assert "leak" not in argv2 and "--setenv GH_TOKEN" not in argv2


def test_docker_argv_caps(wt):
    cont = cfg.ContainerLimits(image="img:1", cpus="1.5",
                               memory="2g", pids=64)
    argv = steps._docker_argv(steps.Step("t", ("pytest",), net=True),
                              wt, {"PATH": "/usr/bin"}, cont)
    joined = " ".join(argv)
    assert "--network bridge" in joined and "--cpus 1.5" in joined
    assert "--memory 2g" in joined and "--pids-limit 64" in joined
    assert argv[-1] == "pytest" and "img:1" in argv


def test_scope_wrap_caps():
    cont = cfg.ContainerLimits(cpus="2.0", memory="4g")
    argv = steps._scope_wrap(["pytest"], cont)
    assert argv[0] == "systemd-run"
    assert "CPUQuota=200%" in argv and "MemoryMax=4g" in argv


# ---- execution ----------------------------------------------------------

def test_run_steps_findings_and_scope(wt, monkeypatch):
    (wt / "pr-watch.yaml").write_text("""steps:
  - {name: unit, argv: [pytest, -q], required: true, scope: related}
""")
    conf = cfg.Config(github_user="x")
    captured = {}

    def fake_run(argv, **kw):
        captured["argv"] = argv
        return proc.ProcResult(argv=tuple(argv), exit_code=1,
                               stdout="1 failed", stderr="",
                               timed_out=False, duration_s=1.0)

    monkeypatch.setattr(steps.proc, "run", fake_run)
    sig = {"related_tests": [{"source": "a.py",
                              "tests": ["tests/test_a.py"],
                              "test_changed": True}]}
    out = steps.run_steps(conf, _watched(sandbox="none"), wt, {},
                          ["a.py"], sig)
    assert captured["argv"][-1] == "tests/test_a.py"   # FR-D7 append
    assert out.results[0].exit_code == 1
    blockers = [f for f in out.findings if f["severity"] == "blocker"]
    assert blockers and "unit" in blockers[0]["name"]   # required fail
    assert not out.sandboxed


def test_run_steps_none_tier_scrubs_env(wt, monkeypatch):
    """FR-D5 — sandbox: none must NOT inherit GH_TOKEN."""
    (wt / "pr-watch.yaml").write_text("steps: [{argv: [x]}]\n")
    conf = cfg.Config(github_user="x")
    captured = {}

    def fake_run(argv, **kw):
        captured.update(kw)
        return proc.ProcResult(argv=tuple(argv), exit_code=0,
                               stdout="ok", stderr="", timed_out=False,
                               duration_s=0.1)

    monkeypatch.setattr(steps.proc, "run", fake_run)
    out = steps.run_steps(conf, _watched(sandbox="none"), wt,
                          {"GH_TOKEN": "secret", "PATH": "/usr/bin"},
                          ["a.py"], {})
    assert "GH_TOKEN" not in captured["env"]
    assert captured["env"]["PATH"] == "/usr/bin"


def test_summarize_diff_collapses_lockfile():
    diff = (
        "diff --git a/pnpm-lock.yaml b/pnpm-lock.yaml\n"
        "+ 'left-pad': specifier: ^1.0.0\n"
        "+ 'other': specifier: ^2\n"
        "- 'old': specifier: ^0\n"
        "diff --git a/app.py b/app.py\n"
        "+x = 1\n")
    out, notes = steps.signals.summarize_diff(diff, 10_000)
    assert "<<GENERATED FILE COLLAPSED" in out
    assert "deps added" in out and "left-pad" in out
    assert "+x = 1" in out
    out2, notes2 = steps.signals.summarize_diff(diff, 40)
    assert "TRUNCATED" in out2 and notes2


def test_docker_tier_names_and_removes_container(wt, monkeypatch):
    """FR-D9 — docker steps get a --name and a post-run `rm -f` so a
    SIGKILLed client on timeout can't orphan the container."""
    (wt / "pr-watch.yaml").write_text("steps: [{argv: [x]}]\n")
    conf = cfg.Config(github_user="x")
    calls = []

    def fake_run(argv, **kw):
        calls.append(list(argv))
        return proc.ProcResult(argv=tuple(argv), exit_code=0,
                               stdout="ok", stderr="", timed_out=True,
                               duration_s=0.1)

    monkeypatch.setattr(steps.proc, "run", fake_run)
    steps.run_steps(conf, _watched(sandbox="docker"), wt, {}, [], None)
    run_argv, rm_argv = calls
    i = run_argv.index("--name")
    assert run_argv[i + 1].startswith("pr-watch-")
    assert rm_argv == ["docker", "rm", "-f", run_argv[i + 1]]


def test_docker_container_removed_when_step_crashes(wt, monkeypatch):
    """FR-D9 — rm -f runs even when proc.run raises, not just on
    timeout/normal exit."""
    (wt / "pr-watch.yaml").write_text("steps: [{argv: [x]}]\n")
    conf = cfg.Config(github_user="x")
    calls = []

    def fake_run(argv, **kw):
        calls.append(list(argv))
        if len(calls) == 1:
            raise RuntimeError("client died")
        return proc.ProcResult(argv=tuple(argv), exit_code=0,
                               stdout="", stderr="", timed_out=False,
                               duration_s=0.1)

    monkeypatch.setattr(steps.proc, "run", fake_run)
    with pytest.raises(RuntimeError):
        steps.run_steps(conf, _watched(sandbox="docker"), wt, {},
                        [], None)
    assert calls[1][:3] == ["docker", "rm", "-f"]      # still cleaned


def test_proc_kills_pgid_on_non_timeout_error(monkeypatch):
    """proc.run must not orphan the child pgid when communicate()
    raises something other than TimeoutExpired."""
    killed = []
    monkeypatch.setattr(proc.os, "killpg",
                        lambda pgid, sig: killed.append(pgid))
    monkeypatch.setattr(proc.subprocess.Popen, "communicate",
                        lambda self, **kw: (_ for _ in ()
                                            ).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        proc.run(["true"])
    assert killed


def test_run_steps_deadline_clamps_and_skips(wt, monkeypatch):
    """FR-R3 — steps clamp to the run deadline; overflowed steps are
    skipped with an info finding, not run."""
    (wt / "pr-watch.yaml").write_text("""steps:
  - {name: a, argv: [x], timeout: 600}
  - {name: b, argv: [y]}
""")
    conf = cfg.Config(github_user="x")
    seen = []
    calls = [0]
    clock = [steps.time.monotonic()]

    def fake_run(argv, **kw):
        seen.append(kw.get("timeout"))
        calls[0] += 1
        clock[0] += 5000                  # burn the budget
        return proc.ProcResult(argv=tuple(argv), exit_code=0,
                               stdout="", stderr="", timed_out=False,
                               duration_s=0.1)

    monkeypatch.setattr(steps.proc, "run", fake_run)
    monkeypatch.setattr(steps.time, "monotonic", lambda: clock[0])
    out = steps.run_steps(conf, _watched(sandbox="none"), wt, {},
                          [], None, deadline=clock[0] + 100.0)
    assert seen[0] == pytest.approx(100.0)          # clamped to budget
    assert len(out.results) == 1                    # b never ran
    assert any(f["name"] == "step skipped" for f in out.findings)


def test_docker_argv_mounts_cache_dirs_and_host_uid(wt):
    """FR-D3 — cache_dirs mount rw into the container; the container
    runs as the host uid so bind mounts stay writable."""
    import os
    (wt / "cache").mkdir()
    argv = steps._docker_argv(
        steps.Step("t", ("pytest",)),
        wt, {}, cfg.ContainerLimits(cpus="1", memory="1g", pids=64),
        name="c1", cache_dirs=(str(wt / "cache"), str(wt / "absent")))
    assert argv[argv.index("--user") + 1] == str(os.getuid())
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    assert f"{wt}/cache:{wt}/cache" in mounts
    assert not any("absent" in m for m in mounts)   # skipped, not fatal
