"""FR-P1..P5 — verdict comment contract + publish flow."""

from __future__ import annotations

from pr_watch import proc, publish
from pr_watch import config as cfg


def _comment(cid: int, body: str) -> dict:
    return {"id": cid, "body": body}


# ---- comment contract ----------------------------------------------------

def test_build_comment_shape():
    body = publish.build_verdict_comment(
        "approve",
        [{"name": "unit", "severity": "info", "detail": "46 passed"}],
        "abcdef123",
        summary="Validated head `abcdef1` of a/b#1: signal scan, "
                "1 automated step(s) (sandboxed: bwrap), and a "
                "delegated `devin` review.")
    assert body.startswith("## Functional validation")
    assert "Approved" in body and "no blocking" in body
    assert "unit" in body and "Validated head" in body
    assert body.rstrip().endswith("<!-- pr-review head:abcdef1 -->")


def test_build_comment_groups_findings():
    checks = [
        {"name": "unit", "severity": "info", "detail": "passed"},
        {"kind": "finding", "severity": "warning", "name": "b.py",
         "detail": "warn detail"},
        {"kind": "finding", "severity": "blocker", "name": "a.py",
         "detail": "blocker detail"},
    ]
    body = publish.build_verdict_comment(
        "changes_required", checks, "abcdef123")
    assert "### Automated checks" in body
    assert "### Review findings" in body
    # blockers sort first; severity label + location shown
    assert body.index("blocker") < body.index("warn")
    assert "**blocker** `a.py`" in body
    assert "before merge" in body


def test_find_verdict_comment_latest():
    comments = [
        _comment(1, "no marker"),
        _comment(2, "<!-- pr-review head:aaaaaaa -->"),
        _comment(3, "plain"),
        _comment(4, "<!-- pr-review head:bbbbbbb -->"),
    ]
    assert publish.find_verdict_comment(comments)["id"] == 4
    assert publish.find_verdict_comment(comments[:1]) is None


# ---- publish flow ----------------------------------------------------------

def _watched(**kw):
    return cfg.WatchedRepo(name="a/b", **kw)


def test_publish_updates_own_last_comment(monkeypatch):
    calls = []

    def fake_gh(env, *args):
        calls.append(args)
        if args[0] == "api" and "comments" in args[1] and "-X" not in args:
            return proc.ProcResult((), 0, '[{"id":7,"body":"<!-- pr-review head:aaaaaaa -->"}]', "", False, 0)
        return proc.ProcResult((), 0, "{}", "", False, 0)

    monkeypatch.setattr(publish, "_gh", fake_gh)
    out = publish.publish(_watched(), {}, 3, "approve",
                          [], "abc1234", result="pass")
    assert out["action"] == "updated"
    assert any("issues/comments/7" in a for call in calls for a in call)


def test_publish_posts_fresh_when_thread_continued(monkeypatch):
    calls = []

    def fake_gh(env, *args):
        calls.append(args)
        if args[:2] == ("api", "repos/a/b/issues/3/comments"):
            return proc.ProcResult((), 0,
                '[{"id":7,"body":"<!-- pr-review head:aaaaaaa -->"},'
                '{"id":9,"body":"human reply"}]', "", False, 0)
        return proc.ProcResult((), 0, "{}", "", False, 0)

    monkeypatch.setattr(publish, "_gh", fake_gh)
    out = publish.publish(_watched(), {}, 3, "changes_required",
                          [], "abc1234")
    assert out["action"] == "created"     # fresh comment, old one kept


def test_approve_only_with_opt_in(monkeypatch):
    calls = []

    def fake_gh(e, *a):
        calls.append(a)
        out = "abc1234" if a[0:1] == ("api",) and "pulls" in a[1]             else "[]"
        return proc.ProcResult((), 0, out, "", False, 0)

    monkeypatch.setattr(publish, "_gh", fake_gh)
    out = publish.publish(_watched(auto_approve=False), {}, 3,
                          "approve", [], "abc1234")
    assert not out["approved"]
    assert not any(c[:2] == ("pr", "review") for c in calls)

    calls.clear()
    out = publish.publish(_watched(auto_approve=True), {}, 3,
                          "approve", [], "abc1234")
    assert out["approved"]

    calls.clear()
    out = publish.publish(_watched(auto_approve=True), {}, 3,
                          "error", [], "abc1234")
    assert not out["approved"]             # FR-P2: error never approves


def test_error_verdict_comment(monkeypatch):
    bodies = []
    monkeypatch.setattr(
        publish, "_gh",
        lambda e, *a: (bodies.append(a),
                       proc.ProcResult((), 0, "[]", "", False, 0))[1])
    publish.publish(_watched(), {}, 3, "error", [], "abc1234")
    posted = " ".join(x for call in bodies for x in call)
    assert "could not complete" in posted                  # FR-P3


def test_approve_skipped_when_head_moved(monkeypatch):
    """FR-P2 — a mid-run push must not get this verdict's approval."""
    calls = []

    def fake_gh(e, *a):
        calls.append(a)
        out = "def5678" if a[0:1] == ("api",) and "pulls" in a[1] \
            else "[]"
        return proc.ProcResult((), 0, out, "", False, 0)

    monkeypatch.setattr(publish, "_gh", fake_gh)
    out = publish.publish(_watched(auto_approve=True), {}, 3,
                          "approve", [], "abc1234")
    assert not out["approved"]
    assert "head moved" in out["action"]
    assert not any(c[:2] == ("pr", "review") for c in calls)


def test_approve_fails_closed_on_recheck_error(monkeypatch):
    """FR-P2 — if the head re-check itself fails, do NOT approve."""
    calls = []

    def fake_gh(e, *a):
        calls.append(a)
        if a[0:1] == ("api",) and "pulls" in a[1]:
            return proc.ProcResult((), 1, "", "boom", False, 0)
        return proc.ProcResult((), 0, "[]", "", False, 0)

    monkeypatch.setattr(publish, "_gh", fake_gh)
    out = publish.publish(_watched(auto_approve=True), {}, 3,
                          "approve", [], "abc1234")
    assert not out["approved"]
    assert "re-check failed" in out["action"]
    assert not any(c[:2] == ("pr", "review") for c in calls)
