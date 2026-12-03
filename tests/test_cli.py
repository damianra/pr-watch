"""CLI smoke tests — status must run and never leak env values."""

from __future__ import annotations

from pr_watch import cli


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


def test_unimplemented_command(tmp_path, capsys):
    conf = tmp_path / "config.yaml"
    conf.write_text("github_user: octocat\n")
    assert cli.main(["--config", str(conf), "once"]) == 2
    assert "not implemented" in capsys.readouterr().err
