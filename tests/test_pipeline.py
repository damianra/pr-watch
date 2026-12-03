"""Direct coverage for pipeline.validate — the FR-S3 orchestrator."""

from __future__ import annotations

import pytest

from pr_watch import config as cfg, pipeline, steps, watcher
from pr_watch.state import State


@pytest.fixture
def cand():
    return watcher.Candidate(repo="a/b", pr=3, title="t",
                             head_sha="abc1234", base_ref="main",
                             body="b", author="u")


@pytest.fixture
def conf(tmp_path):
    return cfg.Config(
        github_user="x", state_dir=tmp_path / "st",
        cache_dir=tmp_path / "ca",
        watched_repos=(cfg.WatchedRepo(name="a/b", sandbox="none"),))


def _stub_happy(monkeypatch, findings=None, verdict="approve"):
    monkeypatch.setattr(pipeline.checkout.Checkout, "worktree",
                        lambda *a, **k: _cm("/tmp"))
    monkeypatch.setattr(pipeline, "_diff", lambda *a, **k: "diff --git x")
    monkeypatch.setattr(pipeline.signals, "analyze_diff",
                        lambda *a, **k: {"files": ["a.py"]})
    monkeypatch.setattr(pipeline.signals, "summarize_diff",
                        lambda *a, **k: ("d", []))
    monkeypatch.setattr(pipeline.steps, "run_steps",
                        lambda *a, **k: steps.StepsOutcome(
                            source="contract"))
    monkeypatch.setattr(pipeline.review, "should_skip_llm",
                        lambda *a: False)
    monkeypatch.setattr(pipeline, "_review",
                        lambda *a, **k: (verdict, findings or [], "",
                                        None, {}))
    pubs = []
    monkeypatch.setattr(pipeline.publish, "publish",
                        lambda *a, **k: pubs.append((a, k))
                        or {"action": "x"})
    return pubs


class _cm:
    def __init__(self, path):
        self.path = path

    def __call__(self, *a, **k):
        return self

    def __enter__(self):
        from pathlib import Path
        return Path(self.path)

    def __exit__(self, *exc):
        return False


def test_validate_happy_path(conf, cand, tmp_path, monkeypatch):
    pubs = _stub_happy(monkeypatch)
    state = State(tmp_path / "st")
    result = pipeline.validate(conf, {}, state, cand)
    assert result["verdict"] == "approve"
    # publish(watched, env, pr, verdict, ...) — verdict is arg #3
    assert pubs and pubs[0][0][3] == "approve"
    rec = state.record("a/b", 3)
    assert rec.status == "approve"


def test_validate_error_boundary(conf, cand, tmp_path, monkeypatch):
    """FR-P3: any pipeline exception → error verdict, still published."""
    monkeypatch.setattr(pipeline.checkout.Checkout, "worktree",
                        lambda *a, **k: _cm("/tmp"))
    monkeypatch.setattr(pipeline, "_diff",
                        lambda *a, **k: 1 / 0)
    monkeypatch.setattr(pipeline.signals, "analyze_diff",
                        lambda *a, **k: {"files": []})
    monkeypatch.setattr(pipeline.signals, "summarize_diff",
                        lambda *a, **k: ("", []))
    monkeypatch.setattr(pipeline.steps, "run_steps",
                        lambda *a, **k: steps.StepsOutcome())
    pubs = []
    monkeypatch.setattr(pipeline.publish, "publish",
                        lambda *a, **k: pubs.append((a, k))
                        or {"action": "x"})
    state = State(tmp_path / "st")
    result = pipeline.validate(conf, {}, state, cand)
    assert result["verdict"] == "error"
    assert pubs[0][0][3] == "error"


def test_validate_fr_l7_skip(conf, cand, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.checkout.Checkout, "worktree",
                        lambda *a, **k: _cm("/tmp"))
    monkeypatch.setattr(pipeline, "_diff", lambda *a, **k: "d")
    monkeypatch.setattr(pipeline.signals, "analyze_diff",
                        lambda *a, **k: {"files": []})
    monkeypatch.setattr(pipeline.signals, "summarize_diff",
                        lambda *a, **k: ("d", []))
    monkeypatch.setattr(pipeline.steps, "run_steps",
                        lambda *a, **k: steps.StepsOutcome(
                            findings=[{"severity": "blocker",
                                       "name": "step failed: u",
                                       "detail": "e"}]))
    monkeypatch.setattr(pipeline.review, "should_skip_llm",
                        lambda *a: True)
    called = []
    monkeypatch.setattr(pipeline, "_review",
                        lambda *a, **k: called.append(1)
                        or ("x", [], "", None, {}))
    monkeypatch.setattr(pipeline.publish, "publish",
                        lambda *a, **k: {"action": "x"})
    result = pipeline.validate(conf, {}, State(tmp_path / "st"), cand)
    assert result["verdict"] == "changes_required"
    assert not called                                   # FR-L7


def test_validate_dry_run_writes_no_state(conf, cand, tmp_path,
                                        monkeypatch):
    """Blocker fix: a dry-run must not poison FR-W4 dedup."""
    _stub_happy(monkeypatch)
    state = State(tmp_path / "st")
    result = pipeline.validate(conf, {}, state, cand, dry_run=True)
    assert result["verdict"] == "approve"
    assert state.record("a/b", 3) is None               # nothing recorded
    assert state.needs_validation("a/b", 3, "abc1234")  # still pending


def test_validation_timeout_bounds_run(conf, cand, tmp_path,
                                       monkeypatch):
    """FR-R3 — the whole-run wall-clock cap produces an error verdict
    even when no individual step failed."""
    conf = cfg.Config(
        github_user="x", state_dir=tmp_path / "st",
        cache_dir=tmp_path / "ca",
        resources=cfg.Resources(validation_timeout=0),
        watched_repos=(cfg.WatchedRepo(name="a/b", sandbox="none"),))
    monkeypatch.setattr(pipeline.checkout.Checkout, "worktree",
                        lambda *a, **k: _cm("/tmp"))
    monkeypatch.setattr(pipeline, "_diff", lambda *a, **k: "d")
    monkeypatch.setattr(pipeline.signals, "analyze_diff",
                        lambda *a, **k: {"files": []})
    monkeypatch.setattr(pipeline.signals, "summarize_diff",
                        lambda *a, **k: ("d", []))
    monkeypatch.setattr(pipeline.steps, "run_steps",
                        lambda *a, **k: steps.StepsOutcome())
    monkeypatch.setattr(pipeline.publish, "publish",
                        lambda *a, **k: {"action": "x"})
    result = pipeline.validate(conf, {}, State(tmp_path / "st"), cand)
    assert result["verdict"] == "error"
    assert "validation_timeout" in result["detail"]


def test_transient_error_is_non_terminal(conf, cand, tmp_path,
                                         monkeypatch):
    """FR-W4 — a checkout failure records `interrupted`, not a
    terminal error, so the head re-enqueues next poll."""
    monkeypatch.setattr(pipeline.checkout.Checkout, "worktree",
                        lambda *a, **k: (_ for _ in ()).throw(
                            pipeline.checkout.CheckoutError(
                                "ref race")))
    monkeypatch.setattr(pipeline.publish, "publish",
                        lambda *a, **k: {"action": "x"})
    state = State(tmp_path / "st")
    result = pipeline.validate(conf, {}, state, cand)
    assert result["verdict"] == "error"             # FR-P3 still posts
    rec = state.record("a/b", 3)
    assert rec.status == "interrupted"
    assert state.needs_validation("a/b", 3, "abc1234")  # re-enqueued
