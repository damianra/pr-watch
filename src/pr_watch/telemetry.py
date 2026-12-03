"""FR-S6 — local SQLite telemetry: one row per validation run, one per
finding, one per step, plus per-PR convergence tracking.

The business questions this answers: how many defects were caught
before merge, how many iterations a PR needs to converge, what a
delegated review costs in tokens, and how reliable the gate itself is.

Best-effort by contract: telemetry failures are swallowed (logged to
stderr) — a corrupt metrics.db must never break a validation.
"""

from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from . import config as cfg, steps, watcher

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS runs(
    id INTEGER PRIMARY KEY,
    repo TEXT NOT NULL, pr INTEGER NOT NULL, head_sha TEXT NOT NULL,
    dry_run INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL, duration_s REAL NOT NULL,
    verdict TEXT NOT NULL,
    steps_total INTEGER NOT NULL, steps_failed INTEGER NOT NULL,
    llm_ran INTEGER NOT NULL,
    agent_preset TEXT, agent_duration_s REAL,
    prompt_tokens INTEGER, completion_tokens INTEGER,
    cached_tokens INTEGER, agent_steps INTEGER,
    findings_blocker INTEGER NOT NULL DEFAULT 0,
    findings_warning INTEGER NOT NULL DEFAULT 0,
    findings_info INTEGER NOT NULL DEFAULT 0,
    publish_action TEXT, error_kind TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS findings(
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    severity TEXT NOT NULL, file TEXT, title TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS steps(
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    name TEXT NOT NULL, exit_code INTEGER, timed_out INTEGER,
    duration_s REAL, sandboxed INTEGER);
CREATE TABLE IF NOT EXISTS prs(
    repo TEXT NOT NULL, pr INTEGER NOT NULL,
    first_seen TEXT NOT NULL,
    heads_validated INTEGER NOT NULL DEFAULT 0,
    final_verdict TEXT, resolved_at TEXT,
    PRIMARY KEY (repo, pr));
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def db_path(conf: cfg.Config) -> Path:
    return conf.state_dir / "metrics.db"


def _utc(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5)
    conn.executescript(SCHEMA)
    return conn


def _prune(conn: sqlite3.Connection, ttl_days: int) -> None:
    conn.execute(
        "DELETE FROM runs WHERE created_at < datetime('now', ?)",
        (f"-{ttl_days} days",))


def record(conf: cfg.Config, cand: watcher.Candidate,
           result: dict[str, Any],
           outcome: steps.StepsOutcome,
           metrics: dict[str, Any], agent_res: Any,
           llm_ran: bool, duration_s: float,
           started: float, error_kind: str,
           dry_run: bool) -> None:
    """Persist one validation run. Never raises (FR-S6)."""
    try:
        _record(conf, cand, result, outcome, metrics, agent_res,
                llm_ran, duration_s, started, error_kind, dry_run)
    except Exception as exc:                       # best-effort only
        print(f"pr-watch: telemetry skipped ({exc})",
              file=sys.stderr)


def _record(conf: cfg.Config, cand: watcher.Candidate,
            result: dict[str, Any],
            outcome: steps.StepsOutcome,
            metrics: dict[str, Any], agent_res: Any,
            llm_ran: bool, duration_s: float,
            started: float, error_kind: str,
            dry_run: bool) -> None:
    checks = result.get("checks", [])
    findings = [c for c in checks if c.get("kind") == "finding"]
    sev = {"blocker": 0, "warning": 0, "info": 0}
    for f in findings:
        sev[f.get("severity", "info")] = \
            sev.get(f.get("severity", "info"), 0) + 1
    pub = (result.get("publish") or {}).get("action", "")

    conn = _connect(db_path(conf))
    try:
        cur = conn.execute(
            """INSERT INTO runs
               (repo, pr, head_sha, dry_run, started_at, duration_s,
                verdict, steps_total, steps_failed, llm_ran,
                agent_preset, agent_duration_s,
                prompt_tokens, completion_tokens, cached_tokens,
                agent_steps, findings_blocker, findings_warning,
                findings_info, publish_action, error_kind)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (cand.repo, cand.pr, cand.head_sha, int(dry_run),
             _utc(started), round(duration_s, 3),
             result.get("verdict", "error"),
             len(outcome.results),
             sum(1 for r in outcome.results if r.exit_code != 0),
             int(llm_ran),
             conf.agent.preset,
             getattr(agent_res, "duration_s", None),
             metrics.get("total_prompt_tokens"),
             metrics.get("total_completion_tokens"),
             metrics.get("total_cached_tokens"),
             metrics.get("total_steps"),
             sev["blocker"], sev["warning"], sev["info"],
             pub, error_kind))
        run_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO findings(run_id, severity, file, title,"
            " detail) VALUES (?,?,?,?,?)",
            [(run_id, f.get("severity", "info"),
              f.get("name", ""), f.get("title", "") or f.get("name", ""),
              f.get("impact", "") or f.get("detail", ""))
             for f in findings])
        conn.executemany(
            "INSERT INTO steps(run_id, name, exit_code, timed_out,"
            " duration_s, sandboxed) VALUES (?,?,?,?,?,?)",
            [(run_id, r.name, r.exit_code, int(r.timed_out),
              r.duration_s, int(r.sandboxed))
             for r in outcome.results])
        if not dry_run:                       # convergence (FR-S6)
            conn.execute(
                """INSERT INTO prs(repo, pr, first_seen)
                   VALUES (?,?,?)
                   ON CONFLICT(repo, pr) DO NOTHING""",
                (cand.repo, cand.pr, _utc(started)))
            verdict = result.get("verdict", "error")
            conn.execute(
                """UPDATE prs SET heads_validated = (
                       SELECT COUNT(DISTINCT head_sha) FROM runs
                       WHERE repo=? AND pr=? AND dry_run=0),
                   final_verdict = CASE WHEN ? != 'error'
                                        THEN ? ELSE final_verdict END,
                   resolved_at = CASE WHEN ? = 'approve'
                                      THEN ? ELSE resolved_at END
                 WHERE repo=? AND pr=?""",
                (cand.repo, cand.pr, verdict, verdict,
                 verdict, _utc(started), cand.repo, cand.pr))
        _prune(conn, conf.metrics_ttl_days)
        conn.commit()
    finally:
        conn.close()


def weekly_summary(conf: cfg.Config) -> dict[str, Any] | None:
    """Aggregate the last 7 days for `pr-watch status`; None when the
    DB does not exist yet."""
    path = db_path(conf)
    if not path.exists():
        return None
    conn = _connect(path)
    try:
        row = conn.execute(
            """SELECT COUNT(*),
                      SUM(verdict='changes_required'),
                      SUM(verdict='error'),
                      SUM(findings_blocker), SUM(findings_warning),
                      SUM(prompt_tokens), SUM(completion_tokens),
                      SUM(llm_ran)
               FROM runs
               WHERE dry_run=0
                 AND created_at > datetime('now','-7 days')"""
        ).fetchone()
        conv = conn.execute(
            """SELECT AVG(heads_validated), COUNT(*)
               FROM prs WHERE final_verdict='approve'
                 AND resolved_at > datetime('now','-7 days')""",
        ).fetchone()
        if not row or not row[0]:
            return None
        return {
            "runs": row[0], "changes_required": row[1] or 0,
            "errors": row[2] or 0,
            "blockers": row[3] or 0, "warnings": row[4] or 0,
            "prompt_tokens": row[5] or 0,
            "completion_tokens": row[6] or 0,
            "llm_runs": row[7] or 0,
            "avg_heads_to_approve": round(conv[0] or 0.0, 2),
            "approved": conv[1] or 0}
    except sqlite3.Error:
        return None
    finally:
        conn.close()
