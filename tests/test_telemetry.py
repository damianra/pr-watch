"""FR-S6 — SQLite telemetry: schema, record, convergence, prune,
best-effort contract."""

from __future__ import annotations

import sqlite3
import time

import pytest

from pr_watch import config as cfg, steps, telemetry, watcher


@pytest.fixture
def conf(tmp_path):
    return cfg.Config(github_user="x", state_dir=tmp_path / "st")


@pytest.fixture
def cand():
    return watcher.Candidate(repo="a/b", pr=5, title="t",
                             head_sha="abc1234", base_ref="main",
                             body="", author="u")


def _result(verdict="changes_required"):
    return {"verdict": verdict, "detail": "d",
            "checks": [
                {"kind": "finding", "severity": "blocker",
                 "name": "a.py", "title": "t1", "impact": "i"},
                {"kind": "finding", "severity": "info",
                 "name": "b.py", "title": "t2", "action": "fix"},
                {"severity": "info", "name": "step: unit-tests",
                 "detail": "passed"}],
            "publish": {"action": "created comment 1"}}


def _outcome():
    return steps.StepsOutcome(
        results=[steps.StepResult(
            name="unit", argv=("pytest",), exit_code=0,
            timed_out=False, duration_s=0.5, sandboxed=True,
            output_tail="ok")])


def test_record_run_full(conf, cand):
    telemetry.record(conf, cand, _result(), _outcome(),
                     {"total_prompt_tokens": 100,
                      "total_completion_tokens": 10,
                      "total_cached_tokens": 50, "total_steps": 3},
                     agent_res=None, llm_ran=True,
                     duration_s=42.0, started=time.time(),
                     error_kind="", dry_run=False)
    conn = sqlite3.connect(telemetry.db_path(conf))
    run = conn.execute("SELECT * FROM runs").fetchone()
    cols = [d[0] for d in conn.execute(
        "SELECT * FROM runs").description]
    r = dict(zip(cols, run))
    assert (r["repo"], r["pr"], r["verdict"]) == ("a/b", 5,
                                                "changes_required")
    assert r["findings_blocker"] == 1 and r["findings_info"] == 1
    assert r["prompt_tokens"] == 100 and r["cached_tokens"] == 50
    assert r["steps_total"] == 1 and r["llm_ran"] == 1
    assert conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM steps").fetchone()[0] == 1
    conn.close()


def test_pr_convergence(conf, cand):
    """heads_validated tracks distinct SHAs until approve resolves."""
    for sha, verdict in (("a1" * 5, "changes_required"),
                         ("b2" * 5, "approve")):
        c = watcher.Candidate(repo="a/b", pr=5, title="t",
                              head_sha=sha, base_ref="main",
                              body="", author="u")
        telemetry.record(conf, c, _result(verdict), _outcome(), {},
                         None, True, 1.0, time.time(), "", False)
    conn = sqlite3.connect(telemetry.db_path(conf))
    row = conn.execute(
        "SELECT heads_validated, final_verdict, resolved_at"
        " FROM prs WHERE repo='a/b' AND pr=5").fetchone()
    assert row == (2, "approve", row[2]) and row[2]
    conn.close()


def test_dry_run_flagged_not_converged(conf, cand):
    telemetry.record(conf, cand, _result("approve"), _outcome(), {},
                     None, False, 1.0, time.time(), "", True)
    conn = sqlite3.connect(telemetry.db_path(conf))
    assert conn.execute(
        "SELECT dry_run FROM runs").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM prs").fetchone()[0] == 0
    conn.close()


def test_never_raises(conf, cand):
    """FR-S6 contract: telemetry must not break a validation."""
    telemetry.record(conf, cand, _result(), None, {}, None, False,
                     0.0, time.time(), "", False)   # outcome=None
    conf.state_dir.chmod(0o000)                     # unwritable db
    telemetry.record(conf, cand, _result(), _outcome(), {},
                     None, False, 0.0, time.time(), "", False)
    conf.state_dir.chmod(0o755)


def test_prune(conf, cand):
    conn = telemetry._connect(telemetry.db_path(conf))
    conn.execute(
        "INSERT INTO runs(repo, pr, head_sha, started_at,"
        " duration_s, verdict, steps_total, steps_failed, llm_ran,"
        " created_at) VALUES ('x/y',1,'s','t',0,'error',0,0,0,"
        " datetime('now','-100 days'))")
    conn.commit(); conn.close()
    telemetry.record(conf, cand, _result(), _outcome(), {}, None,
                     False, 0.0, time.time(), "", False)
    conn = sqlite3.connect(telemetry.db_path(conf))
    assert conn.execute(
        "SELECT COUNT(*) FROM runs WHERE repo='x/y'"
        ).fetchone()[0] == 0                                # pruned
    conn.close()


def test_weekly_summary(conf, cand):
    assert telemetry.weekly_summary(conf) is None           # no db yet
    telemetry.record(conf, cand, _result(), _outcome(),
                     {"total_prompt_tokens": 7}, None, True,
                     1.0, time.time(), "", False)
    wk = telemetry.weekly_summary(conf)
    assert wk["runs"] == 1 and wk["blockers"] == 1
    assert wk["prompt_tokens"] == 7
