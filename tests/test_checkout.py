"""FR-C — mirror/worktree lifecycle (git calls mocked)."""

from __future__ import annotations

import pytest

from pr_watch import config as cfg
from pr_watch import checkout as ck


@pytest.fixture
def co(tmp_path, monkeypatch):
    conf = cfg.Config(github_user="x", cache_dir=tmp_path / "repos")
    calls: list[tuple[str, ...]] = []

    def fake_git(env, *args, nice=None, timeout=None):
        calls.append(tuple(str(a) for a in args))
        return ""

    monkeypatch.setattr(ck, "_git", fake_git)
    return ck.Checkout(conf, {}), calls, tmp_path


def test_mirror_path(co):
    checkout, _, _ = co
    assert checkout.mirror_path("acme/app").name == "acme__app.git"


def test_ensure_mirror_clones_once(co, tmp_path):
    checkout, calls, tmp = co
    mirror = checkout.ensure_mirror("acme/app")
    assert calls[0][0] == "clone"
    assert "--mirror" in calls[0]
    assert "credential.helper=!gh auth git-credential" in " ".join(calls[0])
    assert calls[0][-1] == str(mirror)

    mirror.mkdir(parents=True)          # now exists -> no clone
    calls.clear()
    checkout.ensure_mirror("acme/app")
    assert all(c[0] != "clone" for c in calls)


def test_fetch_pr_head_refspec(co):
    checkout, calls, tmp = co
    checkout.mirror_path("acme/app").mkdir(parents=True)
    checkout.fetch_pr_head("acme/app", 7)
    fetch = [c for c in calls if c[0] == "-C" and "fetch" in c][0]
    assert "+refs/pull/7/head:refs/pr-watch/7" in fetch   # FR-C3 forks too


def test_worktree_always_removed(co):
    checkout, calls, tmp = co
    checkout.mirror_path("acme/app").mkdir(parents=True)
    wt_seen = None
    with checkout.worktree("acme/app", 1, "deadbeef" * 5) as wt:
        wt_seen = wt
        assert "__1-deadbee" in wt.name
    removed = [c for c in calls if "worktree" in c and "remove" in c]
    assert removed and str(wt_seen) in removed[0]


def test_worktree_cleanup_on_body_exception(co):
    checkout, calls, tmp = co
    checkout.mirror_path("acme/app").mkdir(parents=True)
    with pytest.raises(RuntimeError):
        with checkout.worktree("acme/app", 1, "deadbeef" * 5):
            raise RuntimeError("boom")
    assert any("remove" in c for c in calls if "worktree" in c)


def test_cleanup_stale(co, monkeypatch):
    checkout, calls, tmp = co
    mirror = checkout.mirror_path("acme/app")
    mirror.mkdir(parents=True)
    root = checkout.worktrees_root()
    stale = root / "acme__app__1-deadbee"
    stale.mkdir(parents=True)

    def fake_git(env, *args, nice=None, timeout=None):
        if "worktree" in args and "list" in args:
            return f"worktree {mirror}\nworktree {stale}\n"
        calls.append(tuple(str(a) for a in args))
        return ""

    monkeypatch.setattr(ck, "_git", fake_git)
    assert checkout.cleanup_stale() == 1
    assert any("remove" in c and str(stale) in c for c in calls)


def test_fetch_pr_head_retries_until_sha_lands(co, monkeypatch):
    calls = []

    def fake_git(env, *args, **kw):
        calls.append(args)
        verifies = sum("rev-parse" in c for c in calls)
        if "rev-parse" in args and verifies == 1:
            raise ck.CheckoutError("missing")
        return "ok"

    monkeypatch.setattr(ck, "_git", fake_git)
    monkeypatch.setattr(ck.time, "sleep", lambda s: None)
    co[0].fetch_pr_head("a/b", 7, expect="abc123")
    assert sum("fetch" in c for c in calls) == 2    # refetched once


def test_fetch_pr_head_gives_up(co, monkeypatch):
    def fake_git(env, *args, **kw):
        if "rev-parse" in args:
            raise ck.CheckoutError("x")
        return "ok"

    monkeypatch.setattr(ck, "_git", fake_git)
    monkeypatch.setattr(ck.time, "sleep", lambda s: None)
    with pytest.raises(ck.CheckoutError):
        co[0].fetch_pr_head("a/b", 7, expect="abc123")
