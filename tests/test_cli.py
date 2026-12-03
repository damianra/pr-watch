"""CLI smoke tests — status must run and never leak env values."""

from __future__ import annotations

from pr_watch import cli
from pr_watch.state import State


def test_status_prints_summary(tmp_path, capsys):
    envf = tmp_path / ".env"
    envf.write_text("GH_TOKEN=ghp_secret_123\n")
    conf = tmp_path / "config.yaml"
    conf.write_text(
        "github_user: octocat\n"
        f"env_file: {envf}\n"
        "watched_repos:\n  - {repo: acme/app}\n")
    assert cli.main(["--config", str(conf), "status"]) == 0
    out = capsys.readouterr().out
    assert "octocat" in out and "acme/app" in out
    assert "ghp_secret_123" not in out       # values never printed


def test_status_missing_config(tmp_path, capsys):
    rc = cli.main(["--config", str(tmp_path / "nope.yaml"), "status"])
    assert rc == 2
    assert "not found" in capsys.readouterr().err


def test_dry_run_invokes_pipeline(tmp_path, capsys, monkeypatch):
    conf = tmp_path / "config.yaml"
    conf.write_text("github_user: octocat\n")
    import pr_watch.watcher as w
    import pr_watch.pipeline as pl
    monkeypatch.setattr(w, "pr_meta", lambda *a, **k: {
        "head_sha": "abc1234", "draft": False, "base_ref": "main",
        "title": "t", "body": "", "author": "u"})
    monkeypatch.setattr(pl, "validate",
                        lambda *a, **k: {"verdict": "approve"})
    assert cli.main(["--config", str(conf), "dry-run", "a/b#1"]) == 0
    assert "verdict: approve" in capsys.readouterr().out


def test_status_shows_state(tmp_path, capsys):
    state_dir = tmp_path / "state"
    s = State(state_dir)
    s.finish(s.start_run("acme/app", 5, "abc1234"),
             "approve", {"verdict": "approve"})
    s.start_run("acme/app", 6, "def5678")
    conf = tmp_path / "config.yaml"
    conf.write_text(
        "github_user: octocat\n"
        f"state_dir: {state_dir}\n")
    assert cli.main(["--config", str(conf), "status"]) == 0
    out = capsys.readouterr().out
    # the running record recovered as interrupted on load
    assert "acme/app#6" in out and "interrupted" in out
    assert "acme/app#5" in out and "approve" in out
