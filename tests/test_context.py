"""FR-L2 — linked-context collectors (GitHub issues today, Jira seam)."""

from __future__ import annotations

import json

import pytest

from pr_watch import context, proc, signals


def _gh_ok(payload):
    def fake(argv, **kw):
        return proc.ProcResult(argv=tuple(argv), exit_code=0,
                               stdout=json.dumps(payload), stderr="",
                               timed_out=False, duration_s=0.1)
    return fake


def test_collects_closes_ref(monkeypatch):
    monkeypatch.setattr(context.proc, "run", _gh_ok(
        {"title": "crash on empty diff", "body": "steps to repro"}))
    out = context.collect("Fixes #42 please review", "a/b", {})
    assert out == [{"source": "github-issue", "ref": "a/b#42",
                    "title": "crash on empty diff",
                    "body": "steps to repro"}]


def test_cross_repo_ref_and_cap(monkeypatch):
    seen = []

    def fake(argv, **kw):
        seen.append(argv[2])
        return proc.ProcResult(argv=tuple(argv), exit_code=0,
                               stdout='{"title":"t","body":"b"}',
                               stderr="", timed_out=False,
                               duration_s=0.1)

    monkeypatch.setattr(context.proc, "run", fake)
    body = " ".join(f"closes org/x#{i}" for i in range(1, 6))
    out = context.collect(body, "a/b", {})
    assert len(out) == context.MAX_ITEMS            # capped at 3
    assert all(item["ref"].startswith("org/x#") for item in out)


def test_bare_ref_and_failed_fetch(monkeypatch):
    def fake(argv, **kw):
        return proc.ProcResult(argv=tuple(argv), exit_code=1,
                               stdout="", stderr="not found",
                               timed_out=False, duration_s=0.1)

    monkeypatch.setattr(context.proc, "run", fake)
    assert context.collect("see #7", "a/b", {}) == []


def test_no_scope_signal():
    sig = signals.analyze_diff("diff --git a/x.py b/x.py\n+pass\n",
                             pr_body="")
    assert sig["no_declared_scope"] is True
    sig = signals.analyze_diff("diff --git a/x.py b/x.py\n+pass\n",
                               pr_body="adds feature")
    assert sig["no_declared_scope"] is False


def test_jira_keys_extracted():
    assert context.jira_keys("fixes PROJ-123 and SEC-7") == \
        ["PROJ-123", "SEC-7"]
