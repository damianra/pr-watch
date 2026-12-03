"""FR-W — poll filtering, dedup, adaptive backoff."""

from __future__ import annotations

import json

import pytest

from pr_watch import config as cfg
from pr_watch import state as st
from pr_watch import watcher


def _conf(tmp_path, **over):
    conf_file = tmp_path / "config.yaml"
    conf_file.write_text(
        "github_user: octocat\n"
        "watched_repos:\n"
        "  - {repo: acme/app}\n"
        "  - {repo: acme/other}\n")
    return cfg.load(conf_file)


def _search_item(repo, number, title="t"):
    return {"repository_url": f"https://api.github.com/repos/{repo}",
            "number": number, "title": title}


def _patch_gh(monkeypatch, items, heads):
    """heads: {(repo, n): (sha, draft)}"""
    monkeypatch.setattr(watcher, "search_assigned",
                        lambda user, env, nice=None: items)

    def meta(repo, n, env, nice=None):
        sha, draft = heads[(repo, n)]
        return {"head_sha": sha, "draft": draft, "base_ref": "main",
                "title": "t", "body": "", "author": "u"}

    monkeypatch.setattr(watcher, "pr_meta", meta)


def test_poll_filters_allowlist_draft_and_dedup(tmp_path, monkeypatch):
    conf = _conf(tmp_path)
    items = [_search_item("acme/app", 1), _search_item("acme/app", 2),
             _search_item("acme/other", 3), _search_item("evil/repo", 4)]
    heads = {("acme/app", 1): ("sha1", False),
             ("acme/app", 2): ("sha2", True),      # draft -> FR-W3 skip
             ("acme/other", 3): ("sha3", False)}
    _patch_gh(monkeypatch, items, heads)
    state = st.State(tmp_path)
    state.finish(state.start_run("acme/app", 1, "sha1"),
                 st.STATUS_APPROVE, {})            # FR-W4 dedup
    candidates, err = watcher.poll(conf, {}, state)
    assert err is None
    assert [(c.repo, c.pr, c.head_sha)
            for c in candidates] == [("acme/other", 3, "sha3")]


def test_poll_search_error(tmp_path, monkeypatch):
    conf = _conf(tmp_path)
    monkeypatch.setattr(watcher, "search_assigned",
                        lambda *a, **k: (_ for _ in ()).throw(
                            watcher.GhError("rate limited")))
    candidates, err = watcher.poll(conf, {}, st.State(tmp_path))
    assert candidates == [] and "rate limited" in err


def test_next_interval_backoff(tmp_path):
    conf = _conf(tmp_path)
    assert watcher.next_interval(conf, 5) == 120        # adaptive off
    conf = cfg.Config(github_user="x", poll_interval=100,
                      adaptive_poll=True, poll_max=400)
    assert watcher.next_interval(conf, 0) == 100
    assert watcher.next_interval(conf, 1) == 200
    assert watcher.next_interval(conf, 9) == 400        # capped


def test_gh_api_wraps_failure(monkeypatch):
    monkeypatch.setattr(watcher.proc, "run",
                        lambda *a, **k: proc_result(1, "", "boom"))
    with pytest.raises(watcher.GhError, match="boom"):
        watcher.gh_api({}, "search/issues")
    monkeypatch.setattr(watcher.proc, "run",
                        lambda *a, **k: proc_result(0, '{"a":1}', ""))
    assert watcher.gh_api({}, "x") == {"a": 1}


def proc_result(code, out, err):
    return watcher.proc.ProcResult(argv=(), exit_code=code, stdout=out,
                                   stderr=err, timed_out=False,
                                   duration_s=0.0)
